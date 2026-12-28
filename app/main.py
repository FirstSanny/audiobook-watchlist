from __future__ import annotations

import asyncio
import calendar
import json
import logging
import re
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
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
from pydantic import ValidationError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import catalog, db
from .audible import ProductInfo
from .auth import create_oauth, csrf_matches, new_csrf_token
from .catalog import AudibleClientFactory, CatalogCache
from .config import Settings, parse_language_list
from .notify import NotifyError, send_ntfy
from .scanner import load_effective_settings, run_scan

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


async def read_form(request: Request) -> dict[str, str]:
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
    return {key: values[0] for key, values in parsed.items() if values}


def _flash(request: Request, message: str, level: str = "info") -> None:
    request.session["flash"] = {"message": message, "level": level}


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


def _require_admin(request: Request, conn: Any) -> None:
    if current_user_role(request, conn) != "admin":
        raise HTTPException(status_code=403, detail="Admin access required.")


def _format_date(value: str | None) -> str:
    if not value:
        return ""
    try:
        parsed = date.fromisoformat(value[:10])
    except ValueError:
        return value
    return f"{parsed.day} {calendar.month_abbr[parsed.month]} {parsed.year}"


def _format_runtime(minutes: Any) -> str:
    if not isinstance(minutes, int) or isinstance(minutes, bool) or minutes <= 0:
        return ""
    hours, mins = divmod(minutes, 60)
    parts: list[str] = []
    if hours:
        parts.append("1 hr" if hours == 1 else f"{hours} hrs")
    if mins:
        parts.append("1 min" if mins == 1 else f"{mins} mins")
    return " ".join(parts)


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
    return {
        "request": request,
        "user": current_user,
        "csrf": _csrf_for(request),
        "is_admin": current_user_role(request, conn) == "admin",
        "flash": request.session.pop("flash", None),
        "meta": _meta_view(db.all_meta(conn)),
    }


def _pluralize(count: int, singular: str, plural: str | None = None) -> str:
    if count == 1:
        return f"{count} {singular}"
    return f"{count} {plural or singular + 's'}"


def _default_language_text(active: Settings) -> str:
    return ",".join(sorted(parse_language_list(active.audible_languages)))


def _catalog_params(request: Request) -> dict[str, Any]:
    return {
        "client_factory": request.app.state.audible_factory,
        "cache": request.app.state.catalog_cache,
    }


def _catalog_title_view(info: ProductInfo) -> dict[str, Any]:
    release_date = info.release_date
    release_text = ""
    if release_date:
        prefix = "Preorder · " if info.is_preorder else "Released "
        release_text = prefix + _format_date(release_date)
    title_text = info.title.strip()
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
        "release_date_display": _format_date(release_date or ""),
        "release_text": release_text,
        "is_preorder": info.is_preorder,
        "cover_url": info.cover_url,
        "cover_letter": title_text[:1].upper() or "?",
        "runtime_length_min": info.runtime_length_min,
        "runtime_text": _format_runtime(info.runtime_length_min),
        "publisher": info.publisher,
        "description": info.description,
        "audible_url": info.audible_url,
        "state": "",
        "state_label": "",
        "reserved_by": None,
        "bought_by": None,
        "ignored_by": None,
        "abs_url": None,
        "can_reserve": False,
        "can_release": False,
        "can_buy": False,
        "can_ignore": False,
        "catalog": True,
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


