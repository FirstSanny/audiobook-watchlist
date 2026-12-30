from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from . import db
from .abs_client import AbsClient, AbsError, AbsIndex, build_abs_index, find_abs_item
from .audible import (
    PAGE_SIZE,
    AudibleClient,
    ProductInfo,
    matches_author,
    matches_narrator,
    matches_series,
    parse_product,
    product_release_date,
    should_stop_paging,
)
from .config import Settings, parse_language_list
from .mailer import (
    Mailer,
    MailError,
    format_digest_body,
    format_digest_html,
    format_digest_subject,
    format_error_body,
    format_error_html,
    format_error_subject,
)
from .notify import send_ntfy

logger = logging.getLogger(__name__)

AudibleFactory = Callable[[str], AudibleClient]


@dataclass
class ScanReport:
    watches_scanned: int = 0
    watches_failed: int = 0
    titles_new: int = 0
    titles_released: int = 0
    titles_arrived: int = 0
    digest_sent: bool = False
    error_mail_sent: bool = False
    scan_error: str | None = None
    mail_error: str | None = None

    def summary(self) -> str:
        parts = [
            f"watches scanned: {self.watches_scanned}",
            f"watch failures: {self.watches_failed}",
            f"new titles: {self.titles_new}",
            f"released: {self.titles_released}",
            f"arrived: {self.titles_arrived}",
            f"digest sent: {'yes' if self.digest_sent else 'no'}",
        ]
        if self.error_mail_sent:
            parts.append("error mail sent: yes")
        if self.scan_error:
            parts.append(f"scan error: {self.scan_error}")
        if self.mail_error:
            parts.append(f"mail error: {self.mail_error}")
        return "; ".join(parts)


