from __future__ import annotations

import html
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import httpx

from .config import audible_domain
from .textnorm import normalize_text

PAGE_SIZE = 50
RESPONSE_GROUPS = (
    "contributors,product_desc,product_attrs,product_extended_attrs,"
    "media,series,product_details,category_ladders,rating"
)
_ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")
_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_TAG_RE = re.compile(r"<[^>]+>")
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_DESCRIPTION_KEYS = (
    "publisher_summary",
    "description",
    "product_description",
    "merchandising_summary",
)
_DESCRIPTION_MAX_LENGTH = 4000


class AudibleError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProductInfo:
    asin: str
    title: str
    subtitle: str | None
    authors: tuple[str, ...]
    series_name: str | None
    series_asin: str | None
    sequence: str | None
    language: str | None
    release_date: str | None
    is_preorder: bool
    cover_url: str | None
    audible_url: str
    narrators: tuple[str, ...] = ()
    runtime_length_min: int | None = None
    publisher: str | None = None
    description: str | None = None
    rating_average: float | None = None
    rating_count: int | None = None
    rating_reviews: int | None = None


def parse_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    match = _DATE_RE.match(value.strip())
    return match.group(1) if match else None


def product_release_date(product: dict[str, Any]) -> str | None:
    for key in ("release_date", "issue_date", "publication_datetime"):
        parsed = parse_date(product.get(key))
        if parsed:
            return parsed
    return None


def product_language(product: dict[str, Any]) -> str:
    return str(product.get("language") or "").strip().lower()


def _author_entries(product: dict[str, Any]) -> list[dict[str, Any]]:
    authors = product.get("authors")
    if not isinstance(authors, list):
        return []
    return [author for author in authors if isinstance(author, dict)]


def _series_entries(product: dict[str, Any]) -> list[dict[str, Any]]:
    series = product.get("series")
    if not isinstance(series, list):
        return []
    return [entry for entry in series if isinstance(entry, dict)]


def _language_matches(product: dict[str, Any], languages: frozenset[str]) -> bool:
    return not languages or product_language(product) in languages


def matches_author(
    product: dict[str, Any],
    *,
    name: str,
    asin: str | None,
    languages: frozenset[str],
) -> bool:
    if not _language_matches(product, languages):
        return False
    authors = _author_entries(product)
    if not authors:
        return False
    wanted_name = normalize_text(name)
    if not asin:
        return any(
            normalize_text(str(author.get("name") or "")) == wanted_name for author in authors
        )
    wanted_asin = asin.strip().upper()
    if any(str(author.get("asin") or "").strip().upper() == wanted_asin for author in authors):
        return True
    # Some catalogue entries omit author ASINs entirely; then the exact name is the best we have.
    has_any_asin = any(str(author.get("asin") or "").strip() for author in authors)
    if has_any_asin:
        return False
    return any(normalize_text(str(author.get("name") or "")) == wanted_name for author in authors)


def _matching_author_entries(product: dict[str, Any], wanted_name: str) -> list[dict[str, Any]]:
    return [
        author
        for author in _author_entries(product)
        if normalize_text(str(author.get("name") or "")) == wanted_name
    ]


def author_identity_products(products: list[dict[str, Any]], *, name: str) -> list[dict[str, Any]]:
    """Keep the products that belong to the author with exactly this name.

    Audible's author filter matches names loosely: it returns titles by other
    people with a similar name and, for common names, works by namesakes. The
    contributor ASIN tells them apart. When the results carry more than one
    ASIN for the exact name, only the dominant ASIN (most titles) is kept and
    titles whose matching author entry has no ASIN are dropped because they
    cannot be attributed. Without an ASIN clash, exact-name matches win and
    entries without an ASIN stay. If nothing matches the name exactly, the
    unfiltered results stand.
    """
    wanted = normalize_text(name)
    if not wanted:
        return list(products)
    exact = [product for product in products if _matching_author_entries(product, wanted)]
    if not exact:
        return list(products)
    counts: dict[str, int] = {}
    for product in exact:
        for author in _matching_author_entries(product, wanted):
            asin = str(author.get("asin") or "").strip().upper()
            if asin:
                counts[asin] = counts.get(asin, 0) + 1
    if len(counts) < 2:
        return exact
    dominant = max(counts, key=lambda asin: counts[asin])
    return [
        product
        for product in exact
        if any(
            str(author.get("asin") or "").strip().upper() == dominant
            for author in _matching_author_entries(product, wanted)
        )
    ]


def matches_narrator(product: dict[str, Any], *, name: str, languages: frozenset[str]) -> bool:
    if not _language_matches(product, languages):
        return False
    wanted_name = normalize_text(name)
    if not wanted_name:
        return False
    return any(normalize_text(narrator) == wanted_name for narrator in _narrator_names(product))


