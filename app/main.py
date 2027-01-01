from __future__ import annotations

import asyncio
import base64
import calendar
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import pass_context
from markupsafe import Markup, escape
from pydantic import ValidationError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import catalog, db, recommender
from .abs_client import AbsClient, AbsError, AbsIndex, find_abs_item
from .audible import ProductInfo
from .auth import create_oauth, csrf_matches, new_csrf_token
from .catalog import AudibleClientFactory, CatalogCache
from .config import Settings, parse_language_list
from .i18n import SUPPORTED_LANGUAGES, translate, translate_plural
from .mailer import Mailer, MailError, format_digest_body, format_digest_html
from .notify import NotifyError, send_ntfy
from .recommender import LlmClient, LlmError
from .scanner import load_effective_settings, run_scan, title_payload

logger = logging.getLogger(__name__)

PUBLIC_PATHS = frozenset(
    {
        "/healthz",
        "/auth/login",
        "/auth/callback",
        "/manifest.webmanifest",
        "/sw.js",
        "/offline",
        "/favicon.ico",
    }
)
STATE_LABELS = {
    "new": "New",
    "reserved": "Reserved",
    "bought": "Bought",
    "present": "Present",
    "ignored": "Ignored",
}
LIST_SHELVES = (
    ("reserved", "Reserved"),
    ("bought", "Bought"),
    ("present", "Available in Audiobookshelf"),
    ("ignored", "Ignored"),
)
DISCOVER_BROWSE_SORTS = (
    ("best", "BestSellers", "Bestsellers"),
    ("new", "-ReleaseDate", "New releases"),
    ("rating", "AvgRating", "Top rated"),
)
SEARCH_SORTS = (
    ("newest", "Newest"),
    ("oldest", "Oldest"),
    ("title", "Title (A-Z)"),
    ("author", "Author (A-Z)"),
)
_ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")
_REGION_RE = re.compile(r"^[a-z0-9-]{2,8}$")
_LANGUAGE_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9 -]*$")
_WATCH_KINDS = frozenset({"author", "narrator", "series"})
_NUMBER_RE = re.compile(r"^\d+(?:\.\d+)?$")
_ITEM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
HISTORY_PAGE_SIZE = 50
HISTORY_FETCH_PAGE_SIZE = 500
# Safety ceiling only: every Audiobookshelf page is fetched up to this many sessions.
HISTORY_MAX_SESSIONS = 20000
HISTORY_USERS_TTL = 300
HISTORY_SESSIONS_TTL = 120
HISTORY_LIBRARY_TTL = 300
RECO_CACHE_SECONDS = 600
HISTORY_RANGES = (
    ("all", "All time"),
    ("7", "Last 7 days"),
    ("30", "Last 30 days"),
    ("90", "Last 90 days"),
    ("365", "Last 365 days"),
)
HISTORY_TYPES = (
    ("all", "All types"),
    ("book", "Books"),
    ("podcast", "Podcasts"),
)
HISTORY_SORTS = (
    ("newest", "Newest first"),
    ("oldest", "Oldest first"),
)
APP_LANGUAGE_OPTIONS = (
    ("en", "English"),
    ("de", "Deutsch"),
)
AUDIOBOOK_LANGUAGE_OPTIONS = (
    ("german", "German"),
    ("english", "English"),
    ("french", "French"),
    ("spanish", "Spanish"),
    ("italian", "Italian"),
    ("dutch", "Dutch"),
    ("polish", "Polish"),
    ("swedish", "Swedish"),
    ("japanese", "Japanese"),
)


class LoginRequiredMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Any) -> Any:
        path = request.url.path
        if path in PUBLIC_PATHS or path.startswith("/static/"):
            return await call_next(request)
        if not request.session.get("user"):
            return RedirectResponse("/auth/login", status_code=302)
        return await call_next(request)


def next_scan_datetime(now: datetime, scan_time: str, timezone_name: str) -> datetime:
    tz = ZoneInfo(timezone_name)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    local_now = now.astimezone(tz)
    hour_text, minute_text = scan_time.split(":", 1)
    target = local_now.replace(
        hour=int(hour_text), minute=int(minute_text), second=0, microsecond=0
    )
    if target <= local_now:
        target += timedelta(days=1)
    return target


async def _scheduler_loop(base_settings: Settings, stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        settings = await asyncio.to_thread(load_effective_settings, base_settings)
        now = datetime.now(UTC)
        target = next_scan_datetime(now, settings.scan_time, settings.scan_timezone)
        delay = max(0.0, (target - now).total_seconds())
        logger.info("Next scan scheduled at %s", target.isoformat())
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
            return
        except TimeoutError:
            pass
        try:
            report = await asyncio.to_thread(run_scan, settings)
            logger.info("Scheduled scan finished: %s", report.summary())
        except Exception:
            logger.exception("Scheduled scan failed unexpectedly")


async def read_form_values(request: Request) -> dict[str, list[str]]:
    body = await request.body()
    if len(body) > 65536:
        raise HTTPException(status_code=413, detail="Form body too large")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="Invalid form encoding") from None
    try:
        parsed = parse_qs(text, keep_blank_values=True, max_num_fields=50)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid form data") from None
    return {key: values for key, values in parsed.items() if values}


async def read_form(request: Request) -> dict[str, str]:
    values = await read_form_values(request)
    return {key: entries[0] for key, entries in values.items() if entries}


def _flash(request: Request, message: str, level: str = "info", **params: Any) -> None:
    payload: dict[str, Any] = {"message": message, "level": level}
    if params:
        payload["params"] = params
    request.session["flash"] = payload


def _csrf_for(request: Request) -> str:
    token = request.session.get("csrf")
    if not isinstance(token, str) or not token:
        token = new_csrf_token()
        request.session["csrf"] = token
    return token


async def _read_form_and_csrf(request: Request) -> dict[str, str]:
    form = await read_form(request)
    if not csrf_matches(request, form.get("csrf", "")):
        raise HTTPException(status_code=400, detail="Invalid CSRF token")
    return form


async def _read_form_values_and_csrf(request: Request) -> dict[str, list[str]]:
    form = await read_form_values(request)
    csrf = (form.get("csrf") or [""])[0]
    if not csrf_matches(request, csrf):
        raise HTTPException(status_code=400, detail="Invalid CSRF token")
    return form


def _next_target(form: dict[str, str], default: str = "/") -> str:
    target = (form.get("next") or "").strip()
    if (
        target.startswith("/")
        and not target.startswith("//")
        and not any(char in target for char in ("\\", "\r", "\n"))
    ):
        return target
    return default


def _redirect_back(form: dict[str, str], default: str = "/") -> RedirectResponse:
    return RedirectResponse(_next_target(form, default), status_code=303)


def current_user_role(request: Request, conn: Any) -> str:
    username = str(request.session.get("user") or "")
    if not username:
        return "user"
    row = db.get_user(conn, username)
    if row is None:
        return "user"
    return str(row["role"])


def current_language(request: Request, conn: Any) -> str:
    """Return the signed-in user's UI language, defaulting to English."""
    username = str(request.session.get("user") or "")
    if not username:
        return "en"
    language = db.get_user_preferences(conn, username)["language"].strip().lower()
    if language in SUPPORTED_LANGUAGES:
        return language
    return "en"


def _preferred_language_text(conn: Any, username: str, active: Settings) -> str:
    """Default audiobook languages for new watches: user preference, then settings."""
    stored = ""
    if username:
        stored = db.get_user_preferences(conn, username)["audiobook_languages"]
    tokens = sorted(parse_language_list(stored))
    if tokens:
        return ",".join(tokens)
    return _default_language_text(active)


def _counted(count: int, singular: str, plural: str, lang: str) -> str:
    if count == 1:
        return translate(singular, lang)
    return translate(plural, lang, count=count)


def _require_admin(request: Request, conn: Any) -> None:
    if current_user_role(request, conn) != "admin":
        raise HTTPException(status_code=403, detail="Admin access required.")


_MONTH_ABBR_DE = (
    "Jan",
    "Feb",
    "Mär",
    "Apr",
    "Mai",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Okt",
    "Nov",
    "Dez",
)


def _format_date(value: str | None, lang: str = "en") -> str:
    if not value:
        return ""
    try:
        parsed = date.fromisoformat(value[:10])
    except ValueError:
        return value
    month = _MONTH_ABBR_DE[parsed.month - 1] if lang == "de" else calendar.month_abbr[parsed.month]
    return f"{parsed.day} {month} {parsed.year}"


def _format_runtime(minutes: Any, lang: str = "en") -> str:
    if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes <= 0:
        return ""
    hours, mins = divmod(minutes, 60)
    parts: list[str] = []
    if hours:
        unit = translate("hr" if hours == 1 else "hrs", lang)
        parts.append(f"{hours} {unit}")
    if mins:
        unit = translate("min" if mins == 1 else "mins", lang)
        parts.append(f"{mins} {unit}")
    return " ".join(parts)


def _language_label(code: str, lang: str = "en") -> str:
    label = dict(AUDIOBOOK_LANGUAGE_OPTIONS).get(code)
    return translate(label, lang) if label else code


def _rating_texts(average: Any, count: Any, reviews: Any, lang: str = "en") -> tuple[str, str]:
    """Short card text (``★ 4.5 (666)``) and detail text for a rating."""
    if not isinstance(average, (int, float)) or isinstance(average, bool) or average <= 0:
        return "", ""
    short = f"★ {average:.1f}"
    if isinstance(count, int) and count > 0:
        short += f" ({count})"
    parts = [f"{average:.1f} / 5"]
    if isinstance(count, int) and count > 0:
        parts.append(_counted(count, "1 rating", "{count} ratings", lang))
    if isinstance(reviews, int) and reviews > 0:
        parts.append(_counted(reviews, "1 review", "{count} reviews", lang))
    return short, " · ".join(parts)


def _json_list(value: Any) -> list[str]:
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if isinstance(item, str) and item.strip()]


def _sequence_sort_key(sequence: Any) -> tuple[int, float, str]:
    text = str(sequence or "").strip()
    if not text:
        return (2, 0.0, "")
    if _NUMBER_RE.fullmatch(text):
        return (0, float(text), text)
    return (1, 0.0, text.casefold())


