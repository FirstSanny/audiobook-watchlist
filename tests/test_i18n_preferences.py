from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

from app import db
from app.config import Settings
from app.i18n import TRANSLATIONS, translate, translate_plural
from tests.conftest import client_for

T0 = "2026-12-25T00:00:00Z"


def add_user(
    settings: Settings,
    username: str,
    role: str = "user",
    *,
    language: str | None = None,
    languages: str | None = None,
) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        actual = db.upsert_login(conn, username, T0)
        if actual != role:
            db.set_user_role(conn, username, role)
        if language is not None or languages is not None:
            db.set_user_preferences(
                conn,
                username,
                language=language or "",
                audiobook_languages=languages or "",
            )
    finally:
        conn.close()


def user_preferences(settings: Settings, username: str) -> dict[str, str]:
    conn = db.connect(settings.database_path)
    try:
        return db.get_user_preferences(conn, username)
    finally:
        conn.close()


def watches(settings: Settings) -> list[dict[str, object]]:
    conn = db.connect(settings.database_path)
    try:
        return [dict(row) for row in db.list_watches(conn)]
    finally:
        conn.close()


def test_translate_helpers_cover_english_german_and_placeholders() -> None:
    assert translate("New", "en") == "New"
    assert translate("New", "de") == "Neu"
    assert translate("Unknown text", "de") == "Unknown text"
    assert translate("{count} sessions", "de", count=3) == "3 Sitzungen"
    # Missing formatting values never crash a page.
    assert translate("{count} sessions", "de") == "{count} Sitzungen"
    assert translate_plural("Series", "de", 1) == "Serie"
    assert translate_plural("Series", "de", 2) == "Serien"
    assert translate_plural("Series", "en", 2) == "Series"


def test_every_template_translation_key_has_a_german_entry() -> None:
    root = Path(__file__).resolve().parents[1] / "app" / "templates"
    pattern = re.compile(r"\bt\(\s*(['\"])(.+?)\1", re.S)
    missing: set[str] = set()
    for path in sorted(root.glob("*.html")):
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            key = match.group(2)
            if key not in TRANSLATIONS:
                missing.add(key)
    assert missing == set()


def test_init_db_migrates_existing_users_table_with_preference_columns(tmp_path) -> None:
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    try:
        raw.execute(
            "CREATE TABLE users ("
            " username TEXT PRIMARY KEY,"
            " role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user')),"
            " created_at TEXT NOT NULL,"
            " last_login_at TEXT"
            ")"
        )
        raw.execute(
            "INSERT INTO users (username, role, created_at, last_login_at)"
            " VALUES ('alice', 'admin', ?, ?)",
            (T0, T0),
        )
        raw.commit()
    finally:
        raw.close()

    db.init_db(path)

    conn = db.connect(path)
    try:
        columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(users)")}
        assert {"language", "audiobook_languages"} <= columns
        alice = db.get_user(conn, "alice")
        assert alice is not None
        assert alice["role"] == "admin"
        assert alice["language"] is None
        assert alice["audiobook_languages"] is None
        assert db.get_user_preferences(conn, "alice") == {
            "language": "",
            "audiobook_languages": "",
        }
        assert db.set_user_preferences(
            conn, "alice", language="de", audiobook_languages="german,english"
        )
        assert db.get_user_preferences(conn, "alice") == {
            "language": "de",
            "audiobook_languages": "german,english",
        }
        assert (
            db.set_user_preferences(conn, "ghost", language="de", audiobook_languages="german")
            is False
        )
    finally:
        conn.close()


