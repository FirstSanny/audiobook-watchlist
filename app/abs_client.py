from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from .textnorm import normalize_text, normalize_title


class AbsError(RuntimeError):
    pass


@dataclass(frozen=True)
class AbsItemSummary:
    norm_title: str
    norm_authors: tuple[str, ...]
    item_id: str


@dataclass(frozen=True)
class AbsIndex:
    by_asin: dict[str, str]
    items: tuple[AbsItemSummary, ...]


def build_abs_index(items: Iterable[dict[str, Any]]) -> AbsIndex:
    by_asin: dict[str, str] = {}
    summaries: list[AbsItemSummary] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        if not isinstance(item_id, str) or not item_id:
            continue
        media = item.get("media")
        metadata = media.get("metadata") if isinstance(media, dict) else None
        if not isinstance(metadata, dict):
            continue
        asin = str(metadata.get("asin") or "").strip().upper()
        if asin:
            by_asin[asin] = item_id
        norm_title = normalize_title(str(metadata.get("title") or ""))
        if not norm_title:
            continue
        authors: set[str] = set()
        raw_authors = metadata.get("authors")
        if isinstance(raw_authors, list):
            for author in raw_authors:
                if isinstance(author, dict) and author.get("name"):
                    authors.add(normalize_text(str(author["name"])))
        author_name = metadata.get("authorName")
        if isinstance(author_name, str) and author_name.strip():
            authors.add(normalize_text(author_name))
            for part in author_name.split(","):
                authors.add(normalize_text(part))
        authors.discard("")
        if authors:
            summaries.append(AbsItemSummary(norm_title, tuple(sorted(authors)), item_id))
    return AbsIndex(by_asin=by_asin, items=tuple(summaries))


def find_abs_item(index: AbsIndex, *, asin: str, title: str, authors: Iterable[str]) -> str | None:
    if asin:
        hit = index.by_asin.get(asin.strip().upper())
        if hit:
            return hit
    norm_title = normalize_title(title)
    if not norm_title:
        return None
    candidates = [normalize_text(author) for author in authors]
    candidates = [candidate for candidate in candidates if candidate]
    if not candidates:
        return None
    for summary in index.items:
        if summary.norm_title != norm_title:
            continue
        for candidate in candidates:
            for stored in summary.norm_authors:
                if candidate == stored or candidate in stored:
                    return summary.item_id
    return None


class AbsClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> AbsClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            response = self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise AbsError(f"Audiobookshelf request failed: {exc}") from exc
        if response.status_code != 200:
            raise AbsError(f"Audiobookshelf returned HTTP {response.status_code} for {path}")
        try:
            data = response.json()
        except ValueError as exc:
            raise AbsError(f"Audiobookshelf returned invalid JSON for {path}") from exc
        if not isinstance(data, dict):
            raise AbsError(f"Audiobookshelf returned unexpected JSON for {path}")
        return data

    def get_libraries(self) -> list[dict[str, Any]]:
        data = self._get("/api/libraries")
        libraries = data.get("libraries")
        if not isinstance(libraries, list):
            raise AbsError("Audiobookshelf response has no libraries list")
        return [library for library in libraries if isinstance(library, dict)]

    def resolve_library(self, setting: str) -> dict[str, Any]:
        libraries = self.get_libraries()
        if not libraries:
            raise AbsError("Audiobookshelf has no libraries")
        wanted = setting.strip()
        if wanted:
            for library in libraries:
                if (
                    str(library.get("id") or "") == wanted
                    or str(library.get("name") or "").casefold() == wanted.casefold()
                ):
                    return library
            raise AbsError(f"Audiobookshelf library not found: {wanted}")
        books = [library for library in libraries if library.get("mediaType") == "book"]
        return (books or libraries)[0]

    def list_items(
        self, library_id: str, *, page_size: int = 100, max_pages: int = 100
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 0
        while page < max_pages:
            data = self._get(
                f"/api/libraries/{library_id}/items",
                {"limit": page_size, "page": page, "minified": 1},
            )
            results = data.get("results")
            if not isinstance(results, list):
                raise AbsError("Audiobookshelf item response has no results list")
            items.extend(item for item in results if isinstance(item, dict))
            total = data.get("total")
            if not results:
                break
            if isinstance(total, int) and len(items) >= total:
                break
            if not isinstance(total, int) and len(results) < page_size:
                break
            page += 1
        return items

    def list_users(self) -> list[dict[str, Any]]:
        data = self._get("/api/users")
        users = data.get("users")
        if not isinstance(users, list):
            raise AbsError("Audiobookshelf response has no users list")
        return [user for user in users if isinstance(user, dict)]

    def user_sessions(
        self, user_id: str, *, page: int = 0, items_per_page: int = 100
    ) -> dict[str, Any]:
        data = self._get(
            f"/api/users/{quote(user_id, safe='')}/listening-sessions",
            {"page": page, "itemsPerPage": items_per_page},
        )
        sessions = data.get("sessions")
        if not isinstance(sessions, list):
            raise AbsError("Audiobookshelf response has no sessions list")
        return data

    def cover(self, item_id: str) -> bytes | None:
        path = f"/api/items/{quote(item_id, safe='')}/cover"
        try:
            response = self._client.get(path)
        except httpx.HTTPError as exc:
            raise AbsError(f"Audiobookshelf request failed: {exc}") from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise AbsError(f"Audiobookshelf returned HTTP {response.status_code} for {path}")
        if not response.headers.get("content-type", "").lower().startswith("image/"):
            return None
        return response.content
