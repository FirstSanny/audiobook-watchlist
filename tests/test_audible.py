from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from app.audible import (
    AudibleClient,
    AudibleError,
    author_identity_products,
    matches_author,
    matches_narrator,
    matches_series,
    parse_product,
    should_stop_paging,
)
from app.config import audible_domain

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_audible_domain_mapping() -> None:
    assert audible_domain("de") == "audible.de"
    assert audible_domain("US") == "audible.com"
    assert audible_domain("uk") == "audible.co.uk"
    assert audible_domain("xx") == "audible.xx"


def test_author_match_uses_asin_when_available() -> None:
    products = load_fixture("audible_author_page.json")["products"]
    german_christie = products[2]
    languages = frozenset({"german", "english"})
    assert matches_author(
        german_christie, name="Agatha Christie", asin="B000APENBC", languages=languages
    )
    assert not matches_author(
        german_christie, name="Agatha Christie", asin="B000OTHERX", languages=languages
    )
    assert not matches_author(
        german_christie, name="Agatha Christie", asin=None, languages=frozenset({"french"})
    )


def test_author_match_falls_back_to_name_only_when_entry_has_no_author_asins() -> None:
    products = load_fixture("audible_author_page.json")["products"]
    anthology = products[0]
    languages = frozenset({"english"})
    assert matches_author(anthology, name="agatha christie", asin="B000APENBC", languages=languages)
    assert matches_author(anthology, name="AGATHA  CHRISTIE", asin=None, languages=languages)
    assert not matches_author(
        anthology, name="Agatha Christie", asin=None, languages=frozenset({"french"})
    )
    other = products[1]
    assert not matches_author(other, name="Agatha Christie", asin="B000APENBC", languages=languages)


def test_author_identity_products_separates_namesakes_by_author_asin() -> None:
    own = [
        {"asin": "B0OWN00001", "authors": [{"name": "Richard Schwartz", "asin": "B0043BX5AY"}]},
        {"asin": "B0OWN00002", "authors": [{"name": "Richard Schwartz", "asin": "B0043BX5AY"}]},
        {"asin": "B0OWN00003", "authors": [{"name": "Richard Schwartz", "asin": "B0043BX5AY"}]},
    ]
    namesake = {
        "asin": "B0OTHER001",
        "authors": [{"name": "Richard Schwartz", "asin": "B001IGR1B6"}],
    }
    no_asin = {"asin": "B0OTHER002", "authors": [{"name": "Richard Schwartz"}]}
    similar = {"asin": "B0OTHER003", "authors": [{"name": "Richard C. Schwartz"}]}

    kept = author_identity_products([*own, namesake, no_asin, similar], name="Richard Schwartz")

    assert [product["asin"] for product in kept] == [product["asin"] for product in own]


def test_author_identity_products_keeps_asinless_entries_without_an_asin_clash() -> None:
    asin_entry = {
        "asin": "B0OWN00001",
        "authors": [{"name": "Agatha Christie", "asin": "B000APENBC"}],
    }
    no_asin = {"asin": "B0OWN00002", "authors": [{"name": "Agatha Christie"}]}
    similar = {"asin": "B0OTHER001", "authors": [{"name": "Agatha Christie Ltd"}]}

    kept = author_identity_products([asin_entry, no_asin, similar], name="agatha christie")

    assert [product["asin"] for product in kept] == ["B0OWN00001", "B0OWN00002"]


def test_author_identity_products_falls_back_when_no_name_matches_exactly() -> None:
    products = [
        {"asin": "B0ONE00001", "authors": [{"name": "A. Christie", "asin": "B000APENBC"}]},
        {"asin": "B0ONE00002", "authors": [{"name": "Agatha M. Christie"}]},
    ]
    assert author_identity_products(products, name="Agatha Christie") == products


def test_narrator_match_uses_name_and_language() -> None:
    product = {
        "asin": "B0NARR0001",
        "title": "Narrated Book",
        "language": "german",
        "narrators": [{"name": "David Nathan"}, {"name": "Mia Müller"}],
    }
    german = frozenset({"german"})
    assert matches_narrator(product, name="David Nathan", languages=german)
    assert matches_narrator(product, name="  david   nathan ", languages=german)
    assert matches_narrator(product, name="mia muller", languages=german)
    assert not matches_narrator(product, name="David Nathan", languages=frozenset({"english"}))
    assert not matches_narrator(product, name="Someone Else", languages=german)
    assert not matches_narrator(
        {"asin": "B0NARR0002", "language": "german", "narrators": []},
        name="David Nathan",
        languages=german,
    )