def test_preferences_roundtrip_saves_language_and_sorted_audiobook_languages(
    settings: Settings,
) -> None:
    add_user(settings, "root", "admin")
    add_user(settings, "bob", "user")

    with client_for(settings, user="bob", csrf="tok") as client:
        page = client.get("/preferences")
        assert page.status_code == 200
        assert 'action="/preferences"' in page.text
        assert 'name="language"' in page.text
        assert 'name="languages"' in page.text
        assert 'value="german"' in page.text
        assert 'value="japanese"' in page.text
        assert 'value="de"' in page.text

        response = client.post(
            "/preferences",
            data={
                "csrf": "tok",
                "language": "de",
                "languages": ["polish", "english", "german", "english"],
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/preferences?tab=language"

        saved = client.get("/preferences")
        assert saved.status_code == 200
        assert '<html lang="de">' in saved.text
        assert "Einstellungen gespeichert." in saved.text
        assert "App-Sprache" in saved.text
        assert "Hörbuchsprachen" in saved.text
        assert 'value="english" checked' in saved.text
        assert 'value="german" checked' in saved.text
        assert 'value="polish" checked' in saved.text
        assert 'value="french" checked' not in saved.text
        assert '<option value="de" selected>' in saved.text

    assert user_preferences(settings, "bob") == {
        "language": "de",
        "audiobook_languages": "english,german,polish",
    }


def test_english_is_the_default_ui_language(settings: Settings) -> None:
    add_user(settings, "alice", "user")

    with client_for(settings, user="alice", csrf="tok") as client:
        home = client.get("/")
        assert home.status_code == 200
        assert '<html lang="en">' in home.text
        assert "New on Audible" in home.text
        assert "Entdecken" not in home.text
        discover = client.get("/discover")
        assert "Search mode" in discover.text
        assert "AI recommendation" in discover.text
        assert "Suchmodus" not in discover.text
        assert "KI-Empfehlung" not in discover.text


def test_german_preference_translates_navigation_headings_and_server_texts(
    settings: Settings,
) -> None:
    add_user(settings, "root", "admin")
    add_user(settings, "bob", "user", language="de", languages="german,english")

    with client_for(settings, user="bob", csrf="tok") as client:
        home = client.get("/")
        assert home.status_code == 200
        assert '<html lang="de">' in home.text
        assert ">Entdecken</a>" in home.text
        assert "<h1>Neu</h1>" in home.text
        assert "Neu bei Audible" in home.text
        assert "New on Audible" not in home.text
        assert ">Hörverlauf</a>" in home.text
        assert ">Überwacht</a>" in home.text
        assert ">Abmelden</button>" in home.text

        discover = client.get("/discover")
        assert "Suchmodus" in discover.text
        assert "KI-Empfehlung" in discover.text
        assert "Audible-Katalog durchsuchen" in discover.text

        search = client.get("/search")
        assert "Suche Titel nach Name, Autor, Serie, ASIN oder Verlag." in search.text
        assert "Sortieren" in search.text

        lists = client.get("/lists")
        assert "Reserviert" in lists.text
        assert "Gekauft" in lists.text
        assert "Verfügbar in Audiobookshelf" in lists.text
        assert "Keine Titel vorhanden." in lists.text

        watched = client.get("/watched")
        assert "Überwachung hinzufügen" in watched.text
        assert "Noch keine Überwachungen" in watched.text

        settings_page = client.get("/preferences")
        assert "Einstellungen" in settings_page.text
        assert "Spracheinstellungen" in settings_page.text
        assert "Ignorierliste" in settings_page.text
        assert "Wähle die App-Sprache" in settings_page.text


def test_german_admin_settings_page_translates_sections_and_links_preferences(
    settings: Settings,
) -> None:
    add_user(settings, "root", "admin", language="de", languages="german,english")

    with client_for(settings, user="root", csrf="tok") as client:
        page = client.get("/settings")
        assert page.status_code == 200
        assert '<html lang="de">' in page.text
        assert "Einstellungen" in page.text
        assert "Benutzer & Rollen" in page.text
        assert "Audiobookshelf speichern" in page.text
        assert "Audible-Einstellungen speichern" in page.text
        assert "Push-Einstellungen speichern" in page.text
        assert 'href="/preferences"' in page.text


def test_german_preferences_use_german_flash_messages_and_watch_pages(
    settings: Settings,
) -> None:
    add_user(settings, "alice", "user", language="de", languages="english")

    with client_for(settings, user="alice", csrf="tok") as client:
        created = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "author",
                "name": "Zogarth",
                "region": "de",
                "languages": "german",
                "next": "/watched",
            },
            follow_redirects=True,
        )
        assert created.status_code == 200
        assert "Überwachung hinzugefügt." in created.text
        assert "Watch added." not in created.text
        assert "Letzter Scan" in created.text
        assert "Pausieren" in created.text

        watch_id = int(watches(settings)[0]["id"])
        paused = client.post(
            f"/watches/{watch_id}/toggle",
            data={"csrf": "tok", "next": "/watched"},
            follow_redirects=True,
        )
        assert "Überwachung pausiert." in paused.text
        assert "Watch paused." not in paused.text

        deleted = client.post(
            f"/watches/{watch_id}/delete",
            data={"csrf": "tok", "next": "/watched"},
            follow_redirects=True,
        )
        assert "Überwachung inklusive ihrer Titel gelöscht." in deleted.text


