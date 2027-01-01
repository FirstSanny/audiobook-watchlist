from __future__ import annotations

from datetime import UTC, date
from typing import Any

from app import catalog, db
from app.abs_client import build_abs_index
from app.audible import PAGE_SIZE, AudibleError, parse_product
from app.config import Settings
from app.main import next_scan_datetime
from tests.conftest import client_for, set_session

T0 = "2026-12-25T00:00:00Z"
RELEASED = "2020-05-01"
FUTURE = "2099-01-01"


def catalog_product(
    asin: str,
    title: str,
    *,
    authors: tuple[str, ...] = ("Zogarth",),
    narrators: tuple[str, ...] = ("Felix Adler",),
    release: str = RELEASED,
    language: str = "german",
    series_asin: str | None = None,
    series_name: str | None = None,
    sequence: str | None = None,
    description: str | None = None,
    publisher: str | None = None,
) -> dict[str, Any]:
    product: dict[str, Any] = {
        "asin": asin,
        "title": title,
        "language": language,
        "release_date": release,
        "authors": [{"name": author} for author in authors],
        "narrators": [{"name": narrator} for narrator in narrators],
        "product_images": {"500": "https://m.media-amazon.com/images/I/cover.jpg"},
    }
    if series_asin:
        product["series"] = [
            {"asin": series_asin, "title": series_name or "Series", "sequence": sequence or "1"}
        ]
    if description:
        product["publisher_summary"] = description
    if publisher:
        product["publisher_name"] = publisher
    return product


class FakeCatalog:
    def __init__(
        self,
        *,
        pages: list[list[dict]] | None = None,
        author_results: dict[str, list[dict]] | None = None,
        narrator_results: dict[str, list[dict]] | None = None,
        keyword_results: dict[str, list[dict]] | None = None,
        details: dict[str, dict] | None = None,
        categories: list[dict] | None = None,
        category_results: dict[tuple[str, str, int], list[dict]] | None = None,
        ranking_results: dict[tuple[str, int], list[dict]] | None = None,
        fail: bool = False,
    ) -> None:
        self.pages = pages or []
        self.author_results = author_results or {}
        self.narrator_results = narrator_results or {}
        self.keyword_results = keyword_results or {}
        self.details = details or {}
        self.categories_tree = categories or []
        self.category_results = category_results or {}
        self.ranking_results = ranking_results or {}
        self.fail = fail
        self.calls: list[tuple[Any, ...]] = []

    def search_products(
        self,
        *,
        author=None,
        narrator=None,
        keywords=None,
        category_id=None,
        page: int = 0,
        sort=None,
    ) -> list[dict]:
        if category_id is not None:
            self.calls.append(("category", page, category_id, sort))
            if self.fail:
                raise AudibleError("catalogue down")
            return list(self.category_results.get((category_id, sort or "", page), []))
        if sort in ("BestSellers", "AvgRating"):
            self.calls.append(("ranking", page, sort))
            if self.fail:
                raise AudibleError("catalogue down")
            return list(self.ranking_results.get((sort, page), []))
        self.calls.append(("search", page, author, narrator, keywords))
        if self.fail:
            raise AudibleError("catalogue down")
        if author is not None:
            return self._page_of(self.author_results.get(author, []), page)
        if narrator is not None:
            return self._page_of(self.narrator_results.get(narrator, []), page)
        if keywords is not None:
            return list(self.keyword_results.get(keywords, []))
        return list(self.pages[page]) if page < len(self.pages) else []

    @staticmethod
    def _page_of(results: list, page: int) -> list[dict]:
        """A list of products answers every page; a list of lists is paginated."""
        if results and isinstance(results[0], list):
            return list(results[page]) if page < len(results) else []
        return list(results)

    def categories(self, *, num_levels: int = 2) -> list[dict]:
        self.calls.append(("categories", num_levels))
        if self.fail:
            raise AudibleError("catalogue down")
        return list(self.categories_tree)

    def product(self, asin: str) -> dict:
        self.calls.append(("product", asin))
        if self.fail:
            raise AudibleError("catalogue down")
        if asin not in self.details:
            raise AudibleError(f"catalogue has no product {asin}")
        return self.details[asin]

    def close(self) -> None:
        pass


def make_watch(
    settings: Settings,
    *,
    kind: str = "series",
    name: str = "Primal Hunter",
    asin: str | None = "B0F7587KQG",
    region: str = "de",
    languages: str = "german",
    owner: str = "alice",
) -> int:
    conn = db.connect(settings.database_path)
    try:
        return db.create_watch(
            conn,
            kind=kind,
            name=name,
            asin=asin,
            region=region,
            languages=languages,
            now=T0,
            owner=owner,
        )
    finally:
        conn.close()


def make_title(
    settings: Settings,
    asin: str,
    *,
    watch_id: int,
    state: str = "new",
    title: str = "Primal Hunter 12",
    subtitle: str | None = None,
    authors: tuple[str, ...] = ("Zogarth",),
    narrators: tuple[str, ...] = (),
    runtime_length_min: int | None = None,
    publisher: str | None = None,
    description: str | None = None,
    release: str = "2027-03-01",
    owner: str = "alice",
    abs_item_id: str | None = None,
    series_name: str = "Primal Hunter",
    series_asin: str = "B0F7587KQG",
    sequence: str = "12",
    watch_owner: str = "alice",
    language: str = "german",
    rating_average: float | None = None,
    rating_count: int | None = None,
    rating_reviews: int | None = None,
) -> None:
    product: dict[str, Any] = {
        "asin": asin,
        "title": title,
        "language": language,
        "release_date": release,
        "authors": [{"name": author} for author in authors],
        "series": [{"asin": series_asin, "title": series_name, "sequence": sequence}],
    }
    if rating_average is not None:
        product["rating"] = {
            "num_reviews": rating_reviews or 0,
            "overall_distribution": {
                "display_average_rating": f"{rating_average:.1f}",
                "num_ratings": rating_count or 0,
            },
        }
    if subtitle is not None:
        product["subtitle"] = subtitle
    if narrators:
        product["narrators"] = [{"name": narrator} for narrator in narrators]
    if runtime_length_min is not None:
        product["runtime_length_min"] = runtime_length_min
    if publisher is not None:
        product["publisher_name"] = publisher
    if description is not None:
        product["publisher_summary"] = description
    info = parse_product(product, region="de", today=date(2026, 12, 25))
    conn = db.connect(settings.database_path)
    try:
        db.insert_title(
            conn,
            info,
            watch_id=watch_id,
            owner=watch_owner,
            state="present" if state == "present" else "new",
            abs_item_id=abs_item_id if state == "present" else None,
            notified_at=T0 if state == "present" else None,
            now=T0,
        )
        if state == "reserved":
            assert db.reserve_title(conn, asin, owner, T0).status == "reserved"
        elif state == "bought":
            assert db.reserve_title(conn, asin, owner, T0).status == "reserved"
            assert db.mark_bought(conn, asin, owner, T0) is True
        elif state == "ignored":
            assert db.ignore_title(conn, asin, owner, T0) is True
        elif state not in ("new", "present"):
            raise AssertionError(state)
    finally:
        conn.close()


def get_title(settings: Settings, asin: str):
    conn = db.connect(settings.database_path)
    try:
        return db.get_title(conn, asin)
    finally:
        conn.close()


