"""Read-only lookups against the live Audible catalogue.

Every function here is defensive: network and parsing failures are logged and
turned into ``None`` (unavailable) or skipped products, so a catalogue outage
never breaks a page. Results are cached in a per-app :class:`CatalogCache`.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

from .audible import (
    PAGE_SIZE,
    AudibleClient,
    AudibleError,
    ProductInfo,
    author_identity_products,
    matches_series,
    parse_product,
)
from .config import Settings, parse_language_list

logger = logging.getLogger(__name__)

AudibleClientFactory = Callable[[Settings], Any]

# The catalogue sorts by -ReleaseDate, so the first pages can be all preorders.
NEW_ON_AUDIBLE_PAGES = 4
SERIES_MAX_PAGES = 3
# Author/narrator pages walk every result page so no work is cut off at 24 titles.
PERSON_MAX_PAGES = 10
DISCOVER_SORT = "Relevance"
CATEGORY_PAGE_SIZE = 24
_MISSING = object()


def default_client_factory(settings: Settings) -> AudibleClient:
    return AudibleClient(
        settings.audible_region,
        timeout=settings.audible_timeout,
        retry_backoff=settings.audible_retry_backoff,
    )


class CatalogCache:
    """Thread-safe in-memory TTL cache for catalogue results."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._entries: dict[tuple[Any, ...], tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: tuple[Any, ...], ttl: int) -> Any:
        if ttl <= 0:
            return _MISSING
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return _MISSING
            expires_at, value = entry
            if expires_at <= self._clock():
                self._entries.pop(key, None)
                return _MISSING
            return value

    def set(self, key: tuple[Any, ...], value: Any, ttl: int) -> None:
        if ttl <= 0:
            return
        with self._lock:
            self._entries[key] = (self._clock() + ttl, value)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


def _parse(
    product: dict[str, Any],
    settings: Settings,
    today: date,
    *,
    series_asin: str | None = None,
) -> ProductInfo | None:
    try:
        return parse_product(
            product,
            region=settings.audible_region,
            series_asin=series_asin,
            today=today,
        )
    except AudibleError as exc:
        logger.debug("Skipping unparseable Audible product: %s", exc)
        return None


def _load(
    settings: Settings,
    *,
    key: tuple[Any, ...],
    cache: CatalogCache | None,
    client_factory: AudibleClientFactory | None,
    fetch: Callable[[Any], Any],
) -> Any:
    ttl = settings.catalog_cache_seconds
    full_key = (settings.audible_region, settings.audible_languages, *key)
    if cache is not None:
        cached = cache.get(full_key, ttl)
        if cached is not _MISSING:
            return cached
    client: Any = None
    try:
        factory = client_factory or default_client_factory
        client = factory(settings)
        result = fetch(client)
    except Exception as exc:  # noqa: BLE001 - a catalogue outage must not break a page
        logger.warning("Audible catalogue lookup failed for %s: %s", key, exc)
        return None
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                logger.debug("Closing Audible client failed", exc_info=True)
    if cache is not None:
        cache.set(full_key, result, ttl)
    return result


def new_on_audible(
    settings: Settings,
    *,
    limit: int = 12,
    today: date | None = None,
    client_factory: AudibleClientFactory | None = None,
    cache: CatalogCache | None = None,
) -> list[ProductInfo] | None:
    """Newest already-released titles across the general catalogue.

    Pages are ordered by release date descending, so far-future preorders come
    first. We walk up to :data:`NEW_ON_AUDIBLE_PAGES` pages and keep only titles
    released today or earlier.
    """
    day = today or datetime.now(UTC).date()
    cutoff = day.isoformat()
    languages = parse_language_list(settings.audible_languages)

    def fetch(client: Any) -> list[ProductInfo]:
        results: list[ProductInfo] = []
        seen: set[str] = set()
        for page in range(NEW_ON_AUDIBLE_PAGES):
            products = client.search_products(page=page)
            if not products:
                break
            for product in products:
                info = _parse(product, settings, day)
                if info is None or info.asin in seen:
                    continue
                if not info.release_date or info.release_date > cutoff:
                    continue
                if languages and (info.language or "") not in languages:
                    continue
                seen.add(info.asin)
                results.append(info)
                if len(results) >= limit:
                    return results
        return results

    return _load(
        settings,
        key=("new", cutoff, limit),
        cache=cache,
        client_factory=client_factory,
        fetch=fetch,
    )


