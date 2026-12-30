from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from app import db
from app.abs_client import AbsError
from app.audible import AudibleError
from app.config import Settings
from app.mailer import MailError
from app.notify import NotifyError
from app.scanner import run_scan

FIXTURES = Path(__file__).parent / "fixtures"
WATCH_CREATED = "2026-12-25T05:00:00Z"
T1 = datetime(2026, 12, 25, 6, 30, tzinfo=UTC)
T2 = datetime(2026, 12, 26, 6, 30, tzinfo=UTC)
T3 = datetime(2026, 12, 27, 6, 30, tzinfo=UTC)


def product(
    asin: str,
    title: str,
    author: str,
    *,
    author_asin: str | None = "B09MV5DTRC",
    language: str = "german",
    release: str = "2027-03-01",
    series_asin: str | None = "B0F7587KQG",
    series_title: str = "Primal Hunter",
    sequence: str = "12",
    narrators: tuple[str, ...] = (),
) -> dict:
    authors = [{"name": author}]
    if author_asin:
        authors[0]["asin"] = author_asin
    series = []
    if series_asin:
        series.append({"asin": series_asin, "title": series_title, "sequence": sequence})
    result: dict = {
        "asin": asin,
        "title": title,
        "language": language,
        "release_date": release,
        "issue_date": release,
        "authors": authors,
        "series": series,
        "product_images": {"500": "https://m.media-amazon.com/images/I/x.jpg"},
    }
    if narrators:
        result["narrators"] = [{"name": narrator} for narrator in narrators]
    return result


class FakeAudible:
    def __init__(
        self,
        pages: list[list[dict]] | None = None,
        details: dict[str, dict] | None = None,
        *,
        fail_search: bool = False,
        fail_detail: set[str] | None = None,
    ) -> None:
        self.pages = pages or []
        self.details = details or {}
        self.fail_search = fail_search
        self.fail_detail = fail_detail or set()
        self.search_calls: list[tuple[int, str | None, str | None, str | None]] = []
        self.detail_calls: list[str] = []

    def search_products(
        self, *, author=None, narrator=None, keywords=None, page: int = 0, sort=None
    ) -> list[dict]:
        self.search_calls.append((page, author, keywords, narrator))
        if self.fail_search:
            raise AudibleError("search unavailable")
        return list(self.pages[page]) if page < len(self.pages) else []

    def product(self, asin: str) -> dict:
        self.detail_calls.append(asin)
        if asin in self.fail_detail:
            raise AudibleError(f"detail failed for {asin}")
        return self.details[asin]

    def close(self) -> None:
        pass


class FakeAbs:
    def __init__(
        self,
        items: list[dict] | None = None,
        *,
        lib_error: str | None = None,
        list_error: str | None = None,
    ) -> None:
        self.items = items or []
        self.lib_error = lib_error
        self.list_error = list_error
        self.library_settings: list[str] = []

    def resolve_library(self, setting: str) -> dict:
        self.library_settings.append(setting)
        if self.lib_error:
            raise AbsError(self.lib_error)
        return {"id": "lib-1", "name": "Books"}

    def list_items(self, library_id: str) -> list[dict]:
        if self.list_error:
            raise AbsError(self.list_error)
        return list(self.items)

    def close(self) -> None:
        pass


class FakeMailer:
    def __init__(self, *, configured: bool = True, fail: bool = False) -> None:
        self.configured = configured
        self.fail = fail
        self.sent: list[tuple[str, str]] = []
        self.html: list[str] = []

    def send(self, subject: str, body: str, html_body: str | None = None) -> None:
        if self.fail:
            raise MailError("smtp down")
        self.sent.append((subject, body))
        self.html.append(html_body or "")


def add_watch(
    settings: Settings,
    *,
    kind: str = "author",
    name: str = "Agatha Christie",
    asin: str | None = None,
    region: str = "de",
    languages: str = "german,english",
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
            now=WATCH_CREATED,
            owner=owner,
        )
    finally:
        conn.close()