def test_german_discover_page_translates_kinds_and_uses_preferred_languages(
    settings: Settings,
) -> None:
    from tests.test_routes import FakeCatalog, catalog_product

    add_user(settings, "alice", "user", language="de", languages="english")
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
        assert "Beste Treffer für „primal“" in page.text
        assert ">Hörbuch</span>" in page.text
        assert ">Autor</span>" in page.text
        assert ">Sprecher</span>" in page.text
        assert ">Serie</span>" in page.text
        assert ">Folgen</button>" in page.text
        assert 'name="languages" value="english"' in page.text
        assert "Erschienen " in page.text


def test_preferred_languages_are_defaults_for_follow_and_add_watch_forms(
    settings: Settings,
) -> None:
    add_user(settings, "root", "admin")
    add_user(settings, "bob", "user", language="en", languages="english")

    with client_for(settings, user="bob", csrf="tok") as client:
        author = client.get("/authors/Nobody")
        assert author.status_code == 200
        assert 'name="kind" value="author"' in author.text
        assert 'name="languages" value="english"' in author.text
        assert 'name="languages" value="english,german"' not in author.text

        watched = client.get("/watched")
        assert watched.status_code == 200
        assert 'name="languages" value="english"' in watched.text
        assert 'name="languages" value="english,german"' not in watched.text