def create_app(
    settings: Settings | None = None,
    *,
    audible_factory: AudibleClientFactory | None = None,
) -> FastAPI:
    settings = settings or Settings()
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
    templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
    static_dir = Path(__file__).parent / "static"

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
    app.state.catalog_cache = CatalogCache()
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
            rows = db.list_titles(conn, "new")
            context = _base_context(request, conn, current_user)
            context["titles"] = [
                _title_view(row, current_user, active.abs_base_url) for row in rows
            ]
        finally:
            conn.close()
        audible = catalog.new_on_audible(active, **_catalog_params(request))
        context["audible_available"] = audible is not None
        context["audible_titles"] = [_catalog_title_view(info) for info in (audible or [])]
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
            if row is not None:
                context.update(
                    {
                        "title": _title_view(row, current_user, active.abs_base_url),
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
                    "title": _catalog_title_view(info),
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
            watches = [_watch_view(watch) for watch in db.list_watches(conn)]
            context = _base_context(request, conn, current_user)
            groups = []
            for kind, label in (
                ("author", "Authors"),
                ("narrator", "Narrators"),
                ("series", "Series"),
            ):
                members = [watch for watch in watches if watch["kind"] == kind]
                if members:
                    groups.append({"kind": kind, "label": label, "watches": members})
            counts = {
                kind: sum(1 for watch in watches if watch["kind"] == kind)
                for kind in ("author", "narrator", "series")
            }
            context.update(
                {
                    "watches": watches,
                    "watch_groups": groups,
                    "watch_counts": (
                        "Following "
                        f"{_pluralize(counts['author'], 'author')}, "
                        f"{_pluralize(counts['narrator'], 'narrator')}, "
                        f"{_pluralize(counts['series'], 'series')}"
                    ),
                    "next_path": request.url.path,
                    "default_region": active.audible_region,
                    "default_languages": _default_language_text(active),
                }
            )
        finally:
            conn.close()
        return templates.TemplateResponse(request=request, name="watched.html", context=context)

    @app.get("/authors/{name}", response_class=HTMLResponse)
    def author_page(request: Request, name: str) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        wanted = " ".join(name.split()).casefold()
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            rows = db.list_titles(conn)
            matches = [
                row
                for row in rows
                if any(
                    " ".join(author.split()).casefold() == wanted
                    for author in _json_list(row["authors"])
                )
            ]
            watches = db.list_watches(conn)
            watch = _find_follow_watch(watches, kind="author", name=name)
            watch_view = _watch_view(watch) if watch is not None else None
            local_views = [_title_view(row, current_user, active.abs_base_url) for row in matches]
            context = _base_context(request, conn, current_user)
            follow_next = "/authors/" + quote(name, safe="")
            context.update(
                {
                    "author_name": name,
                    "titles": local_views,
                    "watch": watch_view,
                    "follow_kind": "author",
                    "follow_name": name,
                    "follow_asin": "",
                    "follow_watch": watch_view,
                    "follow_next": follow_next,
                    "next_path": follow_next,
                    "default_region": active.audible_region,
                    "default_languages": _default_language_text(active),
                }
            )
        finally:
            conn.close()
        live = catalog.author_titles(active, name, **_catalog_params(request))
        context["catalog_unavailable"] = live is None
        context["titles"] = _merge_title_views(
            local_views, [_catalog_title_view(info) for info in (live or [])]
        )
        _sort_views_by_release(context["titles"])
        return templates.TemplateResponse(request=request, name="author.html", context=context)

    @app.get("/narrators/{name}", response_class=HTMLResponse)
    def narrator_page(request: Request, name: str) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        wanted = " ".join(name.split()).casefold()
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            rows = db.list_titles(conn)
            matches = [
                row
                for row in rows
                if any(
                    " ".join(narrator.split()).casefold() == wanted
                    for narrator in _json_list(row["narrators"])
                )
            ]
            watches = db.list_watches(conn)
            watch = _find_follow_watch(watches, kind="narrator", name=name)
            watch_view = _watch_view(watch) if watch is not None else None
            local_views = [_title_view(row, current_user, active.abs_base_url) for row in matches]
            context = _base_context(request, conn, current_user)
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
                    "default_languages": _default_language_text(active),
                }
            )
        finally:
            conn.close()
        live = catalog.narrator_titles(active, name, **_catalog_params(request))
        context["catalog_unavailable"] = live is None
        context["titles"] = _merge_title_views(
            local_views, [_catalog_title_view(info) for info in (live or [])]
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
                for row in db.list_titles(conn)
                if str(row["series_asin"] or "").strip().upper() == series_key
            ]
            watches = db.list_watches(conn)
            watch = _find_follow_watch(watches, kind="series", asin=series_key)
            local_name = next((str(row["series_name"]) for row in rows if row["series_name"]), "")
            watch_name = str(watch["name"]) if watch is not None else ""
            series_name = query_name or watch_name or local_name or series_key
            search_name = query_name or watch_name or local_name
            local_views = [_title_view(row, current_user, active.abs_base_url) for row in rows]
            watch_view = _watch_view(watch) if watch is not None else None
            follow_next = request.url.path
            if query_name:
                follow_next += "?name=" + quote(query_name, safe="")
            context = _base_context(request, conn, current_user)
            context.update(
                {
                    "series_name": series_name,
                    "series_asin": series_key,
                    "titles": local_views,
                    "watch": watch_view,
                    "follow_kind": "series",
                    "follow_name": series_name,
                    "follow_asin": series_key,
                    "follow_watch": watch_view,
                    "follow_next": follow_next,
                    "next_path": follow_next,
                    "default_region": active.audible_region,
                    "default_languages": _default_language_text(active),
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
            local_views, [_catalog_title_view(info) for info in (live or [])]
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
    def discover_page(request: Request, q: str | None = None) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        query = " ".join((q or "").split())
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            watch_views = [_watch_view(watch) for watch in db.list_watches(conn)]
            context = _base_context(request, conn, current_user)
        finally:
            conn.close()
        next_path = "/discover" + (f"?q={quote(query, safe='')}" if query else "")
        context.update(
            {
                "q": query,
                "next_path": next_path,
                "default_region": active.audible_region,
                "default_languages": _default_language_text(active),
                "authors": [],
                "narrators": [],
                "series": [],
                "titles": [],
                "message": "",
                "catalog_unavailable": False,
            }
        )
        if not query:
            return templates.TemplateResponse(
                request=request, name="discover.html", context=context
            )
        found = catalog.discover_titles(active, query, **_catalog_params(request))
        if found is None:
            context["catalog_unavailable"] = True
            return templates.TemplateResponse(
                request=request, name="discover.html", context=context
            )
        context["titles"] = [_catalog_title_view(info) for info in found]
        authors: dict[str, dict[str, Any]] = {}
        narrators: dict[str, dict[str, Any]] = {}
        series_entities: dict[str, dict[str, Any]] = {}
        for info in found:
            for author in info.authors:
                key = " ".join(author.split()).casefold()
                if not key or key in authors:
                    continue
                watch = _find_follow_watch(watch_views, kind="author", name=author)
                authors[key] = {"name": author, "watch": watch}
            for narrator in info.narrators:
                key = " ".join(narrator.split()).casefold()
                if not key or key in narrators:
                    continue
                watch = _find_follow_watch(watch_views, kind="narrator", name=narrator)
                narrators[key] = {"name": narrator, "watch": watch}
            if info.series_asin:
                series_key = info.series_asin.upper()
                if series_key in series_entities:
                    continue
                watch = _find_follow_watch(watch_views, kind="series", asin=series_key)
                series_entities[series_key] = {
                    "asin": series_key,
                    "name": info.series_name or series_key,
                    "watch": watch,
                }
        context["authors"] = list(authors.values())
        context["narrators"] = list(narrators.values())
        context["series"] = list(series_entities.values())
        if not found:
            context["message"] = "No catalogue titles matched your search."
        return templates.TemplateResponse(request=request, name="discover.html", context=context)

    @app.get("/lists", response_class=HTMLResponse)
    def lists_page(request: Request) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            shelves: list[dict[str, Any]] = []
            for key, label in LIST_SHELVES:
                rows = db.list_titles(conn, key)
                shelves.append(
                    {
                        "key": key,
                        "label": label,
                        "count": len(rows),
                        "titles": [
                            _title_view(row, current_user, active.abs_base_url) for row in rows
                        ],
                    }
                )
            context = _base_context(request, conn, current_user)
            context["shelves"] = shelves
        finally:
            conn.close()
        return templates.TemplateResponse(request=request, name="lists.html", context=context)

    @app.get("/search", response_class=HTMLResponse)
    def search_page(
        request: Request, q: str | None = None, sort: str | None = None
    ) -> HTMLResponse:
        current_user = str(request.session.get("user") or "")
        query = (q or "").strip()
        selected_sort = sort if sort in {key for key, _ in SEARCH_SORTS} else "newest"
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
            views = [
                _title_view(row, current_user, active.abs_base_url) for row in db.list_titles(conn)
            ]
            if query:
                needle = query.casefold()
                views = [view for view in views if _title_matches(view, needle)]
                _sort_title_views(views, selected_sort)
            else:
                views = []
            context = _base_context(request, conn, current_user)
            if not query:
                message = "Search titles by name, author, series, ASIN or publisher."
            elif not views:
                message = "No titles matched your search."
            else:
                message = ""
            context.update(
                {
                    "q": query,
                    "sort": selected_sort,
                    "sorts": [{"value": key, "label": label} for key, label in SEARCH_SORTS],
                    "titles": views,
                    "message": message,
                }
            )
        finally:
            conn.close()
        return templates.TemplateResponse(request=request, name="search.html", context=context)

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
                }
            )
        finally:
            conn.close()
        return templates.TemplateResponse(request=request, name="settings.html", context=context)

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
                "abs_library": (form.get("abs_library") or "").strip(),
            }
            store_keys = ["abs_base_url", "abs_library"]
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
            _flash(request, f"Push test failed: {exc}", "error")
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
            _flash(request, f"Already reserved by {result.reserved_by}.", "warning")
        else:
            _flash(request, f"Title cannot be reserved (state: {result.status}).", "warning")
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
        kind = (form.get("kind") or "").strip().lower()
        name = (form.get("name") or "").strip()
        asin = (form.get("asin") or "").strip().upper()
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
        finally:
            conn.close()
        region = (form.get("region") or active.audible_region).strip().lower()
        languages_raw = (form.get("languages") or active.audible_languages).strip()

        def warn(message: str) -> RedirectResponse:
            _flash(request, message, "warning")
            return RedirectResponse(target, status_code=303)

        if kind not in _WATCH_KINDS:
            return warn("Choose author, narrator or series.")
        if not name or len(name) > 200:
            return warn("Enter a name (at most 200 characters).")
        if asin and not _ASIN_RE.fullmatch(asin):
            return warn("ASIN must be 10 letters or digits.")
        if kind == "series" and not asin:
            return warn("A series watch needs the series ASIN.")
        if not _REGION_RE.fullmatch(region):
            return warn("Region must be a short code such as de, uk or us.")
        tokens = []
        for token in languages_raw.split(","):
            cleaned = token.strip().lower()
            if not cleaned:
                continue
            if len(cleaned) > 30 or not _LANGUAGE_TOKEN_RE.fullmatch(cleaned):
                return warn("Languages must be comma-separated words such as german,english.")
            tokens.append(cleaned)
        if not tokens:
            return warn("Enter at least one language.")
        languages = ",".join(sorted(set(tokens)))
        conn = db.connect(settings.database_path)
        try:
            if db.find_watch(conn, kind=kind, name=name, asin=asin or None) is not None:
                _flash(request, "Already following.", "warning")
                return RedirectResponse(target, status_code=303)
            db.create_watch(
                conn,
                kind=kind,
                name=name,
                asin=asin or None,
                region=region,
                languages=languages,
                now=db.utc_now_iso(),
            )
        finally:
            conn.close()
        _flash(request, "Watch added.")
        return RedirectResponse(target, status_code=303)

    @app.post("/watches/{watch_id}/toggle")
    async def toggle_watch(request: Request, watch_id: int) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        conn = db.connect(settings.database_path)
        try:
            watch = db.get_watch(conn, watch_id)
            if watch is None:
                _flash(request, "Watch not found.", "warning")
            else:
                new_active = not bool(watch["active"])
                db.set_watch_active(conn, watch_id, new_active)
                _flash(request, "Watch resumed." if new_active else "Watch paused.")
        finally:
            conn.close()
        return _redirect_back(form, "/watched")

    @app.post("/watches/{watch_id}/delete")
    async def delete_watch(request: Request, watch_id: int) -> RedirectResponse:
        form = await _read_form_and_csrf(request)
        conn = db.connect(settings.database_path)
        try:
            deleted = db.delete_watch(conn, watch_id)
        finally:
            conn.close()
        if deleted:
            _flash(request, "Watch deleted, including its titles.")
        else:
            _flash(request, "Watch not found.", "warning")
        return _redirect_back(form, "/watched")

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