def fetch_title(settings: Settings, asin: str):
    conn = db.connect(settings.database_path)
    try:
        return db.get_title(conn, asin)
    finally:
        conn.close()


def fetch_watch(settings: Settings, watch_id: int):
    conn = db.connect(settings.database_path)
    try:
        return db.get_watch(conn, watch_id)
    finally:
        conn.close()


def fetch_meta(settings: Settings) -> dict:
    conn = db.connect(settings.database_path)
    try:
        return db.all_meta(conn)
    finally:
        conn.close()


def auth_page() -> list[dict]:
    return json.loads((FIXTURES / "audible_author_page.json").read_text())["products"]


def test_first_scan_skips_old_titles_and_digests_preorder(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, languages="german,english")
    products = auth_page()
    preorder, old_christie, other = products[0], products[2], products[1]
    fake = FakeAudible([[old_christie, preorder, other]], {preorder["asin"]: preorder})
    mailer = FakeMailer()
    report = run_scan(settings, now=T1, audible_factory=lambda region: fake, mailer=mailer)
    assert report.watches_scanned == 1
    assert report.titles_new == 1
    assert report.digest_sent is True
    assert report.scan_error is None
    assert fake.detail_calls == [preorder["asin"]]
    row = fetch_title(settings, preorder["asin"])
    assert row is not None
    assert row["state"] == "new"
    assert row["is_preorder"] == 1
    assert row["release_date"] == "2027-09-21"
    assert row["notified_at"] == "2026-12-25T06:30:00Z"
    assert "Agatha Christie" in json.loads(row["authors"])
    assert row["audible_url"] == "https://www.audible.de/pd/B0HX65SMFS"
    assert fetch_title(settings, old_christie["asin"]) is None
    assert fetch_title(settings, other["asin"]) is None
    watch = fetch_watch(settings, 1)
    assert watch["last_scan_at"] == "2026-12-25T06:30:00Z"
    assert watch["last_error"] is None
    assert len(mailer.sent) == 1
    subject, body = mailer.sent[0]
    assert subject == "Audiobook watchlist: 1 new title"
    assert "Poirot: Twelve New Mysteries" in body
    assert "Release: 2027-09-21 (preorder)" in body
    assert "https://watchlist.example.com/titles/B0HX65SMFS" in body
    assert "Mord im Orient-Express" not in body
    assert len(mailer.html) == 1
    assert "https://m.media-amazon.com/images/I/41IagjpxDtL._SL500_.jpg" in mailer.html[0]
    assert "Poirot: Twelve New Mysteries" in mailer.html[0]
    assert "Releases 21 September 2027" in mailer.html[0]
    assert fetch_meta(settings)["last_digest_at"] == "2026-12-25T06:30:00Z"


def test_title_already_in_abs_is_present_without_digest(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, kind="series", name="Primal Hunter", asin="B0F7587KQG", languages="german")
    item = product(
        "B0TEST0001", "Primal Hunter 12: Ein LitRPG-Abenteuer (German Edition)", "Zogarth"
    )
    fake = FakeAudible([[item]], {item["asin"]: item})
    abs_client = FakeAbs(
        [
            {
                "id": "abs-1",
                "media": {
                    "metadata": {"asin": "B0TEST0001", "title": "x", "authorName": "Zogarth"}
                },
            }
        ]
    )
    mailer = FakeMailer()
    report = run_scan(
        settings,
        now=T1,
        audible_factory=lambda region: fake,
        abs_client=abs_client,
        mailer=mailer,
    )
    assert report.titles_new == 0
    assert report.titles_arrived == 0
    assert report.digest_sent is False
    assert mailer.sent == []
    assert abs_client.library_settings == [""]
    row = fetch_title(settings, "B0TEST0001")
    assert row["state"] == "present"
    assert row["abs_item_id"] == "abs-1"
    assert row["notified_at"] == "2026-12-25T06:30:00Z"
    assert fake.search_calls == [(0, None, "Primal Hunter", None)]
    conn = db.connect(settings.database_path)
    try:
        snapshot = db.load_abs_index(conn)
    finally:
        conn.close()
    assert snapshot.by_asin == {"B0TEST0001": "abs-1"}