def test_watch_created_without_languages_uses_user_preference(settings: Settings) -> None:
    add_user(settings, "root", "admin")
    add_user(settings, "bob", "user", languages="english")

    with client_for(settings, user="bob", csrf="tok") as client:
        response = client.post(
            "/watches",
            data={"csrf": "tok", "kind": "author", "name": "Some Author", "next": "/watched"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "Watch added." in response.text

    rows = watches(settings)
    assert len(rows) == 1
    assert rows[0]["languages"] == "english"
    assert rows[0]["region"] == "de"


def test_language_preference_falls_back_to_settings_when_unset(settings: Settings) -> None:
    add_user(settings, "alice", "user")

    with client_for(settings, user="alice", csrf="tok") as client:
        author = client.get("/authors/Nobody")
        assert 'name="languages" value="english,german"' in author.text


def test_preferences_are_available_to_non_admins_but_settings_stays_admin_only(
    settings: Settings,
) -> None:
    add_user(settings, "root", "admin")
    add_user(settings, "bob", "user")

    with client_for(settings, user="bob", csrf="tok") as client:
        page = client.get("/preferences")
        assert page.status_code == 200
        assert 'href="/preferences"' in page.text
        assert "Settings" in page.text
        assert "Language settings" in page.text
        assert "Ignore list" in page.text
        assert client.get("/settings").status_code == 403


def test_settings_page_splits_language_and_ignore_list_into_tabs(settings: Settings) -> None:
    add_user(settings, "alice", "user", language="de", languages="german")

    with client_for(settings, user="alice", csrf="tok") as client:
        language_tab = client.get("/preferences")
        assert language_tab.status_code == 200
        assert "Spracheinstellungen" in language_tab.text
        assert "Ignorierliste" in language_tab.text
        assert 'href="/preferences?tab=language"' in language_tab.text
        assert 'href="/preferences?tab=ignore"' in language_tab.text
        assert 'name="language"' in language_tab.text
        assert "Ignorierte Titel" not in language_tab.text
        assert 'class="sort-tab active" href="/preferences?tab=language"' in language_tab.text

        ignore_tab = client.get("/preferences", params={"tab": "ignore"})
        assert ignore_tab.status_code == 200
        assert "Ignorierte Titel" in ignore_tab.text
        assert "Ignorierte Autoren" in ignore_tab.text
        assert "Ignorierte Serien" in ignore_tab.text
        assert 'name="language"' not in ignore_tab.text
        assert 'class="sort-tab active" href="/preferences?tab=ignore"' in ignore_tab.text

        search = client.get("/preferences", params={"q": "Primal"})
        assert "Ignorierte Titel" in search.text
        assert 'name="language"' not in search.text


@pytest.mark.parametrize("languages", ["<script>", "english,<bad>", ""])
def test_preferences_reject_invalid_languages(settings: Settings, languages: str) -> None:
    add_user(settings, "alice", "user", language="de", languages="german")

    with client_for(settings, user="alice", csrf="tok") as client:
        data = {"csrf": "tok", "language": "de"}
        if languages != "":
            data["languages"] = languages
        response = client.post("/preferences", data=data, follow_redirects=True)
        assert response.status_code == 200
        assert (
            "Sprachen müssen durch Kommas getrennte Wörter sein" in response.text
            or "Gib mindestens eine Sprache ein." in response.text
        )

    assert user_preferences(settings, "alice") == {
        "language": "de",
        "audiobook_languages": "german",
    }


def test_preferences_reject_unknown_app_language(settings: Settings) -> None:
    add_user(settings, "alice", "user", language="en", languages="german")

    with client_for(settings, user="alice", csrf="tok") as client:
        response = client.post(
            "/preferences",
            data={"csrf": "tok", "language": "fr", "languages": "english"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "Choose English or Deutsch." in response.text

    assert user_preferences(settings, "alice") == {
        "language": "en",
        "audiobook_languages": "german",
    }


def test_preferences_require_csrf_and_login(settings: Settings) -> None:
    add_user(settings, "alice", "user", language="en", languages="german")

    with client_for(settings) as client:
        anonymous = client.get("/preferences", follow_redirects=False)
        assert anonymous.status_code == 302
        assert anonymous.headers["location"] == "/auth/login"

    with client_for(settings, user="alice", csrf="tok") as client:
        missing = client.post(
            "/preferences",
            data={"language": "de", "languages": "english"},
        )
        assert missing.status_code == 400

    assert user_preferences(settings, "alice")["language"] == "en"


def test_german_history_page_translates_filters_and_summary(settings: Settings) -> None:
    from tests.test_history import USERS, FakeHistoryAbs, make_session

    sessions = [
        make_session(
            "s1",
            title="Buch Eins",
            author="Autor Eins",
            days_ago=1,
            time_listening=3900,
            start_time=3600,
            library_item_id="item-de-1",
        ),
        make_session(
            "s2",
            title="Buch Eins",
            author="Autor Eins",
            days_ago=2,
            time_listening=600,
            library_item_id="item-de-1",
        ),
    ]
    fake = FakeHistoryAbs(users=USERS, sessions={"u-email": sessions})
    add_user(settings, "akadmin", "user", language="de", languages="german")

    with client_for(
        settings,
        user="akadmin",
        csrf="tok",
        email="ale.bartsch@gmail.com",
        abs_factory=lambda _settings: fake,
    ) as client:
        page = client.get("/history?full=1")
        assert page.status_code == 200
        assert '<html lang="de">' in page.text
        assert "Hörverlauf" in page.text
        assert "Zeitraum" in page.text
        assert "Alle Geräte" in page.text
        assert "Anwenden" in page.text
        assert "Letzte Sitzung:" in page.text
        assert "beginnt bei 1 Std." in page.text
        assert "1 Std. 15 Min." in page.text
        assert "2 Sitzungen · 1 Std. 15 Min. gehört · 1 verschiedener Titel" in page.text
        assert "2 sessions" not in page.text
        assert "Page" not in page.text
