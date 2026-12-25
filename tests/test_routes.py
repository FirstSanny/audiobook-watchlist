from __future__ import annotations

from datetime import UTC, date

from app import db
from app.audible import parse_product
from app.config import Settings
from app.main import next_scan_datetime
from tests.conftest import client_for, set_session

T0 = "2026-12-25T00:00:00Z"


def make_watch(
    settings: Settings,
    *,
    kind: str = "series",
    name: str = "Primal Hunter",
    asin: str | None = "B0F7587KQG",
    region: str = "de",
    languages: str = "german",
) -> int:
    conn = db.connect(settings.database_path)
    try:
        return db.create_watch(
            conn, kind=kind, name=name, asin=asin, region=region, languages=languages, now=T0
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
    authors: tuple[str, ...] = ("Zogarth",),
    release: str = "2027-03-01",
    owner: str = "alice",
    abs_item_id: str | None = None,
) -> None:
    info = parse_product(
        {
            "asin": asin,
            "title": title,
            "language": "german",
            "release_date": release,
            "authors": [{"name": author} for author in authors],
            "series": [{"asin": "B0F7587KQG", "title": "Primal Hunter", "sequence": "12"}],
        },
        region="de",
        today=date(2026, 12, 25),
    )
    conn = db.connect(settings.database_path)
    try:
        db.insert_title(
            conn,
            info,
            watch_id=watch_id,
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


def test_index_lists_titles_tabs_and_links(settings: Settings) -> None:
    active = settings.model_copy(update={"abs_base_url": "https://abs.example.com"})
    with client_for(active, user="alice", csrf="tok") as client:
        watch_id = make_watch(active)
        make_title(active, "B0TEST0001", watch_id=watch_id, state="new", title="New Book")
        make_title(active, "B0TEST0002", watch_id=watch_id, state="reserved", title="Reserved Book")
        make_title(
            active,
            "B0TEST0003",
            watch_id=watch_id,
            state="present",
            title="Present Book",
            abs_item_id="abs-42",
        )
        page = client.get("/")
        assert page.status_code == 200
        assert "New Book" in page.text and "Reserved Book" in page.text
        assert "Present Book" in page.text
        assert "reserved by alice" in page.text
        assert "Open in Audiobookshelf" in page.text
        assert "https://abs.example.com/item/abs-42" in page.text
        assert "https://www.audible.de/pd/B0TEST0001" in page.text
        assert "Add a watch" in page.text
        assert "Active" in page.text

        new_page = client.get("/?state=new")
        assert "New Book" in new_page.text
        assert "Reserved Book" not in new_page.text
        assert "Present Book" not in new_page.text

        reserved_page = client.get("/?state=reserved")
        assert "Reserved Book" in reserved_page.text
        assert "New Book" not in reserved_page.text
        assert "Release reservation" in reserved_page.text
        assert "Mark as bought" in reserved_page.text
        assert "Reserve (I&#39;ll buy it)" not in reserved_page.text

        present_page = client.get("/?state=present")
        assert "Present Book" in present_page.text
        assert "Open in Audiobookshelf" in present_page.text


def test_index_escapes_user_and_catalogue_content(settings: Settings) -> None:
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
            state="reserved",
            owner="<b>mallory</b>",
        )
        page = client.get("/")
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page.text
    assert "<img src=x onerror=alert(1)>" not in page.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in page.text
    assert "<b>mallory</b>" not in page.text
    assert "&lt;b&gt;mallory&lt;/b&gt;" in page.text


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
        page = client.get("/?state=ignored")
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
