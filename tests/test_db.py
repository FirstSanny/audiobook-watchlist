from __future__ import annotations

import sqlite3
import threading
from datetime import date

import pytest

from app import db
from app.abs_client import build_abs_index, find_abs_item
from app.audible import ProductInfo

T0 = "2026-12-25T00:00:00Z"


def info(asin: str = "B0TEST0001") -> ProductInfo:
    return ProductInfo(
        asin=asin,
        title="Primal Hunter 12",
        subtitle=None,
        authors=("Zogarth",),
        series_name="Primal Hunter",
        series_asin="B0F7587KQG",
        sequence="12",
        language="german",
        release_date="2027-03-01",
        is_preorder=True,
        cover_url=None,
        audible_url=f"https://www.audible.de/pd/{asin}",
    )


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "watchlist.db"
    db.init_db(path)
    connection = db.connect(path)
    yield connection
    connection.close()


def seed_watch_and_title(conn, asin: str = "B0TEST0001") -> int:
    watch_id = db.create_watch(
        conn,
        kind="series",
        name="Primal Hunter",
        asin="B0F7587KQG",
        region="de",
        languages="german",
        now=T0,
        owner="alice",
    )
    assert db.insert_title(
        conn,
        info(asin),
        watch_id=watch_id,
        owner="alice",
        state="new",
        abs_item_id=None,
        notified_at=None,
        now=T0,
    )
    return watch_id


def test_state_transitions_and_ownership(conn) -> None:
    seed_watch_and_title(conn)
    asin = "B0TEST0001"
    first = db.reserve_title(conn, asin, "alice", T0)
    assert first.status == "reserved" and first.reserved_by == "alice"
    second = db.reserve_title(conn, asin, "bob", T0)
    assert second.status == "conflict" and second.reserved_by == "alice"
    assert db.release_title(conn, asin, "bob", T0) is False
    assert db.mark_bought(conn, asin, "bob", T0) is False
    assert db.ignore_title(conn, asin, "bob", T0) is False
    assert db.release_title(conn, asin, "alice", T0) is True
    assert db.get_title(conn, asin)["state"] == "new"

    assert db.reserve_title(conn, asin, "alice", T0).status == "reserved"
    assert db.mark_bought(conn, asin, "alice", T0) is True
    row = db.get_title(conn, asin)
    assert row["state"] == "bought"
    assert row["bought_by"] == "alice"
    assert row["reserved_by"] is None
    assert db.ignore_title(conn, asin, "bob", T0) is False

    assert db.mark_present(conn, asin, "abs-1", T0) is True
    row = db.get_title(conn, asin)
    assert row["state"] == "present"
    assert row["abs_item_id"] == "abs-1"
    assert row["notified_at"] is None
    assert row["bought_by"] == "alice"
    db.mark_notified(conn, "2026-12-25T01:00:00Z")
    assert db.mark_present(conn, asin, "abs-2", T0) is False
    row = db.get_title(conn, asin)
    assert row["abs_item_id"] == "abs-2"
    assert row["notified_at"] == "2026-12-25T01:00:00Z"


def test_ignore_and_missing_paths(conn) -> None:
    seed_watch_and_title(conn)
    asin = "B0TEST0001"
    assert db.ignore_title(conn, asin, "alice", T0) is True
    row = db.get_title(conn, asin)
    assert row["state"] == "ignored" and row["ignored_by"] == "alice"
    assert db.reserve_title(conn, asin, "bob", T0).status == "ignored"
    assert db.mark_present(conn, asin, "abs-1", T0) is False
    assert db.get_title(conn, asin)["state"] == "ignored"
    missing = db.reserve_title(conn, "B0MISSING1", "bob", T0)
    assert missing.status == "missing"
    assert db.ignore_title(conn, "B0MISSING1", "bob", T0) is False
    assert db.mark_present(conn, "B0MISSING1", "abs-x", T0) is False