def test_series_match_requires_series_asin_and_language() -> None:
    products = load_fixture("audible_series_page.json")["products"]
    german = frozenset({"german"})
    assert matches_series(products[0], series_asin="b0f7587kqg", languages=german)
    assert not matches_series(products[0], series_asin="B0OTHER001", languages=german)
    assert not matches_series(
        products[0], series_asin="B0F7587KQG", languages=frozenset({"english"})
    )
    english_other = products[2]
    assert matches_series(english_other, series_asin="B0OTHER001", languages=frozenset({"english"}))
    assert not matches_series(english_other, series_asin="B0F7587KQG", languages=german)


def test_parse_product_extracts_fields_and_preorder() -> None:
    detail = load_fixture("audible_product.json")["product"]
    info = parse_product(detail, region="de", today=date(2026, 12, 25))
    assert info.asin == "B0TEST0001"
    assert info.title == "Primal Hunter 12: Ein LitRPG-Abenteuer (German Edition)"
    assert info.subtitle == "Teil 12"
    assert info.authors == ("Zogarth",)
    assert info.series_name == "Primal Hunter"
    assert info.series_asin == "B0F7587KQG"
    assert info.sequence == "12"
    assert info.language == "german"
    assert info.release_date == "2027-03-01"
    assert info.is_preorder is True
    assert info.cover_url == "https://m.media-amazon.com/images/I/cover.jpg"
    assert info.audible_url == "https://www.audible.de/pd/B0TEST0001"
    released = parse_product(detail, region="de", today=date(2027, 3, 1))
    assert released.is_preorder is False


def test_parse_product_honours_requested_series_and_rejects_unsafe_cover() -> None:
    detail = load_fixture("audible_product.json")["product"]
    detail["product_images"] = {"500": "http://insecure.example/cover.jpg"}
    info = parse_product(detail, region="us", series_asin="B000OTHERX", today=date(2026, 12, 25))
    assert info.series_name is None
    assert info.series_asin is None
    assert info.sequence is None
    assert info.cover_url is None
    assert info.audible_url == "https://www.audible.com/pd/B0TEST0001"


@pytest.mark.parametrize(
    "product",
    [
        {"asin": "bad", "title": "x"},
        {"asin": "B0TEST0001", "title": ""},
    ],
)
def test_parse_product_rejects_incomplete_products(product: dict) -> None:
    with pytest.raises(AudibleError):
        parse_product(product, region="de", today=date(2026, 12, 25))


def test_should_stop_paging() -> None:
    cutoff = date(2026, 12, 24)
    recent = [{"release_date": "2027-01-01"} for _ in range(49)]
    assert should_stop_paging(recent, cutoff_date=cutoff) is True
    full = [{"release_date": "2027-01-01"} for _ in range(49)] + [{"release_date": "2026-12-24"}]
    assert should_stop_paging(full, cutoff_date=cutoff) is False
    full_with_old = [{"release_date": "2027-01-01"} for _ in range(49)] + [
        {"release_date": "2026-12-23"}
    ]
    assert should_stop_paging(full_with_old, cutoff_date=cutoff) is True
    without_dates = [{} for _ in range(50)]
    assert should_stop_paging(without_dates, cutoff_date=cutoff) is False
    assert should_stop_paging(without_dates, cutoff_date=None) is False


def test_client_base_url_follows_region() -> None:
    with AudibleClient("us") as client:
        assert client.base_url == "https://api.audible.com"
    with AudibleClient("de") as client:
        assert client.base_url == "https://api.audible.de"


def test_client_retries_transient_errors_with_backoff() -> None:
    calls: list[httpx.Request] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(503, headers={"Retry-After": "2"})
        if len(calls) == 2:
            return httpx.Response(429)
        return httpx.Response(200, json={"products": [{"asin": "B0TEST0001"}]})

    client = AudibleClient(
        "de",
        transport=httpx.MockTransport(handler),
        sleep=sleeps.append,
        retry_backoff=1.0,
    )
    try:
        products = client.search_products(author="Zogarth", page=1)
    finally:
        client.close()
    assert products == [{"asin": "B0TEST0001"}]
    assert len(calls) == 3
    assert sleeps == [2.0, 2.0]
    params = calls[0].url.params
    assert params["author"] == "Zogarth"
    assert params["page"] == "1"
    assert params["products_sort_by"] == "-ReleaseDate"
    assert params["num_results"] == "50"