def test_new_page_shows_grid_and_empty_state(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        empty = client.get("/")
        assert empty.status_code == 200
        assert "No new titles right now" in empty.text
        assert 'href="/watched"' in empty.text
        assert 'href="/lists"' in empty.text
        assert 'action="/discover"' in empty.text
        assert 'action="/search"' not in empty.text

        watch_id = make_watch(settings)
        make_title(settings, "B0TEST0001", watch_id=watch_id, title="New Book")
        make_title(
            settings, "B0TEST0002", watch_id=watch_id, state="reserved", title="Reserved Book"
        )
        page = client.get("/?state=reserved")
        assert page.status_code == 200
        assert "New Book" in page.text
        assert "Reserved Book" not in page.text
        assert 'href="/titles/B0TEST0001"' in page.text
        assert "Zogarth" in page.text
        assert "Preorder · 1 Mar 2027" in page.text
        assert "Preorder" in page.text
        assert "badge-preorder" in page.text
        assert "cover-tag-right" in page.text
        assert "badge-new" not in page.text


def test_title_detail_shows_product_facts_and_actions(settings: Settings) -> None:
    active = settings.model_copy(update={"abs_base_url": "https://abs.example.com"})
    with client_for(active, user="alice", csrf="tok") as client:
        watch_id = make_watch(active)
        make_title(
            active,
            "B0TEST0001",
            watch_id=watch_id,
            title="Primal Hunter 12",
            subtitle="Teil 12",
            authors=("Zogarth",),
            narrators=("Felix Adler", "Mia Müller"),
            runtime_length_min=452,
            publisher="Audible Studios",
            description="Line one.\nLine two.",
        )
        make_title(
            active,
            "B0TEST0002",
            watch_id=watch_id,
            state="present",
            title="Present Book",
            abs_item_id="abs-42",
        )
        page = client.get("/titles/B0TEST0001")
        assert page.status_code == 200
        assert "Primal Hunter 12" in page.text
        assert "Teil 12" in page.text
        assert 'href="/series/B0F7587KQG?name=Primal%20Hunter"' in page.text
        assert "#12" in page.text
        assert 'href="/authors/Zogarth"' in page.text
        assert "Narrated by" in page.text
        assert 'href="/narrators/Felix%20Adler"' in page.text
        assert 'href="/narrators/Mia%20M%C3%BCller"' in page.text
        assert "1 Mar 2027" in page.text
        assert "Preorder" in page.text
        assert "7 hrs 32 mins" in page.text
        assert "german" in page.text
        assert "Audible Studios" in page.text
        assert "Line one. Line two." in page.text
        assert "View on Audible" in page.text
        assert "https://www.audible.de/pd/B0TEST0001" in page.text
        assert 'data-app-url="audible://www.audible.de/pd/B0TEST0001"' in page.text
        assert 'data-app-package="com.audible.application"' in page.text
        assert 'data-app-intent-scheme="https"' in page.text
        assert "/static/applinks.js" in page.text
        assert "Open in Audiobookshelf" not in page.text
        assert "Reserve (I'll buy it)" in page.text
        assert "Ignore" in page.text
        assert "Release reservation" not in page.text
        assert "Mark as bought" not in page.text
        assert 'action="/titles/B0TEST0001/reserve"' in page.text
        assert 'name="next" value="/titles/B0TEST0001"' in page.text
        assert 'name="csrf" value="tok"' in page.text

        present = client.get("/titles/B0TEST0002")
        assert "Open in Audiobookshelf" in present.text
        assert "https://abs.example.com/item/abs-42" in present.text
        assert 'data-app-url="audiobookshelf://item/abs-42"' in present.text
        assert 'data-app-package="com.audiobookshelf.app"' in present.text
        assert "Available in Audiobookshelf" in present.text
        assert "In Audiobookshelf" in present.text
        assert 'action="/titles/B0TEST0002/reserve"' not in present.text

        missing = client.get("/titles/B0MISSING1")
        assert missing.status_code == 404


def test_abs_public_url_is_used_for_browser_links(settings: Settings) -> None:
    active = settings.model_copy(
        update={
            "abs_base_url": "http://audiobookshelf:80",
            "abs_public_url": "https://books.example.com/",
        }
    )
    with client_for(active, user="alice", csrf="tok") as client:
        watch_id = make_watch(active)
        make_title(
            active,
            "B0TEST0001",
            watch_id=watch_id,
            state="present",
            title="Present Book",
            abs_item_id="abs-42",
        )
        page = client.get("/titles/B0TEST0001")
        assert "https://books.example.com/item/abs-42" in page.text
        assert "http://audiobookshelf:80/item/abs-42" not in page.text
        cards = client.get("/lists")
        assert "In Audiobookshelf" in cards.text
        assert "badge-present" in cards.text
        assert "cover-tag-left" in cards.text


def test_catalogue_abs_matches_are_marked_and_preorders_show_badge(settings: Settings) -> None:
    active = settings.model_copy(
        update={
            "abs_base_url": "https://abs.example.com",
            "abs_public_url": "https://books.example.com",
        }
    )
    remote = catalog_product("B0CAT00001", "Catalogue In Library", authors=("Zogarth",))
    preorder = catalog_product(
        "B0CAT00002", "Catalogue Preorder", authors=("Zogarth",), release="2099-01-01"
    )
    fake = FakeCatalog(
        author_results={"Zogarth": [remote, preorder]},
        details={"B0CAT00001": remote},
    )
    with client_for(
        active, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        conn = db.connect(active.database_path)
        try:
            db.replace_abs_index(
                conn,
                build_abs_index(
                    [
                        {
                            "id": "abs-cat-1",
                            "media": {
                                "metadata": {
                                    "asin": "B0CAT00001",
                                    "title": "Catalogue In Library",
                                    "authorName": "Zogarth",
                                }
                            },
                        }
                    ]
                ),
                T0,
            )
        finally:
            conn.close()

        page = client.get("/authors/Zogarth")
        assert page.status_code == 200
        assert "Catalogue In Library" in page.text
        assert "Catalogue Preorder" in page.text
        assert "badge-present" in page.text
        assert "badge-preorder" in page.text
        assert "In Audiobookshelf" in page.text

        detail = client.get("/titles/B0CAT00001")
        assert detail.status_code == 200
        assert "In Audiobookshelf" in detail.text
        assert "Open in Audiobookshelf" in detail.text
        assert "https://books.example.com/item/abs-cat-1" in detail.text
        assert 'data-app-url="audiobookshelf://item/abs-cat-1"' in detail.text
        assert 'data-app-url="audible://www.audible.de/pd/B0CAT00001"' in detail.text


def test_title_detail_actions_depend_on_reserver(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        watch_id = make_watch(settings)
        make_title(settings, "B0TEST0001", watch_id=watch_id, owner="alice")
        make_title(settings, "B0TEST0002", watch_id=watch_id, state="reserved", owner="alice")
        reserved = client.get("/titles/B0TEST0002")
        assert "reserved by" in reserved.text and "alice" in reserved.text
        assert "Release reservation" in reserved.text
        assert "Mark as bought" in reserved.text
        assert "Reserve (I'll buy it)" not in reserved.text
        assert 'action="/titles/B0TEST0002/release"' in reserved.text
        assert 'action="/titles/B0TEST0002/bought"' in reserved.text

        set_session(client, settings, user="bob", csrf="tok2")
        other = client.get("/titles/B0TEST0002")
        assert "reserved by" in other.text and "alice" in other.text
        assert "Release reservation" not in other.text
        assert "Mark as bought" not in other.text

        client.post(
            "/titles/B0TEST0002/bought",
            data={"csrf": "tok2", "next": "/titles/B0TEST0002"},
            follow_redirects=False,
        )
        assert get_title(settings, "B0TEST0002")["state"] == "reserved"

        set_session(client, settings, user="alice", csrf="tok")
        response = client.post(
            "/titles/B0TEST0002/reserve",
            data={"csrf": "tok", "next": "/titles/B0TEST0001"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/titles/B0TEST0001"


def test_lists_page_has_shelves_and_empty_lines(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        watch_id = make_watch(settings)
        make_title(settings, "B0TEST0001", watch_id=watch_id, title="New Book")
        empty = client.get("/lists")
        assert "Reserved" in empty.text
        assert "Bought" in empty.text
        assert "Available in Audiobookshelf" in empty.text
        assert "Ignored" in empty.text
        assert empty.text.count("No titles here.") == 4
        assert "New Book" not in empty.text

        make_title(settings, "B0TEST0002", watch_id=watch_id, state="reserved", title="Res Book")
        make_title(settings, "B0TEST0003", watch_id=watch_id, state="bought", title="Bought Book")
        make_title(
            settings,
            "B0TEST0004",
            watch_id=watch_id,
            state="present",
            title="Present Book",
            abs_item_id="abs-1",
        )
        make_title(settings, "B0TEST0005", watch_id=watch_id, state="ignored", title="Ignored Book")
        page = client.get("/lists")
        assert page.text.count("No titles here.") == 0
        for title in ("Res Book", "Bought Book", "Present Book", "Ignored Book"):
            assert title in page.text
        assert "Res Book" in page.text
        assert "New Book" not in page.text
        assert "badge-reserved" in page.text
        assert "badge-bought" in page.text
        assert "badge-present" in page.text
        assert "badge-ignored" in page.text
        assert page.text.count('<span class="count">1</span>') == 4


def test_watched_page_cards_and_add_form(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        empty = client.get("/watched")
        assert "No watches yet" in empty.text
        assert "Add a watch" in empty.text
        assert "<details" in empty.text

        author_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
        series_id = make_watch(settings, kind="series", name="Primal Hunter")
        conn = db.connect(settings.database_path)
        try:
            db.set_watch_active(conn, series_id, False)
            db.record_watch_failure(conn, author_id, "boom")
        finally:
            conn.close()

        page = client.get("/watched")
        assert "Zogarth" in page.text
        assert 'href="/authors/Zogarth"' in page.text
        assert 'href="/series/B0F7587KQG?name=Primal%20Hunter"' in page.text
        assert "Primal Hunter" in page.text
        assert "Author" in page.text and "Series" in page.text
        assert "B0F7587KQG" in page.text
        assert "Paused" in page.text and "Active" in page.text
        assert "Last error: boom" in page.text
        assert "Pause" in page.text and "Resume" in page.text
        assert f'action="/watches/{author_id}/toggle"' in page.text
        assert f'action="/watches/{author_id}/delete"' in page.text
        assert 'name="next" value="/watched"' in page.text
        assert 'value="english,german"' in page.text
        assert 'action="/watches"' in page.text


def test_author_page_matches_case_insensitively_and_watch_form(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        watch_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
        make_title(settings, "B0TEST0001", watch_id=watch_id, title="Book One")
        make_title(
            settings,
            "B0TEST0002",
            watch_id=watch_id,
            title="Book Two",
            authors=("zogarth",),
            sequence="2",
        )
        make_title(
            settings,
            "B0TEST0003",
            watch_id=watch_id,
            title="Other Book",
            authors=("Someone Else",),
        )
        page = client.get("/authors/ZOGARTH")
        assert page.status_code == 200
        assert "Book One" in page.text and "Book Two" in page.text
        assert "Other Book" not in page.text
        assert "Following" in page.text
        assert "Pause" in page.text
        assert ">Follow</button>" not in page.text
        assert "Unfollow" in page.text
        title_block = page.text[
            page.text.index('<div class="page-title">') : page.text.index(
                '<div class="follow-control">'
            )
        ]
        assert "ZOGARTH" in title_block and "badge-following" in title_block
        follow_block = page.text[
            page.text.index('<div class="follow-control">') : page.text.index(
                "</div>", page.text.index('<div class="follow-control">')
            )
        ]
        assert "badge-following" not in follow_block

        other_id = make_watch(settings, kind="author", name="Other Watcher", asin=None)
        make_title(
            settings,
            "B0TEST0004",
            watch_id=other_id,
            title="Nobody Book",
            authors=("Nobody",),
        )
        form_page = client.get("/authors/Nobody")
        assert ">Follow</button>" in form_page.text
        assert 'action="/watches"' in form_page.text
        assert 'name="kind" value="author"' in form_page.text
        assert 'name="name" value="Nobody"' in form_page.text
        assert 'name="next" value="/authors/Nobody"' in form_page.text
        assert 'name="region" value="de"' in form_page.text
        assert 'name="languages" value="english,german"' in form_page.text
        assert 'aria-pressed="false"' in form_page.text

        created = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "author",
                "name": "Nobody",
                "asin": "",
                "region": "de",
                "languages": "german",
                "next": "/authors/Nobody",
            },
            follow_redirects=True,
        )
        assert "Watch added." in created.text
        assert "Following" in created.text

        unknown = client.get("/authors/Unknown%20Person")
        assert "No titles by this author yet." in unknown.text
        assert ">Follow</button>" in unknown.text


def test_series_page_orders_numerically_and_watch_form(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        watch_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
        make_title(
            settings,
            "B0TEST0001",
            watch_id=watch_id,
            title="Primal Hunter 10",
            sequence="10",
            release="2027-03-01",
        )
        make_title(
            settings,
            "B0TEST0002",
            watch_id=watch_id,
            title="Primal Hunter 2",
            sequence="2",
            release="2027-03-01",
        )
        make_title(
            settings,
            "B0TEST0003",
            watch_id=watch_id,
            title="Primal Hunter Extras",
            sequence="Extras",
            release="2027-03-01",
        )
        make_title(
            settings,
            "B0TEST0004",
            watch_id=watch_id,
            title="Other Series",
            series_name="Other",
            series_asin="B0OTHER001",
            sequence="1",
        )
        page = client.get("/series/b0f7587kqg")
        assert page.status_code == 200
        assert "Primal Hunter" in page.text
        assert "Primal Hunter 2" in page.text
        assert "Primal Hunter 10" in page.text
        assert "Primal Hunter Extras" in page.text
        assert "Other Series" not in page.text
        assert page.text.index("Primal Hunter 2") < page.text.index("Primal Hunter 10")
        assert page.text.index("Primal Hunter 10") < page.text.index("Primal Hunter Extras")
        assert ">Follow</button>" in page.text
        assert 'name="kind" value="series"' in page.text
        assert 'name="asin" value="B0F7587KQG"' in page.text
        assert 'name="name" value="Primal Hunter"' in page.text
        assert 'name="next" value="/series/b0f7587kqg"' in page.text

        make_watch(settings, kind="series", name="Primal Hunter", asin="B0F7587KQG")
        watching = client.get("/series/B0F7587KQG")
        assert "Following" in watching.text
        assert "Unfollow" in watching.text
        assert ">Follow</button>" not in watching.text

        empty = client.get("/series/B0MISSING9")
        assert "No titles in this series yet." in empty.text


def test_search_filters_and_sorts(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        watch_id = make_watch(settings, kind="author", name="Mix", asin=None)
        make_title(
            settings,
            "B0TEST0001",
            watch_id=watch_id,
            title="Alpha Book",
            authors=("Zed Author",),
            publisher="Zeta Press",
            release="2026-01-01",
            series_name="Alpha",
        )
        make_title(
            settings,
            "B0TEST0002",
            watch_id=watch_id,
            title="Zeta Book",
            authors=("Amy Author",),
            publisher="ACME Press",
            release="2028-06-15",
            series_name="Zeta",
        )
        make_title(
            settings,
            "B0TEST0003",
            watch_id=watch_id,
            title="Middle Book",
            authors=("Amy Author",),
            publisher="Mid Press",
            release="2027-01-01",
            series_name="Middle",
        )

        empty = client.get("/search")
        assert "Search titles by name" in empty.text
        assert "Alpha Book" not in empty.text

        by_title = client.get("/search", params={"q": "ALPHA"})
        assert "Alpha Book" in by_title.text
        assert "Zeta Book" not in by_title.text

        by_author = client.get("/search", params={"q": "amy author"})
        assert "Zeta Book" in by_author.text
        assert "Middle Book" in by_author.text
        assert "Alpha Book" not in by_author.text

        by_publisher = client.get("/search", params={"q": "acme"})
        assert "Zeta Book" in by_publisher.text
        assert "Alpha Book" not in by_publisher.text

        by_asin = client.get("/search", params={"q": "B0TEST0001"})
        assert "Alpha Book" in by_asin.text
        assert "Zeta Book" not in by_asin.text

        by_series = client.get("/search", params={"q": "middle"})
        assert "Middle Book" in by_series.text

        newest = client.get("/search", params={"q": "book", "sort": "newest"})
        assert newest.text.index("Zeta Book") < newest.text.index("Middle Book")
        assert newest.text.index("Middle Book") < newest.text.index("Alpha Book")
        assert '<option value="newest" selected>' in newest.text

        oldest = client.get("/search", params={"q": "book", "sort": "oldest"})
        assert oldest.text.index("Alpha Book") < oldest.text.index("Middle Book")
        assert oldest.text.index("Middle Book") < oldest.text.index("Zeta Book")
        assert '<option value="oldest" selected>' in oldest.text

        by_sort_title = client.get("/search", params={"q": "book", "sort": "title"})
        assert by_sort_title.text.index("Alpha Book") < by_sort_title.text.index("Middle Book")
        assert by_sort_title.text.index("Middle Book") < by_sort_title.text.index("Zeta Book")

        by_sort_author = client.get("/search", params={"q": "book", "sort": "author"})
        assert by_sort_author.text.index("Middle Book") < by_sort_author.text.index("Zeta Book")
        assert by_sort_author.text.index("Zeta Book") < by_sort_author.text.index("Alpha Book")

        no_match = client.get("/search", params={"q": "does-not-exist"})
        assert "No titles matched your search." in no_match.text
        assert 'href="/titles/' not in no_match.text


def test_escaping_of_user_and_catalogue_content(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        watch_id = make_watch(
            settings, kind="author", name="<img src=x onerror=alert(1)>", asin=None
        )
        make_title(
            settings,
            "B0TEST0001",
            watch_id=watch_id,
            title="<script>alert(1)</script>",
            authors=("<b>mallory</b>",),
            publisher="<i>bad publisher</i>",
            state="new",
        )
        make_title(
            settings,
            "B0TEST0002",
            watch_id=watch_id,
            title="Escaped Owner",
            state="reserved",
            owner="<b>mallory</b>",
        )
        page = client.get("/")
        assert "<script>alert(1)</script>" not in page.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text
        assert "<b>mallory</b>" not in page.text
        assert "&lt;b&gt;mallory&lt;/b&gt;" in page.text

        detail = client.get("/titles/B0TEST0001")
        assert "<i>bad publisher</i>" not in detail.text
        assert "&lt;i&gt;bad publisher&lt;/i&gt;" in detail.text

        watched = client.get("/watched")
        assert "<img src=x onerror=alert(1)>" not in watched.text
        assert "&lt;img src=x onerror=alert(1)&gt;" in watched.text

        lists = client.get("/lists")
        assert "Escaped Owner" in lists.text
        owner_detail = client.get("/titles/B0TEST0002")
        assert "reserved by" in owner_detail.text
        assert "&lt;b&gt;mallory&lt;/b&gt;" in owner_detail.text
        assert "<b>mallory</b>" not in owner_detail.text


def test_next_redirect_only_accepts_local_paths(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        watch_id = make_watch(settings)
        make_title(settings, "B0TEST0001", watch_id=watch_id)

        local = client.post(
            "/titles/B0TEST0001/reserve",
            data={"csrf": "tok", "next": "/titles/B0TEST0001"},
            follow_redirects=False,
        )
        assert local.status_code == 303
        assert local.headers["location"] == "/titles/B0TEST0001"

        back = client.post(
            "/titles/B0TEST0001/release",
            data={"csrf": "tok", "next": "//evil.example/path"},
            follow_redirects=False,
        )
        assert back.status_code == 303
        assert back.headers["location"] == "/"
        assert get_title(settings, "B0TEST0001")["state"] == "new"

        external = client.post(
            "/titles/B0TEST0001/reserve",
            data={"csrf": "tok", "next": "https://evil.example/"},
            follow_redirects=False,
        )
        assert external.status_code == 303
        assert external.headers["location"] == "/"

        watch_redirect = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "series",
                "name": "Primal Hunter",
                "asin": "B0F7587KQG",
                "region": "de",
                "languages": "german",
                "next": "//evil.example",
            },
            follow_redirects=False,
        )
        assert watch_redirect.status_code == 303
        assert watch_redirect.headers["location"] == "/watched"


def test_create_watch_validation_and_success(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        no_csrf = client.post("/watches", data={"kind": "author", "name": "X"})
        assert no_csrf.status_code == 400

        missing_asin = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "series",
                "name": "Primal Hunter",
                "asin": "",
                "region": "de",
                "languages": "german",
            },
            follow_redirects=True,
        )
        assert "A series watch needs the series ASIN." in missing_asin.text

        bad_asin = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "author",
                "name": "Zogarth",
                "asin": "bad",
                "region": "de",
                "languages": "german",
            },
            follow_redirects=True,
        )
        assert "ASIN must be 10 letters or digits." in bad_asin.text

        bad_region = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "author",
                "name": "Zogarth",
                "asin": "",
                "region": "d",
                "languages": "german",
            },
            follow_redirects=True,
        )
        assert "Region must be a short code" in bad_region.text

        bad_languages = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "author",
                "name": "Zogarth",
                "asin": "",
                "region": "de",
                "languages": "<script>",
            },
            follow_redirects=True,
        )
        assert "Languages must be comma-separated" in bad_languages.text

        conn = db.connect(settings.database_path)
        try:
            assert db.list_watches(conn) == []
        finally:
            conn.close()

        created = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "series",
                "name": "Primal Hunter",
                "asin": "b0f7587kqg",
                "region": "de",
                "languages": "german, english, german",
            },
            follow_redirects=True,
        )
        assert "Watch added." in created.text
        conn = db.connect(settings.database_path)
        try:
            watches = db.list_watches(conn)
        finally:
            conn.close()
        assert len(watches) == 1
        assert watches[0]["kind"] == "series"
        assert watches[0]["asin"] == "B0F7587KQG"
        assert watches[0]["languages"] == "english,german"
        assert watches[0]["region"] == "de"
        assert watches[0]["active"] == 1