def test_narrator_watch_filters_by_narrator_name_and_language(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, kind="narrator", name="David Nathan", languages="german")
    match = product(
        "B0NARR0001",
        "Narrated Book",
        "Some Author",
        release="2027-04-01",
        narrators=("David Nathan",),
    )
    other = product(
        "B0NARR0002",
        "Other Voice",
        "Some Author",
        release="2027-04-01",
        narrators=("Someone Else",),
    )
    english = product(
        "B0NARR0003",
        "English Book",
        "Some Author",
        language="english",
        release="2027-04-01",
        narrators=("David Nathan",),
    )
    fake = FakeAudible(
        [[match, other, english]],
        {item["asin"]: item for item in (match, other, english)},
    )
    report = run_scan(settings, now=T1, audible_factory=lambda region: fake, mailer=FakeMailer())
    assert report.watches_scanned == 1
    assert report.titles_new == 1
    assert report.watches_failed == 0
    assert fake.search_calls == [(0, None, None, "David Nathan")]
    assert fetch_title(settings, "B0NARR0001") is not None
    assert fetch_title(settings, "B0NARR0002") is None
    assert fetch_title(settings, "B0NARR0003") is None


def test_second_scan_reconciles_arrival_once(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, kind="series", name="Primal Hunter", asin="B0F7587KQG", languages="german")
    item = product(
        "B0TEST0001", "Primal Hunter 12: Ein LitRPG-Abenteuer (German Edition)", "Zogarth"
    )
    fake = FakeAudible([[item]], {item["asin"]: item})
    mailer = FakeMailer()
    first = run_scan(settings, now=T1, audible_factory=lambda region: fake, mailer=mailer)
    assert first.titles_new == 1 and first.digest_sent is True
    assert len(mailer.sent) == 1
    assert mailer.sent[0][0] == "Audiobook watchlist: 1 new title"

    abs_client = FakeAbs(
        [
            {
                "id": "abs-1",
                "media": {
                    "metadata": {"asin": "B0TEST0001", "title": "x", "authorName": "Zogarth"}
                },
            }
        ]
    )
    second = run_scan(
        settings,
        now=T2,
        audible_factory=lambda region: fake,
        abs_client=abs_client,
        mailer=mailer,
    )
    assert second.titles_new == 0
    assert second.titles_arrived == 1
    assert second.digest_sent is True
    assert len(mailer.sent) == 2
    assert mailer.sent[1][0] == ("Audiobook watchlist: 1 title arrived in Audiobookshelf")
    assert "Arrived in Audiobookshelf (1)" in mailer.sent[1][1]
    assert "Primal Hunter 12" in mailer.sent[1][1]
    assert fake.detail_calls == ["B0TEST0001"]
    row = fetch_title(settings, "B0TEST0001")
    assert row["state"] == "present"
    assert row["notified_at"] == "2026-12-26T06:30:00Z"
    assert row["reserved_by"] is None

    third = run_scan(
        settings,
        now=T3,
        audible_factory=lambda region: fake,
        abs_client=abs_client,
        mailer=mailer,
    )
    assert third.titles_new == 0 and third.titles_arrived == 0
    assert third.digest_sent is False
    assert len(mailer.sent) == 2