def test_parallel_reservation_has_exactly_one_winner(tmp_path) -> None:
    path = tmp_path / "watchlist.db"
    db.init_db(path)
    setup = db.connect(path)
    seed_watch_and_title(setup)
    setup.close()

    workers = 12
    barrier = threading.Barrier(workers)
    results: list[db.ReserveResult] = []
    lock = threading.Lock()

    def reserve(username: str) -> None:
        connection = db.connect(path)
        try:
            barrier.wait(timeout=5)
            result = db.reserve_title(connection, "B0TEST0001", username, T0)
        finally:
            connection.close()
        with lock:
            results.append(result)

    threads = [
        threading.Thread(target=reserve, args=(f"user-{index}",)) for index in range(workers)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    winners = [result for result in results if result.status == "reserved"]
    conflicts = [result for result in results if result.status == "conflict"]
    assert len(winners) == 1
    assert len(conflicts) == workers - 1
    winner = winners[0].reserved_by
    assert all(result.reserved_by == winner for result in conflicts)
    conn = db.connect(path)
    try:
        row = db.get_title(conn, "B0TEST0001")
    finally:
        conn.close()
    assert row["state"] == "reserved"
    assert row["reserved_by"] == winner


def test_delete_watch_cascades_to_titles(conn) -> None:
    watch_id = seed_watch_and_title(conn)
    assert db.delete_watch(conn, watch_id) is True
    assert db.delete_watch(conn, watch_id) is False
    assert db.get_title(conn, "B0TEST0001") is None
    assert db.list_titles(conn) == []


def test_watch_failure_counter_and_success_reset(conn) -> None:
    watch_id = seed_watch_and_title(conn)
    assert db.record_watch_failure(conn, watch_id, "boom") == 1
    assert db.record_watch_failure(conn, watch_id, "boom again") == 2
    row = db.get_watch(conn, watch_id)
    assert row["last_error"] == "boom again"
    db.record_watch_success(conn, watch_id, T0)
    row = db.get_watch(conn, watch_id)
    assert row["consecutive_failures"] == 0
    assert row["last_error"] is None
    assert row["last_scan_at"] == T0


def test_meta_roundtrip(conn) -> None:
    assert db.meta_get(conn, "scan_failures") == "0"
    assert db.meta_get(conn, "unknown") == ""
    db.meta_set(conn, "last_digest_at", T0)
    assert db.all_meta(conn)["last_digest_at"] == T0


def test_abs_index_snapshot_roundtrip(conn) -> None:
    index = build_abs_index(
        [
            {
                "id": "abs-1",
                "media": {
                    "metadata": {
                        "asin": "B0TEST0001",
                        "title": "Primal Hunter 12",
                        "authors": [{"name": "Zogarth"}],
                    }
                },
            },
            {
                "id": "abs-2",
                "media": {"metadata": {"title": "Title Match", "authorName": "Alice Author"}},
            },
        ]
    )
    db.replace_abs_index(conn, index, T0)
    loaded = db.load_abs_index(conn)
    assert loaded.by_asin == {"B0TEST0001": "abs-1"}
    assert find_abs_item(loaded, asin="B0TEST0001", title="Other", authors=[]) == "abs-1"
    assert find_abs_item(loaded, asin="", title="Title Match", authors=["Alice Author"]) == "abs-2"

    db.replace_abs_index(conn, build_abs_index([]), "2026-12-26T00:00:00Z")
    empty = db.load_abs_index(conn)
    assert empty.by_asin == {} and empty.items == ()


def test_release_due_preorders_marks_once_and_skips_ignored(conn) -> None:
    watch_id = seed_watch_and_title(conn)
    assert db.pending_released_titles(conn) == []
    assert db.release_due_preorders(conn, "2027-02-28", T0) == 0
    row = db.get_title(conn, "B0TEST0001")
    assert row["is_preorder"] == 1 and row["released_at"] is None

    assert db.release_due_preorders(conn, "2027-03-01", T0) == 1
    row = db.get_title(conn, "B0TEST0001")
    assert row["is_preorder"] == 0
    assert row["released_at"] == T0
    assert row["released_notified_at"] is None
    pending = db.pending_released_titles(conn)
    assert [item["asin"] for item in pending] == ["B0TEST0001"]

    db.mark_notified(conn, "2026-12-25T01:00:00Z")
    db.mark_released_notified(conn, "2026-12-25T01:00:00Z")
    assert db.pending_released_titles(conn) == []
    assert db.get_title(conn, "B0TEST0001")["released_notified_at"] == "2026-12-25T01:00:00Z"

    # Present or ignored titles drop the preorder flag without a new-availability alert.
    second_watch = db.create_watch(
        conn,
        kind="author",
        name="A",
        asin=None,
        region="de",
        languages="german",
        now=T0,
        owner="alice",
    )
    ignored = info("B0TEST0002")
    db.insert_title(
        conn,
        ignored,
        watch_id=second_watch,
        owner="alice",
        state="new",
        abs_item_id=None,
        notified_at=None,
        now=T0,
    )
    assert db.ignore_title(conn, "B0TEST0002", "alice", T0) is True
    assert db.release_due_preorders(conn, "2027-03-01", T0) == 0
    ignored_row = db.get_title(conn, "B0TEST0002")
    assert ignored_row["is_preorder"] == 0 and ignored_row["released_at"] is None
    assert watch_id != second_watch


def test_title_order_prefers_release_date_desc(conn) -> None:
    watch_id = db.create_watch(
        conn,
        kind="author",
        name="A",
        asin=None,
        region="de",
        languages="german",
        now=T0,
        owner="alice",
    )
    early = info("B0TEST0002")
    later = info("B0TEST0003")
    early = early.__class__(
        **{**early.__dict__, "release_date": "2026-01-01", "is_preorder": False}
    )
    later = later.__class__(**{**later.__dict__, "release_date": "2027-01-01"})
    db.insert_title(
        conn,
        early,
        watch_id=watch_id,
        owner="alice",
        state="new",
        abs_item_id=None,
        notified_at=None,
        now=T0,
    )
    db.insert_title(
        conn,
        later,
        watch_id=watch_id,
        owner="alice",
        state="new",
        abs_item_id=None,
        notified_at=None,
        now=T0,
    )
    assert [row["asin"] for row in db.list_titles(conn)] == ["B0TEST0003", "B0TEST0002"]
    assert date.fromisoformat(db.list_titles(conn)[0]["release_date"]) > date(2026, 1, 1)


def test_init_db_migrates_old_watches_table_to_allow_narrator_and_manual(tmp_path) -> None:
    path = tmp_path / "old.db"
    old_schema = db.SCHEMA.replace(
        "('author', 'series', 'narrator', 'manual')", "('author', 'series')"
    )
    assert old_schema != db.SCHEMA
    raw = sqlite3.connect(path)
    try:
        raw.executescript(old_schema)
        raw.execute(
            "INSERT INTO watches (id, kind, name, asin, region, languages, active,"
            " created_at, last_scan_at, last_error, consecutive_failures)"
            " VALUES (5, 'author', 'Zogarth', NULL, 'de', 'german', 1, ?, ?, 'boom', 2)",
            (T0, T0),
        )
        raw.execute(
            "INSERT INTO titles (asin, watch_id, title, audible_url, first_seen_at,"
            " updated_at) VALUES ('B0OLD00001', 5, 'Old Book',"
            " 'https://www.audible.de/pd/B0OLD00001', ?, ?)",
            (T0, T0),
        )
        raw.commit()
    finally:
        raw.close()

    db.init_db(path)

    conn = db.connect(path)
    try:
        table_sql = str(
            conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'watches'"
            ).fetchone()["sql"]
        )
        assert "'narrator'" in table_sql
        assert "'manual'" in table_sql
        old = db.get_watch(conn, 5)
        assert old is not None
        assert old["name"] == "Zogarth"
        assert old["last_error"] == "boom"
        assert old["consecutive_failures"] == 2
        assert db.get_title(conn, "B0OLD00001") is not None
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        narrator_id = db.create_watch(
            conn,
            kind="narrator",
            name="David Nathan",
            asin=None,
            region="de",
            languages="german",
            now=T0,
            owner="alice",
        )
        assert narrator_id != 5
        assert db.get_watch(conn, narrator_id)["kind"] == "narrator"
        assert db.delete_watch(conn, 5) is True
        assert db.get_title(conn, "B0OLD00001") is None
    finally:
        conn.close()