def _title_view(row: Any, current_user: str, abs_base_url: str) -> dict[str, Any]:
    authors = _json_list(row["authors"])
    narrators = _json_list(row["narrators"])
    state = str(row["state"])
    abs_url = None
    if row["abs_item_id"] and abs_base_url:
        abs_url = f"{abs_base_url}/item/{row['abs_item_id']}"
    release_date = row["release_date"]
    is_preorder = bool(row["is_preorder"])
    release_text = ""
    if release_date:
        prefix = "Preorder · " if is_preorder else "Releases "
        release_text = prefix + _format_date(str(release_date))
    title_text = str(row["title"] or "")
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
        "release_date_display": _format_date(str(release_date) if release_date else ""),
        "release_text": release_text,
        "is_preorder": is_preorder,
        "cover_url": row["cover_url"],
        "cover_letter": title_text.strip()[:1].upper() or "?",
        "runtime_length_min": row["runtime_length_min"],
        "runtime_text": _format_runtime(row["runtime_length_min"]),
        "publisher": row["publisher"],
        "description": row["description"],
        "audible_url": row["audible_url"],
        "state": state,
        "state_label": STATE_LABELS.get(state, state),
        "reserved_by": row["reserved_by"],
        "bought_by": row["bought_by"],
        "ignored_by": row["ignored_by"],
        "abs_url": abs_url,
        "can_reserve": state == "new",
        "can_release": state == "reserved" and row["reserved_by"] == current_user,
        "can_buy": state == "reserved" and row["reserved_by"] == current_user,
        "can_ignore": state == "new",
        "catalog": False,
    }


def _watch_view(row: Any) -> dict[str, Any]:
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
        "kind": kind,
        "kind_label": kind_labels.get(kind, kind.title()),
        "name": name,
        "name_url": name_url,
        "asin": row["asin"],
        "region": row["region"],
        "languages_display": ", ".join(languages),
        "active": bool(row["active"]),
        "last_scan_at": row["last_scan_at"],
        "last_error": row["last_error"],
    }