def _collect(
    products: list[dict[str, Any]],
    settings: Settings,
    today: date,
    *,
    limit: int | None,
    series_asin: str | None = None,
    accept: Callable[[dict[str, Any]], bool] | None = None,
) -> list[ProductInfo]:
    results: list[ProductInfo] = []
    seen: set[str] = set()
    for product in products:
        if accept is not None and not accept(product):
            continue
        info = _parse(product, settings, today, series_asin=series_asin)
        if info is None or info.asin in seen:
            continue
        seen.add(info.asin)
        results.append(info)
        if limit is not None and len(results) >= limit:
            break
    return results


def _fetch_person_products(client: Any, *, max_pages: int, **search: Any) -> list[dict[str, Any]]:
    """Walk the Audible result pages of an author or narrator query."""
    products: list[dict[str, Any]] = []
    for page in range(max_pages):
        batch = client.search_products(page=page, **search)
        if not batch:
            break
        products.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
    return products


def category_tree(
    settings: Settings,
    *,
    client_factory: AudibleClientFactory | None = None,
    cache: CatalogCache | None = None,
) -> list[dict[str, Any]] | None:
    def fetch(client: Any) -> list[dict[str, Any]]:
        raw = client.categories(num_levels=2)
        if not isinstance(raw, list):
            raise AudibleError("Audible API response has no category list")
        return _normalize_categories(raw)

    return _load(
        settings,
        key=("categories",),
        cache=cache,
        client_factory=client_factory,
        fetch=fetch,
    )