def test_toggle_delete_and_cascade(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        watch_id = make_watch(settings)
        paused = client.post(
            f"/watches/{watch_id}/toggle", data={"csrf": "tok"}, follow_redirects=True
        )
        assert "Watch paused." in paused.text
        conn = db.connect(settings.database_path)
        assert db.get_watch(conn, watch_id)["active"] == 0
        conn.close()
        resumed = client.post(
            f"/watches/{watch_id}/toggle", data={"csrf": "tok"}, follow_redirects=True
        )
        assert "Watch resumed." in resumed.text
        conn = db.connect(settings.database_path)
        assert db.get_watch(conn, watch_id)["active"] == 1
        conn.close()

        make_title(settings, "B0TEST0001", watch_id=watch_id)
        deleted = client.post(
            f"/watches/{watch_id}/delete", data={"csrf": "tok"}, follow_redirects=True
        )
        assert "Watch deleted, including its titles." in deleted.text
        conn = db.connect(settings.database_path)
        assert db.get_watch(conn, watch_id) is None
        assert db.list_titles(conn) == []
        conn.close()

        unknown = client.post("/watches/999/delete", data={"csrf": "tok"}, follow_redirects=True)
        assert "Watch not found." in unknown.text


def test_reserve_requires_csrf_and_reports_conflicts(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        watch_id = make_watch(settings)
        make_title(settings, "B0TEST0001", watch_id=watch_id)
        missing = client.post("/titles/B0MISSING1/reserve", data={"csrf": "tok"})
        assert missing.status_code == 404
        no_csrf = client.post("/titles/B0TEST0001/reserve", data={})
        assert no_csrf.status_code == 400
        assert get_title(settings, "B0TEST0001")["state"] == "new"
        wrong_csrf = client.post("/titles/B0TEST0001/reserve", data={"csrf": "nope"})
        assert wrong_csrf.status_code == 400
        assert get_title(settings, "B0TEST0001")["state"] == "new"

        reserved = client.post(
            "/titles/B0TEST0001/reserve", data={"csrf": "tok"}, follow_redirects=False
        )
        assert reserved.status_code == 303
        assert get_title(settings, "B0TEST0001")["reserved_by"] == "alice"

        set_session(client, settings, user="bob", csrf="tok2")
        conflict = client.post(
            "/titles/B0TEST0001/reserve", data={"csrf": "tok2"}, follow_redirects=True
        )
        assert "Already reserved by alice." in conflict.text
        assert get_title(settings, "B0TEST0001")["reserved_by"] == "alice"


def test_only_reserver_can_release_or_mark_bought(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        watch_id = make_watch(settings)
        make_title(settings, "B0TEST0001", watch_id=watch_id, state="reserved", owner="alice")
        set_session(client, settings, user="bob", csrf="tok2")
        blocked_release = client.post(
            "/titles/B0TEST0001/release", data={"csrf": "tok2"}, follow_redirects=True
        )
        assert "Only the user who reserved this title can release it." in blocked_release.text
        blocked_bought = client.post(
            "/titles/B0TEST0001/bought", data={"csrf": "tok2"}, follow_redirects=True
        )
        assert "Only the user who reserved this title can mark it as bought." in blocked_bought.text
        assert get_title(settings, "B0TEST0001")["state"] == "reserved"

        set_session(client, settings, user="alice", csrf="tok")
        bought = client.post(
            "/titles/B0TEST0001/bought", data={"csrf": "tok"}, follow_redirects=True
        )
        assert "Waiting for import into Audiobookshelf." in bought.text
        row = get_title(settings, "B0TEST0001")
        assert row["state"] == "bought"
        assert row["bought_by"] == "alice"
        assert row["reserved_by"] is None


def test_release_and_ignore_flow(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        watch_id = make_watch(settings)
        make_title(settings, "B0TEST0001", watch_id=watch_id, state="reserved", owner="alice")
        released = client.post(
            "/titles/B0TEST0001/release", data={"csrf": "tok"}, follow_redirects=True
        )
        assert "Reservation released." in released.text
        assert get_title(settings, "B0TEST0001")["state"] == "new"

        ignored = client.post(
            "/titles/B0TEST0001/ignore", data={"csrf": "tok"}, follow_redirects=True
        )
        assert "Title ignored." in ignored.text
        row = get_title(settings, "B0TEST0001")
        assert row["state"] == "ignored" and row["ignored_by"] == "alice"
        again = client.post(
            "/titles/B0TEST0001/ignore", data={"csrf": "tok"}, follow_redirects=True
        )
        assert "Only new titles can be ignored." in again.text
        page = client.get("/titles/B0TEST0001")
        assert "ignored by alice" in page.text


def test_next_scan_datetime_handles_local_time_and_rollover() -> None:
    from datetime import datetime

    before = datetime(2026, 12, 25, 4, 0, tzinfo=UTC)  # 05:00 in Berlin
    assert next_scan_datetime(before, "06:30", "Europe/Berlin").isoformat() == (
        "2026-12-25T06:30:00+01:00"
    )
    after = datetime(2026, 12, 25, 6, 0, tzinfo=UTC)  # 07:00 in Berlin
    assert next_scan_datetime(after, "06:30", "Europe/Berlin").isoformat() == (
        "2026-12-26T06:30:00+01:00"
    )
    exact = datetime(2026, 12, 25, 5, 30, tzinfo=UTC)  # 06:30 in Berlin
    assert next_scan_datetime(exact, "06:30", "Europe/Berlin").isoformat() == (
        "2026-12-26T06:30:00+01:00"
    )
    summer = datetime(2026, 7, 1, 4, 0, tzinfo=UTC)  # 06:00 in Berlin (CEST)
    assert next_scan_datetime(summer, "06:30", "Europe/Berlin").isoformat() == (
        "2026-07-01T06:30:00+02:00"
    )
    utc = datetime(2026, 12, 25, 8, 0, tzinfo=UTC)
    assert next_scan_datetime(utc, "06:30", "UTC").isoformat() == "2026-12-26T06:30:00+00:00"


def test_new_on_audible_skips_preorders_and_respects_limit(settings: Settings) -> None:
    released = [catalog_product(f"B0CAT0000{index}", f"Released {index}") for index in range(1, 4)]
    future = catalog_product("B0CAT00009", "Future Book", release=FUTURE)
    fake = FakeCatalog(pages=[[future], [released[0], future], [released[1], released[2]]])
    infos = catalog.new_on_audible(
        settings, client_factory=lambda _settings: fake, today=date(2026, 12, 28)
    )
    assert infos is not None
    assert [info.title for info in infos] == ["Released 1", "Released 2", "Released 3"]
    limited = catalog.new_on_audible(
        settings,
        limit=2,
        client_factory=lambda _settings: fake,
        today=date(2026, 12, 28),
    )
    assert limited is not None
    assert len(limited) == 2


def test_browse_titles_filters_language_and_passes_category(settings: Settings) -> None:
    german = catalog_product("B0GER00001", "German Book", language="german")
    french = catalog_product("B0FRE00001", "French Book", language="french")
    fake = FakeCatalog(category_results={("123", "BestSellers", 2): [german, french]})
    infos = catalog.browse_titles(
        settings,
        category_id="123",
        sort="BestSellers",
        page=2,
        client_factory=lambda _settings: fake,
        today=date(2026, 12, 29),
    )
    assert infos is not None
    assert [info.title for info in infos] == ["German Book"]
    assert ("category", 2, "123", "BestSellers") in fake.calls


def test_discover_landing_browses_categories_and_shelves(settings: Settings) -> None:
    categories = [
        {
            "id": "16209910031",
            "name": "Krimis & Thriller",
            "children": [
                {"id": "16209919031", "name": "Krimis"},
                {"id": "16209934031", "name": "Thriller"},
            ],
        },
        {"id": "16245830031", "name": "Science Fiction & Fantasy", "children": []},
    ]
    best = catalog_product("B0BEST0001", "Bestseller Book")
    fresh = catalog_product("B0NEW00001", "Fresh Browse Book", release="2026-01-01")
    rated = catalog_product("B0RATE0001", "Rated Book")
    fake = FakeCatalog(
        pages=[[fresh]],
        categories=categories,
        ranking_results={
            ("BestSellers", 0): [best],
            ("AvgRating", 0): [rated],
        },
    )
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/discover")
        assert page.status_code == 200
        assert "Browse by category" in page.text
        assert "Krimis &amp; Thriller" in page.text
        assert 'href="/discover?category=16209910031"' in page.text
        assert "2 subcategories" in page.text
        assert "Bestsellers" in page.text
        assert "New releases" in page.text
        assert "Top rated" in page.text
        assert "Bestseller Book" in page.text
        assert "Fresh Browse Book" in page.text
        assert "Rated Book" in page.text
        assert 'class="card-rail"' in page.text
        assert 'class="category-tile"' in page.text
        assert 'id="search-combined"' in page.text
        assert 'class="example-chip"' in page.text

        calls_before = len(fake.calls)
        cached = client.get("/discover")
        assert "Fresh Browse Book" in cached.text
        assert len(fake.calls) == calls_before


def test_discover_category_page_sorts_and_subcategories(settings: Settings) -> None:
    categories = [
        {
            "id": "16209910031",
            "name": "Krimis & Thriller",
            "children": [
                {"id": "16209919031", "name": "Krimis"},
                {"id": "16209934031", "name": "Thriller"},
            ],
        }
    ]
    krimi = catalog_product("B0KRIMI001", "Krimi Book")
    rated = catalog_product("B0KRIMI002", "Rated Krimi")
    child = catalog_product("B0KRIMI003", "Child Krimi Book")
    fake = FakeCatalog(
        categories=categories,
        category_results={
            ("16209910031", "BestSellers", 0): [krimi],
            ("16209910031", "AvgRating", 0): [rated],
            ("16209919031", "BestSellers", 0): [child],
        },
    )
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/discover", params={"category": "16209910031"})
        assert page.status_code == 200
        assert "Krimis &amp; Thriller" in page.text
        assert "Krimi Book" in page.text
        assert 'class="sort-tab active"' in page.text
        assert 'href="/discover?category=16209919031"' in page.text
        assert "Thriller" in page.text
        assert ("category", 0, "16209910031", "BestSellers") in fake.calls

        rated_page = client.get("/discover", params={"category": "16209910031", "sort": "rating"})
        assert "Rated Krimi" in rated_page.text
        assert ("category", 0, "16209910031", "AvgRating") in fake.calls

        child_page = client.get("/discover", params={"category": "16209919031"})
        assert "Child Krimi Book" in child_page.text
        assert 'href="/discover?category=16209910031"' in child_page.text
        assert "Thriller" in child_page.text

        missing = client.get("/discover", params={"category": "999999"})
        assert "This category is not available." in missing.text


def test_discover_category_pagination(settings: Settings) -> None:
    categories = [{"id": "1", "name": "Fantasy", "children": []}]
    many = [catalog_product(f"B0PAGE{i:04d}", f"Paged {i}") for i in range(24)]
    second = catalog_product("B0PAGE9999", "Second Page Book")
    fake = FakeCatalog(
        categories=categories,
        category_results={
            ("1", "BestSellers", 0): many,
            ("1", "BestSellers", 1): [second],
        },
    )
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        first_page = client.get("/discover", params={"category": "1"})
        assert "More titles" in first_page.text
        assert "page=1" in first_page.text
        second_page = client.get("/discover", params={"category": "1", "page": 1})
        assert "Second Page Book" in second_page.text
        assert "Previous page" in second_page.text
        assert ("category", 1, "1", "BestSellers") in fake.calls


def test_home_shows_new_on_audible_row_without_preorders(settings: Settings) -> None:
    released = catalog_product("B0CAT00001", "Fresh Release")
    future = catalog_product("B0CAT00002", "Far Future Book", release=FUTURE)
    foreign = catalog_product("B0CAT00003", "Foreign Language Book", language="french")
    fake = FakeCatalog(pages=[[future], [released, future, foreign]])
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "No new titles right now" in page.text
        assert "New on Audible" in page.text
        assert "Fresh Release" in page.text
        assert "Far Future Book" not in page.text
        assert "Foreign Language Book" not in page.text
        assert 'href="/titles/B0CAT00001"' in page.text
        assert 'href="/discover"' in page.text
        assert "Discover more" in page.text
        assert "The Audible catalogue is unavailable" not in page.text

        calls_before = len(fake.calls)
        cached = client.get("/")
        assert "Fresh Release" in cached.text
        assert len(fake.calls) == calls_before


def test_catalogue_outage_degrades_home_and_discover(settings: Settings) -> None:
    fake = FakeCatalog(fail=True)
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        home = client.get("/")
        assert home.status_code == 200
        assert "The Audible catalogue is unavailable right now." in home.text
        discover = client.get("/discover", params={"q": "Zogarth"})
        assert discover.status_code == 200
        assert "The Audible catalogue is unavailable right now." in discover.text
        landing = client.get("/discover")
        assert landing.status_code == 200
        assert "The Audible catalogue is unavailable right now." in landing.text


def test_discover_lists_titles_and_entity_links(settings: Settings) -> None:
    product = catalog_product(
        "B0CAT00001",
        "Primal Hunter 13",
        authors=("Zogarth",),
        narrators=("Felix Adler",),
        series_asin="B0F7587KQG",
        series_name="Primal Hunter",
        sequence="13",
    )
    fake = FakeCatalog(keyword_results={"primal": [product]})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        empty = client.get("/discover")
        assert empty.status_code == 200
        assert 'id="search-combined"' in empty.text
        assert "Browse by category" not in empty.text
        assert 'class="example-chip"' in empty.text

        page = client.get("/discover", params={"q": "primal"})
        assert page.status_code == 200
        assert "Primal Hunter 13" in page.text
        assert 'href="/titles/B0CAT00001"' in page.text
        assert 'href="/authors/Zogarth"' in page.text
        assert 'href="/narrators/Felix%20Adler"' in page.text
        assert 'href="/series/B0F7587KQG?name=Primal%20Hunter"' in page.text
        assert 'name="kind" value="author"' in page.text
        assert 'name="kind" value="narrator"' in page.text
        assert 'name="kind" value="series"' in page.text
        assert 'name="next" value="/discover?q=primal"' in page.text
        assert ("search", 0, None, None, "primal") in fake.calls


def test_narrator_page_lists_catalogue_titles_and_follow_toggle(settings: Settings) -> None:
    product = catalog_product("B0CAT00001", "Narrated by Felix", narrators=("Felix Adler",))
    fake = FakeCatalog(narrator_results={"Felix Adler": [product]})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/narrators/Felix%20Adler")
        assert page.status_code == 200
        assert "Felix Adler" in page.text
        assert "Narrated by Felix" in page.text
        assert ">Follow</button>" in page.text
        assert 'name="kind" value="narrator"' in page.text
        assert 'name="name" value="Felix Adler"' in page.text
        assert 'name="asin" value=""' in page.text
        assert 'name="next" value="/narrators/Felix%20Adler"' in page.text
        assert ("search", 0, None, "Felix Adler", None) in fake.calls

        created = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "narrator",
                "name": "Felix Adler",
                "asin": "",
                "region": "de",
                "languages": "german",
                "next": "/narrators/Felix%20Adler",
            },
            follow_redirects=True,
        )
        assert "Watch added." in created.text
        assert "Following" in created.text
        assert "Unfollow" in created.text
        assert ">Follow</button>" not in created.text
        conn = db.connect(settings.database_path)
        try:
            watches = db.list_watches(conn)
        finally:
            conn.close()
        assert [(watch["kind"], watch["name"]) for watch in watches] == [
            ("narrator", "Felix Adler")
        ]

        unfollowed = client.post(
            f"/watches/{watches[0]['id']}/delete",
            data={"csrf": "tok", "next": "/narrators/Felix%20Adler"},
            follow_redirects=False,
        )
        assert unfollowed.status_code == 303
        assert unfollowed.headers["location"] == "/narrators/Felix%20Adler"
        conn = db.connect(settings.database_path)
        try:
            assert db.list_watches(conn) == []
        finally:
            conn.close()

        unknown = client.get("/narrators/Nobody%20Here")
        assert unknown.status_code == 200
        assert "No titles by this narrator yet." in unknown.text
        assert ">Follow</button>" in unknown.text


def test_author_page_merges_local_and_catalogue_titles(settings: Settings) -> None:
    remote_same = catalog_product("B0LOCAL001", "Remote Version", release="2026-01-01")
    remote_new = catalog_product("B0CAT00002", "Catalogue Book", release="2020-01-01")
    fake = FakeCatalog(author_results={"Zogarth": [remote_same, remote_new]})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        watch_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
        make_title(
            settings,
            "B0LOCAL001",
            watch_id=watch_id,
            title="Local Book",
            release="2026-01-01",
        )
        page = client.get("/authors/Zogarth")
        assert page.status_code == 200
        assert "Local Book" in page.text
        assert "Remote Version" not in page.text
        assert "Catalogue Book" in page.text
        assert page.text.count('href="/titles/B0LOCAL001"') == 1
        assert "Following" in page.text
        assert ("search", 0, "Zogarth", None, None) in fake.calls


def test_series_page_merges_catalogue_titles_sorted_by_sequence(settings: Settings) -> None:
    fake = FakeCatalog(
        keyword_results={
            "Primal Hunter": [
                catalog_product(
                    "B0CAT00002",
                    "Primal Hunter 2",
                    series_asin="B0F7587KQG",
                    series_name="Primal Hunter",
                    sequence="2",
                ),
                catalog_product(
                    "B0CAT00101",
                    "Primal Hunter 11",
                    series_asin="B0F7587KQG",
                    series_name="Primal Hunter",
                    sequence="11",
                ),
                catalog_product(
                    "B0OTHER001",
                    "Other Series Book",
                    series_asin="B0OTHER001",
                    series_name="Other",
                    sequence="1",
                ),
            ]
        }
    )
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        watch_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
        make_title(
            settings,
            "B0LOCAL010",
            watch_id=watch_id,
            title="Primal Hunter 10",
            sequence="10",
            release="2027-03-01",
        )
        page = client.get("/series/B0F7587KQG", params={"name": "Primal Hunter"})
        assert page.status_code == 200
        assert "Primal Hunter 2" in page.text
        assert "Primal Hunter 10" in page.text
        assert "Primal Hunter 11" in page.text
        assert "Other Series Book" not in page.text
        assert (
            page.text.index("Primal Hunter 2")
            < page.text.index("Primal Hunter 10")
            < page.text.index("Primal Hunter 11")
        )
        assert ">Follow</button>" in page.text
        assert 'name="next" value="/series/B0F7587KQG?name=Primal%20Hunter"' in page.text


def test_catalogue_only_title_detail_and_unknown_asin_404(settings: Settings) -> None:
    product = catalog_product(
        "B0CAT00001",
        "Catalogue Only",
        authors=("Zogarth",),
        narrators=("Felix Adler",),
        series_asin="B0F7587KQG",
        series_name="Primal Hunter",
        sequence="4",
        description="A catalogue description.",
        publisher="Audible Studios",
    )
    fake = FakeCatalog(details={"B0CAT00001": product})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/titles/B0CAT00001")
        assert page.status_code == 200
        assert "Catalogue Only" in page.text
        assert "From the Audible catalogue — not tracked by a watch" in page.text
        assert "A catalogue description." in page.text
        assert 'href="/authors/Zogarth"' in page.text
        assert 'href="/narrators/Felix%20Adler"' in page.text
        assert 'href="/series/B0F7587KQG?name=Primal%20Hunter"' in page.text
        assert 'action="/titles/B0CAT00001/reserve"' not in page.text
        assert 'action="/titles/B0CAT00001/ignore"' not in page.text
        assert "Reserve (I'll buy it)" not in page.text
        assert "status-panel" not in page.text
        assert 'action="/titles/B0CAT00001/track"' in page.text
        assert "Add to watchlist" in page.text
        assert 'action="/ignored/add"' in page.text
        assert 'value="already_read"' in page.text
        assert 'value="disliked"' in page.text
        assert 'action="/ignored/authors/add"' in page.text
        assert 'value="Zogarth"' in page.text
        assert 'action="/ignored/series/add"' in page.text
        assert 'value="Primal Hunter"' in page.text
        assert 'href="/preferences?tab=ignore"' in page.text

        missing = client.get("/titles/B0CAT99999")
        assert missing.status_code == 404


def test_catalogue_title_can_be_added_to_watchlist_and_reserved(settings: Settings) -> None:
    product = catalog_product(
        "B0CAT00001",
        "Catalogue Only",
        authors=("Zogarth",),
        narrators=("Felix Adler",),
    )
    fake = FakeCatalog(details={"B0CAT00001": product})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        tracked = client.post(
            "/titles/B0CAT00001/track",
            data={"csrf": "tok", "next": "/titles/B0CAT00001"},
            follow_redirects=True,
        )
        assert "Title added to your watchlist." in tracked.text
        assert "Reserve (I'll buy it)" in tracked.text
        assert 'action="/titles/B0CAT00001/track"' not in tracked.text
        assert 'action="/titles/B0CAT00001/reserve"' in tracked.text

        conn = db.connect(settings.database_path)
        try:
            row = db.get_title(conn, "B0CAT00001")
            assert row is not None
            assert row["state"] == "new"
            assert row["reserved_by"] is None
            manual = [w for w in db.list_watches(conn, include_manual=True)]
            assert len(manual) == 1 and manual[0]["kind"] == "manual"
            assert manual[0]["active"] == 0
            assert manual[0]["id"] == row["watch_id"]
            assert db.list_watches(conn) == []
        finally:
            conn.close()

        reserved = client.post(
            "/titles/B0CAT00001/reserve",
            data={"csrf": "tok", "next": "/titles/B0CAT00001"},
            follow_redirects=True,
        )
        assert "Title reserved for you." in reserved.text
        assert "reserved by alice" in reserved.text
        lists = client.get("/lists")
        assert "Catalogue Only" in lists.text
        watched = client.get("/watched")
        assert "Manual" not in watched.text

        duplicate = client.post(
            "/titles/B0CAT00001/track",
            data={"csrf": "tok", "next": "/titles/B0CAT00001"},
            follow_redirects=True,
        )
        assert "Title is already on your watchlist." in duplicate.text


def test_manual_track_marks_title_present_when_in_abs(settings: Settings) -> None:
    product = catalog_product("B0CAT00002", "Catalogue In Library", authors=("Zogarth",))
    fake = FakeCatalog(details={"B0CAT00002": product})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        conn = db.connect(settings.database_path)
        try:
            db.replace_abs_index(
                conn,
                build_abs_index(
                    [
                        {
                            "id": "abs-manual-1",
                            "media": {
                                "metadata": {
                                    "asin": "B0CAT00002",
                                    "title": "Catalogue In Library",
                                    "authorName": "Zogarth",
                                }
                            },
                        }
                    ]
                ),
                T0,
            )
        finally:
            conn.close()
        page = client.post(
            "/titles/B0CAT00002/track",
            data={"csrf": "tok", "next": "/titles/B0CAT00002"},
            follow_redirects=True,
        )
        assert "Title added to your watchlist." in page.text
        assert "Available in Audiobookshelf" in page.text
        assert 'action="/titles/B0CAT00002/reserve"' not in page.text
        conn = db.connect(settings.database_path)
        try:
            row = db.get_title(conn, "B0CAT00002")
            assert row is not None
            assert row["state"] == "present"
            assert row["abs_item_id"] == "abs-manual-1"
            assert row["notified_at"] is not None
        finally:
            conn.close()


def test_watch_creation_prevents_duplicates_and_accepts_narrator(settings: Settings) -> None:
    fake = FakeCatalog()
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        first = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "author",
                "name": "Zogarth",
                "asin": "",
                "region": "de",
                "languages": "german",
                "next": "/authors/Zogarth",
            },
            follow_redirects=True,
        )
        assert "Watch added." in first.text
        duplicate = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "author",
                "name": "  zogarth ",
                "asin": "",
                "region": "de",
                "languages": "german",
                "next": "/authors/Zogarth",
            },
            follow_redirects=True,
        )
        assert "Already following." in duplicate.text

        bad_kind = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "podcast",
                "name": "Something",
                "asin": "",
                "region": "de",
                "languages": "german",
            },
            follow_redirects=True,
        )
        assert "Choose author, narrator or series." in bad_kind.text

        narrator = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "narrator",
                "name": "David Nathan",
                "asin": "",
                "region": "de",
                "languages": "german",
                "next": "/watched",
            },
            follow_redirects=True,
        )
        assert "Watch added." in narrator.text
        assert "David Nathan" in narrator.text
        assert 'href="/narrators/David%20Nathan"' in narrator.text
        assert "Following 1 author, 1 narrator, 0 series" in narrator.text

        conn = db.connect(settings.database_path)
        try:
            watches = db.list_watches(conn)
        finally:
            conn.close()
        assert [(watch["kind"], watch["name"]) for watch in watches] == [
            ("author", "Zogarth"),
            ("narrator", "David Nathan"),
        ]