def matches_series(product: dict[str, Any], *, series_asin: str, languages: frozenset[str]) -> bool:
    if not _language_matches(product, languages):
        return False
    wanted = series_asin.strip().upper()
    if not wanted:
        return False
    return any(
        str(entry.get("asin") or "").strip().upper() == wanted for entry in _series_entries(product)
    )


def should_stop_paging(
    products: list[dict[str, Any]], *, page_size: int = PAGE_SIZE, cutoff_date: date | None = None
) -> bool:
    if len(products) < page_size:
        return True
    if cutoff_date is None:
        return False
    dates = [
        date.fromisoformat(release)
        for release in (product_release_date(product) for product in products)
        if release
    ]
    return bool(dates) and min(dates) < cutoff_date


def _plain_text(value: Any, *, max_length: int = _DESCRIPTION_MAX_LENGTH) -> str | None:
    if not isinstance(value, str):
        return None
    text = html.unescape(_TAG_RE.sub(" ", value))
    text = " ".join(text.split())
    if not text:
        return None
    if len(text) > max_length:
        text = text[:max_length].rstrip()
    return text


def _narrator_names(product: dict[str, Any]) -> tuple[str, ...]:
    narrators = product.get("narrators")
    if not isinstance(narrators, list):
        return ()
    names: list[str] = []
    for entry in narrators:
        if isinstance(entry, dict):
            name = str(entry.get("name") or "").strip()
        elif isinstance(entry, str):
            name = entry.strip()
        else:
            name = ""
        if name:
            names.append(name)
    return tuple(names)


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


def _publisher_name(product: dict[str, Any]) -> str | None:
    for key in ("publisher_name", "publication_name"):
        value = product.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _description(product: dict[str, Any]) -> str | None:
    for key in _DESCRIPTION_KEYS:
        text = _plain_text(product.get(key))
        if text:
            return text
    return None


def _rating_average(overall: dict[str, Any]) -> float | None:
    for key in ("display_average_rating", "average_rating"):
        raw = overall.get(key)
        if isinstance(raw, bool):
            continue
        value: float | None = None
        if isinstance(raw, (int, float)):
            value = float(raw)
        elif isinstance(raw, str):
            try:
                value = float(raw.strip())
            except ValueError:
                continue
        if value is not None and 0 < value <= 5:
            return round(value, 2)
    return None


def _rating(product: dict[str, Any]) -> tuple[float | None, int | None, int | None]:
    rating = product.get("rating")
    if not isinstance(rating, dict):
        return None, None, None
    overall = rating.get("overall_distribution")
    if not isinstance(overall, dict):
        overall = {}
    average = _rating_average(overall)
    count = _positive_int(overall.get("num_ratings"))
    reviews = _positive_int(rating.get("num_reviews"))
    return average, count, reviews


def _cover_url(product: dict[str, Any]) -> str | None:
    images = product.get("product_images")
    if not isinstance(images, dict):
        return None
    ordered_keys = ["500", "1000", "2000", *images.keys()]
    seen: set[str] = set()
    for key in ordered_keys:
        if key in seen:
            continue
        seen.add(key)
        url = images.get(key)
        if isinstance(url, str) and url.startswith("https://"):
            return url
    return None


def parse_product(
    product: dict[str, Any],
    *,
    region: str,
    series_asin: str | None = None,
    today: date | None = None,
) -> ProductInfo:
    asin = str(product.get("asin") or "").strip().upper()
    if not _ASIN_RE.fullmatch(asin):
        raise AudibleError("Audible product has no valid ASIN")
    title = str(product.get("title") or "").strip()
    if not title:
        raise AudibleError(f"Audible product {asin} has no title")
    subtitle_raw = product.get("subtitle")
    subtitle = (
        str(subtitle_raw).strip()
        if isinstance(subtitle_raw, str) and subtitle_raw.strip()
        else None
    )
    authors = tuple(
        str(author.get("name") or "").strip()
        for author in _author_entries(product)
        if str(author.get("name") or "").strip()
    )
    entries = _series_entries(product)
    chosen: dict[str, Any] | None = None
    if series_asin:
        wanted = series_asin.strip().upper()
        chosen = next(
            (entry for entry in entries if str(entry.get("asin") or "").strip().upper() == wanted),
            None,
        )
    elif entries:
        chosen = entries[0]
    series_name = None
    series_asin_value = None
    sequence = None
    if chosen is not None:
        raw_name = str(chosen.get("title") or "").strip()
        series_name = raw_name or None
        raw_asin = str(chosen.get("asin") or "").strip().upper()
        series_asin_value = raw_asin or None
        raw_sequence = str(chosen.get("sequence") or "").strip()
        sequence = raw_sequence or None
    release_date = product_release_date(product)
    if today is None:
        today = datetime.now(UTC).date()
    is_preorder = bool(release_date and date.fromisoformat(release_date) > today)
    rating_average, rating_count, rating_reviews = _rating(product)
    return ProductInfo(
        asin=asin,
        title=title,
        subtitle=subtitle,
        authors=authors,
        series_name=series_name,
        series_asin=series_asin_value,
        sequence=sequence,
        language=product_language(product) or None,
        release_date=release_date,
        is_preorder=is_preorder,
        cover_url=_cover_url(product),
        audible_url=f"https://www.{audible_domain(region)}/pd/{asin}",
        narrators=_narrator_names(product),
        runtime_length_min=_positive_int(product.get("runtime_length_min")),
        publisher=_publisher_name(product),
        description=_description(product),
        rating_average=rating_average,
        rating_count=rating_count,
        rating_reviews=rating_reviews,
    )


