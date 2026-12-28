from __future__ import annotations

import threading
from datetime import date

import pytest

from app import db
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
    )
    assert db.insert_title(
        conn, info(asin), watch_id=watch_id, state="new", abs_item_id=None, notified_at=None, now=T0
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


def test_title_order_prefers_release_date_desc(conn) -> None:
    watch_id = db.create_watch(
        conn, kind="author", name="A", asin=None, region="de", languages="german", now=T0
    )
    early = info("B0TEST0002")
    later = info("B0TEST0003")
    early = early.__class__(
        **{**early.__dict__, "release_date": "2026-01-01", "is_preorder": False}
    )
    later = later.__class__(**{**later.__dict__, "release_date": "2027-01-01"})
    db.insert_title(
        conn, early, watch_id=watch_id, state="new", abs_item_id=None, notified_at=None, now=T0
    )
    db.insert_title(
        conn, later, watch_id=watch_id, state="new", abs_item_id=None, notified_at=None, now=T0
    )
    assert [row["asin"] for row in db.list_titles(conn)] == ["B0TEST0003", "B0TEST0002"]
    assert date.fromisoformat(db.list_titles(conn)[0]["release_date"]) > date(2026, 1, 1)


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