def test_pwa_manifest_icons_and_service_worker(settings: Settings) -> None:
    with client_for(settings, user="alice") as client:
        response = client.get("/manifest.webmanifest")
        assert response.status_code == 200
        manifest = response.json()
        assert manifest["name"] == "Audiobook Watchlist"
        assert manifest["short_name"] == "Watchlist"
        assert manifest["start_url"] == "/"
        assert manifest["scope"] == "/"
        assert manifest["display"] == "standalone"
        assert manifest["theme_color"] == "#0e1014"
        sizes = {icon["sizes"] for icon in manifest["icons"]}
        assert {"192x192", "512x512"} <= sizes
        assert any(icon.get("purpose") == "maskable" for icon in manifest["icons"])
        for icon in manifest["icons"]:
            image = client.get(icon["src"])
            assert image.status_code == 200
            assert image.content.startswith(b"\x89PNG")

        service_worker = client.get("/sw.js")
        assert service_worker.status_code == 200
        assert "javascript" in service_worker.headers["content-type"]
        assert service_worker.headers["service-worker-allowed"] == "/"
        assert "addEventListener" in service_worker.text
        assert "caches" in service_worker.text

        script = client.get("/static/pwa.js")
        assert script.status_code == 200
        assert "serviceWorker" in script.text

        app_links = client.get("/static/applinks.js")
        assert app_links.status_code == 200
        assert "data-app-url" in app_links.text
        assert "S.browser_fallback_url" in app_links.text
        assert "visibilitychange" in app_links.text