def test_preorder_release_notifies_once_via_mail_and_push(
    tmp_path, settings: Settings, monkeypatch
) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, languages="german,english")
    item = product("B0PRE00001", "Preorder Book", "Agatha Christie", release="2026-12-26")
    fake = FakeAudible([[item]], {item["asin"]: item})
    mailer = FakeMailer()
    pushed: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "app.scanner.send_ntfy",
        lambda settings_arg, title, message: pushed.append((title, message)),
    )
    ntfy_settings = settings.model_copy(
        update={
            "ntfy_enabled": True,
            "ntfy_url": "https://ntfy.example",
            "ntfy_topic": "watchlist",
        }
    )

    first = run_scan(ntfy_settings, now=T1, audible_factory=lambda region: fake, mailer=mailer)
    assert first.titles_new == 1 and first.titles_released == 0
    row = fetch_title(settings, "B0PRE00001")
    assert row["is_preorder"] == 1 and row["released_at"] is None
    assert len(pushed) == 1
    assert "1 new title" in pushed[0][1]

    second = run_scan(ntfy_settings, now=T2, audible_factory=lambda region: fake, mailer=mailer)
    assert second.titles_new == 0
    assert second.titles_released == 1
    assert second.digest_sent is True
    assert len(mailer.sent) == 2
    assert mailer.sent[1][0] == "Audiobook watchlist: 1 title now available"
    assert "Now available (1)" in mailer.sent[1][1]
    assert "Preorder Book" in mailer.sent[1][1]
    row = fetch_title(settings, "B0PRE00001")
    assert row["is_preorder"] == 0
    assert row["released_at"] == "2026-12-26T06:30:00Z"
    assert row["released_notified_at"] == "2026-12-26T06:30:00Z"
    assert "1 title now available" in pushed[1][1]

    third = run_scan(ntfy_settings, now=T3, audible_factory=lambda region: fake, mailer=mailer)
    assert third.titles_released == 0 and third.digest_sent is False
    assert len(mailer.sent) == 2
    assert len(pushed) == 2


def test_bought_title_is_reconciled_by_title_and_author_fallback(
    tmp_path, settings: Settings
) -> None:
    db.init_db(settings.database_path)
    detail = json.loads((FIXTURES / "audible_product.json").read_text())["product"]
    watch_id = add_watch(
        settings, kind="series", name="Primal Hunter", asin="B0F7587KQG", languages="german"
    )
    from datetime import date

    from app.audible import parse_product

    info = parse_product(detail, region="de", today=date(2026, 12, 25))
    conn = db.connect(settings.database_path)
    try:
        db.insert_title(
            conn,
            info,
            watch_id=watch_id,
            owner="alice",
            state="new",
            abs_item_id=None,
            notified_at=None,
            now=WATCH_CREATED,
        )
        db.reserve_title(conn, info.asin, "alice", WATCH_CREATED)
        db.mark_bought(conn, info.asin, "alice", WATCH_CREATED)
    finally:
        conn.close()
    abs_client = FakeAbs(
        [
            {
                "id": "abs-2",
                "media": {
                    "metadata": {
                        "asin": None,
                        "title": (
                            "Primal Hunter 12: Ein LitRPG-Abenteuer (German Edition) (Unabridged)"
                        ),
                        "authorName": "Zogarth",
                    }
                },
            }
        ]
    )
    fake = FakeAudible([[]], {})
    mailer = FakeMailer()
    report = run_scan(
        settings,
        now=T1,
        audible_factory=lambda region: fake,
        abs_client=abs_client,
        mailer=mailer,
    )
    assert report.titles_arrived == 1
    assert report.digest_sent is True
    assert fake.detail_calls == []
    row = fetch_title(settings, "B0TEST0001")
    assert row["state"] == "present"
    assert row["abs_item_id"] == "abs-2"
    assert row["bought_by"] == "alice"
    assert row["reserved_by"] is None
    assert "Arrived in Audiobookshelf (1)" in mailer.sent[0][1]


def test_second_user_following_same_author_gets_the_title_too(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, name="Agatha Christie", languages="german,english", owner="alice")
    products = auth_page()
    preorder = products[0]
    fake = FakeAudible([[preorder]], {preorder["asin"]: preorder})
    mailer = FakeMailer()
    first = run_scan(settings, now=T1, audible_factory=lambda region: fake, mailer=mailer)
    assert first.titles_new == 1

    add_watch(settings, name="Agatha Christie", languages="german,english", owner="bob")
    second = run_scan(settings, now=T2, audible_factory=lambda region: fake, mailer=mailer)
    assert second.titles_new == 0
    assert second.digest_sent is False
    conn = db.connect(settings.database_path)
    try:
        assert db.title_members(conn, preorder["asin"]) == ["alice", "bob"]
        assert [row["asin"] for row in db.list_titles(conn, owner="alice")] == [preorder["asin"]]
        assert [row["asin"] for row in db.list_titles(conn, owner="bob")] == [preorder["asin"]]
        bob_watch = db.list_watches(conn, owner="bob")[0]
        assert db.delete_watch(conn, int(bob_watch["id"]), owner="bob") is True
        assert db.title_members(conn, preorder["asin"]) == ["alice"]
        assert db.get_title(conn, preorder["asin"]) is not None
    finally:
        conn.close()


