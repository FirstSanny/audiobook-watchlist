from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.abs_client import AbsClient, AbsError, build_abs_index, find_abs_item

FIXTURES = Path(__file__).parent / "fixtures"


def load_items() -> list[dict]:
    return json.loads((FIXTURES / "abs_items.json").read_text(encoding="utf-8"))["results"]


def test_match_by_asin_is_case_insensitive() -> None:
    index = build_abs_index(load_items())
    hit = find_abs_item(
        index,
        asin="b0hsp98t1n",
        title="irrelevant",
        authors=["Nobody"],
    )
    assert hit == "item-1"


def test_match_falls_back_to_title_and_author_with_edition_suffixes() -> None:
    index = build_abs_index(load_items())
    hit = find_abs_item(
        index,
        asin="",
        title="Mord im Orient-Express (Unabridged)",
        authors=["Agatha Christie"],
    )
    assert hit == "item-2"


def test_match_falls_back_to_author_inside_abs_author_name() -> None:
    index = build_abs_index(load_items())
    hit = find_abs_item(
        index,
        asin="",
        title="Bücher der Nacht",
        authors=["Matt Dinniman"],
    )
    assert hit == "item-3"


def test_match_requires_same_author_and_title() -> None:
    index = build_abs_index(load_items())
    assert find_abs_item(index, asin="", title="Bücher der Nacht", authors=["Someone Else"]) is None
    assert (
        find_abs_item(index, asin="B0UNKNOWN1", title="Unknown Book", authors=["Agatha Christie"])
        is None
    )
    assert find_abs_item(index, asin="", title="", authors=["Agatha Christie"]) is None


def test_resolve_library_by_name_id_and_auto() -> None:
    libraries = {
        "libraries": [
            {"id": "lib-a", "name": "Audiobooks", "mediaType": "book"},
            {"id": "lib-b", "name": "Podcasts", "mediaType": "podcast"},
            {"id": "lib-c", "name": "Uploads", "mediaType": "book"},
        ]
    }
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["Authorization"] == "Bearer test-key"
        return httpx.Response(200, json=libraries)

    with AbsClient("http://abs.example", "test-key", transport=httpx.MockTransport(handler)) as c:
        assert c.resolve_library("audiobooks")["id"] == "lib-a"
        assert c.resolve_library("lib-c")["id"] == "lib-c"
        assert c.resolve_library("")["id"] == "lib-a"
        with pytest.raises(AbsError, match="library not found"):
            c.resolve_library("Missing")
    assert len(requests) == 4


def test_list_items_paginates_until_total() -> None:
    pages = {
        "0": {"total": 3, "results": [{"id": "1"}, {"id": "2"}]},
        "1": {"total": 3, "results": [{"id": "3"}]},
    }
    seen_pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/libraries/lib-a/items"
        assert request.url.params["limit"] == "2"
        assert request.url.params["minified"] == "1"
        page = request.url.params["page"]
        seen_pages.append(page)
        return httpx.Response(200, json=pages[page])

    with AbsClient("http://abs.example", "k", transport=httpx.MockTransport(handler)) as client:
        items = client.list_items("lib-a", page_size=2)
    assert [item["id"] for item in items] == ["1", "2", "3"]
    assert seen_pages == ["0", "1"]


def test_abs_http_error_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized"})

    with (
        AbsClient("http://abs.example", "bad", transport=httpx.MockTransport(handler)) as client,
        pytest.raises(AbsError, match="HTTP 401"),
    ):
        client.get_libraries()