def test_pwa_metadata_on_pages(settings: Settings) -> None:
    with client_for(settings, user="alice") as client:
        page = client.get("/")
        assert 'rel="manifest"' in page.text
        assert 'name="theme-color"' in page.text
        assert 'rel="apple-touch-icon"' in page.text
        assert "/static/pwa.js" in page.text
        login = client.get("/auth/login", follow_redirects=False)
        assert login.status_code in (302, 503)


def test_pwa_assets_are_public(settings: Settings) -> None:
    with client_for(settings) as client:
        for path in ("/manifest.webmanifest", "/sw.js", "/offline", "/favicon.ico"):
            response = client.get(path, follow_redirects=False)
            assert response.status_code == 200, path
        offline = client.get("/offline")
        assert "offline" in offline.text.lower()
        favicon = client.get("/favicon.ico")
        assert favicon.content.startswith(b"\x89PNG")


def test_header_menu_layout(settings: Settings) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        db.upsert_login(conn, "alice", db.utc_now_iso(), admin=True)
    finally:
        conn.close()
    with client_for(settings, user="alice") as client:
        page = client.get("/")
        assert page.status_code == 200
        text = page.text
        assert 'aria-label="Menu"' in text
        assert 'aria-label="Search"' in text
        assert "/static/menu.js" in text
        assert "search-menu" in text
        assert "account-menu" in text
        nav = text.split('<nav class="site-nav"', 1)[1].split("</nav>", 1)[0]
        for label in ("New", "Discover", "Watched", "Listening", "Lists"):
            assert f">{label}</a>" in nav
        assert "Settings" not in nav
        assert 'href="/settings"' in text
        account_menu = text.split("account-menu", 1)[1]
        assert "Log out" in account_menu
        assert 'action="/auth/logout"' in account_menu


