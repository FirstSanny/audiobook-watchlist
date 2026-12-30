from __future__ import annotations

from typing import Any

from app import db
from app.config import Settings
from tests.conftest import client_for

T0 = "2026-12-25T00:00:00Z"


def make_watch(
    settings: Settings,
    *,
    kind: str = "author",
    name: str = "Zogarth",
    asin: str | None = None,
    region: str = "de",
    languages: str = "german,english",
    owner: str = "alice",
) -> int:
    db.init_db(settings.database_path)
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


def get_watch(settings: Settings, watch_id: int) -> Any:
    conn = db.connect(settings.database_path)
    try:
        return db.get_watch(conn, watch_id)
    finally:
        conn.close()


def test_edit_page_prefills_author_watch(settings: Settings) -> None:
    watch_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
    with client_for(settings, user="alice", csrf="tok") as client:
        page = client.get(f"/watches/{watch_id}/edit")
    assert page.status_code == 200
    assert "Edit watch" in page.text
    assert f'action="/watches/{watch_id}/update"' in page.text
    assert 'name="csrf" value="tok"' in page.text
    assert 'value="Zogarth"' in page.text
    assert 'value="author" selected' in page.text
    assert 'name="asin" value=""' in page.text
    assert 'name="region" value="de"' in page.text
    assert 'name="languages" value="german,english"' in page.text


def test_edit_page_prefills_narrator_and_series_watches(settings: Settings) -> None:
    narrator_id = make_watch(settings, kind="narrator", name="David Nathan", asin=None)
    series_id = make_watch(
        settings,
        kind="series",
        name="Primal Hunter",
        asin="B0F7587KQG",
        region="us",
        languages="english",
    )
    with client_for(settings, user="alice", csrf="tok") as client:
        narrator = client.get(f"/watches/{narrator_id}/edit")
        series = client.get(f"/watches/{series_id}/edit")
    assert 'value="narrator" selected' in narrator.text
    assert 'value="David Nathan"' in narrator.text
    assert 'value="series" selected' in series.text
    assert 'name="asin" value="B0F7587KQG"' in series.text
    assert 'name="region" value="us"' in series.text
    assert 'name="languages" value="english"' in series.text


def test_watched_cards_link_to_edit(settings: Settings) -> None:
    watch_id = make_watch(settings)
    with client_for(settings, user="alice", csrf="tok") as client:
        page = client.get("/watched")
    assert f'href="/watches/{watch_id}/edit"' in page.text
    assert ">Edit</a>" in page.text


def test_update_watch_changes_fields_and_keeps_scan_state(settings: Settings) -> None:
    watch_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
    conn = db.connect(settings.database_path)
    try:
        db.set_watch_active(conn, watch_id, False)
        db.record_watch_success(conn, watch_id, T0)
        db.record_watch_failure(conn, watch_id, "old error")
    finally:
        conn.close()
    with client_for(settings, user="alice", csrf="tok") as client:
        response = client.post(
            f"/watches/{watch_id}/update",
            data={
                "csrf": "tok",
                "kind": "series",
                "name": "Primal Hunter",
                "asin": "b0f7587kqg",
                "region": "US",
                "languages": "english, german, german",
                "next": "/watched",
            },
            follow_redirects=False,
        )
        page = client.get("/watched")
    assert response.status_code == 303
    assert response.headers["location"] == "/watched"
    assert "Watch updated." in page.text
    row = get_watch(settings, watch_id)
    assert row["kind"] == "series"
    assert row["name"] == "Primal Hunter"
    assert row["asin"] == "B0F7587KQG"
    assert row["region"] == "us"
    assert row["languages"] == "english,german"
    assert row["active"] == 0
    assert row["last_scan_at"] == T0
    assert row["last_error"] == "old error"
    assert row["consecutive_failures"] == 1