class AudibleClient:
    def __init__(
        self,
        region: str,
        *,
        timeout: float = 15.0,
        retry_backoff: float = 1.0,
        max_attempts: int = 3,
        transport: httpx.BaseTransport | None = None,
        base_url: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.region = region.strip().lower()
        self._sleep = sleep
        self._retry_backoff = max(0.0, retry_backoff)
        self._max_attempts = max(1, max_attempts)
        domain = audible_domain(self.region)
        self.base_url = (base_url or f"https://api.{domain}").rstrip("/")
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            headers={"User-Agent": "audiobook-watchlist/0.1"},
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> AudibleClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _retry_delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                seconds = float(retry_after)
            except ValueError:
                seconds = 0.0
            if seconds > 0:
                return min(seconds, 30.0)
        return min(self._retry_backoff * (2**attempt), 30.0)

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        last_error = "unknown error"
        attempts = 0
        for attempt in range(self._max_attempts):
            attempts = attempt + 1
            last_try = attempts == self._max_attempts
            try:
                response = self._client.get(path, params=params)
            except httpx.HTTPError as exc:
                last_error = f"request failed: {exc}"
                if not last_try:
                    self._sleep(self._retry_delay(attempt, None))
                    continue
                break
            if response.status_code == 200:
                try:
                    data = response.json()
                except ValueError as exc:
                    raise AudibleError(f"Audible API returned invalid JSON for {path}") from exc
                if not isinstance(data, dict):
                    raise AudibleError(f"Audible API returned unexpected JSON for {path}")
                return data
            last_error = f"HTTP {response.status_code}"
            if response.status_code in _RETRYABLE_STATUS and not last_try:
                self._sleep(self._retry_delay(attempt, response.headers.get("Retry-After")))
                continue
            break
        raise AudibleError(
            f"Audible API request {path} failed: {last_error} (after {attempts} attempt(s))"
        )

    def search_products(
        self,
        *,
        author: str | None = None,
        narrator: str | None = None,
        keywords: str | None = None,
        category_id: str | None = None,
        page: int = 0,
        sort: str = "-ReleaseDate",
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "products_sort_by": sort,
            "num_results": PAGE_SIZE,
            "page": page,
            "response_groups": RESPONSE_GROUPS,
        }
        if author is not None:
            params["author"] = author
        elif narrator is not None:
            params["narrator"] = narrator
        elif keywords is not None:
            params["keywords"] = keywords
        elif category_id is not None:
            params["category_id"] = category_id
        # With no filter at all this is the general catalogue, sorted newest first.
        data = self._get("/1.0/catalog/products", params)
        products = data.get("products")
        if not isinstance(products, list):
            raise AudibleError("Audible API response has no product list")
        return [product for product in products if isinstance(product, dict)]

    def categories(self, *, num_levels: int = 2) -> list[dict[str, Any]]:
        data = self._get("/1.0/catalog/categories", {"categories_num_levels": num_levels})
        categories = data.get("categories")
        if not isinstance(categories, list):
            raise AudibleError("Audible API response has no category list")
        return [category for category in categories if isinstance(category, dict)]

    def product(self, asin: str) -> dict[str, Any]:
        asin = asin.strip().upper()
        if not _ASIN_RE.fullmatch(asin):
            raise AudibleError(f"Invalid ASIN: {asin}")
        data = self._get(
            f"/1.0/catalog/products/{asin}",
            {"response_groups": RESPONSE_GROUPS},
        )
        product = data.get("product")
        if not isinstance(product, dict):
            products = data.get("products")
            if isinstance(products, list) and products and isinstance(products[0], dict):
                product = products[0]
        if not isinstance(product, dict):
            raise AudibleError(f"Audible API returned no product for {asin}")
        return product