def test_watch_failure_alerts_only_after_threshold(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    watch_id = add_watch(settings, name="Zogarth", asin="B09MV5DTRC", languages="german")
    fake = FakeAudible(fail_search=True)
    mailer = FakeMailer()
    reports = [
        run_scan(settings, now=T1, audible_factory=lambda region: fake, mailer=mailer)
        for _ in range(4)
    ]
    assert [report.watches_failed for report in reports] == [1, 1, 1, 1]
    assert [report.error_mail_sent for report in reports] == [False, False, True, False]
    assert len(mailer.sent) == 1
    subject, body = mailer.sent[0]
    assert subject == "Audiobook watchlist scan problem: 1 failing watch"
    assert 'Author watch "Zogarth"' in body
    assert "search unavailable" in body
    watch = fetch_watch(settings, watch_id)
    assert watch["consecutive_failures"] == 4
    assert "search unavailable" in watch["last_error"]
    assert watch["last_scan_at"] is None


def test_watch_success_resets_failure_counter(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    watch_id = add_watch(settings, name="Zogarth", asin="B09MV5DTRC", languages="german")
    fake = FakeAudible(fail_search=True)
    mailer = FakeMailer()
    run_scan(settings, now=T1, audible_factory=lambda region: fake, mailer=mailer)
    run_scan(settings, now=T2, audible_factory=lambda region: fake, mailer=mailer)
    fake.fail_search = False
    fake.pages = [[]]
    report = run_scan(settings, now=T3, audible_factory=lambda region: fake, mailer=mailer)
    assert report.watches_failed == 0
    watch = fetch_watch(settings, watch_id)
    assert watch["consecutive_failures"] == 0
    assert watch["last_error"] is None
    assert watch["last_scan_at"] == "2026-12-27T06:30:00Z"
    assert mailer.sent == []


def test_abs_failure_is_visible_recorded_and_alerted(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    watch_id = add_watch(settings, name="Zogarth", asin="B09MV5DTRC", languages="german")
    abs_settings = settings.model_copy(
        update={"abs_base_url": "http://abs.example", "abs_api_key": "key", "abs_library": ""}
    )
    abs_client = FakeAbs(lib_error="connection refused")
    fake = FakeAudible()
    mailer = FakeMailer()
    reports = []
    for _ in range(4):
        reports.append(
            run_scan(
                abs_settings,
                now=T1,
                audible_factory=lambda region: fake,
                abs_client=abs_client,
                mailer=mailer,
            )
        )
    assert all("connection refused" in str(report.scan_error) for report in reports)
    assert all(report.watches_scanned == 0 for report in reports)
    assert [report.error_mail_sent for report in reports] == [False, False, True, False]
    assert len(mailer.sent) == 1
    assert mailer.sent[0][0] == "Audiobook watchlist scan problem: 1 failing watch"
    assert "- Scan: connection refused" in mailer.sent[0][1]
    assert "Scan problem: 1 failing watch" in mailer.html[0]
    assert "Scan: connection refused" in mailer.html[0]
    meta = fetch_meta(abs_settings)
    assert meta["scan_failures"] == "4"
    assert "connection refused" in meta["last_scan_error"]
    assert fake.search_calls == []
    assert fetch_watch(abs_settings, watch_id)["last_scan_at"] is None

    abs_client.lib_error = None
    recovered = run_scan(
        abs_settings,
        now=T2,
        audible_factory=lambda region: fake,
        abs_client=abs_client,
        mailer=mailer,
    )
    assert recovered.scan_error is None
    meta = fetch_meta(abs_settings)
    assert meta["scan_failures"] == "0"
    assert meta["last_scan_error"] == ""
    assert fetch_watch(abs_settings, watch_id)["last_scan_at"] == "2026-12-26T06:30:00Z"


def test_partial_abs_config_is_a_visible_scan_error(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    add_watch(settings)
    partial = settings.model_copy(update={"abs_base_url": "http://abs.example", "abs_api_key": ""})
    mailer = FakeMailer()
    report = run_scan(partial, now=T1, audible_factory=lambda region: FakeAudible(), mailer=mailer)
    assert report.scan_error is not None
    assert "ABS_BASE_URL and ABS_API_KEY" in report.scan_error
    assert mailer.sent == []


def test_mail_failure_keeps_digest_pending(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, languages="german,english")
    products = auth_page()
    preorder, old_christie = products[0], products[2]
    fake = FakeAudible([[old_christie, preorder]], {preorder["asin"]: preorder})
    failing_mailer = FakeMailer(fail=True)
    first = run_scan(settings, now=T1, audible_factory=lambda region: fake, mailer=failing_mailer)
    assert first.digest_sent is False
    assert first.mail_error == "smtp down"
    assert first.titles_new == 1
    row = fetch_title(settings, preorder["asin"])
    assert row["notified_at"] is None
    assert fetch_meta(settings)["last_mail_error"] == "smtp down"

    good_mailer = FakeMailer()
    second = run_scan(settings, now=T2, audible_factory=lambda region: fake, mailer=good_mailer)
    assert second.digest_sent is True
    assert len(good_mailer.sent) == 1
    assert good_mailer.sent[0][0] == "Audiobook watchlist: 1 new title"
    assert fetch_title(settings, preorder["asin"])["notified_at"] == "2026-12-26T06:30:00Z"
    assert fetch_meta(settings)["last_mail_error"] == ""
    assert fake.detail_calls == [preorder["asin"]]


def test_unconfigured_mailer_leaves_titles_pending(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, languages="german,english")
    products = auth_page()
    preorder = products[0]
    fake = FakeAudible([[preorder]], {preorder["asin"]: preorder})
    report = run_scan(
        settings,
        now=T1,
        audible_factory=lambda region: fake,
        mailer=FakeMailer(configured=False),
    )
    assert report.digest_sent is False
    assert report.mail_error is None
    assert fetch_title(settings, preorder["asin"])["notified_at"] is None


def test_paging_stops_on_old_page(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, name="Zogarth", asin="B09MV5DTRC", languages="german")
    paged = settings.model_copy(update={"audible_max_pages": 4})
    full_page = [
        product(f"B0PAGE{i:04d}", f"English Book {i}", "Zogarth", language="english")
        for i in range(49)
    ]
    full_page.append(
        product(
            "B0PAGE9999", "Old English Book", "Zogarth", language="english", release="2026-12-20"
        )
    )
    next_page = [product("B0PAGE0000", "Later Page", "Zogarth", language="english")]
    fake = FakeAudible([full_page, next_page], {})
    report = run_scan(paged, now=T1, audible_factory=lambda region: fake, mailer=FakeMailer())
    assert report.watches_scanned == 1
    assert fake.detail_calls == []
    assert len(fake.search_calls) == 1
    assert fetch_meta(paged)["last_scan_at"] == "2026-12-25T06:30:00Z"


def test_series_watch_ignores_other_series(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, kind="series", name="Primal Hunter", asin="B0F7587KQG", languages="german")
    other = product(
        "B0OTHER001",
        "Primal Hunter: English Edition",
        "Zogarth",
        language="english",
        release="2027-01-10",
        series_asin="B0OTHER001",
        sequence="1",
    )
    match = product(
        "B0TEST0001", "Primal Hunter 12: Ein LitRPG-Abenteuer (German Edition)", "Zogarth"
    )
    fake = FakeAudible([[other, match]], {match["asin"]: match})
    report = run_scan(settings, now=T1, audible_factory=lambda region: fake, mailer=FakeMailer())
    assert report.titles_new == 1
    assert fake.detail_calls == ["B0TEST0001"]
    assert fetch_title(settings, "B0OTHER001") is None
    row = fetch_title(settings, "B0TEST0001")
    assert row["series_asin"] == "B0F7587KQG" and row["sequence"] == "12"


def test_detail_failure_aborts_watch_without_partial_titles(tmp_path, settings: Settings) -> None:
    db.init_db(settings.database_path)
    watch_id = add_watch(
        settings, kind="series", name="Primal Hunter", asin="B0F7587KQG", languages="german"
    )
    first = product("B0TEST0001", "Primal Hunter 12", "Zogarth")
    second = product("B0TEST0002", "Primal Hunter 13", "Zogarth", sequence="13")
    fake = FakeAudible([[first, second]], {first["asin"]: first}, fail_detail={second["asin"]})
    mailer = FakeMailer()
    report = run_scan(settings, now=T1, audible_factory=lambda region: fake, mailer=mailer)
    assert report.watches_failed == 1
    assert report.titles_new == 0
    assert fake.detail_calls == ["B0TEST0001", "B0TEST0002"]
    assert fetch_title(settings, "B0TEST0001") is None
    watch = fetch_watch(settings, watch_id)
    assert watch["consecutive_failures"] == 1
    assert "detail failed for B0TEST0002" in watch["last_error"]
    assert mailer.sent == []


def test_push_notification_uses_stored_settings_and_records_success(
    tmp_path, settings: Settings, monkeypatch
) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, languages="german,english")
    conn = db.connect(settings.database_path)
    try:
        db.meta_set(conn, "setting.ntfy_enabled", "1")
        db.meta_set(conn, "setting.ntfy_url", "https://ntfy.example")
        db.meta_set(conn, "setting.ntfy_topic", "watchlist")
    finally:
        conn.close()
    products = auth_page()
    preorder = products[0]
    fake = FakeAudible([[preorder]], {preorder["asin"]: preorder})
    pushed: list[tuple[str, str]] = []

    def fake_send(settings_arg, title: str, message: str) -> None:
        pushed.append((title, message))

    monkeypatch.setattr("app.scanner.send_ntfy", fake_send)
    report = run_scan(settings, now=T1, audible_factory=lambda region: fake, mailer=FakeMailer())
    assert report.titles_new == 1
    assert report.scan_error is None
    assert len(pushed) == 1
    title, message = pushed[0]
    assert title == "Audiobook watchlist"
    assert "1 new title" in message
    assert "Poirot: Twelve New Mysteries" in message
    meta = fetch_meta(settings)
    assert meta["last_push_at"] == "2026-12-25T06:30:00Z"
    assert meta["last_push_error"] == ""


def test_push_failure_does_not_break_scan(tmp_path, settings: Settings, monkeypatch) -> None:
    db.init_db(settings.database_path)
    add_watch(settings, languages="german,english")
    products = auth_page()
    preorder = products[0]
    fake = FakeAudible([[preorder]], {preorder["asin"]: preorder})
    ntfy_settings = settings.model_copy(
        update={
            "ntfy_enabled": True,
            "ntfy_url": "https://ntfy.example",
            "ntfy_topic": "watchlist",
        }
    )

    def failing_send(settings_arg, title: str, message: str) -> None:
        raise NotifyError("ntfy down")

    monkeypatch.setattr("app.scanner.send_ntfy", failing_send)
    report = run_scan(
        ntfy_settings, now=T1, audible_factory=lambda region: fake, mailer=FakeMailer()
    )
    assert report.scan_error is None
    assert report.titles_new == 1
    meta = fetch_meta(ntfy_settings)
    assert meta["last_push_error"] == "ntfy down"
    assert meta["last_push_at"] == ""
    assert fetch_title(ntfy_settings, preorder["asin"])["state"] == "new"