def test_update_watch_redirects_to_next(settings: Settings) -> None:
    watch_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
    with client_for(settings, user="alice", csrf="tok") as client:
        response = client.post(
            f"/watches/{watch_id}/update",
            data={
                "csrf": "tok",
                "kind": "author",
                "name": "Zogarth",
                "asin": "",
                "region": "de",
                "languages": "german",
                "next": "/authors/Zogarth",
            },
            follow_redirects=False,
        )
        unsafe = client.post(
            f"/watches/{watch_id}/update",
            data={
                "csrf": "tok",
                "kind": "author",
                "name": "Zogarth",
                "asin": "",
                "region": "de",
                "languages": "german",
                "next": "//evil.example/path",
            },
            follow_redirects=False,
        )
    assert response.status_code == 303
    assert response.headers["location"] == "/authors/Zogarth"
    assert unsafe.status_code == 303
    assert unsafe.headers["location"] == "/watched"


def test_update_watch_validation_keeps_old_values(settings: Settings) -> None:
    watch_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
    original = {
        "kind": "author",
        "name": "Zogarth",
        "asin": None,
        "region": "de",
        "languages": "german,english",
    }
    cases = [
        (
            {
                "kind": "podcast",
                "name": "New Name",
                "asin": "",
                "region": "de",
                "languages": "german",
            },
            "Choose author, narrator or series.",
        ),
        (
            {"kind": "author", "name": "", "asin": "", "region": "de", "languages": "german"},
            "Enter a name (at most 200 characters).",
        ),
        (
            {
                "kind": "author",
                "name": "New Name",
                "asin": "bad",
                "region": "de",
                "languages": "german",
            },
            "ASIN must be 10 letters or digits.",
        ),
        (
            {
                "kind": "series",
                "name": "New Name",
                "asin": "",
                "region": "de",
                "languages": "german",
            },
            "A series watch needs the series ASIN.",
        ),
        (
            {
                "kind": "author",
                "name": "New Name",
                "asin": "",
                "region": "d",
                "languages": "german",
            },
            "Region must be a short code such as de, uk or us.",
        ),
        (
            {
                "kind": "author",
                "name": "New Name",
                "asin": "",
                "region": "de",
                "languages": "<script>",
            },
            "Languages must be comma-separated words such as german,english.",
        ),
        (
            {"kind": "author", "name": "New Name", "asin": "", "region": "de", "languages": ",,,"},
            "Enter at least one language.",
        ),
    ]
    with client_for(settings, user="alice", csrf="tok") as client:
        for form, message in cases:
            response = client.post(
                f"/watches/{watch_id}/update",
                data={"csrf": "tok", "next": "/watched", **form},
                follow_redirects=False,
            )
            assert response.status_code == 303, form
            assert response.headers["location"] == f"/watches/{watch_id}/edit"
            page = client.get(f"/watches/{watch_id}/edit")
            assert message in page.text, form
            assert 'value="Zogarth"' in page.text
            row = get_watch(settings, watch_id)
            for key, value in original.items():
                assert row[key] == value, (form, key)


def test_edit_and_update_missing_watch_flash_not_found(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        edit = client.get("/watches/999/edit", follow_redirects=False)
        assert edit.status_code == 303
        assert edit.headers["location"] == "/watched"
        edit_page = client.get("/watched")
        assert "Watch not found." in edit_page.text

        update = client.post(
            "/watches/999/update",
            data={
                "csrf": "tok",
                "kind": "author",
                "name": "Zogarth",
                "asin": "",
                "region": "de",
                "languages": "german",
            },
            follow_redirects=False,
        )
        assert update.status_code == 303
        assert update.headers["location"] == "/watched"
        update_page = client.get("/watched")
        assert "Watch not found." in update_page.text


def test_update_watch_requires_csrf(settings: Settings) -> None:
    watch_id = make_watch(settings)
    with client_for(settings, user="alice", csrf="tok") as client:
        response = client.post(
            f"/watches/{watch_id}/update",
            data={
                "kind": "author",
                "name": "Changed",
                "asin": "",
                "region": "de",
                "languages": "german",
            },
        )
    assert response.status_code == 400
    assert get_watch(settings, watch_id)["name"] == "Zogarth"


def test_edit_page_respects_next_query(settings: Settings) -> None:
    watch_id = make_watch(settings)
    with client_for(settings, user="alice", csrf="tok") as client:
        page = client.get(f"/watches/{watch_id}/edit?next=/watched")
        hostile = client.get(f"/watches/{watch_id}/edit?next=//evil.example")
    assert 'name="next" value="/watched"' in page.text
    assert 'name="next" value="/watched"' in hostile.text