def test_manual_watch_is_hidden_and_protected(conn) -> None:
    manual_id = db.get_or_create_manual_watch(
        conn, region="de", languages="german", now=T0, owner="alice"
    )
    second = db.get_or_create_manual_watch(
        conn, region="de", languages="german", now=T0, owner="alice"
    )
    assert second == manual_id
    other_manual = db.get_or_create_manual_watch(
        conn, region="de", languages="german", now=T0, owner="bob"
    )
    assert other_manual != manual_id
    assert db.list_watches(conn) == []
    assert db.list_watches(conn, include_manual=True, owner="alice")[0]["id"] == manual_id
    all_watches = db.list_watches(conn, include_manual=True)
    assert [(row["kind"], row["active"]) for row in all_watches if row["owner"] == "alice"] == [
        ("manual", 0)
    ]
    assert db.set_watch_active(conn, manual_id, True) is False
    assert (
        db.update_watch(
            conn,
            manual_id,
            kind="author",
            name="Changed",
            asin=None,
            region="de",
            languages="german",
        )
        is False
    )
    assert (
        db.insert_title(
            conn,
            info("B0MAN00001"),
            watch_id=manual_id,
            owner="alice",
            state="new",
            abs_item_id=None,
            notified_at=None,
            now=T0,
        )
        is True
    )
    assert db.reserve_title(conn, "B0MAN00001", "alice", T0).status == "reserved"
    assert db.delete_watch(conn, manual_id) is False
    assert db.get_title(conn, "B0MAN00001") is not None