def _normalize_categories(raw: list[Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for entry in raw:
        category = _normalize_category(entry)
        if category is not None:
            result.append(category)
    return result


def _normalize_category(entry: Any) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None
    category_id = str(entry.get("id") or "").strip()
    name = str(entry.get("name") or "").strip()
    if not category_id or not name:
        return None
    children_raw = entry.get("children")
    children = []
    if isinstance(children_raw, list):
        for child in children_raw:
            normalized = _normalize_category(child)
            if normalized is not None:
                children.append(normalized)
    return {"id": category_id, "name": name, "children": children}


def find_category(
    categories: list[dict[str, Any]], category_id: str
) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
    wanted = str(category_id or "").strip()
    for category in categories:
        if category["id"] == wanted:
            return category, None
        for child in category.get("children", []):
            if child["id"] == wanted:
                return child, category
    return None


def browse_titles(
    settings: Settings,
    *,
    category_id: str | None = None,
    sort: str = "BestSellers",
    page: int = 0,
    limit: int = CATEGORY_PAGE_SIZE,
    today: date | None = None,
    client_factory: AudibleClientFactory | None = None,
    cache: CatalogCache | None = None,
) -> list[ProductInfo] | None:
    category_key = str(category_id or "").strip()
    if category_key and not category_key.isdigit():
        return []
    day = today or datetime.now(UTC).date()
    languages = parse_language_list(settings.audible_languages)
    safe_page = max(0, int(page))

    def accept(product: dict[str, Any]) -> bool:
        if not languages:
            return True
        language = str(product.get("language") or "").strip().lower()
        return not language or language in languages

    def fetch(client: Any) -> list[ProductInfo]:
        products = client.search_products(
            category_id=category_key or None,
            page=safe_page,
            sort=sort,
        )
        return _collect(products, settings, day, limit=limit, accept=accept)

    return _load(
        settings,
        key=("browse", category_key, sort, safe_page, limit),
        cache=cache,
        client_factory=client_factory,
        fetch=fetch,
    )


def discover_titles(
    settings: Settings,
    q: str,
    *,
    limit: int = 24,
    today: date | None = None,
    client_factory: AudibleClientFactory | None = None,
    cache: CatalogCache | None = None,
) -> list[ProductInfo] | None:
    query = " ".join(str(q or "").split())
    if not query:
        return []
    day = today or datetime.now(UTC).date()

    def fetch(client: Any) -> list[ProductInfo]:
        products = client.search_products(keywords=query, sort=DISCOVER_SORT)
        return _collect(products, settings, day, limit=limit)

    return _load(
        settings,
        key=("discover", query.casefold(), limit),
        cache=cache,
        client_factory=client_factory,
        fetch=fetch,
    )


def author_titles(
    settings: Settings,
    name: str,
    *,
    limit: int | None = None,
    today: date | None = None,
    client_factory: AudibleClientFactory | None = None,
    cache: CatalogCache | None = None,
) -> list[ProductInfo] | None:
    """All catalogue titles of one author.

    Walks every result page: Audible returns prolific authors well beyond one
    page, and the page's language tabs must count the full list, not the newest
    24. Results are reduced to the author with this exact name (see
    :func:`author_identity_products`), so namesakes do not leak in.
    """
    wanted = " ".join(str(name or "").split())
    if not wanted:
        return []
    day = today or datetime.now(UTC).date()

    def fetch(client: Any) -> list[ProductInfo]:
        products = _fetch_person_products(client, max_pages=PERSON_MAX_PAGES, author=wanted)
        products = author_identity_products(products, name=wanted)
        return _collect(products, settings, day, limit=limit)

    return _load(
        settings,
        key=("author", wanted.casefold(), limit),
        cache=cache,
        client_factory=client_factory,
        fetch=fetch,
    )


def narrator_titles(
    settings: Settings,
    name: str,
    *,
    limit: int | None = None,
    today: date | None = None,
    client_factory: AudibleClientFactory | None = None,
    cache: CatalogCache | None = None,
) -> list[ProductInfo] | None:
    """All catalogue titles narrated by one narrator (every result page)."""
    wanted = " ".join(str(name or "").split())
    if not wanted:
        return []
    day = today or datetime.now(UTC).date()

    def fetch(client: Any) -> list[ProductInfo]:
        products = _fetch_person_products(client, max_pages=PERSON_MAX_PAGES, narrator=wanted)
        return _collect(products, settings, day, limit=limit)

    return _load(
        settings,
        key=("narrator", wanted.casefold(), limit),
        cache=cache,
        client_factory=client_factory,
        fetch=fetch,
    )


def series_titles(
    settings: Settings,
    asin: str,
    name: str,
    *,
    limit: int | None = None,
    today: date | None = None,
    client_factory: AudibleClientFactory | None = None,
    cache: CatalogCache | None = None,
) -> list[ProductInfo] | None:
    series_key = str(asin or "").strip().upper()
    query = " ".join(str(name or "").split())
    if not series_key or not query:
        return []
    day = today or datetime.now(UTC).date()

    def fetch(client: Any) -> list[ProductInfo]:
        results: list[ProductInfo] = []
        seen: set[str] = set()
        for page in range(SERIES_MAX_PAGES):
            products = client.search_products(keywords=query, page=page)
            for product in products:
                if not matches_series(product, series_asin=series_key, languages=frozenset()):
                    continue
                info = _parse(product, settings, day, series_asin=series_key)
                if info is None or info.asin in seen:
                    continue
                seen.add(info.asin)
                results.append(info)
                if limit is not None and len(results) >= limit:
                    return results
            if len(products) < PAGE_SIZE:
                break
        return results

    return _load(
        settings,
        key=("series", series_key, query.casefold(), limit),
        cache=cache,
        client_factory=client_factory,
        fetch=fetch,
    )


def product_by_asin(
    settings: Settings,
    asin: str,
    *,
    today: date | None = None,
    client_factory: AudibleClientFactory | None = None,
    cache: CatalogCache | None = None,
) -> ProductInfo | None:
    asin_key = str(asin or "").strip().upper()
    if not asin_key:
        return None
    day = today or datetime.now(UTC).date()

    def fetch(client: Any) -> ProductInfo | None:
        return _parse(client.product(asin_key), settings, day)

    result = _load(
        settings,
        key=("product", asin_key, day.isoformat()),
        cache=cache,
        client_factory=client_factory,
        fetch=fetch,
    )
    return result if isinstance(result, ProductInfo) else None