def test_search_merges_catalogue_results(settings: Settings) -> None:
    fake = FakeCatalog(
        keyword_results={
            "dungeon crawler carl": [
                catalog_product(
                    "B0CAT00001",
                    "Dungeon Crawler Carl",
                    authors=("Matt Dinniman",),
                    narrators=("Jeff Hays",),
                    release="2026-05-01",
                )
            ]
        }
    )
    with client_for(settings, user="alice", audible_factory=lambda _s: fake) as client:
        page = client.get("/search", params={"q": "dungeon crawler carl"})
        assert page.status_code == 200
        assert "Dungeon Crawler Carl" in page.text
        assert "From the Audible catalogue" in page.text
        assert 'href="/titles/B0CAT00001"' in page.text
        assert "In your lists" not in page.text


def test_search_suggest_needs_three_characters(settings: Settings) -> None:
    with client_for(settings, user="alice") as client:
        data = client.get("/search/suggest", params={"q": "du"}).json()
        assert data["minLength"] == 3
        assert data["titles"] == []
        assert data["authors"] == []
        assert data["narrators"] == []
        assert data["series"] == []


def test_search_suggest_returns_all_entity_kinds(settings: Settings) -> None:
    fake = FakeCatalog(
        keyword_results={
            "dungeon": [
                catalog_product(
                    "B0CAT00001",
                    "Dungeon Crawler Carl",
                    authors=("Matt Dinniman",),
                    narrators=("Jeff Hays",),
                    series_asin="B0SER00001",
                    series_name="Dungeon Crawler Carl",
                    sequence="1",
                    release="2026-05-01",
                )
            ]
        }
    )
    with client_for(settings, user="alice", audible_factory=lambda _s: fake) as client:
        data = client.get("/search/suggest", params={"q": "dungeon"}).json()
        assert any(
            item["asin"] == "B0CAT00001" and item["url"] == "/titles/B0CAT00001"
            for item in data["titles"]
        )
        assert any(
            item["name"] == "Matt Dinniman" and item["url"].startswith("/authors/")
            for item in data["authors"]
        )
        assert any(
            item["name"] == "Jeff Hays" and item["url"].startswith("/narrators/")
            for item in data["narrators"]
        )
        assert any(
            item["asin"] == "B0SER00001" and item["url"].startswith("/series/B0SER00001")
            for item in data["series"]
        )