def _short_error(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    return (text or exc.__class__.__name__)[:500]


def load_effective_settings(settings: Settings) -> Settings:
    """Load stored setting overrides with a short-lived database connection."""
    conn = None
    try:
        conn = db.connect(settings.database_path)
        return db.effective_settings(conn, settings)
    except Exception:
        logger.warning("Could not load stored settings; using environment settings", exc_info=True)
        return settings
    finally:
        if conn is not None:
            conn.close()


def _watch_cutoff(watch: Any) -> date:
    created = str(watch["created_at"])[:10]
    return date.fromisoformat(created) - timedelta(days=1)


def _collect_candidates(
    settings: Settings,
    watch: Any,
    client: AudibleClient,
    known: set[str],
    today: date,
) -> list[dict[str, Any]]:
    cutoff = _watch_cutoff(watch)
    languages = parse_language_list(str(watch["languages"]))
    candidates: dict[str, dict[str, Any]] = {}
    page = 0
    while page < settings.audible_max_pages:
        if watch["kind"] == "author":
            products = client.search_products(author=str(watch["name"]), page=page)
            matches = lambda product: matches_author(  # noqa: E731
                product,
                name=str(watch["name"]),
                asin=watch["asin"],
                languages=languages,
            )
        elif watch["kind"] == "narrator":
            products = client.search_products(narrator=str(watch["name"]), page=page)
            matches = lambda product: matches_narrator(  # noqa: E731
                product,
                name=str(watch["name"]),
                languages=languages,
            )
        else:
            products = client.search_products(keywords=str(watch["name"]), page=page)
            matches = lambda product: matches_series(  # noqa: E731
                product,
                series_asin=str(watch["asin"] or ""),
                languages=languages,
            )
        for product in products:
            if not matches(product):
                continue
            asin = str(product.get("asin") or "").strip().upper()
            if not asin or asin in known or asin in candidates:
                continue
            release = product_release_date(product)
            if release is None or date.fromisoformat(release) < cutoff:
                continue
            candidates[asin] = product
        if should_stop_paging(products, page_size=PAGE_SIZE, cutoff_date=cutoff):
            break
        page += 1
    return list(candidates.values())


def _load_abs_index(
    settings: Settings, injected_client: AbsClient | None
) -> tuple[AbsIndex, dict[str, Any]]:
    own_client = injected_client is None
    if injected_client is None:
        if not (settings.abs_base_url and settings.abs_api_key):
            raise AbsError(
                "Audiobookshelf is configured incompletely: ABS_BASE_URL and ABS_API_KEY"
                " must both be set"
            )
        client: AbsClient = AbsClient(settings.abs_base_url, settings.abs_api_key)
    else:
        client = injected_client
    try:
        library = client.resolve_library(settings.abs_library)
        library_id = str(library.get("id") or "")
        if not library_id:
            raise AbsError("Audiobookshelf library has no id")
        items = client.list_items(library_id)
        return build_abs_index(items), library
    finally:
        if own_client:
            client.close()


def title_payload(row: Any) -> dict[str, Any]:
    """Convert a ``titles`` row into the dict shape used by the mail formatters."""

    def parsed(name: str) -> list[Any]:
        try:
            value = json.loads(row[name] or "[]")
        except (TypeError, ValueError):
            return []
        return value if isinstance(value, list) else []

    return {
        "asin": row["asin"],
        "title": row["title"],
        "subtitle": row["subtitle"],
        "authors": parsed("authors"),
        "narrators": parsed("narrators"),
        "series_name": row["series_name"],
        "sequence": row["sequence"],
        "release_date": row["release_date"],
        "is_preorder": bool(row["is_preorder"]),
        "language": row["language"],
        "cover_url": row["cover_url"],
        "audible_url": row["audible_url"],
        "abs_item_id": row["abs_item_id"],
        "state": row["state"],
    }


def _note_mail_error(conn: Any, report: ScanReport, exc: MailError) -> None:
    report.mail_error = str(exc)
    db.meta_set(conn, "last_mail_error", report.mail_error[:500])
    logger.error("Mail delivery failed: %s", exc)


def _send_push(
    conn: Any,
    settings: Settings,
    pending_new: list[Any],
    pending_released: list[Any],
    pending_arrived: list[Any],
    now_iso: str,
) -> None:
    if not (settings.ntfy_enabled and settings.ntfy_url and settings.ntfy_topic):
        return
    if not pending_new and not pending_released and not pending_arrived:
        return
    lines: list[str] = []
    if pending_new:
        count = len(pending_new)
        lines.append(f"{count} new title{'s' if count != 1 else ''}")
    if pending_released:
        count = len(pending_released)
        lines.append(f"{count} title{'s' if count != 1 else ''} now available")
    if pending_arrived:
        count = len(pending_arrived)
        lines.append(f"{count} title{'s' if count != 1 else ''} arrived in Audiobookshelf")
    titles = [str(row["title"]) for row in [*pending_new, *pending_released, *pending_arrived][:5]]
    if titles:
        lines.append("")
        lines.extend(f"- {title}" for title in titles)
    try:
        send_ntfy(settings, "Audiobook watchlist", "\n".join(lines))
    except Exception as exc:
        db.meta_set(conn, "last_push_error", _short_error(exc))
        logger.warning("Push notification failed: %s", exc)
    else:
        db.meta_set(conn, "last_push_at", now_iso)
        db.meta_set(conn, "last_push_error", "")


def _clear_mail_error(conn: Any) -> None:
    db.meta_set(conn, "last_mail_error", "")


def _send_error_mail(
    conn: Any,
    settings: Settings,
    report: ScanReport,
    mailer: Mailer,
    entries: list[str],
) -> None:
    if not entries:
        return
    if not mailer.configured:
        logger.warning("SMTP is not configured; error mail was not sent")
        return
    try:
        mailer.send(
            format_error_subject(len(entries)),
            format_error_body(entries, settings.public_url),
            html_body=format_error_html(
                entries,
                settings.public_url,
                timezone_name=settings.scan_timezone,
            ),
        )
    except MailError as exc:
        _note_mail_error(conn, report, exc)
    else:
        report.error_mail_sent = True
        _clear_mail_error(conn)


def _record_scan_failure(
    conn: Any,
    settings: Settings,
    report: ScanReport,
    mailer: Mailer,
    message: str,
    now_iso: str,
) -> None:
    logger.error("Scan failed: %s", message)
    report.scan_error = message
    db.meta_set(conn, "last_scan_error", message)
    db.meta_set(conn, "last_scan_at", now_iso)
    failures = int(db.meta_get(conn, "scan_failures") or "0") + 1
    db.meta_set(conn, "scan_failures", str(failures))
    if failures == settings.failure_alert_after:
        _send_error_mail(conn, settings, report, mailer, [f"Scan: {message}"])


def _execute_scan(
    settings: Settings,
    now: datetime,
    audible_factory: AudibleFactory | None,
    abs_client: AbsClient | None,
    mailer: Mailer,
) -> ScanReport:
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    today = now.date()
    report = ScanReport()
    conn = db.connect(settings.database_path)
    try:
        settings = db.effective_settings(conn, settings)
        abs_index: AbsIndex | None = None
        if abs_client is not None or settings.abs_configured:
            try:
                abs_index, library = _load_abs_index(settings, abs_client)
            except AbsError as exc:
                _record_scan_failure(conn, settings, report, mailer, _short_error(exc), now_iso)
                return report
            db.meta_set(conn, "abs_library_id", str(library.get("id") or ""))
            db.meta_set(conn, "abs_library_name", str(library.get("name") or ""))
            db.replace_abs_index(conn, abs_index, now_iso)

        watches = db.list_watches(conn)
        error_entries: list[str] = []
        for watch in watches:
            if not watch["active"]:
                continue
            report.watches_scanned += 1
            watch_id = int(watch["id"])
            owner = str(watch["owner"] or "")
            known = db.known_asins(conn, owner=owner)
            if audible_factory is None:
                client: Any = AudibleClient(
                    str(watch["region"]),
                    timeout=settings.audible_timeout,
                    retry_backoff=settings.audible_retry_backoff,
                )
            else:
                client = audible_factory(str(watch["region"]))
            infos: list[ProductInfo] = []
            try:
                candidate_products = _collect_candidates(settings, watch, client, known, today)
                for product in candidate_products:
                    asin = str(product.get("asin") or "").strip().upper()
                    detail = client.product(asin)
                    infos.append(
                        parse_product(
                            detail,
                            region=str(watch["region"]),
                            series_asin=str(watch["asin"]) if watch["kind"] == "series" else None,
                            today=today,
                        )
                    )
            except Exception as exc:
                report.watches_failed += 1
                message = _short_error(exc)
                failures = db.record_watch_failure(conn, watch_id, message)
                logger.warning("Watch %s %r failed: %s", watch["kind"], watch["name"], message)
                if failures == settings.failure_alert_after:
                    error_entries.append(
                        f'{str(watch["kind"]).title()} watch "{watch["name"]}": {message}'
                    )
                continue
            finally:
                close = getattr(client, "close", None)
                if callable(close):
                    close()

            for info in infos:
                matched_id = (
                    find_abs_item(
                        abs_index,
                        asin=info.asin,
                        title=info.title,
                        authors=info.authors,
                    )
                    if abs_index is not None
                    else None
                )
                state = "present" if matched_id else "new"
                notified_at = now_iso if matched_id else None
                inserted = db.insert_title(
                    conn,
                    info,
                    watch_id=watch_id,
                    owner=owner,
                    state=state,
                    abs_item_id=matched_id,
                    notified_at=notified_at,
                    now=now_iso,
                )
                if inserted:
                    known.add(info.asin)
                    if state == "new":
                        report.titles_new += 1
                else:
                    # The title exists for another user; add it to this watch's owner too.
                    known.add(info.asin)
                    db.add_title_member(conn, owner, info.asin, watch_id, now_iso)
            db.record_watch_success(conn, watch_id, now_iso)

        if abs_index is not None:
            for row in db.titles_to_reconcile(conn):
                try:
                    authors = json.loads(row["authors"] or "[]")
                except (TypeError, ValueError):
                    authors = []
                item_id = find_abs_item(
                    abs_index,
                    asin=str(row["asin"]),
                    title=str(row["title"]),
                    authors=authors if isinstance(authors, list) else [],
                )
                if item_id and db.mark_present(conn, str(row["asin"]), item_id, now_iso):
                    report.titles_arrived += 1

        report.titles_released = db.release_due_preorders(conn, today.isoformat(), now_iso)

        pending_new = db.pending_new_titles(conn)
        pending_released = db.pending_released_titles(conn)
        pending_arrived = db.pending_arrived_titles(conn)
        if pending_new or pending_released or pending_arrived:
            if mailer.configured:
                new_payloads = [title_payload(row) for row in pending_new]
                released_payloads = [title_payload(row) for row in pending_released]
                arrived_payloads = [title_payload(row) for row in pending_arrived]
                try:
                    mailer.send(
                        format_digest_subject(
                            len(pending_new), len(pending_arrived), len(pending_released)
                        ),
                        format_digest_body(
                            new_payloads,
                            arrived_payloads,
                            settings.public_url,
                            released_titles=released_payloads,
                        ),
                        html_body=format_digest_html(
                            new_payloads,
                            arrived_payloads,
                            settings.public_url,
                            released_titles=released_payloads,
                            abs_url=settings.abs_link_base_url,
                            now=now,
                            timezone_name=settings.scan_timezone,
                        ),
                    )
                except MailError as exc:
                    _note_mail_error(conn, report, exc)
                else:
                    db.mark_notified(conn, now_iso)
                    db.mark_released_notified(conn, now_iso)
                    db.meta_set(conn, "last_digest_at", now_iso)
                    report.digest_sent = True
                    _clear_mail_error(conn)
            else:
                logger.warning(
                    "SMTP is not configured; %d new, %d now available and %d arrived titles"
                    " are waiting for the next digest",
                    len(pending_new),
                    len(pending_released),
                    len(pending_arrived),
                )
        _send_push(conn, settings, pending_new, pending_released, pending_arrived, now_iso)

        if error_entries:
            _send_error_mail(conn, settings, report, mailer, error_entries)

        db.meta_set(conn, "last_scan_at", now_iso)
        db.meta_set(conn, "last_scan_error", "")
        db.meta_set(conn, "scan_failures", "0")
        return report
    finally:
        conn.close()


def run_scan(
    settings: Settings,
    *,
    now: datetime | None = None,
    audible_factory: AudibleFactory | None = None,
    abs_client: AbsClient | None = None,
    mailer: Mailer | None = None,
) -> ScanReport:
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    settings = load_effective_settings(settings)
    mailer = mailer or Mailer(settings)
    try:
        return _execute_scan(settings, now, audible_factory, abs_client, mailer)
    except Exception as exc:
        logger.exception("Scan aborted unexpectedly")
        report = ScanReport(scan_error=_short_error(exc))
        try:
            conn = db.connect(settings.database_path)
            try:
                _record_scan_failure(
                    conn,
                    settings,
                    report,
                    mailer,
                    _short_error(exc),
                    now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                )
            finally:
                conn.close()
        except Exception:
            logger.exception("Could not record scan failure")
        return report