def test_client_supports_narrator_and_unfiltered_catalogue_queries() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path.endswith("/catalog/categories"):
            return httpx.Response(
                200,
                json={
                    "categories": [
                        {
                            "id": "16209910031",
                            "name": "Krimis & Thriller",
                            "children": [{"id": "16209919031", "name": "Krimis"}],
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"products": [{"asin": "B0TEST0001"}]})

    client = AudibleClient("de", transport=httpx.MockTransport(handler), sleep=lambda _: None)
    try:
        assert client.search_products(narrator="David Nathan") == [{"asin": "B0TEST0001"}]
        assert client.search_products(page=2) == [{"asin": "B0TEST0001"}]
        assert client.search_products(category_id="16209910031", sort="BestSellers") == [
            {"asin": "B0TEST0001"}
        ]
        categories = client.categories(num_levels=2)
    finally:
        client.close()
    narrator_params = calls[0].url.params
    assert narrator_params["narrator"] == "David Nathan"
    assert "author" not in narrator_params
    assert "keywords" not in narrator_params
    page_params = calls[1].url.params
    assert page_params["page"] == "2"
    assert "author" not in page_params
    assert "keywords" not in page_params
    assert "narrator" not in page_params
    category_params = calls[2].url.params
    assert category_params["category_id"] == "16209910031"
    assert category_params["products_sort_by"] == "BestSellers"
    assert calls[3].url.path == "/1.0/catalog/categories"
    assert calls[3].url.params["categories_num_levels"] == "2"
    assert categories[0]["id"] == "16209910031"
    assert categories[0]["children"][0]["name"] == "Krimis"


def test_client_stops_on_non_retryable_status_and_invalid_json() -> None:
    calls: list[httpx.Request] = []

    def not_found(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(404)

    client = AudibleClient("de", transport=httpx.MockTransport(not_found), sleep=lambda _: None)
    try:
        with pytest.raises(AudibleError, match="HTTP 404"):
            client.search_products(keywords="Primal Hunter")
    finally:
        client.close()
    assert len(calls) == 1

    def bad_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not json")

    client = AudibleClient("de", transport=httpx.MockTransport(bad_json), sleep=lambda _: None)
    try:
        with pytest.raises(AudibleError, match="invalid JSON"):
            client.product("B0TEST0001")
    finally:
        client.close()


def test_client_exhausts_retries_and_validates_asin() -> None:
    calls: list[httpx.Request] = []

    def unavailable(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(500)

    sleeps: list[float] = []
    client = AudibleClient(
        "de",
        transport=httpx.MockTransport(unavailable),
        sleep=sleeps.append,
        retry_backoff=0.5,
    )
    try:
        with pytest.raises(AudibleError, match=r"after 3 attempt\(s\)"):
            client.search_products(author="Zogarth")
        with pytest.raises(AudibleError, match="Invalid ASIN"):
            client.product("not-an-asin")
    finally:
        client.close()
    assert len(calls) == 3
    assert sleeps == [0.5, 1.0]


def test_parse_product_reads_rating_summary() -> None:
    product = {
        "asin": "B0TEST0001",
        "title": "Rated Book",
        "language": "german",
        "release_date": "2026-05-01",
        "authors": [{"name": "Zogarth"}],
        "rating": {
            "num_reviews": 11,
            "overall_distribution": {
                "average_rating": 4.911111111111111,
                "display_average_rating": "4.9",
                "num_ratings": 180,
            },
        },
    }
    info = parse_product(product, region="de", today=date(2026, 1, 1))
    assert info.rating_average == 4.9
    assert info.rating_count == 180
    assert info.rating_reviews == 11

    product["rating"] = {"overall_distribution": {"display_average_rating": "0"}}
    info = parse_product(product, region="de", today=date(2026, 1, 1))
    assert info.rating_average is None
    assert info.rating_count is None
    assert info.rating_reviews is None

    product["rating"] = "invalid"
    info = parse_product(product, region="de", today=date(2026, 1, 1))
    assert info.rating_average is None

    product.pop("rating")
    info = parse_product(product, region="de", today=date(2026, 1, 1))
    assert info.rating_average is None and info.rating_count is None