def test_find_watch_matches_kind_name_and_asin(conn) -> None:
    watch_id = seed_watch_and_title(conn)
    found = db.find_watch(conn, kind="series", name="  primal   hunter ", asin="b0f7587kqg")
    assert found is not None and found["id"] == watch_id
    assert db.find_watch(conn, kind="series", name="Primal Hunter", asin="B0OTHER001") is None
    assert db.find_watch(conn, kind="author", name="Primal Hunter", asin="B0F7587KQG") is None
    author_id = db.create_watch(
        conn,
        kind="author",
        name="Zogarth",
        asin=None,
        region="de",
        languages="german",
        now=T0,
        owner="alice",
    )
    assert db.find_watch(conn, kind="author", name="zogarth", asin=None)["id"] == author_id
    assert db.find_watch(conn, kind="author", name="Zogarth", asin="B000ASIN00") is None


def test_user_roles_and_login_upsert(conn) -> None:
    assert db.count_admins(conn) == 0
    assert db.upsert_login(conn, "alice", T0) == "admin"
    assert db.upsert_login(conn, "bob", "2026-12-26T00:00:00Z") == "user"
    bob = db.get_user(conn, "bob")
    assert bob is not None and bob["last_login_at"] == "2026-12-26T00:00:00Z"
    assert db.upsert_login(conn, "alice", "2026-12-27T00:00:00Z") == "admin"
    assert db.get_user(conn, "alice")["last_login_at"] == "2026-12-27T00:00:00Z"
    assert db.set_user_role(conn, "bob", "admin") is True
    assert db.count_admins(conn) == 2
    assert [row["username"] for row in db.list_users(conn)] == ["alice", "bob"]
    assert db.set_user_role(conn, "bob", "boss") is False
    assert db.set_user_role(conn, "ghost", "admin") is False
    assert db.upsert_login(conn, "carol", T0, admin=True) == "admin"
    assert db.get_user(conn, "ghost") is None