def _validation_message(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        message = str(error.get("msg") or "invalid value")
        parts.append(f"{location}: {message}" if location else message)
    return "; ".join(parts) or "Invalid settings."


def _serialize_setting(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def _meta_view(meta: dict[str, Any]) -> dict[str, str]:
    keys = (
        "last_scan_at",
        "last_scan_error",
        "last_mail_error",
        "last_digest_at",
        "last_push_at",
        "last_push_error",
    )
    return {key: str(meta.get(key) or "") for key in keys}


def _base_context(request: Request, conn: Any, current_user: str) -> dict[str, Any]:
    current_url = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return {
        "request": request,
        "user": current_user,
        "csrf": _csrf_for(request),
        "is_admin": current_user_role(request, conn) == "admin",
        "flash": request.session.pop("flash", None),
        "meta": _meta_view(db.all_meta(conn)),
        "lang": current_language(request, conn),
        "current_url": current_url,
    }


def _pluralize(count: int, singular: str, plural: str | None = None) -> str:
    if count == 1:
        return f"{count} {singular}"
    return f"{count} {plural or singular + 's'}"


def _default_language_text(active: Settings) -> str:
    return ",".join(sorted(parse_language_list(active.audible_languages)))


def _clean_wish(value: str | None) -> str:
    """Collapse whitespace in a free-text recommendation wish and cap its length."""
    return " ".join((value or "").split())[: recommender.MAX_WISH_LENGTH]


def _catalog_params(request: Request) -> dict[str, Any]:
    return {
        "client_factory": request.app.state.audible_factory,
        "cache": request.app.state.catalog_cache,
    }


def _audible_app_url(audible_url: str | None) -> str:
    value = str(audible_url or "")
    if "://" not in value:
        return ""
    return "audible://" + value.split("://", 1)[1]


def _abs_app_url(item_id: str | None) -> str:
    return f"audiobookshelf://item/{quote(str(item_id), safe='')}" if item_id else ""


def _catalog_title_view(
    info: ProductInfo,
    lang: str = "en",
    *,
    abs_index: AbsIndex | None = None,
    abs_link_base: str = "",
) -> dict[str, Any]:
    release_date = info.release_date
    release_text = ""
    if release_date:
        prefix = translate("Preorder · " if info.is_preorder else "Released ", lang)
        release_text = prefix + _format_date(release_date, lang)
    title_text = info.title.strip()
    item_id = (
        find_abs_item(abs_index, asin=info.asin, title=info.title, authors=info.authors)
        if abs_index is not None
        else None
    )
    abs_url = f"{abs_link_base}/item/{item_id}" if item_id and abs_link_base else None
    rating_text, rating_detail_text = _rating_texts(
        info.rating_average, info.rating_count, info.rating_reviews, lang
    )
    return {
        "asin": info.asin,
        "title": info.title,
        "subtitle": info.subtitle,
        "authors": list(info.authors),
        "narrators": list(info.narrators),
        "series_name": info.series_name,
        "series_asin": info.series_asin,
        "sequence": info.sequence,
        "language": info.language,
        "release_date": release_date,
        "release_date_display": _format_date(release_date or "", lang),
        "release_text": release_text,
        "is_preorder": info.is_preorder,
        "cover_url": info.cover_url,
        "cover_letter": title_text[:1].upper() or "?",
        "runtime_length_min": info.runtime_length_min,
        "runtime_text": _format_runtime(info.runtime_length_min, lang),
        "publisher": info.publisher,
        "description": info.description,
        "rating_average": info.rating_average,
        "rating_count": info.rating_count,
        "rating_reviews": info.rating_reviews,
        "rating_text": rating_text,
        "rating_detail_text": rating_detail_text,
        "audible_url": info.audible_url,
        "audible_app_url": _audible_app_url(info.audible_url),
        "state": "",
        "state_label": "",
        "reserved_by": None,
        "bought_by": None,
        "ignored_by": None,
        "in_abs": bool(item_id),
        "abs_url": abs_url,
        "abs_app_url": _abs_app_url(item_id),
        "can_reserve": False,
        "can_release": False,
        "can_buy": False,
        "can_ignore": False,
        "in_watchlist": False,
        "catalog": True,
        "ignore_meta": _ignore_meta(
            info.asin, info.title, info.authors, info.series_name, info.series_asin
        ),
        "ignore_author": list(info.authors)[0] if info.authors else "",
        "ignore_series_name": info.series_name or "",
        "ignore_series_asin": info.series_asin or "",
    }


def _library_title_keys(context: dict[str, Any]) -> set[tuple[str, str]]:
    """Identities of the titles shown in the unlistened library shelf."""
    return {
        recommender.title_identity(view.get("title") or "", view.get("authors") or [])
        for view in context.get("reco_library") or []
    }


def _drop_title_keys(
    views: list[dict[str, Any]], keys: set[tuple[str, str]]
) -> list[dict[str, Any]]:
    if not keys:
        return views
    return [
        view
        for view in views
        if recommender.title_identity(view.get("title") or "", view.get("authors") or [])
        not in keys
    ]


IGNORE_REASON_LABELS = {
    "already_read": "Already read/listened",
    "disliked": "Didn't like it",
}


def _ignore_reason_label(reason: str, lang: str = "en") -> str:
    return translate(IGNORE_REASON_LABELS.get(reason, reason), lang)


def _ignore_rules(
    rows: list[Any],
    series_rows: list[Any],
    author_rows: list[Any] | None = None,
) -> recommender.IgnoreRules:
    asins: set[str] = set()
    title_keys: set[tuple[str, str]] = set()
    series_keys: set[str] = set()
    series_asins: set[str] = set()
    author_keys: set[str] = set()
    for row in rows:
        asin = str(row["asin"] or "").strip().upper()
        if asin:
            asins.add(asin)
        title_keys.add(
            recommender.title_identity(str(row["title"] or ""), _json_list(row["authors"]))
        )
    for row in series_rows:
        key = str(row["series_key"] or "").strip().casefold()
        if key:
            series_keys.add(key)
        asin = str(row["series_asin"] or "").strip().upper()
        if asin:
            series_asins.add(asin)
    for row in author_rows or []:
        key = str(row["author_key"] or "").strip().casefold()
        if key:
            author_keys.add(key)
    return recommender.IgnoreRules(
        asins=frozenset(asins),
        title_keys=frozenset(title_keys),
        series_keys=frozenset(series_keys),
        series_asins=frozenset(series_asins),
        author_keys=frozenset(author_keys),
    )


def _drop_ignored_views(
    views: list[dict[str, Any]], rules: recommender.IgnoreRules
) -> list[dict[str, Any]]:
    return [
        view
        for view in views
        if not rules.matches(
            asin=str(view.get("asin") or ""),
            title=str(view.get("title") or ""),
            authors=view.get("authors") or [],
            series_name=str(view.get("series_name") or ""),
            series_asin=str(view.get("series_asin") or ""),
        )
    ]


def _encode_ignore_meta(payload: dict[str, Any]) -> str:
    """Opaque form payload for the ignore list; keeps duplicate title text out of the markup."""
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_ignore_meta(raw: str) -> dict[str, Any] | None:
    try:
        decoded = base64.urlsafe_b64decode(str(raw).encode("ascii")).decode("utf-8")
        entry = json.loads(decoded)
    except (ValueError, UnicodeDecodeError):
        return None
    return entry if isinstance(entry, dict) else None


def _ignore_meta(
    asin: Any, title: Any, authors: Any, series_name: Any, series_asin: Any = ""
) -> str:
    return _encode_ignore_meta(
        {
            "asin": str(asin or "").strip().upper(),
            "title": str(title or ""),
            "authors": [str(name) for name in (authors or []) if str(name or "").strip()],
            "series_name": str(series_name or ""),
            "series_asin": str(series_asin or ""),
        }
    )


def _ignore_candidate(
    view: dict[str, Any], lang: str, ignored_reasons: dict[str, str]
) -> dict[str, Any]:
    asin = str(view.get("asin") or "").strip().upper()
    authors = [str(name) for name in view.get("authors") or [] if str(name or "").strip()]
    series_name = str(view.get("series_name") or "").strip()
    series_asin = str(view.get("series_asin") or "").strip()
    series_text = series_name
    if series_name and view.get("sequence"):
        series_text = f"{series_name} #{view['sequence']}"
    reason = ignored_reasons.get(asin, "")
    meta = {
        "asin": asin,
        "title": str(view.get("title") or ""),
        "authors": authors,
        "series_name": series_name,
        "series_asin": series_asin,
    }
    title_text = str(view.get("title") or "")
    return {
        "asin": asin,
        "title": title_text,
        "authors_text": ", ".join(authors),
        "series_text": series_text,
        "cover_url": view.get("cover_url"),
        "cover_letter": view.get("cover_letter") or title_text[:1].upper() or "?",
        "already_ignored": bool(reason),
        "reason_label": _ignore_reason_label(reason, lang) if reason else "",
        "meta_json": _encode_ignore_meta(meta),
        "url": f"/titles/{asin}",
    }


def _abs_item_view(
    item: recommender.LibraryItem,
    *,
    abs_link_base: str = "",
) -> dict[str, Any]:
    """Card view for a title that is already in Audiobookshelf."""
    abs_url = f"{abs_link_base}/item/{item.item_id}" if abs_link_base else ""
    title_text = item.title.strip()
    return {
        "item_id": item.item_id,
        "asin": item.asin,
        "title": item.title,
        "authors": list(item.authors),
        "authors_text": ", ".join(item.authors),
        "series_name": item.series_name,
        "series_text": item.series_name,
        "cover_letter": title_text[:1].upper() or "?",
        "has_cover": item.has_cover,
        "cover_url": f"/history/cover/{item.item_id}" if item.has_cover else "",
        "abs_url": abs_url,
        "url": abs_url or (f"/titles/{item.asin}" if item.asin else ""),
        "ignore_meta": _ignore_meta(item.asin, item.title, item.authors, item.series_name, ""),
        "ignore_author": list(item.authors)[0] if item.authors else "",
        "ignore_series_name": item.series_name or "",
        "ignore_series_asin": "",
    }


def _merge_title_views(
    local_views: list[dict[str, Any]], catalog_views: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Merge catalogue results into local title views; local rows win by ASIN."""
    merged = list(local_views)
    seen = {str(view["asin"]).upper() for view in merged}
    for view in catalog_views:
        asin = str(view["asin"]).upper()
        if asin in seen:
            continue
        seen.add(asin)
        merged.append(view)
    return merged


def _sort_views_by_release(views: list[dict[str, Any]]) -> None:
    views.sort(
        key=lambda view: (
            str(view["release_date"] or ""),
            str(view["title"]).casefold(),
        ),
        reverse=True,
    )


def _find_follow_watch(
    watches: list[Any],
    *,
    kind: str,
    name: str | None = None,
    asin: str | None = None,
) -> Any:
    if kind == "series":
        wanted_asin = (asin or "").strip().upper()
        return next(
            (
                watch
                for watch in watches
                if watch["kind"] == "series"
                and str(watch["asin"] or "").strip().upper() == wanted_asin
            ),
            None,
        )
    wanted_name = " ".join((name or "").split()).casefold()
    return next(
        (
            watch
            for watch in watches
            if watch["kind"] == kind
            and " ".join(str(watch["name"]).split()).casefold() == wanted_name
        ),
        None,
    )


def _watch_fields(
    form: dict[str, str],
    active: Settings,
    *,
    default_languages: str | None = None,
) -> tuple[dict[str, str] | None, str]:
    kind = (form.get("kind") or "").strip().lower()
    name = (form.get("name") or "").strip()
    asin = (form.get("asin") or "").strip().upper()
    region = (form.get("region") or active.audible_region).strip().lower()
    languages_raw = (form.get("languages") or default_languages or active.audible_languages).strip()
    if kind not in _WATCH_KINDS:
        return None, "Choose author, narrator or series."
    if not name or len(name) > 200:
        return None, "Enter a name (at most 200 characters)."
    if asin and not _ASIN_RE.fullmatch(asin):
        return None, "ASIN must be 10 letters or digits."
    if kind == "series" and not asin:
        return None, "A series watch needs the series ASIN."
    if not _REGION_RE.fullmatch(region):
        return None, "Region must be a short code such as de, uk or us."
    tokens, error = _parse_language_tokens([languages_raw])
    if tokens is None:
        return None, error
    return (
        {
            "kind": kind,
            "name": name,
            "asin": asin,
            "region": region,
            "languages": ",".join(tokens),
        },
        "",
    )


def _parse_language_tokens(raw_values: list[str]) -> tuple[list[str] | None, str]:
    tokens: list[str] = []
    for raw in raw_values:
        for token in raw.split(","):
            cleaned = token.strip().lower()
            if not cleaned:
                continue
            if len(cleaned) > 30 or not _LANGUAGE_TOKEN_RE.fullmatch(cleaned):
                return None, "Languages must be comma-separated words such as german,english."
            tokens.append(cleaned)
    if not tokens:
        return None, "Enter at least one language."
    return sorted(set(tokens)), ""


def default_abs_factory(settings: Settings) -> AbsClient | None:
    if not (settings.abs_base_url and settings.abs_api_key):
        return None
    return AbsClient(settings.abs_base_url, settings.abs_api_key, timeout=20.0)


def default_llm_factory(settings: Settings) -> LlmClient | None:
    if not settings.llm_endpoint_set:
        return None
    return LlmClient(
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        api_key=settings.llm_api_key,
        timeout=settings.llm_timeout,
    )


def _llm_client(request: Request, active: Settings) -> tuple[Any, bool]:
    factory = getattr(request.app.state, "llm_factory", None)
    if factory is None:
        return None, False
    client = factory(active)
    if client is None:
        return None, False
    return client, bool(getattr(request.app.state, "llm_factory_owned", False))


def _close_llm_client(client: Any, owned: bool) -> None:
    if not owned or client is None:
        return
    close = getattr(client, "close", None)
    if callable(close):
        close()


def _abs_client(request: Request, active: Settings) -> tuple[Any, bool]:
    factory = getattr(request.app.state, "abs_factory", None)
    if factory is None:
        return None, False
    client = factory(active)
    if client is None:
        return None, False
    return client, bool(getattr(request.app.state, "abs_factory_owned", False))


def _close_abs_client(client: Any, owned: bool) -> None:
    if not owned or client is None:
        return
    close = getattr(client, "close", None)
    if callable(close):
        close()


def _cached_abs_users(request: Request, client: Any, active: Settings) -> list[dict[str, Any]]:
    cache = request.app.state.history_cache
    key = ("abs_users", active.abs_base_url)
    cached = cache.get(key, HISTORY_USERS_TTL)
    if isinstance(cached, list):
        return cached
    users = client.list_users()
    if not isinstance(users, list):
        raise AbsError("Audiobookshelf users response is invalid")
    cache.set(key, users, HISTORY_USERS_TTL)
    return users


def _cached_abs_library_items(request: Request, client: Any, active: Settings) -> list[Any]:
    """Audiobookshelf library titles (all of them), cached for a few minutes."""
    cache = request.app.state.history_cache
    key = ("abs_library_items", active.abs_base_url, active.abs_library)
    cached = cache.get(key, HISTORY_LIBRARY_TTL)
    if isinstance(cached, list):
        return cached
    library = client.resolve_library(active.abs_library)
    library_id = str(library.get("id") or "")
    if not library_id:
        raise AbsError("Audiobookshelf library has no id")
    items = recommender.library_items_from_abs(client.list_items(library_id))
    cache.set(key, items, HISTORY_LIBRARY_TTL)
    return items


def resolve_abs_user(
    conn: Any, settings: Settings, request: Request
) -> tuple[dict[str, Any] | None, str]:
    """Match the signed-in watchlist user to an Audiobookshelf user.

    Email wins over username. Returns ``(user, reason)`` where reason is one of
    ``ok``, ``not_configured``, ``unavailable`` or ``unmapped``.
    """
    active = db.effective_settings(conn, settings)
    client, owned = _abs_client(request, active)
    if client is None:
        return None, "not_configured"
    try:
        users = _cached_abs_users(request, client, active)
    except AbsError:
        return None, "unavailable"
    finally:
        _close_abs_client(client, owned)
    email = str(request.session.get("email") or "").strip()
    username = str(request.session.get("user") or "").strip()
    if email:
        wanted_email = email.casefold()
        for user in users:
            other = str(user.get("email") or "").strip()
            if other and other.casefold() == wanted_email:
                return user, "ok"
    if username:
        wanted_name = username.casefold()
        for user in users:
            other = str(user.get("username") or "").strip()
            if other and other.casefold() == wanted_name:
                return user, "ok"
    return None, "unmapped"


def _fetch_abs_sessions(client: Any, user_id: str) -> list[dict[str, Any]]:
    """Fetch every listening session of one Audiobookshelf user.

    All pages reported by the API are walked (large pages, remaining pages in
    parallel); ``HISTORY_MAX_SESSIONS`` is only a runaway guard.
    """
    page_size = HISTORY_FETCH_PAGE_SIZE
    max_pages = max(1, (HISTORY_MAX_SESSIONS + page_size - 1) // page_size)
    first = client.user_sessions(user_id, page=0, items_per_page=page_size)
    if not isinstance(first, dict):
        raise AbsError("Audiobookshelf sessions response has no sessions list")
    batches: list[Any] = [first]
    pages = 1
    num_pages = first.get("numPages")
    total = first.get("total")
    if isinstance(num_pages, int) and num_pages > 0:
        pages = min(max_pages, num_pages)
    elif isinstance(total, int) and total > 0:
        pages = min(max_pages, (total + page_size - 1) // page_size)
    first_batch = first.get("sessions")
    if isinstance(first_batch, list) and len(first_batch) < page_size:
        pages = 1
    if pages > 1:

        def fetch_page(page: int) -> Any:
            return client.user_sessions(user_id, page=page, items_per_page=page_size)

        with ThreadPoolExecutor(max_workers=min(6, pages - 1)) as pool:
            futures = {pool.submit(fetch_page, page): page for page in range(1, pages)}
            results: dict[int, Any] = {}
            for future, page in futures.items():
                try:
                    results[page] = future.result()
                except Exception as exc:  # noqa: BLE001 - wrap as AbsError below
                    raise AbsError(f"Audiobookshelf sessions page {page} failed: {exc}") from exc
        batches.extend(results[page] for page in range(1, pages))
    sessions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for data in batches:
        batch = data.get("sessions") if isinstance(data, dict) else None
        if not isinstance(batch, list):
            raise AbsError("Audiobookshelf sessions response has no sessions list")
        for item in batch:
            if not isinstance(item, dict):
                continue
            session_id = str(item.get("id") or "")
            if session_id:
                if session_id in seen:
                    continue
                seen.add(session_id)
            sessions.append(dict(item))
            if len(sessions) >= HISTORY_MAX_SESSIONS:
                break
        if len(sessions) >= HISTORY_MAX_SESSIONS:
            break
    return sessions[:HISTORY_MAX_SESSIONS]


def _load_history_sessions(
    request: Request, active: Settings, user_id: str
) -> list[dict[str, Any]]:
    cache = request.app.state.history_cache
    key = ("abs_sessions", active.abs_base_url, user_id)
    cached = cache.get(key, HISTORY_SESSIONS_TTL)
    if isinstance(cached, list):
        return cached
    client, owned = _abs_client(request, active)
    if client is None:
        raise AbsError("Audiobookshelf is not configured")
    try:
        sessions = _fetch_abs_sessions(client, user_id)
    finally:
        _close_abs_client(client, owned)
    cache.set(key, sessions, HISTORY_SESSIONS_TTL)
    return sessions


def _session_metadata(session: dict[str, Any]) -> dict[str, Any]:
    meta = session.get("mediaMetadata")
    return meta if isinstance(meta, dict) else {}


def _session_title(session: dict[str, Any]) -> str:
    meta = _session_metadata(session)
    title = str(session.get("displayTitle") or meta.get("title") or "").strip()
    return title or "Untitled"


def _session_author_names(session: dict[str, Any]) -> list[str]:
    raw = _session_metadata(session).get("authors")
    names: list[str] = []
    if isinstance(raw, list):
        for author in raw:
            if isinstance(author, dict):
                name = str(author.get("name") or "").strip()
            else:
                name = str(author or "").strip()
            if name:
                names.append(name)
    return names


def _session_author_text(session: dict[str, Any]) -> str:
    display = str(session.get("displayAuthor") or "").strip()
    if display:
        return display
    return ", ".join(_session_author_names(session))


def _session_narrators(session: dict[str, Any]) -> list[str]:
    raw = _session_metadata(session).get("narrators")
    names: list[str] = []
    if isinstance(raw, list):
        for narrator in raw:
            if isinstance(narrator, dict):
                name = str(narrator.get("name") or "").strip()
            else:
                name = str(narrator or "").strip()
            if name:
                names.append(name)
    return names


def _session_series(session: dict[str, Any]) -> list[tuple[str, str]]:
    raw = _session_metadata(session).get("series")
    entries: list[tuple[str, str]] = []
    if isinstance(raw, list):
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            sequence = str(entry.get("sequence") or "").strip()
            if name or sequence:
                entries.append((name, sequence))
    return entries


def _session_device_names(session: dict[str, Any]) -> list[str]:
    info = session.get("deviceInfo")
    if not isinstance(info, dict):
        return []
    names: list[str] = []
    for key in ("clientName", "deviceName"):
        name = str(info.get(key) or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def _session_device(session: dict[str, Any]) -> str:
    names = _session_device_names(session)
    return names[0] if names else ""


def _session_media_type(session: dict[str, Any]) -> str:
    value = session.get("mediaType")
    if not value:
        media = session.get("media")
        if isinstance(media, dict):
            value = media.get("mediaType")
    return str(value or "book").strip().lower()


def _session_started_at(session: dict[str, Any]) -> datetime | None:
    started = session.get("startedAt")
    stamp: float | None = None
    if isinstance(started, bool) or started is None:
        stamp = None
    elif isinstance(started, (int, float)) and started > 0:
        stamp = float(started)
    elif isinstance(started, str) and started.strip():
        try:
            stamp = float(started.strip())
        except ValueError:
            stamp = None
    if stamp is not None:
        try:
            return datetime.fromtimestamp(stamp / 1000.0, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    date_text = str(session.get("date") or "").strip()
    if date_text:
        try:
            return datetime.fromisoformat(date_text[:10]).replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def _session_search_text(session: dict[str, Any]) -> str:
    meta = _session_metadata(session)
    parts = [
        str(session.get("displayTitle") or ""),
        str(meta.get("title") or ""),
        str(meta.get("subtitle") or ""),
        str(session.get("displayAuthor") or ""),
        *_session_author_names(session),
        *_session_narrators(session),
        *(name for name, _sequence in _session_series(session)),
        str(meta.get("asin") or ""),
        str(meta.get("publisher") or ""),
    ]
    return " ".join(part for part in parts if part).casefold()


def _history_cutoff(range_key: str, now: datetime) -> datetime | None:
    if range_key == "all":
        return None
    try:
        days = int(range_key)
    except ValueError:
        return None
    if days <= 0:
        return None
    return now - timedelta(days=days)


def _filter_history_sessions(
    sessions: list[dict[str, Any]],
    *,
    query: str,
    range_key: str,
    type_key: str,
    device: str,
    now: datetime,
) -> list[dict[str, Any]]:
    tokens = [token.casefold() for token in query.split() if token]
    cutoff = _history_cutoff(range_key, now)
    filtered: list[dict[str, Any]] = []
    for session in sessions:
        if type_key != "all" and _session_media_type(session) != type_key:
            continue
        if device != "all" and device not in _session_device_names(session):
            continue
        if cutoff is not None:
            started = _session_started_at(session)
            if started is None or started < cutoff:
                continue
        if tokens:
            haystack = _session_search_text(session)
            if not all(token in haystack for token in tokens):
                continue
        filtered.append(session)
    return filtered


def _history_sort_key(session: dict[str, Any]) -> float:
    started = _session_started_at(session)
    return started.timestamp() if started is not None else 0.0


def _sort_history_sessions(sessions: list[dict[str, Any]], sort_key: str) -> list[dict[str, Any]]:
    return sorted(sessions, key=_history_sort_key, reverse=sort_key != "oldest")


def _as_seconds(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    try:
        return max(0.0, float(str(value).strip()))
    except ValueError:
        return 0.0


def _format_listen_time(seconds: float, lang: str = "en") -> str:
    seconds = max(0.0, float(seconds))
    if seconds <= 0:
        return translate("0 min", lang)
    total_minutes = int(seconds // 60)
    if total_minutes <= 0:
        return translate("<1 min", lang)
    hours, minutes = divmod(total_minutes, 60)
    if hours and minutes:
        return translate("{hours} h {minutes:02d} min", lang, hours=hours, minutes=minutes)
    if hours:
        return translate("{hours} h", lang, hours=hours)
    return translate("{minutes} min", lang, minutes=minutes)


def _history_row_view(session: dict[str, Any], lang: str = "en") -> dict[str, Any]:
    title = _session_title(session)
    meta = _session_metadata(session)
    library_id = str(session.get("libraryItemId") or "").strip()
    cover_path = str(session.get("coverPath") or "").strip()
    has_cover = bool(library_id and cover_path and _ITEM_ID_RE.fullmatch(library_id))
    started = _session_started_at(session)
    if started is not None:
        date_text = started.strftime("%Y-%m-%d %H:%M UTC")
    else:
        date_text = str(session.get("date") or "").strip()
    time_seconds = _as_seconds(session.get("timeListening"))
    start_seconds = _as_seconds(session.get("startTime"))
    if start_seconds > 0:
        progress_text = translate(
            "starts at {time}", lang, time=_format_listen_time(start_seconds, lang)
        )
    else:
        progress_text = translate("from the start", lang)
    series_text = ""
    series = _session_series(session)
    if series:
        name, sequence = series[0]
        series_text = name + (f" #{sequence}" if sequence else "")
    return {
        "id": str(session.get("id") or ""),
        "title": title,
        "author_text": _session_author_text(session),
        "series_text": series_text,
        "date_text": date_text,
        "time_text": _format_listen_time(time_seconds, lang),
        "progress_text": progress_text,
        "cover_letter": title[:1].upper() or "?",
        "has_cover": has_cover,
        "cover_url": f"/history/cover/{library_id}" if has_cover else "",
        "media_type": _session_media_type(session),
        "device": _session_device(session),
        "asin": str(meta.get("asin") or "").strip(),
    }


def _history_title_key(session: dict[str, Any]) -> str:
    library_id = str(session.get("libraryItemId") or "").strip()
    if library_id:
        return library_id
    book_id = str(session.get("bookId") or "").strip()
    if book_id:
        return f"book:{book_id}"
    return "title:" + _session_title(session).casefold()


def _group_history_sessions(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse sessions per title, keeping the newest session as the representative."""
    groups: dict[str, dict[str, Any]] = {}
    for session in sessions:
        meta = _session_metadata(session)
        asin = str(meta.get("asin") or "").strip().upper()
        key = f"asin:{asin}" if asin else _history_title_key(session)
        started = _session_started_at(session)
        stamp = started.timestamp() if started is not None else 0.0
        seconds = _as_seconds(session.get("timeListening"))
        entry = groups.get(key)
        if entry is None:
            groups[key] = {
                "key": key,
                "sessions": [session],
                "last": session,
                "last_stamp": stamp,
                "total_seconds": seconds,
            }
            continue
        entry["sessions"].append(session)
        entry["total_seconds"] += seconds
        if stamp >= entry["last_stamp"]:
            entry["last"] = session
            entry["last_stamp"] = stamp
    return list(groups.values())


def _sort_history_groups(groups: list[dict[str, Any]], sort_key: str) -> list[dict[str, Any]]:
    return sorted(groups, key=lambda group: group["last_stamp"], reverse=sort_key != "oldest")


def _history_group_row_view(group: dict[str, Any], lang: str = "en") -> dict[str, Any]:
    row = _history_row_view(group["last"], lang)
    row["sessions_count"] = len(group["sessions"])
    row["total_time_text"] = _format_listen_time(group["total_seconds"], lang)
    asin = str(row.get("asin") or "").strip().upper()
    row["url"] = f"/titles/{asin}" if _ASIN_RE.fullmatch(asin) else ""
    return row


def _history_summary(sessions: list[dict[str, Any]], lang: str = "en") -> str:
    total_seconds = sum(_as_seconds(session.get("timeListening")) for session in sessions)
    titles = {_history_title_key(session) for session in sessions}
    sessions_text = _counted(len(sessions), "1 session", "{count} sessions", lang)
    titles_text = _counted(len(titles), "1 different title", "{count} different titles", lang)
    listened = translate("{time} listened", lang, time=_format_listen_time(total_seconds, lang))
    return f"{sessions_text} · {listened} · {titles_text}"


def _match_score(query: str, text: str) -> int:
    """Coarse best-match score (0-100) for a query against one candidate string."""
    q = " ".join(query.casefold().split())
    c = " ".join((text or "").casefold().split())
    if not q or not c:
        return 0
    if c == q:
        return 100
    if c.startswith(q):
        return 85
    if q in c:
        return 70
    tokens = q.split()
    if not tokens:
        return 0
    hits = sum(1 for token in tokens if token in c)
    if hits == len(tokens):
        return 60
    if hits:
        return int(40 * hits / len(tokens))
    return 0


def _discover_results(
    query: str,
    found: list[ProductInfo],
    watch_views: list[dict[str, Any]],
    lang: str = "en",
    *,
    abs_index: AbsIndex | None = None,
    abs_link_base: str = "",
    local_views: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """One mixed, best-match sorted list of titles, authors, narrators and series."""
    items: list[dict[str, Any]] = []
    authors: dict[str, dict[str, Any]] = {}
    narrators: dict[str, dict[str, Any]] = {}
    series: dict[str, dict[str, Any]] = {}

    def note(bucket: dict[str, dict[str, Any]], key: str, name: str, rank: int) -> None:
        if not key:
            return
        entry = bucket.get(key)
        if entry is None:
            bucket[key] = {"name": name, "count": 1, "best_rank": rank}
        else:
            entry["count"] += 1
            entry["best_rank"] = min(entry["best_rank"], rank)

    for rank, info in enumerate(found):
        title_score = max(_match_score(query, info.title), _match_score(query, info.subtitle or ""))
        title_score = max(title_score, int(0.7 * _match_score(query, " ".join(info.authors))))
        title_score = max(title_score, int(0.7 * _match_score(query, info.series_name or "")))
        title_score = max(title_score, int(0.7 * _match_score(query, " ".join(info.narrators))))
        if title_score > 0:
            title_score += max(0, 20 - rank)
        view = _catalog_title_view(info, lang, abs_index=abs_index, abs_link_base=abs_link_base)
        items.append(
            {
                "kind": "title",
                "score": title_score,
                "order": rank,
                "asin": info.asin,
                "title": info.title,
                "subtitle": info.subtitle,
                "authors_text": ", ".join(info.authors),
                "series_text": (info.series_name or "")
                + (f" #{info.sequence}" if info.series_name and info.sequence else ""),
                "release_text": view["release_text"],
                "rating_text": view["rating_text"],
                "cover_url": view["cover_url"],
                "cover_letter": view["cover_letter"],
                "in_abs": view["in_abs"],
                "is_preorder": info.is_preorder,
                "url": f"/titles/{info.asin}",
            }
        )
        for author in info.authors:
            note(authors, " ".join(author.split()).casefold(), author, rank)
        for narrator in info.narrators:
            note(narrators, " ".join(narrator.split()).casefold(), narrator, rank)
        if info.series_asin and info.series_name:
            note(series, info.series_asin.upper(), info.series_name, rank)

    def entity_score(name: str, count: int) -> int:
        association = 0 if count <= 0 else 40 + min(count, 12) * 3
        return max(_match_score(query, name), association)

    for kind, bucket, label in (
        ("author", authors, "Author"),
        ("narrator", narrators, "Narrator"),
        ("series", series, "Series"),
    ):
        for key, entry in bucket.items():
            if kind == "series":
                watch = _find_follow_watch(watch_views, kind="series", asin=key)
                url = f"/series/{key}?name={quote(entry['name'], safe='')}"
            else:
                watch = _find_follow_watch(watch_views, kind=kind, name=entry["name"])
                prefix = "/authors/" if kind == "author" else "/narrators/"
                url = prefix + quote(entry["name"], safe="")
            items.append(
                {
                    "kind": kind,
                    "score": entity_score(entry["name"], entry["count"]),
                    "order": entry["best_rank"],
                    "name": entry["name"],
                    "name_url": url,
                    "kind_label": translate(label, lang),
                    "watch": watch,
                    "asin": key if kind == "series" else "",
                }
            )

    # Watchlist titles the catalogue search did not return (manual watches, removed editions).
    found_asins = {str(info.asin).upper() for info in found}
    needle = query.casefold()
    for index, view in enumerate(local_views or []):
        asin = str(view.get("asin") or "").upper()
        if not asin or asin in found_asins or not _title_matches(view, needle):
            continue
        title_text = str(view.get("title") or "")
        authors_text = ", ".join(str(author) for author in view.get("authors") or [])
        series_text = str(view.get("series_name") or "")
        if series_text and view.get("sequence"):
            series_text += f" #{view['sequence']}"
        items.append(
            {
                "kind": "title",
                "score": _match_score(query, f"{title_text} {authors_text}"),
                "order": 1000 + index,
                "asin": view.get("asin"),
                "title": title_text,
                "subtitle": view.get("subtitle"),
                "authors_text": authors_text,
                "series_text": series_text,
                "release_text": view.get("release_text") or "",
                "rating_text": view.get("rating_text") or "",
                "cover_url": view.get("cover_url"),
                "cover_letter": view.get("cover_letter") or title_text[:1].upper() or "?",
                "in_abs": bool(view.get("in_abs")),
                "is_preorder": bool(view.get("is_preorder")),
                "url": f"/titles/{view.get('asin')}",
            }
        )

    kind_priority = {"title": 0, "series": 1, "author": 2, "narrator": 3}
    items.sort(key=lambda item: (-int(item["score"]), kind_priority[item["kind"]], item["order"]))
    return items


def create_app(
    settings: Settings | None = None,
    *,
    audible_factory: AudibleClientFactory | None = None,
    abs_factory: Any | None = None,
    llm_factory: Any | None = None,
) -> FastAPI:
    settings = settings or Settings()
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
    templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
    static_dir = Path(__file__).parent / "static"

    @pass_context
    def _template_translate(
        context: Any, message: str, params: Any = None, **kwargs: Any
    ) -> Markup:
        language = str(context.get("lang") or "en")
        values = dict(params or {})
        values.update(kwargs)
        safe_values = {
            key: value if isinstance(value, (int, float)) else escape(str(value))
            for key, value in values.items()
        }
        return Markup(translate(message, language, **safe_values))

    templates.env.globals["t"] = _template_translate

    def _record_llm_picks(
        request: Request,
        context: dict[str, Any],
        active: Settings,
        profile: recommender.HistoryProfile,
        client: Any,
        *,
        wish: str,
        lang: str,
        excluded: set[str],
        abs_index: AbsIndex,
        user: str,
        library_keys: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
        ignore_rules: recommender.IgnoreRules | None = None,
    ) -> None:
        """Ask the LLM once per wish/profile and store the resulting card views in context."""
        cache = request.app.state.reco_cache
        key = (
            "llm",
            user,
            wish.casefold(),
            lang,
            recommender.profile_summary(profile),
            ignore_rules.signature() if ignore_rules is not None else (),
        )
        cached = cache.get(key, RECO_CACHE_SECONDS)
        try:
            if isinstance(cached, recommender.LlmResult):
                result = cached
            else:
                result = recommender.recommend_with_llm(
                    active,
                    profile,
                    wish,
                    lang=lang,
                    llm=client,
                    excluded=excluded,
                    client_factory=request.app.state.audible_factory,
                    cache=request.app.state.catalog_cache,
                    ignore_rules=ignore_rules,
                )
                cache.set(key, result, RECO_CACHE_SECONDS)
        except LlmError as exc:
            context["reco_error"] = str(exc)
            return
        context["reco_note"] = result.note
        picked: set[str] = set()
        titles: list[dict[str, Any]] = []
        for pick in result.picks:
            info = pick.info
            if ignore_rules is not None and ignore_rules.matches(
                asin=info.asin,
                title=info.title,
                authors=info.authors,
                series_name=info.series_name or "",
                series_asin=info.series_asin or "",
            ):
                continue
            picked.add(info.asin.upper())
            view = _catalog_title_view(
                info,
                lang,
                abs_index=abs_index,
                abs_link_base=active.abs_link_base_url,
            )
            view["reason"] = pick.reason
            titles.append(view)
        # Titles the listener already owns sit in the library shelf, not in the picks.
        titles = _drop_title_keys(titles, set(library_keys) | _library_title_keys(context))
        if result.picks and not titles:
            context["reco_note"] = ""
        context["reco_titles"] = titles
        rails: list[dict[str, Any]] = []
        for rail in context.get("reco_rails") or []:
            remaining = [
                title for title in rail["titles"] if str(title["asin"]).upper() not in picked
            ]
            if remaining:
                rails.append({**rail, "titles": remaining})
        context["reco_rails"] = rails

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> Any:
        db.init_db(settings.database_path)
        stop_event = asyncio.Event()
        task: asyncio.Task[None] | None = None
        if settings.scan_enabled:
            logger.info(
                "Scan scheduler enabled: daily at %s (%s)",
                settings.scan_time,
                settings.scan_timezone,
            )
            task = asyncio.create_task(_scheduler_loop(settings, stop_event))
        try:
            yield
        finally:
            if task is not None:
                stop_event.set()
                await task

    app = FastAPI(
        title="Audiobook Watchlist",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.oauth = create_oauth(settings) if settings.oidc_configured else None
    app.state.audible_factory = audible_factory
    app.state.abs_factory = abs_factory or default_abs_factory
    app.state.abs_factory_owned = abs_factory is None
    app.state.llm_factory = llm_factory or default_llm_factory
    app.state.llm_factory_owned = llm_factory is None
    app.state.history_cache = CatalogCache()
    app.state.catalog_cache = CatalogCache()
    app.state.reco_cache = CatalogCache()
    app.state.templates = templates
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    app.add_middleware(LoginRequiredMiddleware)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie="watchlist_session",
        max_age=settings.session_max_age,
        same_site="lax",
        https_only=settings.session_cookie_secure,
    )

    @app.get("/manifest.webmanifest", include_in_schema=False)
    async def web_manifest() -> Response:
        return Response(
            content=(static_dir / "manifest.webmanifest").read_text(encoding="utf-8"),
            media_type="application/manifest+json",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.get("/sw.js", include_in_schema=False)
    async def service_worker() -> Response:
        return Response(
            content=(static_dir / "sw.js").read_text(encoding="utf-8"),
            media_type="text/javascript",
            headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
        )

    @app.get("/offline", response_class=HTMLResponse, include_in_schema=False)
    async def offline_page(request: Request) -> Any:
        return templates.TemplateResponse(request=request, name="offline.html", context={})

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> FileResponse:
        return FileResponse(static_dir / "icons" / "favicon-32.png", media_type="image/png")

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        try:
            conn = db.connect(settings.database_path)
            try:
                conn.execute("SELECT 1").fetchone()
            finally:
                conn.close()
        except Exception:
            logger.exception("Health check failed")
            return JSONResponse({"status": "error"}, status_code=503)
        return JSONResponse({"status": "ok"})

    @app.get("/auth/login")
    async def auth_login(request: Request) -> Any:
        oauth = request.app.state.oauth
        if oauth is None:
            return PlainTextResponse("OIDC is not configured.", status_code=503)
        return await oauth.oidc.authorize_redirect(request, settings.callback_url)

    @app.get("/auth/callback")
    async def auth_callback(request: Request) -> Any:
        oauth = request.app.state.oauth
        if oauth is None:
            return PlainTextResponse("OIDC is not configured.", status_code=503)
        try:
            token = await oauth.oidc.authorize_access_token(request)
        except Exception:
            logger.exception("OIDC callback failed")
            return PlainTextResponse("Login failed.", status_code=400)
        userinfo = token.get("userinfo") if isinstance(token, dict) else None
        if not isinstance(userinfo, dict):
            try:
                userinfo = await oauth.oidc.userinfo(token=token)
            except Exception:
                logger.exception("OIDC userinfo request failed")
                return PlainTextResponse("Login failed.", status_code=400)
        claim = settings.oidc_username_claim
        username = str(userinfo.get(claim) or "").strip() if isinstance(userinfo, dict) else ""
        if not username:
            logger.warning("OIDC callback: username claim %s is missing", claim)
            return PlainTextResponse("Login failed: username claim missing.", status_code=403)
        admin_unames = {
            part.strip().casefold() for part in settings.admin_users.split(",") if part.strip()
        }
        conn = db.connect(settings.database_path)
        try:
            role = db.upsert_login(
                conn,
                username,
                db.utc_now_iso(),
                admin=username.casefold() in admin_unames,
            )
        finally:
            conn.close()
        request.session.clear()
        request.session["user"] = username
        request.session["email"] = str(userinfo.get("email") or "").strip()
        request.session["role"] = role
        request.session["csrf"] = new_csrf_token()
        return RedirectResponse("/", status_code=303)

    @app.post("/auth/logout")
    async def auth_logout(request: Request) -> RedirectResponse:
        await _read_form_and_csrf(request)
        request.session.clear()
        return RedirectResponse("/", status_code=303)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            rows = db.list_titles(conn, "new", owner=current_user)
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            abs_index = db.load_abs_index(conn)
            abs_link_base = active.abs_link_base_url
            context["titles"] = [
                _title_view(row, current_user, abs_link_base, lang, abs_index=abs_index)
                for row in rows
            ]
        finally:
            conn.close()
        audible = catalog.new_on_audible(active, **_catalog_params(request))
        context["audible_available"] = audible is not None
        context["audible_titles"] = [
            _catalog_title_view(info, lang, abs_index=abs_index, abs_link_base=abs_link_base)
            for info in (audible or [])
        ]
        return templates.TemplateResponse(request=request, name="index.html", context=context)

    @app.get("/titles/{asin}", response_class=HTMLResponse)
    def title_detail(request: Request, asin: str) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        asin_key = asin.strip().upper()
        row = None
        conn = db.connect(settings.database_path)
        try:
            row = db.get_title(conn, asin_key)
            active = db.effective_settings(conn, settings)
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            abs_index = db.load_abs_index(conn)
            abs_link_base = active.abs_link_base_url
            if row is not None:
                context.update(
                    {
                        "title": _title_view(
                            row,
                            current_user,
                            abs_link_base,
                            lang,
                            abs_index=abs_index,
                            in_watchlist=db.is_title_member(conn, current_user, asin_key),
                        ),
                        "next_path": request.url.path,
                    }
                )
        finally:
            conn.close()
        if row is None:
            info = catalog.product_by_asin(active, asin_key, **_catalog_params(request))
            if info is None:
                raise HTTPException(status_code=404, detail="Title not found")
            context.update(
                {
                    "title": _catalog_title_view(
                        info,
                        lang,
                        abs_index=abs_index,
                        abs_link_base=abs_link_base,
                    ),
                    "next_path": request.url.path,
                }
            )
        return templates.TemplateResponse(request=request, name="detail.html", context=context)

    @app.get("/watched", response_class=HTMLResponse)
    def watched_page(request: Request) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            watches = [
                _watch_view(watch, lang) for watch in db.list_watches(conn, owner=current_user)
            ]
            groups = []
            for kind, label in (
                ("author", "Authors"),
                ("narrator", "Narrators"),
                ("series", "Series"),
            ):
                members = [watch for watch in watches if watch["kind"] == kind]
                if members:
                    groups.append(
                        {
                            "kind": kind,
                            "label": translate_plural(label, lang, len(members)),
                            "watches": members,
                        }
                    )
            counts = {
                kind: sum(1 for watch in watches if watch["kind"] == kind)
                for kind in ("author", "narrator", "series")
            }
            watch_counts = translate(
                "Following {authors}, {narrators}, {series}",
                lang,
                authors=_counted(counts["author"], "1 author", "{count} authors", lang),
                narrators=_counted(counts["narrator"], "1 narrator", "{count} narrators", lang),
                series=_counted(counts["series"], "1 series", "{count} series", lang),
            )
            context.update(
                {
                    "watches": watches,
                    "watch_groups": groups,
                    "watch_counts": watch_counts,
                    "next_path": request.url.path,
                    "default_region": active.audible_region,
                    "default_languages": _preferred_language_text(conn, current_user, active),
                }
            )
        finally:
            conn.close()
        return templates.TemplateResponse(request=request, name="watched.html", context=context)

    @app.get("/authors/{name}", response_class=HTMLResponse)
    def author_page(request: Request, name: str, language: str | None = None) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        wanted = " ".join(name.split()).casefold()
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            rows = db.list_titles(conn, owner=current_user)
            matches = [
                row
                for row in rows
                if any(
                    " ".join(author.split()).casefold() == wanted
                    for author in _json_list(row["authors"])
                )
            ]
            watches = db.list_watches(conn, owner=current_user)
            watch = _find_follow_watch(watches, kind="author", name=name)
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            author_key = recommender.author_key(name)
            ignored_authors = {
                str(row["author_key"]) for row in db.list_ignored_authors(conn, current_user)
            }
            watch_view = _watch_view(watch, lang) if watch is not None else None
            abs_index = db.load_abs_index(conn)
            abs_link_base = active.abs_link_base_url
            local_views = [
                _title_view(row, current_user, abs_link_base, lang, abs_index=abs_index)
                for row in matches
            ]
            follow_next = "/authors/" + quote(name, safe="")
            context.update(
                {
                    "author_name": name,
                    "author_key": author_key,
                    "author_ignored": author_key in ignored_authors,
                    "titles": local_views,
                    "watch": watch_view,
                    "follow_kind": "author",
                    "follow_name": name,
                    "follow_asin": "",
                    "follow_watch": watch_view,
                    "follow_next": follow_next,
                    "next_path": follow_next,
                    "default_region": active.audible_region,
                    "default_languages": _preferred_language_text(conn, current_user, active),
                }
            )
        finally:
            conn.close()
        live = catalog.author_titles(active, name, **_catalog_params(request))
        context["catalog_unavailable"] = live is None
        merged = _merge_title_views(
            local_views,
            [
                _catalog_title_view(info, lang, abs_index=abs_index, abs_link_base=abs_link_base)
                for info in (live or [])
            ],
        )
        _sort_views_by_release(merged)
        language_counts: dict[str, int] = {}
        for view in merged:
            code = str(view.get("language") or "").strip().lower()
            if code:
                language_counts[code] = language_counts.get(code, 0) + 1
        selected_language = (language or "").strip().lower()
        if selected_language not in language_counts:
            selected_language = ""
        context["language_options"] = [
            {
                "code": "",
                "label": translate("All languages", lang),
                "count": len(merged),
                "active": not selected_language,
            },
            *[
                {
                    "code": code,
                    "label": _language_label(code, lang),
                    "count": language_counts[code],
                    "active": code == selected_language,
                }
                for code in sorted(language_counts)
            ],
        ]
        context["selected_language"] = selected_language
        context["titles"] = (
            [
                view
                for view in merged
                if str(view.get("language") or "").strip().lower() == selected_language
            ]
            if selected_language
            else merged
        )
        return templates.TemplateResponse(request=request, name="author.html", context=context)

    @app.get("/narrators/{name}", response_class=HTMLResponse)
    def narrator_page(request: Request, name: str) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        wanted = " ".join(name.split()).casefold()
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            rows = db.list_titles(conn, owner=current_user)
            matches = [
                row
                for row in rows
                if any(
                    " ".join(narrator.split()).casefold() == wanted
                    for narrator in _json_list(row["narrators"])
                )
            ]
            watches = db.list_watches(conn, owner=current_user)
            watch = _find_follow_watch(watches, kind="narrator", name=name)
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            watch_view = _watch_view(watch, lang) if watch is not None else None
            abs_index = db.load_abs_index(conn)
            abs_link_base = active.abs_link_base_url
            local_views = [
                _title_view(row, current_user, abs_link_base, lang, abs_index=abs_index)
                for row in matches
            ]
            follow_next = "/narrators/" + quote(name, safe="")
            context.update(
                {
                    "narrator_name": name,
                    "titles": local_views,
                    "watch": watch_view,
                    "follow_kind": "narrator",
                    "follow_name": name,
                    "follow_asin": "",
                    "follow_watch": watch_view,
                    "follow_next": follow_next,
                    "next_path": follow_next,
                    "default_region": active.audible_region,
                    "default_languages": _preferred_language_text(conn, current_user, active),
                }
            )
        finally:
            conn.close()
        live = catalog.narrator_titles(active, name, **_catalog_params(request))
        context["catalog_unavailable"] = live is None
        context["titles"] = _merge_title_views(
            local_views,
            [
                _catalog_title_view(info, lang, abs_index=abs_index, abs_link_base=abs_link_base)
                for info in (live or [])
            ],
        )
        _sort_views_by_release(context["titles"])
        return templates.TemplateResponse(request=request, name="narrator.html", context=context)

    @app.get("/series/{asin}", response_class=HTMLResponse)
    def series_page(request: Request, asin: str, name: str | None = None) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        series_key = asin.strip().upper()
        query_name = " ".join((name or "").split())[:200]
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            rows = [
                row
                for row in db.list_titles(conn, owner=current_user)
                if str(row["series_asin"] or "").strip().upper() == series_key
            ]
            watches = db.list_watches(conn, owner=current_user)
            watch = _find_follow_watch(watches, kind="series", asin=series_key)
            local_name = next((str(row["series_name"]) for row in rows if row["series_name"]), "")
            watch_name = str(watch["name"]) if watch is not None else ""
            series_name = query_name or watch_name or local_name or series_key
            search_name = query_name or watch_name or local_name
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            abs_index = db.load_abs_index(conn)
            abs_link_base = active.abs_link_base_url
            local_views = [
                _title_view(row, current_user, abs_link_base, lang, abs_index=abs_index)
                for row in rows
            ]
            watch_view = _watch_view(watch, lang) if watch is not None else None
            series_ignored = any(
                str(row["series_key"]) == recommender.series_key(series_name)
                or str(row["series_asin"] or "").strip().upper() == series_key
                for row in db.list_ignored_series(conn, current_user)
            )
            follow_next = request.url.path
            if query_name:
                follow_next += "?name=" + quote(query_name, safe="")
            context.update(
                {
                    "series_name": series_name,
                    "series_asin": series_key,
                    "series_ignored": series_ignored,
                    "ignore_series_key": recommender.series_key(series_name),
                    "titles": local_views,
                    "watch": watch_view,
                    "follow_kind": "series",
                    "follow_name": series_name,
                    "follow_asin": series_key,
                    "follow_watch": watch_view,
                    "follow_next": follow_next,
                    "next_path": follow_next,
                    "default_region": active.audible_region,
                    "default_languages": _preferred_language_text(conn, current_user, active),
                }
            )
        finally:
            conn.close()
        live: list[ProductInfo] | None = None
        attempted = bool(search_name)
        if attempted:
            live = catalog.series_titles(
                active, series_key, search_name, **_catalog_params(request)
            )
        context["catalog_unavailable"] = attempted and live is None
        merged = _merge_title_views(
            local_views,
            [
                _catalog_title_view(info, lang, abs_index=abs_index, abs_link_base=abs_link_base)
                for info in (live or [])
            ],
        )
        merged.sort(
            key=lambda view: (
                _sequence_sort_key(view["sequence"]),
                str(view["title"]).casefold(),
            )
        )
        context["titles"] = merged
        return templates.TemplateResponse(request=request, name="series.html", context=context)

    @app.get("/discover", response_class=HTMLResponse)
    def discover_page(
        request: Request,
        q: str | None = None,
        category: str | None = None,
        sort: str | None = None,
        page: int = 0,
        wish: str | None = None,
        mode: str | None = None,
    ) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        mode_raw = (mode or "").strip().lower()
        search_mode = "ai" if (wish is not None or mode_raw == "ai") else "catalog"
        wish_text = _clean_wish(wish if wish is not None else (q if search_mode == "ai" else None))
        if search_mode == "ai":
            q = None
        query = " ".join((q or "").split())
        category_id = (category or "").strip()
        recs_url = "/recommendations" + (
            "?" + urlencode({"wish": wish_text}) if search_mode == "ai" else ""
        )
        sort_keys = {key for key, _, _ in DISCOVER_BROWSE_SORTS}
        sort_key = sort if sort in sort_keys else "best"
        page_number = max(0, min(int(page), 100))
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            watch_views = [
                _watch_view(watch, lang) for watch in db.list_watches(conn, owner=current_user)
            ]
            default_languages = _preferred_language_text(conn, current_user, active)
            abs_index = db.load_abs_index(conn)
            abs_link_base = active.abs_link_base_url
            local_titles = [
                _title_view(row, current_user, abs_link_base, lang, abs_index=abs_index)
                for row in db.list_titles(conn, owner=current_user)
            ]
        finally:
            conn.close()
        next_path = "/discover"
        if query:
            next_path += f"?q={quote(query, safe='')}"
        elif category_id:
            next_path += f"?category={quote(category_id, safe='')}"
        context.update(
            {
                "q": query,
                "next_path": next_path,
                "default_region": active.audible_region,
                "default_languages": default_languages,
                "authors": [],
                "narrators": [],
                "series": [],
                "titles": [],
                "message": "",
                "catalog_unavailable": False,
                "categories": [],
                "category": None,
                "parent_category": None,
                "related_categories": [],
                "sort_key": sort_key,
                "sort_options": [
                    {"key": key, "label": translate(label, lang)}
                    for key, _, label in DISCOVER_BROWSE_SORTS
                ],
                "page": page_number,
                "has_more": False,
                "category_missing": False,
                "bestsellers": [],
                "new_titles": [],
                "top_rated": [],
                "wish": wish_text,
                "search_mode": search_mode,
                "recs_url": recs_url,
                "show_recs": not (query or category_id),
            }
        )
        if query:
            found = catalog.discover_titles(active, query, **_catalog_params(request))
            if found is None:
                context["catalog_unavailable"] = True
                return templates.TemplateResponse(
                    request=request, name="discover.html", context=context
                )
            results = _discover_results(
                query,
                found,
                watch_views,
                lang,
                abs_index=abs_index,
                abs_link_base=abs_link_base,
                local_views=local_titles,
            )
            context["results"] = results
            context["title_count"] = sum(1 for item in results if item["kind"] == "title")
            context["entity_count"] = len(results) - int(context["title_count"])
            if not found:
                context["message"] = "No catalogue titles matched your search."
            return templates.TemplateResponse(
                request=request, name="discover.html", context=context
            )

        catalog_params = _catalog_params(request)
        if category_id:
            categories = catalog.category_tree(active, **catalog_params)
            if categories is None:
                context["catalog_unavailable"] = True
                return templates.TemplateResponse(
                    request=request, name="discover.html", context=context
                )
            match = catalog.find_category(categories, category_id)
            if match is None:
                context["category_missing"] = True
                return templates.TemplateResponse(
                    request=request, name="discover.html", context=context
                )
            selected, parent = match
            api_sort = next(api for key, api, _ in DISCOVER_BROWSE_SORTS if key == sort_key)
            books = catalog.browse_titles(
                active,
                category_id=selected["id"],
                sort=api_sort,
                page=page_number,
                limit=catalog.CATEGORY_PAGE_SIZE,
                **catalog_params,
            )
            if books is None:
                context["catalog_unavailable"] = True
                return templates.TemplateResponse(
                    request=request, name="discover.html", context=context
                )
            base_category = parent if parent is not None else selected
            context.update(
                {
                    "category": selected,
                    "parent_category": parent,
                    "related_categories": [
                        child
                        for child in base_category.get("children", [])
                        if child["id"] != selected["id"]
                    ],
                    "titles": [
                        _catalog_title_view(
                            info,
                            lang,
                            abs_index=abs_index,
                            abs_link_base=abs_link_base,
                        )
                        for info in books
                    ],
                    "has_more": len(books) >= catalog.CATEGORY_PAGE_SIZE,
                }
            )
            return templates.TemplateResponse(
                request=request, name="discover.html", context=context
            )

        categories = catalog.category_tree(active, **catalog_params)
        bestsellers = catalog.browse_titles(active, sort="BestSellers", limit=12, **catalog_params)
        new_titles = catalog.new_on_audible(active, limit=12, **catalog_params)
        top_rated = catalog.browse_titles(active, sort="AvgRating", limit=12, **catalog_params)
        if all(item is None for item in (categories, bestsellers, new_titles, top_rated)):
            context["catalog_unavailable"] = True
            return templates.TemplateResponse(
                request=request, name="discover.html", context=context
            )
        context["categories"] = categories or []
        context["bestsellers"] = [
            _catalog_title_view(info, lang, abs_index=abs_index, abs_link_base=abs_link_base)
            for info in (bestsellers or [])
        ]
        context["new_titles"] = [
            _catalog_title_view(info, lang, abs_index=abs_index, abs_link_base=abs_link_base)
            for info in (new_titles or [])
        ]
        context["top_rated"] = [
            _catalog_title_view(info, lang, abs_index=abs_index, abs_link_base=abs_link_base)
            for info in (top_rated or [])
        ]
        return templates.TemplateResponse(request=request, name="discover.html", context=context)

    @app.get("/lists", response_class=HTMLResponse)
    def lists_page(request: Request) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            abs_index = db.load_abs_index(conn)
            abs_link_base = active.abs_link_base_url
            shelves: list[dict[str, Any]] = []
            for key, label in LIST_SHELVES:
                rows = db.list_titles(conn, key, owner=current_user)
                shelves.append(
                    {
                        "key": key,
                        "label": translate(label, lang),
                        "count": len(rows),
                        "titles": [
                            _title_view(
                                row,
                                current_user,
                                abs_link_base,
                                lang,
                                abs_index=abs_index,
                            )
                            for row in rows
                        ],
                    }
                )
            context["shelves"] = shelves
        finally:
            conn.close()
        return templates.TemplateResponse(request=request, name="lists.html", context=context)

    @app.get("/search", response_class=HTMLResponse)
    def search_page(
        request: Request, q: str | None = None, sort: str | None = None
    ) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        query = " ".join((q or "").split())
        selected_sort = sort if sort in {key for key, _ in SEARCH_SORTS} else "newest"
        catalog_views: list[dict[str, Any]] = []
        catalog_unavailable = False
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            lang = current_language(request, conn)
            abs_index = db.load_abs_index(conn)
            abs_link_base = active.abs_link_base_url
            views = [
                _title_view(row, current_user, abs_link_base, lang, abs_index=abs_index)
                for row in db.list_titles(conn, owner=current_user)
            ]
            if query:
                needle = query.casefold()
                views = [view for view in views if _title_matches(view, needle)]
                _sort_title_views(views, selected_sort)
            else:
                views = []
            if query:
                found = catalog.discover_titles(active, query, **_catalog_params(request))
                if found is None:
                    catalog_unavailable = True
                else:
                    local_asins = {str(view["asin"]) for view in views}
                    catalog_views = [
                        _catalog_title_view(
                            info, lang, abs_index=abs_index, abs_link_base=abs_link_base
                        )
                        for info in found
                        if str(info.asin) not in local_asins
                    ]
            context = _base_context(request, conn, current_user)
            if not query:
                message = "Search titles by name, author, series, ASIN or publisher."
            elif not views and not catalog_views:
                message = "No titles matched your search."
            else:
                message = ""
            context.update(
                {
                    "q": query,
                    "sort": selected_sort,
                    "sorts": [
                        {"value": key, "label": translate(label, lang)}
                        for key, label in SEARCH_SORTS
                    ],
                    "titles": views,
                    "catalog_titles": catalog_views,
                    "catalog_unavailable": catalog_unavailable,
                    "message": message,
                }
            )
        finally:
            conn.close()
        return templates.TemplateResponse(request=request, name="search.html", context=context)

    @app.get("/search/suggest")
    def search_suggest(request: Request, q: str | None = None) -> JSONResponse:
        current_user = str(request.session.get("user") or "")
        query = " ".join((q or "").split())
        empty: dict[str, Any] = {
            "query": query,
            "minLength": 3,
            "titles": [],
            "authors": [],
            "narrators": [],
            "series": [],
        }
        if len(query) < 3:
            return JSONResponse(empty)
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            abs_index = db.load_abs_index(conn)
            views = [
                _title_view(
                    row,
                    current_user,
                    active.abs_link_base_url,
                    abs_index=abs_index,
                )
                for row in db.list_titles(conn, owner=current_user)
            ]
        finally:
            conn.close()
        needle = query.casefold()
        local = [view for view in views if _title_matches(view, needle)][:6]
        found = catalog.discover_titles(active, query, limit=12, **_catalog_params(request))
        infos = list(found or [])
        titles: list[dict[str, Any]] = []
        seen_asins: set[str] = set()
        for view in local:
            asin = str(view["asin"])
            if asin in seen_asins:
                continue
            seen_asins.add(asin)
            titles.append(
                {
                    "asin": asin,
                    "title": str(view["title"]),
                    "authors": list(view.get("authors") or []),
                    "url": f"/titles/{asin}",
                }
            )
        for info in infos:
            if info.asin in seen_asins:
                continue
            seen_asins.add(info.asin)
            titles.append(
                {
                    "asin": info.asin,
                    "title": info.title,
                    "authors": list(info.authors),
                    "url": f"/titles/{info.asin}",
                }
            )
        authors: dict[str, dict[str, str]] = {}
        narrators: dict[str, dict[str, str]] = {}
        series: dict[str, dict[str, str]] = {}

        def add_author(name: str) -> None:
            key = " ".join(name.split()).casefold()
            if key and key not in authors:
                authors[key] = {"name": name, "url": f"/authors/{quote(name, safe='')}"}

        def add_narrator(name: str) -> None:
            key = " ".join(name.split()).casefold()
            if key and key not in narrators:
                narrators[key] = {"name": name, "url": f"/narrators/{quote(name, safe='')}"}

        def add_series(name: str | None, asin: str | None) -> None:
            if not name or not asin:
                return
            key = asin.upper()
            if key not in series:
                series[key] = {
                    "name": name,
                    "asin": key,
                    "url": f"/series/{key}?name={quote(name, safe='')}",
                }

        for view in local:
            for author in view.get("authors") or []:
                add_author(str(author))
            for narrator in view.get("narrators") or []:
                add_narrator(str(narrator))
            add_series(view.get("series_name"), view.get("series_asin"))
        for info in infos:
            for author in info.authors:
                add_author(author)
            for narrator in info.narrators:
                add_narrator(narrator)
            add_series(info.series_name, info.series_asin)
        return JSONResponse(
            {
                "query": query,
                "minLength": 3,
                "titles": titles[:8],
                "authors": list(authors.values())[:6],
                "narrators": list(narrators.values())[:6],
                "series": list(series.values())[:6],
            }
        )

    def _ignore_overview(
        request: Request,
        active: Settings,
        current_user: str,
        lang: str,
        abs_index: AbsIndex,
        abs_link_base: str,
        query: str,
    ) -> dict[str, Any]:
        """Search candidates and lists for the ignore section in Preferences."""
        conn = db.connect(settings.database_path)
        try:
            ignored_rows = db.list_ignored_titles(conn, current_user)
            series_rows = db.list_ignored_series(conn, current_user)
            author_rows = db.list_ignored_authors(conn, current_user)
            local_views = [
                _title_view(row, current_user, abs_link_base, lang, abs_index=abs_index)
                for row in db.list_titles(conn, owner=current_user)
            ]
        finally:
            conn.close()
        ignored_reasons = {str(row["asin"]).upper(): str(row["reason"]) for row in ignored_rows}
        series_keys = {str(row["series_key"]) for row in series_rows}
        series_asins = {
            str(row["series_asin"] or "").strip().upper()
            for row in series_rows
            if str(row["series_asin"] or "").strip()
        }
        ignored_author_keys = {str(row["author_key"]) for row in author_rows}
        candidates: list[dict[str, Any]] = []
        catalog_unavailable = False
        author_suggestions: list[dict[str, Any]] = []
        series_suggestions: list[dict[str, Any]] = []
        if query:
            needle = query.casefold()
            local_matches = [view for view in local_views if _title_matches(view, needle)][:8]
            found = catalog.discover_titles(active, query, limit=12, **_catalog_params(request))
            if found is None:
                catalog_unavailable = True
            by_asin: dict[str, dict[str, Any]] = {}
            matched_views: list[dict[str, Any]] = []
            for view in local_matches:
                asin = str(view.get("asin") or "").strip().upper()
                if asin and asin not in by_asin:
                    by_asin[asin] = _ignore_candidate(view, lang, ignored_reasons)
                    matched_views.append(view)
            for info in found or []:
                asin = info.asin.strip().upper()
                if asin and asin not in by_asin:
                    view = _catalog_title_view(
                        info, lang, abs_index=abs_index, abs_link_base=abs_link_base
                    )
                    by_asin[asin] = _ignore_candidate(view, lang, ignored_reasons)
                    matched_views.append(view)
            candidates = list(by_asin.values())[:16]
            authors_seen: dict[str, str] = {}
            series_seen: dict[str, dict[str, str]] = {}
            for view in matched_views:
                for raw_name in view.get("authors") or []:
                    name = " ".join(str(raw_name).split())
                    key = recommender.author_key(name)
                    if key and key not in ignored_author_keys and key not in authors_seen:
                        authors_seen[key] = name
                series_name = str(view.get("series_name") or "").strip()
                key = recommender.series_key(series_name) if series_name else ""
                if key and key not in series_keys and key not in series_seen:
                    series_seen[key] = {
                        "key": key,
                        "name": series_name,
                        "asin": str(view.get("series_asin") or "").strip().upper(),
                    }
            author_suggestions = [{"key": key, "name": name} for key, name in authors_seen.items()]
            series_suggestions = list(series_seen.values())
        ignored_views = []
        for row in ignored_rows:
            authors = _json_list(row["authors"])
            series_name = str(row["series_name"] or "")
            key = recommender.series_key(series_name) if series_name else ""
            series_asin = str(row["series_asin"] or "").strip().upper()
            reason = str(row["reason"])
            ignored_views.append(
                {
                    "asin": str(row["asin"]),
                    "title": str(row["title"]),
                    "authors_text": ", ".join(authors),
                    "series_name": series_name,
                    "series_ignored": bool(
                        (key and key in series_keys)
                        or (series_asin and series_asin in series_asins)
                    ),
                    "reason": reason,
                    "reason_label": _ignore_reason_label(reason, lang),
                    "created_text": _format_date(str(row["created_at"] or "")[:10], lang),
                }
            )
        return {
            "q": query,
            "candidates": candidates,
            "catalog_unavailable": catalog_unavailable,
            "ignored_titles": ignored_views,
            "ignored_authors": [
                {"key": str(row["author_key"]), "name": str(row["author_name"])}
                for row in author_rows
            ],
            "ignored_series": [
                {
                    "key": str(row["series_key"]),
                    "name": str(row["series_name"]),
                    "asin": str(row["series_asin"] or ""),
                }
                for row in series_rows
            ],
            "author_suggestions": author_suggestions,
            "series_suggestions": series_suggestions,
        }

    @app.get("/ignored")
    def ignored_page(q: str | None = None) -> RedirectResponse:
        """Old ignore page URL: the list now lives in Preferences."""
        query = " ".join((q or "").split())
        target = "/preferences?tab=ignore" + (f"&q={quote(query, safe='')}" if query else "")
        return RedirectResponse(target, status_code=303)

    @app.post("/ignored/add")
    async def add_ignored_titles(request: Request) -> RedirectResponse:
        form = await _read_form_values_and_csrf(request)
        username = str(request.session["user"])
        flat = {key: values[0] for key, values in form.items() if values}
        next_url = _next_target(flat, "/preferences?tab=ignore")
        reason = (flat.get("reason") or "").strip()
        if reason not in db.IGNORE_REASONS:
            _flash(request, "Choose a reason.", "warning")
            return RedirectResponse(next_url, status_code=303)
        selected: list[str] = []
        seen: set[str] = set()
        for raw in form.get("asin", []):
            asin = str(raw).strip().upper()
            if _ASIN_RE.fullmatch(asin) and asin not in seen:
                seen.add(asin)
                selected.append(asin)
        if not selected:
            _flash(request, "Select at least one title.", "warning")
            return RedirectResponse(next_url, status_code=303)
        meta_by_asin: dict[str, dict[str, Any]] = {}
        for raw in form.get("meta", []):
            entry = _decode_ignore_meta(raw)
            if entry is None:
                continue
            asin = str(entry.get("asin") or "").strip().upper()
            if asin and asin not in meta_by_asin:
                meta_by_asin[asin] = entry
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            local_rows: dict[str, Any] = {}
            for asin in selected:
                row = db.get_title(conn, asin)
                if row is not None:
                    local_rows[asin] = row
        finally:
            conn.close()
        resolved: list[dict[str, Any]] = []
        missing = 0
        for asin in selected:
            meta = meta_by_asin.get(asin) or {}
            authors_raw = meta.get("authors")
            authors = (
                [str(name) for name in authors_raw if str(name or "").strip()]
                if isinstance(authors_raw, list)
                else []
            )
            title = str(meta.get("title") or "").strip()
            series_name = str(meta.get("series_name") or "").strip()
            series_asin = str(meta.get("series_asin") or "").strip()
            if not title and asin in local_rows:
                row = local_rows[asin]
                title = str(row["title"])
                authors = _json_list(row["authors"])
                series_name = str(row["series_name"] or "")
                series_asin = str(row["series_asin"] or "")
            if not title:
                info = catalog.product_by_asin(active, asin, **_catalog_params(request))
                if info is not None:
                    title = info.title
                    authors = list(info.authors)
                    series_name = info.series_name or ""
                    series_asin = info.series_asin or ""
            if not title:
                missing += 1
                continue
            resolved.append(
                {
                    "asin": asin,
                    "title": title,
                    "authors": authors,
                    "series_name": series_name,
                    "series_asin": series_asin,
                }
            )
        added = 0
        if resolved:
            conn = db.connect(settings.database_path)
            try:
                now = db.utc_now_iso()
                for entry in resolved:
                    db.add_ignored_title(
                        conn,
                        username,
                        asin=entry["asin"],
                        title=entry["title"],
                        authors=entry["authors"],
                        series_name=entry["series_name"],
                        series_asin=entry["series_asin"],
                        reason=reason,
                        now=now,
                    )
                    if reason == "disliked" and entry["series_name"]:
                        db.add_ignored_series(
                            conn,
                            username,
                            series_key=recommender.series_key(entry["series_name"]),
                            series_name=entry["series_name"],
                            series_asin=entry["series_asin"],
                            now=now,
                        )
                    added += 1
            finally:
                conn.close()
        if added == 1:
            _flash(request, "Added 1 title to the ignore list.")
        elif added > 1:
            _flash(request, "Added {count} titles to the ignore list.", count=added)
        if missing:
            _flash(
                request,
                "Could not load the selected title from the Audible catalogue.",
                "warning",
            )
        return RedirectResponse(next_url, status_code=303)

    @app.post("/ignored/remove")
    async def remove_ignored_title_route(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session["user"])
        asin = str(form.get("asin") or "").strip().upper()
        conn = db.connect(settings.database_path)
        try:
            removed = bool(asin) and db.remove_ignored_title(conn, username, asin)
        finally:
            conn.close()
        if removed:
            _flash(request, "Removed from the ignore list.")
        else:
            _flash(request, "Title was not on the ignore list.", "warning")
        return _redirect_back(form, "/preferences?tab=ignore")

    @app.post("/ignored/authors/add")
    async def add_ignored_author_route(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session["user"])
        name = " ".join((form.get("name") or "").split())[:200]
        key = recommender.author_key(name)
        if not key:
            _flash(request, "Author name is missing.", "warning")
            return _redirect_back(form, "/preferences?tab=ignore")
        conn = db.connect(settings.database_path)
        try:
            db.add_ignored_author(
                conn,
                username,
                author_key=key,
                author_name=name,
                now=db.utc_now_iso(),
            )
        finally:
            conn.close()
        _flash(request, "Added author to the ignore list.")
        return _redirect_back(form, "/preferences?tab=ignore")

    @app.post("/ignored/authors/remove")
    async def remove_ignored_author_route(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session["user"])
        key = str(form.get("author_key") or "").strip().casefold()
        conn = db.connect(settings.database_path)
        try:
            removed = bool(key) and db.remove_ignored_author(conn, username, key)
        finally:
            conn.close()
        if removed:
            _flash(request, "Removed author from the ignore list.")
        else:
            _flash(request, "Author was not on the ignore list.", "warning")
        return _redirect_back(form, "/preferences?tab=ignore")

    @app.post("/ignored/series/add")
    async def add_ignored_series_route(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session["user"])
        name = " ".join((form.get("name") or "").split())[:200]
        key = recommender.series_key(name)
        asin = str(form.get("asin") or "").strip().upper()
        if not key:
            _flash(request, "Series name is missing.", "warning")
            return _redirect_back(form, "/preferences?tab=ignore")
        conn = db.connect(settings.database_path)
        try:
            db.add_ignored_series(
                conn,
                username,
                series_key=key,
                series_name=name or asin,
                series_asin=asin if _ASIN_RE.fullmatch(asin) else None,
                now=db.utc_now_iso(),
            )
        finally:
            conn.close()
        _flash(request, "Added series to the ignore list.")
        return _redirect_back(form, "/preferences?tab=ignore")

    @app.post("/ignored/series/remove")
    async def remove_ignored_series_route(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session["user"])
        key = str(form.get("series_key") or "").strip().casefold()
        conn = db.connect(settings.database_path)
        try:
            removed = bool(key) and db.remove_ignored_series(conn, username, key)
        finally:
            conn.close()
        if removed:
            _flash(request, "Removed series from the ignore list.")
        else:
            _flash(request, "Series was not on the ignore list.", "warning")
        return _redirect_back(form, "/preferences?tab=ignore")

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        conn = db.connect(settings.database_path)
        try:
            _require_admin(request, conn)
            effective = db.effective_settings(conn, settings)
            users = [
                {
                    "username": row["username"],
                    "role": row["role"],
                    "created_at": row["created_at"],
                    "last_login_at": row["last_login_at"],
                }
                for row in db.list_users(conn)
            ]
            context = _base_context(request, conn, current_user)
            context.update(
                {
                    "s": effective,
                    "users": users,
                    "abs_key_set": bool(effective.abs_api_key),
                    "smtp_password_set": bool(effective.smtp_password),
                    "ntfy_token_set": bool(effective.ntfy_token),
                    "llm_key_set": bool(effective.llm_api_key),
                }
            )
        finally:
            conn.close()
        return templates.TemplateResponse(request=request, name="settings.html", context=context)

    @app.get("/preferences", response_class=HTMLResponse)
    def preferences_page(
        request: Request, q: str | None = None, tab: str | None = None
    ) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        query = " ".join((q or "").split())
        tab_raw = (tab or "").strip().lower()
        active_tab = "ignore" if tab_raw == "ignore" or (not tab_raw and query) else "language"
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            abs_index = db.load_abs_index(conn)
            abs_link_base = active.abs_link_base_url
            preferences = db.get_user_preferences(conn, current_user)
            stored_language = preferences["language"].strip().lower()
            selected_language = stored_language if stored_language in SUPPORTED_LANGUAGES else "en"
            stored_languages = preferences["audiobook_languages"] or _default_language_text(active)
            selected = set(parse_language_list(stored_languages))
            options = [
                {"code": code, "label": translate(label, lang)}
                for code, label in AUDIOBOOK_LANGUAGE_OPTIONS
            ]
            known = {code for code, _ in AUDIOBOOK_LANGUAGE_OPTIONS}
            for code in sorted(selected - known):
                options.append({"code": code, "label": code})
            context.update(
                {
                    "app_languages": [
                        {"code": code, "label": label} for code, label in APP_LANGUAGE_OPTIONS
                    ],
                    "selected_language": selected_language,
                    "language_options": options,
                    "selected_languages": selected,
                }
            )
        finally:
            conn.close()
        context.update({"active_tab": active_tab, "q": query})
        if active_tab == "ignore":
            context.update(
                _ignore_overview(
                    request,
                    active,
                    current_user,
                    lang,
                    abs_index,
                    abs_link_base,
                    query,
                )
            )
        return templates.TemplateResponse(request=request, name="preferences.html", context=context)

    @app.post("/preferences")
    async def preferences_save(request: Request) -> RedirectResponse:
        form = await _read_form_values_and_csrf(request)
        current_user = str(request.session.get("user") or "")
        language_raw = ((form.get("language") or [""])[0] or "").strip().lower()
        conn = db.connect(settings.database_path)
        try:
            if db.get_user(conn, current_user) is None:
                db.upsert_login(conn, current_user, db.utc_now_iso())
            language = language_raw or current_language(request, conn)
            if language not in SUPPORTED_LANGUAGES:
                _flash(request, "Choose English or Deutsch.", "warning")
                return RedirectResponse("/preferences?tab=language", status_code=303)
            tokens, error = _parse_language_tokens(form.get("languages") or [])
            if tokens is None:
                _flash(request, error, "warning")
                return RedirectResponse("/preferences?tab=language", status_code=303)
            db.set_user_preferences(
                conn,
                current_user,
                language=language,
                audiobook_languages=",".join(tokens),
            )
        finally:
            conn.close()
        _flash(request, "Settings saved.")
        return RedirectResponse("/preferences?tab=language", status_code=303)

    @app.post("/settings/users/{username}/role")
    async def settings_user_role(request: Request, username: str) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        target = _next_target(form, "/settings")
        role = (form.get("role") or "").strip().lower()
        conn = db.connect(settings.database_path)
        try:
            _require_admin(request, conn)
            user = db.get_user(conn, username)
            if user is None:
                _flash(request, "User not found.", "warning")
            elif role not in ("admin", "user"):
                _flash(request, "Choose admin or user.", "warning")
            elif role == "user" and user["role"] == "admin" and db.count_admins(conn) <= 1:
                _flash(request, "At least one admin is required.", "warning")
            else:
                db.set_user_role(conn, username, role)
                _flash(request, "Role updated.")
        finally:
            conn.close()
        return RedirectResponse(target, status_code=303)

    @app.post("/settings/abs")
    async def settings_abs(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        target = _next_target(form, "/settings")
        conn = db.connect(settings.database_path)
        try:
            _require_admin(request, conn)
            effective = db.effective_settings(conn, settings)
            updates: dict[str, Any] = {
                "abs_base_url": (form.get("abs_base_url") or "").strip(),
                "abs_public_url": (form.get("abs_public_url") or "").strip(),
                "abs_library": (form.get("abs_library") or "").strip(),
            }
            store_keys = ["abs_base_url", "abs_public_url", "abs_library"]
            secret_input = form.get("abs_api_key") or ""
            if form.get("clear_abs_api_key"):
                updates["abs_api_key"] = ""
                store_keys.append("abs_api_key")
            elif secret_input:
                updates["abs_api_key"] = secret_input
                store_keys.append("abs_api_key")
            try:
                candidate = _candidate_settings(effective, updates)
            except ValidationError as exc:
                _flash(request, _validation_message(exc), "error")
            else:
                _store_settings(conn, candidate, store_keys)
                _flash(request, "Settings saved.")
        finally:
            conn.close()
        return RedirectResponse(target, status_code=303)

    @app.post("/settings/mail")
    async def settings_mail(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        target = _next_target(form, "/settings")
        conn = db.connect(settings.database_path)
        try:
            _require_admin(request, conn)
            effective = db.effective_settings(conn, settings)
            updates: dict[str, Any] = {
                "smtp_host": (form.get("smtp_host") or "").strip(),
                "smtp_port": (form.get("smtp_port") or "").strip(),
                "smtp_user": (form.get("smtp_user") or "").strip(),
                "smtp_from": (form.get("smtp_from") or "").strip(),
                "mail_to": (form.get("mail_to") or "").strip(),
            }
            store_keys = ["smtp_host", "smtp_port", "smtp_user", "smtp_from", "mail_to"]
            secret_input = form.get("smtp_password") or ""
            if form.get("clear_smtp_password"):
                updates["smtp_password"] = ""
                store_keys.append("smtp_password")
            elif secret_input:
                updates["smtp_password"] = secret_input
                store_keys.append("smtp_password")
            try:
                candidate = _candidate_settings(effective, updates)
            except ValidationError as exc:
                _flash(request, _validation_message(exc), "error")
            else:
                _store_settings(conn, candidate, store_keys)
                _flash(request, "Settings saved.")
        finally:
            conn.close()
        return RedirectResponse(target, status_code=303)

    @app.post("/settings/mail/test")
    async def settings_mail_test(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        target = _next_target(form, "/settings")
        conn = db.connect(settings.database_path)
        try:
            _require_admin(request, conn)
            effective = db.effective_settings(conn, settings)
            rows = db.list_titles(conn)[:4]
        finally:
            conn.close()
        sample_titles = [title_payload(row) for row in rows]
        if not sample_titles:
            sample_titles = [
                {
                    "asin": None,
                    "title": "Sample audiobook",
                    "subtitle": "This is how a title looks in the digest.",
                    "authors": ["Sample author"],
                    "narrators": ["Sample narrator"],
                    "series_name": "Sample series",
                    "sequence": "1",
                    "release_date": None,
                    "is_preorder": False,
                    "language": "english",
                    "cover_url": None,
                    "audible_url": "",
                }
            ]
        mailer = Mailer(effective)
        try:
            mailer.send(
                "Audiobook watchlist test",
                format_digest_body(sample_titles, [], effective.public_url),
                html_body=format_digest_html(
                    sample_titles,
                    [],
                    effective.public_url,
                    abs_url=effective.abs_link_base_url,
                    timezone_name=effective.scan_timezone,
                    test_notice=(
                        "This is a test email. The titles below are sample content from your"
                        " watchlist; real digests are sent only when something changes."
                    ),
                    headline="Test email",
                ),
            )
        except MailError as exc:
            _flash(request, "Mail test failed: {error}", "error", error=str(exc))
        else:
            _flash(request, "Test mail sent.")
        return RedirectResponse(target, status_code=303)

    @app.post("/settings/push")
    async def settings_push(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        target = _next_target(form, "/settings")
        conn = db.connect(settings.database_path)
        try:
            _require_admin(request, conn)
            effective = db.effective_settings(conn, settings)
            enabled_raw = (form.get("ntfy_enabled") or "").strip().lower()
            updates: dict[str, Any] = {
                "ntfy_enabled": enabled_raw in {"1", "true", "yes", "on"},
                "ntfy_url": (form.get("ntfy_url") or "").strip(),
                "ntfy_topic": (form.get("ntfy_topic") or "").strip(),
            }
            store_keys = ["ntfy_enabled", "ntfy_url", "ntfy_topic"]
            secret_input = form.get("ntfy_token") or ""
            if form.get("clear_ntfy_token"):
                updates["ntfy_token"] = ""
                store_keys.append("ntfy_token")
            elif secret_input:
                updates["ntfy_token"] = secret_input
                store_keys.append("ntfy_token")
            try:
                candidate = _candidate_settings(effective, updates)
            except ValidationError as exc:
                _flash(request, _validation_message(exc), "error")
            else:
                _store_settings(conn, candidate, store_keys)
                _flash(request, "Settings saved.")
        finally:
            conn.close()
        return RedirectResponse(target, status_code=303)

    @app.post("/settings/push/test")
    async def settings_push_test(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        target = _next_target(form, "/settings")
        conn = db.connect(settings.database_path)
        try:
            _require_admin(request, conn)
            effective = db.effective_settings(conn, settings)
        finally:
            conn.close()
        try:
            send_ntfy(
                effective,
                "Audiobook watchlist test",
                "This is a test notification from your audiobook watchlist.",
            )
        except NotifyError as exc:
            _flash(request, "Push test failed: {error}", "error", error=str(exc))
        else:
            _flash(request, "Test push sent.")
        return RedirectResponse(target, status_code=303)

    @app.post("/settings/audible")
    async def settings_audible(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        target = _next_target(form, "/settings")
        conn = db.connect(settings.database_path)
        try:
            _require_admin(request, conn)
            effective = db.effective_settings(conn, settings)
            updates: dict[str, Any] = {
                "audible_region": (form.get("audible_region") or "").strip(),
                "audible_languages": (form.get("audible_languages") or "").strip(),
                "audible_max_pages": (form.get("audible_max_pages") or "").strip(),
                "scan_time": (form.get("scan_time") or "").strip(),
                "scan_timezone": (form.get("scan_timezone") or "").strip(),
            }
            try:
                candidate = _candidate_settings(effective, updates)
            except ValidationError as exc:
                _flash(request, _validation_message(exc), "error")
            else:
                store_keys = [
                    "audible_region",
                    "audible_languages",
                    "audible_max_pages",
                    "scan_time",
                    "scan_timezone",
                ]
                _store_settings(conn, candidate, store_keys)
                _flash(request, "Settings saved.")
        finally:
            conn.close()
        return RedirectResponse(target, status_code=303)

    @app.post("/settings/llm")
    async def settings_llm(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        target = _next_target(form, "/settings")
        conn = db.connect(settings.database_path)
        try:
            _require_admin(request, conn)
            effective = db.effective_settings(conn, settings)
            enabled_raw = (form.get("llm_enabled") or "").strip().lower()
            updates: dict[str, Any] = {
                "llm_enabled": enabled_raw in {"1", "true", "yes", "on"},
                "llm_base_url": (form.get("llm_base_url") or "").strip(),
                "llm_model": (form.get("llm_model") or "").strip(),
                "llm_timeout": (form.get("llm_timeout") or "").strip(),
            }
            store_keys = ["llm_enabled", "llm_base_url", "llm_model", "llm_timeout"]
            secret_input = form.get("llm_api_key") or ""
            if form.get("clear_llm_api_key"):
                updates["llm_api_key"] = ""
                store_keys.append("llm_api_key")
            elif secret_input:
                updates["llm_api_key"] = secret_input
                store_keys.append("llm_api_key")
            try:
                candidate = _candidate_settings(effective, updates)
            except ValidationError as exc:
                _flash(request, _validation_message(exc), "error")
            else:
                _store_settings(conn, candidate, store_keys)
                _flash(request, "Settings saved.")
        finally:
            conn.close()
        return RedirectResponse(target, status_code=303)

    @app.post("/settings/llm/test")
    async def settings_llm_test(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        target = _next_target(form, "/settings")
        conn = db.connect(settings.database_path)
        try:
            _require_admin(request, conn)
            effective = db.effective_settings(conn, settings)
        finally:
            conn.close()
        client, owned = _llm_client(request, effective)
        if client is None:
            _flash(request, "Configure an LLM base URL and model first.", "warning")
            return RedirectResponse(target, status_code=303)
        try:
            reply = client.chat(
                [
                    {
                        "role": "user",
                        "content": "Reply with the single word OK and nothing else.",
                    }
                ]
            )
        except LlmError as exc:
            _flash(request, "LLM test failed: {error}", "error", error=str(exc))
        else:
            answer = " ".join(reply.split())[:60]
            _flash(request, "LLM connection works: {reply}", reply=answer)
        finally:
            _close_llm_client(client, owned)
        return RedirectResponse(target, status_code=303)

    @app.post("/titles/{asin}/track")
    async def track_title(request: Request, asin: str) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session.get("user") or "")
        asin_key = asin.strip().upper()
        if not _ASIN_RE.fullmatch(asin_key):
            raise HTTPException(status_code=404, detail="Title not found")
        conn = db.connect(settings.database_path)
        try:
            if db.is_title_member(conn, username, asin_key):
                _flash(request, "Title is already on your watchlist.", "warning")
                return _redirect_back(form, f"/titles/{asin_key}")
            active = db.effective_settings(conn, settings)
        finally:
            conn.close()
        info = catalog.product_by_asin(active, asin_key, **_catalog_params(request))
        if info is None:
            _flash(
                request,
                "Could not load the title from the Audible catalogue.",
                "error",
            )
            return _redirect_back(form, f"/titles/{asin_key}")
        conn = db.connect(settings.database_path)
        try:
            abs_index = db.load_abs_index(conn)
            abs_item_id = find_abs_item(
                abs_index,
                asin=info.asin,
                title=info.title,
                authors=info.authors,
            )
            now = db.utc_now_iso()
            watch_id = db.get_or_create_manual_watch(
                conn,
                region=active.audible_region,
                languages=active.audible_languages,
                now=now,
                owner=username,
            )
            inserted = db.insert_title(
                conn,
                info,
                watch_id=watch_id,
                owner=username,
                state="present" if abs_item_id else "new",
                abs_item_id=abs_item_id,
                notified_at=now if abs_item_id else None,
                now=now,
            )
            added = inserted or db.add_title_member(conn, username, asin_key, watch_id, now)
        finally:
            conn.close()
        if added:
            _flash(request, "Title added to your watchlist.")
        else:
            _flash(request, "Title is already on your watchlist.", "warning")
        return _redirect_back(form, f"/titles/{asin_key}")

    @app.post("/titles/{asin}/reserve")
    async def reserve_title(request: Request, asin: str) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session["user"])
        conn = db.connect(settings.database_path)
        try:
            result = db.reserve_title(conn, asin.upper(), username, db.utc_now_iso())
        finally:
            conn.close()
        if result.status == "missing":
            raise HTTPException(status_code=404, detail="Title not found")
        if result.status == "reserved":
            _flash(request, "Title reserved for you.")
        elif result.status == "conflict":
            _flash(
                request,
                "Already reserved by {user}.",
                "warning",
                user=result.reserved_by,
            )
        else:
            _flash(
                request,
                "Title cannot be reserved (state: {state}).",
                "warning",
                state=result.status,
            )
        return _redirect_back(form)

    @app.post("/titles/{asin}/release")
    async def release_title(request: Request, asin: str) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session["user"])
        conn = db.connect(settings.database_path)
        try:
            updated = db.release_title(conn, asin.upper(), username, db.utc_now_iso())
        finally:
            conn.close()
        if updated:
            _flash(request, "Reservation released.")
        else:
            _flash(
                request,
                "Only the user who reserved this title can release it.",
                "warning",
            )
        return _redirect_back(form)

    @app.post("/titles/{asin}/bought")
    async def bought_title(request: Request, asin: str) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session["user"])
        conn = db.connect(settings.database_path)
        try:
            updated = db.mark_bought(conn, asin.upper(), username, db.utc_now_iso())
        finally:
            conn.close()
        if updated:
            _flash(request, "Marked as bought. Waiting for import into Audiobookshelf.")
        else:
            _flash(
                request,
                "Only the user who reserved this title can mark it as bought.",
                "warning",
            )
        return _redirect_back(form)

    @app.post("/titles/{asin}/ignore")
    async def ignore_title(request: Request, asin: str) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session["user"])
        conn = db.connect(settings.database_path)
        try:
            updated = db.ignore_title(conn, asin.upper(), username, db.utc_now_iso())
        finally:
            conn.close()
        if updated:
            _flash(request, "Title ignored.")
        else:
            _flash(request, "Only new titles can be ignored.", "warning")
        return _redirect_back(form)

    @app.post("/watches")
    async def create_watch_route(request: Request) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        target = _next_target(form, "/watched")
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            username = str(request.session.get("user") or "")
            fields, error = _watch_fields(
                form,
                active,
                default_languages=_preferred_language_text(conn, username, active),
            )
            if fields is None:
                _flash(request, error, "warning")
                return RedirectResponse(target, status_code=303)
            existing = db.find_watch(
                conn,
                kind=fields["kind"],
                name=fields["name"],
                asin=fields["asin"] or None,
                owner=username,
            )
            if existing is not None:
                _flash(request, "Already following.", "warning")
                return RedirectResponse(target, status_code=303)
            db.create_watch(
                conn,
                kind=fields["kind"],
                name=fields["name"],
                asin=fields["asin"] or None,
                region=fields["region"],
                languages=fields["languages"],
                now=db.utc_now_iso(),
                owner=username,
            )
        finally:
            conn.close()
        _flash(request, "Watch added.")
        return RedirectResponse(target, status_code=303)

    @app.get("/watches/{watch_id}/edit", response_class=HTMLResponse)
    def edit_watch_page(request: Request, watch_id: int) -> Any:
        current_user = str(request.session.get("user") or "")
        conn = db.connect(settings.database_path)
        try:
            watch = db.get_watch(conn, watch_id)
            if (
                watch is None
                or str(watch["owner"]) != current_user
                or str(watch["kind"]) == "manual"
            ):
                _flash(request, "Watch not found.", "warning")
                return RedirectResponse("/watched", status_code=303)
            context = _base_context(request, conn, current_user)
            context.update(
                {
                    "watch": {
                        "id": watch["id"],
                        "kind": watch["kind"],
                        "name": watch["name"],
                        "asin": watch["asin"] or "",
                        "region": watch["region"],
                        "languages": str(watch["languages"] or ""),
                    },
                    "next_path": _next_target(
                        {"next": request.query_params.get("next") or ""}, "/watched"
                    ),
                }
            )
        finally:
            conn.close()
        return templates.TemplateResponse(request=request, name="watch_edit.html", context=context)

    @app.post("/watches/{watch_id}/update")
    async def update_watch_route(request: Request, watch_id: int) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        target = _next_target(form, "/watched")
        conn = db.connect(settings.database_path)
        try:
            username = str(request.session.get("user") or "")
            watch = db.get_watch(conn, watch_id)
            if watch is None or str(watch["owner"]) != username or str(watch["kind"]) == "manual":
                _flash(request, "Watch not found.", "warning")
                return RedirectResponse("/watched", status_code=303)
            active = db.effective_settings(conn, settings)
            fields, error = _watch_fields(
                form,
                active,
                default_languages=_preferred_language_text(conn, username, active),
            )
            if fields is None:
                _flash(request, error, "warning")
                return RedirectResponse(f"/watches/{watch_id}/edit", status_code=303)
            duplicate = db.find_watch(
                conn,
                kind=fields["kind"],
                name=fields["name"],
                asin=fields["asin"] or None,
                owner=username,
            )
            if duplicate is not None and int(duplicate["id"]) != watch_id:
                _flash(request, "Already following.", "warning")
                return RedirectResponse(f"/watches/{watch_id}/edit", status_code=303)
            db.update_watch(
                conn,
                watch_id,
                kind=fields["kind"],
                name=fields["name"],
                asin=fields["asin"] or None,
                region=fields["region"],
                languages=fields["languages"],
                owner=username,
            )
        finally:
            conn.close()
        _flash(request, "Watch updated.")
        return RedirectResponse(target, status_code=303)

    @app.post("/watches/{watch_id}/toggle")
    async def toggle_watch(request: Request, watch_id: int) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session.get("user") or "")
        conn = db.connect(settings.database_path)
        try:
            watch = db.get_watch(conn, watch_id)
            if watch is None or str(watch["owner"]) != username or str(watch["kind"]) == "manual":
                _flash(request, "Watch not found.", "warning")
            else:
                new_active = not bool(watch["active"])
                db.set_watch_active(conn, watch_id, new_active, owner=username)
                _flash(request, "Watch resumed." if new_active else "Watch paused.")
        finally:
            conn.close()
        return _redirect_back(form, "/watched")

    @app.post("/watches/{watch_id}/delete")
    async def delete_watch(request: Request, watch_id: int) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        username = str(request.session.get("user") or "")
        conn = db.connect(settings.database_path)
        try:
            deleted = db.delete_watch(conn, watch_id, owner=username)
        finally:
            conn.close()
        if deleted:
            _flash(request, "Watch deleted, including its titles.")
        else:
            _flash(request, "Watch not found.", "warning")
        return _redirect_back(form, "/watched")

    def _history_data(
        request: Request,
        *,
        q: str,
        range_value: str,
        type_value: str,
        device: str,
        sort: str,
        page: str,
    ) -> tuple[str, dict[str, Any]]:
        """Compute the listening-history view model (state + template context)."""
        current_user = str(request.session.get("user") or "")
        query = " ".join((q or "").split())
        range_key = range_value if range_value in dict(HISTORY_RANGES) else "all"
        type_key = type_value if type_value in dict(HISTORY_TYPES) else "all"
        sort_key = sort if sort in dict(HISTORY_SORTS) else "newest"
        device_key = (device or "all").strip() or "all"
        try:
            page_number = int((page or "1").strip())
        except ValueError:
            page_number = 1
        if page_number < 1:
            page_number = 1
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            abs_user, reason = resolve_abs_user(conn, active, request)
        finally:
            conn.close()
        context.update(
            {
                "history_state": reason,
                "q": query,
                "range_key": range_key,
                "type_key": type_key,
                "device_key": device_key,
                "sort_key": sort_key,
                "range_options": [
                    {"value": v, "label": translate(label, lang)} for v, label in HISTORY_RANGES
                ],
                "type_options": [
                    {"value": v, "label": translate(label, lang)} for v, label in HISTORY_TYPES
                ],
                "sort_options": [
                    {"value": v, "label": translate(label, lang)} for v, label in HISTORY_SORTS
                ],
                "device_options": [],
                "rows": [],
                "summary": "",
                "page": 1,
                "total_pages": 0,
                "prev_url": "",
                "next_url": "",
                "lookup_email": str(request.session.get("email") or "").strip(),
                "lookup_name": current_user,
            }
        )
        if reason != "ok" or abs_user is None:
            context["history_state"] = reason if reason != "ok" else "unavailable"
            return context["history_state"], context
        user_id = str(abs_user.get("id") or "").strip()
        if not user_id:
            context["history_state"] = "unmapped"
            return "unmapped", context
        try:
            sessions = _load_history_sessions(request, active, user_id)
        except AbsError:
            context["history_state"] = "unavailable"
            return "unavailable", context
        devices: set[str] = set()
        for session in sessions:
            devices.update(_session_device_names(session))
        device_options = sorted(devices)
        if device_key != "all" and device_key not in device_options:
            device_options.append(device_key)
        filtered = _filter_history_sessions(
            sessions,
            query=query,
            range_key=range_key,
            type_key=type_key,
            device=device_key,
            now=datetime.now(UTC),
        )
        ordered = _sort_history_groups(_group_history_sessions(filtered), sort_key)
        total_pages = max(1, (len(ordered) + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE)
        page_number = min(page_number, total_pages)
        start = (page_number - 1) * HISTORY_PAGE_SIZE
        rows = [
            _history_group_row_view(group, lang)
            for group in ordered[start : start + HISTORY_PAGE_SIZE]
        ]
        query_params = {
            "q": query,
            "range": range_key,
            "type": type_key,
            "device": device_key,
            "sort": sort_key,
        }

        def page_url(number: int) -> str:
            return "/history?" + urlencode({**query_params, "page": number})

        context.update(
            {
                "history_state": "ok",
                "device_options": device_options,
                "rows": rows,
                "summary": _history_summary(filtered, lang),
                "page": page_number,
                "total_pages": total_pages,
                "prev_url": page_url(page_number - 1) if page_number > 1 else "",
                "next_url": page_url(page_number + 1) if page_number < total_pages else "",
            }
        )
        return "ok", context

    @app.get("/history", response_class=HTMLResponse)
    def history_page(
        request: Request,
        q: str = "",
        range_value: str = Query("all", alias="range"),
        type_value: str = Query("all", alias="type"),
        device: str = "all",
        sort: str = "newest",
        page: str = "1",
        full: str = "",
    ) -> HTMLResponse:
        if (full or "") == "1":
            state, context = _history_data(
                request,
                q=q,
                range_value=range_value,
                type_value=type_value,
                device=device,
                sort=sort,
                page=page,
            )
            context["full_render"] = state == "ok"
            return templates.TemplateResponse(request=request, name="history.html", context=context)

        current_user = str(request.session.get("user") or "")
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            abs_user, reason = resolve_abs_user(conn, active, request)
        finally:
            conn.close()
        range_key = range_value if range_value in dict(HISTORY_RANGES) else "all"
        type_key = type_value if type_value in dict(HISTORY_TYPES) else "all"
        sort_key = sort if sort in dict(HISTORY_SORTS) else "newest"
        device_key = (device or "all").strip() or "all"
        params = {
            "q": " ".join((q or "").split()),
            "range": range_key,
            "type": type_key,
            "device": device_key,
            "sort": sort_key,
            "page": page,
        }
        context.update(
            {
                "history_state": "loading",
                "q": params["q"],
                "range_key": range_key,
                "type_key": type_key,
                "device_key": device_key,
                "sort_key": sort_key,
                "range_options": [
                    {"value": v, "label": translate(label, lang)} for v, label in HISTORY_RANGES
                ],
                "type_options": [
                    {"value": v, "label": translate(label, lang)} for v, label in HISTORY_TYPES
                ],
                "sort_options": [
                    {"value": v, "label": translate(label, lang)} for v, label in HISTORY_SORTS
                ],
                "device_options": [],
                "rows": [],
                "summary": "",
                "page": 1,
                "total_pages": 0,
                "prev_url": "",
                "next_url": "",
                "lookup_email": str(request.session.get("email") or "").strip(),
                "lookup_name": current_user,
                "full_render": False,
                "rows_url": "/history/rows?" + urlencode(params),
                "full_url": "/history?full=1&" + urlencode(params),
            }
        )
        if reason != "ok" or abs_user is None or not str(abs_user.get("id") or "").strip():
            context["history_state"] = reason if reason != "ok" else "unavailable"
        return templates.TemplateResponse(request=request, name="history.html", context=context)

    @app.get("/history/rows", response_class=HTMLResponse)
    def history_rows(
        request: Request,
        q: str = "",
        range_value: str = Query("all", alias="range"),
        type_value: str = Query("all", alias="type"),
        device: str = "all",
        sort: str = "newest",
        page: str = "1",
    ) -> HTMLResponse:
        state, context = _history_data(
            request,
            q=q,
            range_value=range_value,
            type_value=type_value,
            device=device,
            sort=sort,
            page=page,
        )
        context["history_state"] = state
        return templates.TemplateResponse(
            request=request, name="history_data.html", context=context
        )

    @app.get("/recommendations", response_class=HTMLResponse)
    def recommendations(request: Request, wish: str | None = None) -> HTMLResponse:
        """Recommendation panel for Discover (history shelves + ABB shelf + LLM wish)."""
        current_user = str(request.session.get("user") or "")
        wish_text = _clean_wish(wish)
        wish_requested = wish is not None
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            context = _base_context(request, conn, current_user)
            lang = str(context["lang"])
            abs_user, reason = resolve_abs_user(conn, active, request)
            ignored_rows = db.list_ignored_titles(conn, current_user)
            ignored_series_rows = db.list_ignored_series(conn, current_user)
            ignored_author_rows = db.list_ignored_authors(conn, current_user)
            ignore_rules = _ignore_rules(ignored_rows, ignored_series_rows, ignored_author_rows)
            excluded = {asin.upper() for asin in db.known_asins(conn)}
            excluded.update(ignore_rules.asins)
            abs_index = db.load_abs_index(conn)
        finally:
            conn.close()
        excluded.update(str(asin).upper() for asin in abs_index.by_asin)
        user_id = str((abs_user or {}).get("id") or "").strip()
        history_ok = reason == "ok" and bool(user_id)
        sessions: list[dict[str, Any]] = []
        if history_ok:
            try:
                sessions = _load_history_sessions(request, active, user_id)
            except AbsError:
                history_ok = False
                reason = "unavailable"
        profile = recommender.build_history_profile(sessions)
        excluded.update(profile.asins)
        context.update(
            {
                "reco_state": "ok" if history_ok else reason,
                "wish": wish_text,
                "wish_requested": wish_requested,
                "llm_configured": active.llm_configured,
                "reco_titles": [],
                "reco_error": "",
                "reco_note": "",
                "reco_rails": [],
                "reco_library": [],
                "reco_library_total": 0,
                "ignore_next": (
                    "/discover?" + urlencode({"q": wish_text, "mode": "ai"})
                    if wish_requested
                    else "/discover"
                ),
            }
        )
        library_keys: set[tuple[str, str]] = set()
        if history_ok:
            library_items: list[recommender.LibraryItem] = []
            client, owned = _abs_client(request, active)
            if client is not None:
                try:
                    library_items = _cached_abs_library_items(request, client, active)
                except AbsError:
                    library_items = []
                finally:
                    _close_abs_client(client, owned)
            excluded.update(item.asin.upper() for item in library_items if item.asin)
            shelf, total = recommender.unheard_items(
                library_items,
                sessions,
                series_names=recommender.profile_series_names(profile),
                ignore_rules=ignore_rules,
            )
            context["reco_library"] = [
                _abs_item_view(item, abs_link_base=active.abs_link_base_url) for item in shelf
            ]
            context["reco_library_total"] = total
            library_keys = _library_title_keys(context) | recommender.unheard_title_keys(
                library_items, sessions
            )
        if not profile.empty:
            rails = recommender.history_rails(
                active,
                profile,
                excluded=excluded,
                client_factory=request.app.state.audible_factory,
                cache=request.app.state.catalog_cache,
                ignore_rules=ignore_rules,
            )
            context["reco_rails"] = []
            for rail in rails:
                views = _drop_title_keys(
                    _drop_ignored_views(
                        [
                            _catalog_title_view(
                                info,
                                lang,
                                abs_index=abs_index,
                                abs_link_base=active.abs_link_base_url,
                            )
                            for info in rail.titles
                        ],
                        ignore_rules,
                    ),
                    library_keys,
                )
                if views:
                    context["reco_rails"].append(
                        {"label": rail.label, "params": rail.params, "titles": views}
                    )
        if wish_requested and active.llm_configured:
            client, owned = _llm_client(request, active)
            try:
                if client is not None:
                    _record_llm_picks(
                        request,
                        context,
                        active,
                        profile,
                        client,
                        wish=wish_text,
                        lang=lang,
                        excluded=excluded,
                        abs_index=abs_index,
                        user=current_user,
                        library_keys=library_keys,
                        ignore_rules=ignore_rules,
                    )
            finally:
                _close_llm_client(client, owned)
        return templates.TemplateResponse(
            request=request, name="recommendations.html", context=context
        )

    @app.get("/history/cover/{library_item_id}")
    def history_cover(request: Request, library_item_id: str) -> Response:
        if not _ITEM_ID_RE.fullmatch(library_item_id):
            return Response(status_code=404)
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
        finally:
            conn.close()
        client, owned = _abs_client(request, active)
        if client is None:
            return Response(status_code=404)
        try:
            data = client.cover(library_item_id)
        except AbsError:
            return Response(status_code=404)
        finally:
            _close_abs_client(client, owned)
        if not data:
            return Response(status_code=404)
        return Response(
            content=data,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=86400"},
        )

    return app


def _candidate_settings(effective: Settings, updates: dict[str, Any]) -> Settings:
    data = effective.model_dump()
    data.update(updates)
    return Settings(**data)


def _store_settings(conn: Any, candidate: Settings, keys: list[str]) -> None:
    for key in keys:
        db.meta_set(conn, f"setting.{key}", _serialize_setting(getattr(candidate, key)))


def _title_matches(view: dict[str, Any], needle: str) -> bool:
    fields = (
        view["title"],
        view["subtitle"],
        view["series_name"],
        view["asin"],
        view["publisher"],
    )
    if any(needle in str(value or "").casefold() for value in fields):
        return True
    return any(needle in author.casefold() for author in view["authors"])


def _sort_title_views(views: list[dict[str, Any]], sort: str) -> None:
    if sort == "oldest":
        views.sort(key=lambda v: (v["release_date"] or "9999-99-99", v["title"].casefold()))
    elif sort == "title":
        views.sort(key=lambda v: v["title"].casefold())
    elif sort == "author":
        views.sort(
            key=lambda v: (
                v["authors"][0].casefold() if v["authors"] else "",
                v["title"].casefold(),
            )
        )
    else:
        views.sort(key=lambda v: (v["release_date"] or "", v["title"].casefold()), reverse=True)


def _title_view(
    row: Any,
    current_user: str,
    abs_link_base: str,
    lang: str = "en",
    *,
    abs_index: AbsIndex | None = None,
    in_watchlist: bool = True,
) -> dict[str, Any]:
    authors = _json_list(row["authors"])
    narrators = _json_list(row["narrators"])
    state = str(row["state"])
    item_id = row["abs_item_id"] or None
    if not item_id and abs_index is not None:
        item_id = find_abs_item(
            abs_index,
            asin=str(row["asin"]),
            title=str(row["title"] or ""),
            authors=authors,
        )
    in_abs = state == "present" or bool(item_id)
    abs_url = f"{abs_link_base}/item/{item_id}" if item_id and abs_link_base else None
    release_date = row["release_date"]
    is_preorder = bool(row["is_preorder"])
    release_text = ""
    if release_date:
        prefix = translate("Preorder · " if is_preorder else "Released ", lang)
        release_text = prefix + _format_date(str(release_date), lang)
    title_text = str(row["title"] or "")
    rating_text, rating_detail_text = _rating_texts(
        row["rating_average"], row["rating_count"], row["rating_reviews"], lang
    )
    return {
        "asin": row["asin"],
        "title": row["title"],
        "subtitle": row["subtitle"],
        "authors": authors,
        "narrators": narrators,
        "series_name": row["series_name"],
        "series_asin": row["series_asin"],
        "sequence": row["sequence"],
        "language": row["language"],
        "release_date": release_date,
        "release_date_display": _format_date(str(release_date) if release_date else "", lang),
        "release_text": release_text,
        "is_preorder": is_preorder,
        "cover_url": row["cover_url"],
        "cover_letter": title_text.strip()[:1].upper() or "?",
        "runtime_length_min": row["runtime_length_min"],
        "runtime_text": _format_runtime(row["runtime_length_min"], lang),
        "publisher": row["publisher"],
        "description": row["description"],
        "rating_average": row["rating_average"],
        "rating_count": row["rating_count"],
        "rating_reviews": row["rating_reviews"],
        "rating_text": rating_text,
        "rating_detail_text": rating_detail_text,
        "audible_url": row["audible_url"],
        "audible_app_url": _audible_app_url(row["audible_url"]),
        "state": state,
        "state_label": translate(STATE_LABELS.get(state, state), lang),
        "reserved_by": row["reserved_by"],
        "bought_by": row["bought_by"],
        "ignored_by": row["ignored_by"],
        "in_abs": in_abs,
        "abs_url": abs_url,
        "abs_app_url": _abs_app_url(item_id),
        "can_reserve": state == "new",
        "can_release": state == "reserved" and row["reserved_by"] == current_user,
        "can_buy": state == "reserved" and row["reserved_by"] == current_user,
        "can_ignore": state == "new",
        "in_watchlist": in_watchlist,
        "catalog": False,
        "ignore_meta": _ignore_meta(
            row["asin"], row["title"], authors, row["series_name"], row["series_asin"]
        ),
        "ignore_author": authors[0] if authors else "",
        "ignore_series_name": row["series_name"] or "",
        "ignore_series_asin": row["series_asin"] or "",
    }


def _watch_view(row: Any, lang: str = "en") -> dict[str, Any]:
    languages = sorted(parse_language_list(str(row["languages"])))
    kind = str(row["kind"])
    name = str(row["name"])
    if kind == "author":
        name_url = "/authors/" + quote(name, safe="")
    elif kind == "narrator":
        name_url = "/narrators/" + quote(name, safe="")
    elif row["asin"]:
        name_url = "/series/" + quote(str(row["asin"]), safe="") + "?name=" + quote(name, safe="")
    else:
        name_url = ""
    kind_labels = {"author": "Author", "narrator": "Narrator", "series": "Series"}
    return {
        "id": row["id"],
        "edit_url": f"/watches/{row['id']}/edit",
        "kind": kind,
        "kind_label": translate(kind_labels.get(kind, kind.title()), lang),
        "name": name,
        "name_url": name_url,
        "asin": row["asin"],
        "region": row["region"],
        "languages_display": ", ".join(languages),
        "active": bool(row["active"]),
        "last_scan_at": row["last_scan_at"],
        "last_error": row["last_error"],
    }