def test_discover_result_layout_has_entity_cards_and_nav(settings: Settings) -> None:
    product = catalog_product(
        "B0CAT00001",
        "Primal Hunter 13",
        authors=("Zogarth",),
        narrators=("Felix Adler",),
        series_asin="B0F7587KQG",
        series_name="Primal Hunter",
        sequence="13",
    )
    fake = FakeCatalog(keyword_results={"primal": [product]})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/discover", params={"q": "primal"})
        assert page.status_code == 200
        assert 'class="discover-results"' in page.text
        assert 'class="result-item result-title"' in page.text
        assert page.text.count('class="result-item result-author"') == 1
        assert page.text.count('class="result-item result-narrator"') == 1
        assert page.text.count('class="result-item result-series"') == 1
        assert "Best matches for" in page.text
        empty = client.get("/discover")
        assert 'id="search-combined"' in empty.text
        assert 'class="example-chip"' in empty.text


def test_discover_unified_results_rank_best_match_first(settings: Settings) -> None:
    best = catalog_product(
        "B0CAT00001",
        "Dungeon Crawler Carl",
        authors=("Matt Dinniman",),
        narrators=("Jeff Hays",),
        release="2021-01-28",
        series_asin="B0SER00001",
        series_name="Dungeon Crawler Carl",
        sequence="1",
    )
    other = catalog_product(
        "B0CAT00002",
        "Unrelated Book",
        authors=("Someone Else",),
        narrators=("Other Narrator",),
        release="2026-12-01",
    )
    fake = FakeCatalog(keyword_results={"dungeon crawler carl": [best, other]})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/discover", params={"q": "dungeon crawler carl"})
        assert page.status_code == 200
        text = page.text
        assert text.index('result-name">Dungeon Crawler Carl') < text.index(
            'result-name">Unrelated Book'
        )
        assert "Matt Dinniman" in text
        assert "Jeff Hays" in text
        assert 'result-kind">Author' in text
        assert 'result-kind">Narrator' in text