def test_list_titles_and_watches_are_scoped_to_owner(conn) -> None:
    alice_watch = db.create_watch(
        conn,
        kind="author",
        name="Zogarth",
        asin=None,
        region="de",
        languages="german",
        now=T0,
        owner="alice",
    )
    bob_watch = db.create_watch(
        conn,
        kind="author",
        name="Zogarth",
        asin=None,
        region="de",
        languages="german",
        now=T0,
        owner="bob",
    )
    assert [row["owner"] for row in db.list_watches(conn)] == ["alice", "bob"]
    assert [row["owner"] for row in db.list_watches(conn, owner="bob")] == ["bob"]
    assert db.find_watch(conn, kind="author", name="Zogarth", owner="alice")["id"] == alice_watch
    assert db.find_watch(conn, kind="author", name="Zogarth", owner="bob")["id"] == bob_watch
    assert db.find_watch(conn, kind="author", name="Zogarth", owner="carol") is None
    assert db.set_watch_active(conn, alice_watch, False, owner="bob") is False
    assert db.get_watch(conn, alice_watch)["active"] == 1
    assert (
        db.update_watch(
            conn,
            alice_watch,
            kind="author",
            name="Changed",
            asin=None,
            region="de",
            languages="german",
            owner="bob",
        )
        is False
    )
    assert db.delete_watch(conn, alice_watch, owner="bob") is False
    assert db.get_watch(conn, alice_watch) is not None

    assert db.insert_title(
        conn,
        info("B0TEST0001"),
        watch_id=alice_watch,
        owner="alice",
        state="new",
        abs_item_id=None,
        notified_at=None,
        now=T0,
    )
    assert [row["asin"] for row in db.list_titles(conn, owner="alice")] == ["B0TEST0001"]
    assert db.list_titles(conn, owner="bob") == []
    assert db.list_titles(conn) != []
    assert db.is_title_member(conn, "alice", "B0TEST0001") is True
    assert db.is_title_member(conn, "bob", "B0TEST0001") is False
    assert db.known_asins(conn, owner="alice") == {"B0TEST0001"}
    assert db.known_asins(conn, owner="bob") == set()
    assert db.add_title_member(conn, "bob", "B0TEST0001", bob_watch, T0) is True
    assert db.add_title_member(conn, "bob", "B0TEST0001", bob_watch, T0) is False
    assert db.title_members(conn, "B0TEST0001") == ["alice", "bob"]
    assert [row["asin"] for row in db.list_titles(conn, owner="bob")] == ["B0TEST0001"]


def test_delete_watch_keeps_titles_shared_with_another_user(conn) -> None:
    alice_watch = db.create_watch(
        conn,
        kind="author",
        name="Zogarth",
        asin=None,
        region="de",
        languages="german",
        now=T0,
        owner="alice",
    )
    bob_watch = db.create_watch(
        conn,
        kind="author",
        name="Zogarth",
        asin=None,
        region="de",
        languages="german",
        now=T0,
        owner="bob",
    )
    assert db.insert_title(
        conn,
        info("B0TEST0001"),
        watch_id=alice_watch,
        owner="alice",
        state="new",
        abs_item_id=None,
        notified_at=None,
        now=T0,
    )
    assert db.add_title_member(conn, "bob", "B0TEST0001", bob_watch, T0) is True
    assert db.delete_watch(conn, alice_watch, owner="alice") is True
    assert db.get_title(conn, "B0TEST0001") is not None
    assert db.list_titles(conn, owner="alice") == []
    assert [row["asin"] for row in db.list_titles(conn, owner="bob")] == ["B0TEST0001"]
    assert db.get_title(conn, "B0TEST0001")["watch_id"] == bob_watch
    assert db.delete_watch(conn, bob_watch, owner="bob") is True
    assert db.get_title(conn, "B0TEST0001") is None
    assert db.title_members(conn, "B0TEST0001") == []
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_init_db_adds_watch_owner_and_backfills_memberships(tmp_path) -> None:
    path = tmp_path / "old.db"
    old_schema = db.SCHEMA.replace("    owner TEXT NOT NULL DEFAULT '',\n", "")
    assert old_schema != db.SCHEMA
    raw = sqlite3.connect(path)
    try:
        raw.executescript(old_schema)
        raw.execute(
            "INSERT INTO users (username, role, created_at) VALUES ('root', 'admin', ?)", (T0,)
        )
        raw.execute(
            "INSERT INTO watches (id, kind, name, asin, region, languages, active, created_at)"
            " VALUES (5, 'author', 'Zogarth', NULL, 'de', 'german', 1, ?)",
            (T0,),
        )
        raw.execute(
            "INSERT INTO titles (asin, watch_id, title, audible_url, first_seen_at,"
            " updated_at) VALUES ('B0OLD00001', 5, 'Old Book',"
            " 'https://www.audible.de/pd/B0OLD00001', ?, ?)",
            (T0, T0),
        )
        raw.commit()
    finally:
        raw.close()

    db.init_db(path)

    conn = db.connect(path)
    try:
        assert db.get_watch(conn, 5)["owner"] == "root"
        assert db.is_title_member(conn, "root", "B0OLD00001") is True
        assert [row["asin"] for row in db.list_titles(conn, owner="root")] == ["B0OLD00001"]
        assert db.get_title(conn, "B0OLD00001")["rating_average"] is None
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()
