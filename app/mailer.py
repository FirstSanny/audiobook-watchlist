from __future__ import annotations

import contextlib
import json
import smtplib
import ssl
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import Settings

_TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates" / "mail"),
    autoescape=select_autoescape(("html", "xml")),
)
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class MailError(RuntimeError):
    pass


def _plural(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def _safe_url(value: Any) -> str:
    text = str(value or "").strip()
    return text if text.startswith(("https://", "http://")) else ""


def _name_list(value: Any) -> str:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = [value]
    if not isinstance(value, (list, tuple)):
        return ""
    return ", ".join(str(part).strip() for part in value if str(part).strip())


def _pretty_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = date.fromisoformat(text[:10])
    except ValueError:
        return text
    return f"{parsed.day} {_MONTHS[parsed.month - 1]} {parsed.year}"


def _day_line(now: datetime | None, timezone_name: str | None) -> str:
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    if timezone_name:
        with contextlib.suppress(ZoneInfoNotFoundError, ValueError):
            moment = moment.astimezone(ZoneInfo(timezone_name))
    return f"{_WEEKDAYS[moment.weekday()]}, {moment.day} {_MONTHS[moment.month - 1]} {moment.year}"


def _public_host(public_url: str) -> str:
    base = public_url.rstrip("/")
    return urlparse(base).netloc or base


def format_digest_subject(new_count: int, arrived_count: int, released_count: int = 0) -> str:
    parts: list[str] = []
    if new_count:
        parts.append(_plural(new_count, "new title", "new titles"))
    if released_count:
        parts.append(f"{_plural(released_count, 'title', 'titles')} now available")
    if arrived_count:
        parts.append(f"{_plural(arrived_count, 'title', 'titles')} arrived in Audiobookshelf")
    if not parts:
        return "Audiobook watchlist digest"
    return "Audiobook watchlist: " + ", ".join(parts)


def format_error_subject(count: int) -> str:
    return f"Audiobook watchlist scan problem: {_plural(count, 'failing watch', 'failing watches')}"


def _title_lines(title: dict[str, Any], public_url: str) -> list[str]:
    lines = [f"- {title['title']}"]
    if title.get("subtitle"):
        lines.append(f"  {title['subtitle']}")
    authors = title.get("authors") or []
    if authors:
        lines.append(f"  Authors: {', '.join(str(author) for author in authors)}")
    if title.get("series_name"):
        series = str(title["series_name"])
        if title.get("sequence"):
            series += f" #{title['sequence']}"
        lines.append(f"  Series: {series}")
    details: list[str] = []
    if title.get("release_date"):
        release = str(title["release_date"])
        if title.get("is_preorder"):
            release += " (preorder)"
        details.append(f"Release: {release}")
    if title.get("language"):
        details.append(f"Language: {title['language']}")
    if details:
        lines.append("  " + " | ".join(details))
    if title.get("audible_url"):
        lines.append(f"  Audible: {title['audible_url']}")
    if title.get("asin"):
        lines.append(f"  Watchlist: {public_url}/titles/{title['asin']}")
    else:
        lines.append(f"  Watchlist: {public_url}/")
    return lines


def format_digest_body(
    new_titles: Iterable[dict[str, Any]],
    arrived_titles: Iterable[dict[str, Any]],
    public_url: str,
    released_titles: Iterable[dict[str, Any]] = (),
) -> str:
    new_list = list(new_titles)
    arrived_list = list(arrived_titles)
    released_list = list(released_titles)
    lines: list[str] = []
    if new_list:
        lines.append(f"New titles ({len(new_list)})")
        lines.append("")
        for title in new_list:
            lines.extend(_title_lines(title, public_url))
            lines.append("")
    if released_list:
        lines.append(f"Now available ({len(released_list)})")
        lines.append("")
        for title in released_list:
            lines.extend(_title_lines(title, public_url))
            lines.append("")
    if arrived_list:
        lines.append(f"Arrived in Audiobookshelf ({len(arrived_list)})")
        lines.append("")
        for title in arrived_list:
            lines.extend(_title_lines(title, public_url))
            lines.append("")
    lines.append(f"Open the watchlist: {public_url}/")
    return "\n".join(lines) + "\n"


def format_error_body(entries: Iterable[str], public_url: str) -> str:
    lines = ["The following watched entries failed repeatedly:", ""]
    lines.extend(f"- {entry}" for entry in entries)
    lines.extend(["", f"Open the watchlist: {public_url}/"])
    return "\n".join(lines) + "\n"


def _digest_title_view(
    title: Mapping[str, Any],
    public_url: str,
    *,
    abs_url: str = "",
    section: str = "new",
) -> dict[str, Any]:
    asin = str(title.get("asin") or "").strip()
    watchlist_url = f"{public_url}/titles/{quote(asin, safe='')}" if asin else f"{public_url}/"
    audible_url = _safe_url(title.get("audible_url"))
    abs_item_id = str(title.get("abs_item_id") or "").strip()
    abs_item_url = (
        f"{abs_url.rstrip('/')}/item/{quote(abs_item_id, safe='')}"
        if abs_url and abs_item_id
        else ""
    )
    if section == "arrived" and abs_item_url:
        buttons = [
            {"label": "Audiobookshelf", "url": abs_item_url, "primary": True},
            {"label": "Watchlist", "url": watchlist_url, "primary": False},
        ]
    else:
        buttons = [{"label": "Open in watchlist", "url": watchlist_url, "primary": True}]
        if audible_url:
            buttons.append({"label": "Audible", "url": audible_url, "primary": False})
    title_text = str(title.get("title") or "").strip() or "Untitled"
    authors = _name_list(title.get("authors"))
    narrators = _name_list(title.get("narrators"))
    series = str(title.get("series_name") or "").strip()
    sequence = str(title.get("sequence") or "").strip()
    if series and sequence:
        series = f"{series} #{sequence}"
    language = str(title.get("language") or "").strip()
    if language:
        language = language[:1].upper() + language[1:]
    meta_parts = [part for part in (series, language) if part]
    release_date = _pretty_date(title.get("release_date"))
    is_preorder = bool(title.get("is_preorder"))
    release_line = ""
    if release_date:
        release_line = f"Releases {release_date}" if is_preorder else f"Released {release_date}"
    return {
        "asin": asin,
        "title": title_text,
        "subtitle": str(title.get("subtitle") or "").strip(),
        "authors_line": f"by {authors}" if authors else "",
        "narrators_line": f"Narrated by {narrators}" if narrators else "",
        "meta_line": " · ".join(meta_parts),
        "release_line": release_line,
        "is_preorder": is_preorder,
        "cover_url": _safe_url(title.get("cover_url")),
        "cover_letter": title_text[:1].upper() or "?",
        "watchlist_url": watchlist_url,
        "primary_url": buttons[0]["url"],
        "buttons": buttons,
    }


def format_digest_html(
    new_titles: Iterable[dict[str, Any]],
    arrived_titles: Iterable[dict[str, Any]],
    public_url: str,
    released_titles: Iterable[dict[str, Any]] = (),
    *,
    abs_url: str = "",
    now: datetime | None = None,
    timezone_name: str | None = None,
    test_notice: str = "",
    headline: str | None = None,
) -> str:
    base = public_url.rstrip("/")
    new_list = list(new_titles)
    arrived_list = list(arrived_titles)
    released_list = list(released_titles)
    sections: list[dict[str, Any]] = []
    if new_list:
        sections.append(
            {
                "label": "New titles",
                "count": len(new_list),
                "titles": [
                    _digest_title_view(title, base, abs_url=abs_url, section="new")
                    for title in new_list
                ],
            }
        )
    if released_list:
        sections.append(
            {
                "label": "Now available",
                "count": len(released_list),
                "titles": [
                    _digest_title_view(title, base, abs_url=abs_url, section="released")
                    for title in released_list
                ],
            }
        )
    if arrived_list:
        sections.append(
            {
                "label": "Arrived in Audiobookshelf",
                "count": len(arrived_list),
                "titles": [
                    _digest_title_view(title, base, abs_url=abs_url, section="arrived")
                    for title in arrived_list
                ],
            }
        )
    headline_parts: list[str] = []
    if new_list:
        headline_parts.append(_plural(len(new_list), "new title", "new titles"))
    if released_list:
        headline_parts.append(
            _plural(len(released_list), "title now available", "titles now available")
        )
    if arrived_list:
        headline_parts.append(
            _plural(
                len(arrived_list),
                "title arrived in Audiobookshelf",
                "titles arrived in Audiobookshelf",
            )
        )
    title_text = headline or " · ".join(headline_parts) or "Audiobook watchlist digest"
    title_text = title_text[:1].upper() + title_text[1:]
    display_parts = (
        [headline]
        if headline
        else [part.replace(" ", "\u00a0", 1) for part in headline_parts] or [title_text]
    )
    display_headline = ", ".join(display_parts)
    preview: list[str] = []
    for group in (new_list, released_list, arrived_list):
        for title in group:
            name = str(title.get("title") or "").strip()
            if name:
                preview.append(name)
    preheader = " · ".join(preview[:3])
    if len(preview) > 3:
        preheader += f" · +{len(preview) - 3} more"
    return _TEMPLATES.get_template("digest.html").render(
        headline=title_text,
        display_headline=display_headline,
        preheader=preheader or title_text,
        date_line=_day_line(now, timezone_name),
        sections=sections,
        public_url=base,
        public_host=_public_host(base),
        brand_icon_url=f"{base}/static/icons/icon-192.png",
        test_notice=test_notice,
    )


def format_error_html(
    entries: Iterable[str],
    public_url: str,
    *,
    now: datetime | None = None,
    timezone_name: str | None = None,
) -> str:
    base = public_url.rstrip("/")
    entry_list = [str(entry) for entry in entries]
    headline = f"Scan problem: {_plural(len(entry_list), 'failing watch', 'failing watches')}"
    return _TEMPLATES.get_template("problem.html").render(
        headline=headline,
        preheader=f"{_plural(len(entry_list), 'watched entry', 'watched entries')} failed"
        " repeatedly during recent scans.",
        date_line=_day_line(now, timezone_name),
        entries=entry_list,
        public_url=base,
        public_host=_public_host(base),
        brand_icon_url=f"{base}/static/icons/icon-192.png",
    )


class Mailer:
    def __init__(
        self,
        settings: Settings,
        *,
        smtp_cls: type[smtplib.SMTP] = smtplib.SMTP,
        smtp_ssl_cls: type[smtplib.SMTP_SSL] = smtplib.SMTP_SSL,
    ) -> None:
        self.settings = settings
        self._smtp_cls = smtp_cls
        self._smtp_ssl_cls = smtp_ssl_cls

    @property
    def configured(self) -> bool:
        return bool(
            self.settings.smtp_host and self.settings.smtp_from and self.settings.mail_recipients
        )

    def send(self, subject: str, body: str, html_body: str | None = None) -> None:
        if not self.configured:
            raise MailError("SMTP is not configured")
        settings = self.settings
        message = EmailMessage()
        message["From"] = settings.smtp_from
        message["To"] = ", ".join(settings.mail_recipients)
        message["Subject"] = subject
        message.set_content(body)
        if html_body:
            message.add_alternative(html_body, subtype="html")
        context = ssl.create_default_context()
        try:
            if settings.smtp_port == 465:
                server: Any = self._smtp_ssl_cls(
                    settings.smtp_host,
                    settings.smtp_port,
                    timeout=settings.smtp_timeout,
                    context=context,
                )
            else:
                server = self._smtp_cls(
                    settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout
                )
            with server:
                if settings.smtp_port != 465:
                    server.ehlo()
                    server.starttls(context=context)
                    server.ehlo()
                if settings.smtp_user:
                    server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(message)
        except (OSError, smtplib.SMTPException) as exc:
            raise MailError(f"SMTP delivery failed: {exc}") from exc