def test_watchlists_are_per_user(settings: Settings) -> None:
    rated = catalog_product("B0TEST0001", "Alice Book", authors=("Zogarth",))
    fake = FakeCatalog(details={"B0TEST0001": rated})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        alice_watch = make_watch(settings, kind="author", name="Zogarth", asin=None, owner="alice")
        make_title(
            settings,
            "B0TEST0001",
            watch_id=alice_watch,
            title="Alice Book",
            watch_owner="alice",
        )
        assert "Alice Book" in client.get("/").text

        set_session(client, settings, user="bob", csrf="tok2")
        watched = client.get("/watched")
        assert "No watches yet" in watched.text
        assert "Zogarth" not in watched.text
        assert "Alice Book" not in client.get("/").text
        assert "Alice Book" not in client.get("/search", params={"q": "alice"}).text

        created = client.post(
            "/watches",
            data={
                "csrf": "tok2",
                "kind": "author",
                "name": "Zogarth",
                "asin": "",
                "region": "de",
                "languages": "german",
                "next": "/watched",
            },
            follow_redirects=True,
        )
        assert "Watch added." in created.text
        assert "Already following." not in created.text

        edit = client.get(f"/watches/{alice_watch}/edit", follow_redirects=True)
        assert "Watch not found." in edit.text
        toggle = client.post(
            f"/watches/{alice_watch}/toggle",
            data={"csrf": "tok2", "next": "/watched"},
            follow_redirects=True,
        )
        assert "Watch not found." in toggle.text
        delete = client.post(
            f"/watches/{alice_watch}/delete",
            data={"csrf": "tok2", "next": "/watched"},
            follow_redirects=True,
        )
        assert "Watch not found." in delete.text
        conn = db.connect(settings.database_path)
        try:
            assert db.get_watch(conn, alice_watch)["active"] == 1
            assert [(w["owner"], w["name"]) for w in db.list_watches(conn, owner="bob")] == [
                ("bob", "Zogarth")
            ]
        finally:
            conn.close()

        detail = client.get("/titles/B0TEST0001")
        assert "Alice Book" in detail.text
        assert "This title is not on your watchlist yet." in detail.text
        assert 'action="/titles/B0TEST0001/track"' in detail.text
        tracked = client.post(
            "/titles/B0TEST0001/track",
            data={"csrf": "tok2", "next": "/titles/B0TEST0001"},
            follow_redirects=True,
        )
        assert "Title added to your watchlist." in tracked.text
        assert "Alice Book" in client.get("/").text
        conn = db.connect(settings.database_path)
        try:
            assert db.title_members(conn, "B0TEST0001") == ["alice", "bob"]
        finally:
            conn.close()


def test_manual_track_creates_one_watchlist_per_user(settings: Settings) -> None:
    product = catalog_product("B0CAT00001", "Catalogue Only", authors=("Zogarth",))
    fake = FakeCatalog(details={"B0CAT00001": product})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        added = client.post(
            "/titles/B0CAT00001/track",
            data={"csrf": "tok", "next": "/titles/B0CAT00001"},
            follow_redirects=True,
        )
        assert "Title added to your watchlist." in added.text

        set_session(client, settings, user="bob", csrf="tok2")
        assert "Catalogue Only" not in client.get("/").text
        assert (
            "Title added to your watchlist."
            in client.post(
                "/titles/B0CAT00001/track",
                data={"csrf": "tok2", "next": "/titles/B0CAT00001"},
                follow_redirects=True,
            ).text
        )
        conn = db.connect(settings.database_path)
        try:
            manuals = [
                w for w in db.list_watches(conn, include_manual=True) if w["kind"] == "manual"
            ]
            assert sorted(w["owner"] for w in manuals) == ["alice", "bob"]
            assert db.title_members(conn, "B0CAT00001") == ["alice", "bob"]
            assert db.list_watches(conn, owner="alice") == []
            assert db.list_titles(conn, owner="alice")[0]["asin"] == "B0CAT00001"
            assert db.list_titles(conn, owner="bob")[0]["asin"] == "B0CAT00001"
        finally:
            conn.close()


def test_audible_rating_is_shown_on_cards_and_detail(settings: Settings) -> None:
    product = catalog_product("B0CAT00001", "Rated Book", authors=("Zogarth",))
    product["rating"] = {
        "num_reviews": 11,
        "overall_distribution": {
            "display_average_rating": "4.9",
            "average_rating": 4.91,
            "num_ratings": 180,
        },
    }
    fake = FakeCatalog(author_results={"Zogarth": [product]}, details={"B0CAT00001": product})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/authors/Zogarth")
        assert "★ 4.9 (180)" in page.text
        detail = client.get("/titles/B0CAT00001")
        assert "Audible rating" in detail.text
        assert "4.9 / 5 · 180 ratings · 11 reviews" in detail.text

        watch_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
        make_title(
            settings,
            "B0TEST0001",
            watch_id=watch_id,
            title="Rated Local Book",
            rating_average=4.5,
            rating_count=666,
            rating_reviews=141,
        )
        home = client.get("/")
        assert "★ 4.5 (666)" in home.text
        local = client.get("/titles/B0TEST0001")
        assert "4.5 / 5 · 666 ratings · 141 reviews" in local.text


def test_author_page_filters_titles_by_language(settings: Settings) -> None:
    english = catalog_product(
        "B0CAT00001", "English Book", authors=("Zogarth",), language="english"
    )
    german = catalog_product(
        "B0CAT00002", "Catalogue German Book", authors=("Zogarth",), language="german"
    )
    fake = FakeCatalog(author_results={"Zogarth": [english, german]})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        watch_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
        make_title(settings, "B0LOC00001", watch_id=watch_id, title="Lokales Buch")
        make_title(
            settings,
            "B0LOC00002",
            watch_id=watch_id,
            title="Local English Book",
            language="english",
        )
        page = client.get("/authors/Zogarth")
        assert 'class="sort-tabs language-filter"' in page.text
        assert "Lokales Buch" in page.text
        assert "English Book" in page.text
        assert "Catalogue German Book" in page.text
        assert "?language=english" in page.text

        filtered = client.get("/authors/Zogarth", params={"language": "english"})
        assert "Local English Book" in filtered.text
        assert "English Book" in filtered.text
        assert "Lokales Buch" not in filtered.text
        assert "Catalogue German Book" not in filtered.text
        assert 'class="sort-tab active"' in filtered.text

        fallback = client.get("/authors/Zogarth", params={"language": "klingon"})
        assert "Lokales Buch" in fallback.text
        assert "English Book" in fallback.text


def test_author_page_pages_through_every_catalogue_result(settings: Settings) -> None:
    first_page = [
        catalog_product(f"B0PAGE{index:04d}", f"Catalogue Title {index}", authors=("Zogarth",))
        for index in range(PAGE_SIZE)
    ]
    second_page = [catalog_product("B0PAGE9999", "Catalogue Title 51", authors=("Zogarth",))]
    fake = FakeCatalog(author_results={"Zogarth": [first_page, second_page]})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/authors/Zogarth")
        assert "Catalogue Title 0" in page.text
        assert "Catalogue Title 51" in page.text
        assert ">51</span>" in page.text
        assert ("search", 1, "Zogarth", None, None) in fake.calls


def test_author_page_keeps_only_the_namesake_with_the_dominant_author_asin(
    settings: Settings,
) -> None:
    own = []
    for index in range(2):
        product = catalog_product(
            f"B0OWN{index:05d}", f"Eigenes Werk {index}", authors=("Richard Schwartz",)
        )
        product["authors"][0]["asin"] = "B0043BX5AY"
        own.append(product)
    namesake = catalog_product("B0OTHER001", "Fremdes Werk", authors=("Richard Schwartz",))
    namesake["authors"][0]["asin"] = "B001IGR1B6"
    fake = FakeCatalog(author_results={"Richard Schwartz": [*own, namesake]})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/authors/Richard%20Schwartz")
        assert "Eigenes Werk 0" in page.text
        assert "Eigenes Werk 1" in page.text
        assert "Fremdes Werk" not in page.text
