from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import db
from app.audible import ProductInfo
from app.config import Settings
from app.mailer import MailError
from app.main import create_app
from app.notify import NotifyError
from tests.conftest import client_for, set_session

T0 = "2026-12-25T00:00:00Z"
OIDC_UPDATES = {
    "oidc_issuer": "https://auth.example.com/application/o/audiobook-watchlist",
    "oidc_client_id": "watchlist-client",
    "oidc_client_secret": "watchlist-secret",
}


def add_user(settings: Settings, username: str, role: str = "user") -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        actual = db.upsert_login(conn, username, T0)
        if actual != role:
            db.set_user_role(conn, username, role)
    finally:
        conn.close()


def make_oidc_app(settings: Settings) -> tuple[FastAPI, dict[str, str]]:
    app = create_app(settings.model_copy(update=OIDC_UPDATES))
    state = {"username": "alice"}

    async def fake_token(request, **kwargs):
        return {"userinfo": {"preferred_username": state["username"]}}

    app.state.oauth.oidc.authorize_access_token = fake_token
    return app, state


def user_row(settings: Settings, username: str):
    conn = db.connect(settings.database_path)
    try:
        return db.get_user(conn, username)
    finally:
        conn.close()


def meta(settings: Settings, key: str) -> str:
    conn = db.connect(settings.database_path)
    try:
        return db.meta_get(conn, key)
    finally:
        conn.close()


def effective(settings: Settings) -> Settings:
    conn = db.connect(settings.database_path)
    try:
        return db.effective_settings(conn, settings)
    finally:
        conn.close()


def test_first_user_becomes_admin_and_second_user_is_user(settings: Settings) -> None:
    app, state = make_oidc_app(settings)
    with TestClient(app) as client:
        response = client.get("/auth/callback?code=abc&state=xyz", follow_redirects=False)
        assert response.status_code == 303
        alice = user_row(settings, "alice")
        assert alice is not None
        assert alice["role"] == "admin"
        assert alice["last_login_at"] is not None
        page = client.get("/")
        assert 'href="/settings"' in page.text
        assert client.get("/settings").status_code == 200

        state["username"] = "bob"
        response = client.get("/auth/callback?code=abc&state=xyz", follow_redirects=False)
        assert response.status_code == 303
        bob = user_row(settings, "bob")
        assert bob is not None
        assert bob["role"] == "user"
        page = client.get("/")
        assert "bob" in page.text
        assert 'href="/settings"' not in page.text
        assert client.get("/settings").status_code == 403


def test_admin_users_env_grants_admin_and_existing_rows_keep_role(settings: Settings) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        assert db.upsert_login(conn, "alice", T0) == "admin"
    finally:
        conn.close()

    env_settings = settings.model_copy(update={"admin_users": "Boss, Carol"})
    app, state = make_oidc_app(env_settings)
    with TestClient(app) as client:
        for username, expected in (("boss", "admin"), ("carol", "admin"), ("dave", "user")):
            state["username"] = username
            response = client.get("/auth/callback?code=abc&state=xyz", follow_redirects=False)
            assert response.status_code == 303
            row = user_row(env_settings, username)
            assert row is not None
            assert row["role"] == expected

        assert user_row(env_settings, "alice")["role"] == "admin"

        conn = db.connect(env_settings.database_path)
        try:
            db.set_user_role(conn, "boss", "user")
        finally:
            conn.close()
        state["username"] = "boss"
        client.get("/auth/callback?code=abc&state=xyz", follow_redirects=False)
        assert user_row(env_settings, "boss")["role"] == "user"


def test_settings_requires_admin(settings: Settings) -> None:
    add_user(settings, "root", "admin")
    add_user(settings, "bob", "user")
    with client_for(settings, user="bob", csrf="tok") as client:
        assert client.get("/settings").status_code == 403
        assert 'href="/settings"' not in client.get("/").text
        posts = [
            ("/settings/abs", {"csrf": "tok"}),
            ("/settings/mail", {"csrf": "tok"}),
            ("/settings/mail/test", {"csrf": "tok"}),
            ("/settings/push", {"csrf": "tok"}),
            ("/settings/push/test", {"csrf": "tok"}),
            ("/settings/audible", {"csrf": "tok"}),
            ("/settings/users/bob/role", {"csrf": "tok", "role": "admin"}),
        ]
        for path, data in posts:
            assert client.post(path, data=data).status_code == 403

    with client_for(settings, user="root", csrf="tok") as client:
        assert client.get("/settings").status_code == 200
        assert 'href="/settings"' in client.get("/").text


def test_role_change_and_last_admin_guard(settings: Settings) -> None:
    add_user(settings, "root", "admin")
    add_user(settings, "bob", "user")
    with client_for(settings, user="root", csrf="tok") as client:
        page = client.get("/settings")
        assert "root" in page.text and "bob" in page.text
        assert 'action="/settings/users/bob/role"' in page.text

        promoted = client.post(
            "/settings/users/bob/role",
            data={"csrf": "tok", "role": "admin", "next": "/settings"},
            follow_redirects=True,
        )
        assert "Role updated." in promoted.text
        assert user_row(settings, "bob")["role"] == "admin"

        set_session(client, settings, user="bob", csrf="tok2")
        demoted = client.post(
            "/settings/users/root/role",
            data={"csrf": "tok2", "role": "user", "next": "/settings"},
            follow_redirects=True,
        )
        assert "Role updated." in demoted.text
        assert user_row(settings, "root")["role"] == "user"
        assert client.get("/settings").status_code == 200

        guard = client.post(
            "/settings/users/bob/role",
            data={"csrf": "tok2", "role": "user", "next": "/settings"},
            follow_redirects=True,
        )
        assert "At least one admin is required." in guard.text
        assert user_row(settings, "bob")["role"] == "admin"

        conn = db.connect(settings.database_path)
        try:
            assert db.count_admins(conn) == 1
        finally:
            conn.close()

        missing = client.post(
            "/settings/users/ghost/role",
            data={"csrf": "tok2", "role": "admin", "next": "/settings"},
            follow_redirects=True,
        )
        assert "User not found." in missing.text

        bad_role = client.post(
            "/settings/users/bob/role",
            data={"csrf": "tok2", "role": "boss", "next": "/settings"},
            follow_redirects=True,
        )
        assert "Choose admin or user." in bad_role.text


def test_abs_and_secret_settings_roundtrip(settings: Settings) -> None:
    add_user(settings, "root", "admin")
    with client_for(settings, user="root", csrf="tok") as client:
        saved = client.post(
            "/settings/abs",
            data={
                "csrf": "tok",
                "abs_base_url": "https://abs.example.com/",
                "abs_public_url": "https://books.example.com/",
                "abs_api_key": "super-secret-key",
                "abs_library": "Books",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." in saved.text
        assert "super-secret-key" not in saved.text
        assert 'API key <span class="muted">(configured)</span>' in saved.text
        assert meta(settings, "setting.abs_base_url") == "https://abs.example.com"
        assert meta(settings, "setting.abs_public_url") == "https://books.example.com"
        assert meta(settings, "setting.abs_api_key") == "super-secret-key"
        assert meta(settings, "setting.abs_library") == "Books"
        active = effective(settings)
        assert active.abs_base_url == "https://abs.example.com"
        assert active.abs_public_url == "https://books.example.com"
        assert active.abs_api_key == "super-secret-key"
        assert active.abs_library == "Books"

        kept = client.post(
            "/settings/abs",
            data={
                "csrf": "tok",
                "abs_base_url": "https://abs.example.com",
                "abs_api_key": "",
                "abs_library": "Other",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." in kept.text
        assert effective(settings).abs_api_key == "super-secret-key"
        assert effective(settings).abs_library == "Other"
        assert "super-secret-key" not in kept.text

        cleared = client.post(
            "/settings/abs",
            data={
                "csrf": "tok",
                "abs_base_url": "https://abs.example.com",
                "abs_api_key": "",
                "abs_library": "Other",
                "clear_abs_api_key": "1",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." in cleared.text
        assert 'API key <span class="muted">(not set)</span>' in cleared.text
        assert effective(settings).abs_api_key == ""
        assert meta(settings, "setting.abs_api_key") == ""


def test_mail_push_and_audible_settings_roundtrip(settings: Settings) -> None:
    add_user(settings, "root", "admin")
    with client_for(settings, user="root", csrf="tok") as client:
        mail_page = client.post(
            "/settings/mail",
            data={
                "csrf": "tok",
                "smtp_host": "smtp.example.com",
                "smtp_port": "465",
                "smtp_user": "user@example.com",
                "smtp_password": "mail-secret",
                "smtp_from": "watchlist@example.com",
                "mail_to": "one@example.com, two@example.com",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." in mail_page.text
        assert "mail-secret" not in mail_page.text
        active = effective(settings)
        assert active.smtp_host == "smtp.example.com"
        assert active.smtp_port == 465
        assert active.smtp_user == "user@example.com"
        assert active.smtp_password == "mail-secret"
        assert active.smtp_from == "watchlist@example.com"
        assert active.mail_to == "one@example.com, two@example.com"
        assert meta(settings, "setting.smtp_port") == "465"

        bad_mail = client.post(
            "/settings/mail",
            data={
                "csrf": "tok",
                "smtp_host": "changed.example.com",
                "smtp_port": "not-a-number",
                "smtp_user": "",
                "smtp_password": "",
                "smtp_from": "",
                "mail_to": "",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." not in bad_mail.text
        assert "smtp_port" in bad_mail.text
        assert effective(settings).smtp_host == "smtp.example.com"
        assert effective(settings).smtp_port == 465

        push_page = client.post(
            "/settings/push",
            data={
                "csrf": "tok",
                "ntfy_enabled": "1",
                "ntfy_url": "https://ntfy.example/",
                "ntfy_topic": "watchlist",
                "ntfy_token": "ntfy-secret",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." in push_page.text
        assert "ntfy-secret" not in push_page.text
        active = effective(settings)
        assert active.ntfy_enabled is True
        assert active.ntfy_url == "https://ntfy.example"
        assert active.ntfy_topic == "watchlist"
        assert active.ntfy_token == "ntfy-secret"
        assert meta(settings, "setting.ntfy_enabled") == "1"

        disabled = client.post(
            "/settings/push",
            data={
                "csrf": "tok",
                "ntfy_url": "https://ntfy.example",
                "ntfy_topic": "watchlist",
                "ntfy_token": "",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." in disabled.text
        assert effective(settings).ntfy_enabled is False
        assert effective(settings).ntfy_token == "ntfy-secret"

        audible_page = client.post(
            "/settings/audible",
            data={
                "csrf": "tok",
                "audible_region": "US",
                "audible_languages": "english",
                "audible_max_pages": "3",
                "scan_time": "07:15",
                "scan_timezone": "Europe/Berlin",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." in audible_page.text
        active = effective(settings)
        assert active.audible_region == "us"
        assert active.audible_languages == "english"
        assert active.audible_max_pages == 3
        assert active.scan_time == "07:15"
        assert active.scan_timezone == "Europe/Berlin"
        assert 'value="07:15"' in audible_page.text
        assert 'value="us"' in audible_page.text

        watched = client.get("/watched")
        assert 'value="us"' in watched.text
        assert 'value="english"' in watched.text

        created = client.post(
            "/watches",
            data={
                "csrf": "tok",
                "kind": "author",
                "name": "Some Author",
                "asin": "",
                "region": "",
                "languages": "",
                "next": "/watched",
            },
            follow_redirects=True,
        )
        assert "Watch added." in created.text
        conn = db.connect(settings.database_path)
        try:
            watch = db.list_watches(conn)[0]
        finally:
            conn.close()
        assert watch["region"] == "us"
        assert watch["languages"] == "english"

        bad_audible = client.post(
            "/settings/audible",
            data={
                "csrf": "tok",
                "audible_region": "de",
                "audible_languages": "german",
                "audible_max_pages": "2",
                "scan_time": "99:99",
                "scan_timezone": "Europe/Berlin",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." not in bad_audible.text
        assert "SCAN_TIME" in bad_audible.text
        assert meta(settings, "setting.scan_time") == "07:15"
        assert effective(settings).audible_region == "us"


def test_mail_test_route_reports_success_and_failure(settings: Settings, monkeypatch) -> None:
    add_user(settings, "root", "admin")
    conn = db.connect(settings.database_path)
    try:
        watch_id = db.create_watch(
            conn,
            kind="author",
            name="Zogarth",
            asin=None,
            region="de",
            languages="german",
            now=T0,
            owner="root",
        )
        info = ProductInfo(
            asin="B0TEST0001",
            title="Primal Hunter 12",
            subtitle=None,
            authors=("Zogarth",),
            series_name="Primal Hunter",
            series_asin=None,
            sequence="12",
            language="german",
            release_date="2027-03-01",
            is_preorder=True,
            cover_url="https://covers.example.com/12.jpg",
            audible_url="https://www.audible.de/pd/B0TEST0001",
            narrators=("Narrator X",),
        )
        db.insert_title(
            conn,
            info,
            watch_id=watch_id,
            owner="root",
            state="new",
            abs_item_id=None,
            notified_at=None,
            now=T0,
        )
    finally:
        conn.close()
    calls: list[tuple[str, str, str]] = []

    class FakeMailer:
        def __init__(self, settings_arg: Settings) -> None:
            self.settings = settings_arg

        def send(self, subject: str, body: str, html_body: str | None = None) -> None:
            calls.append((subject, body, html_body or ""))

    monkeypatch.setattr("app.main.Mailer", FakeMailer)
    with client_for(settings, user="root", csrf="tok") as client:
        response = client.post(
            "/settings/mail/test",
            data={"csrf": "tok", "next": "/settings"},
            follow_redirects=True,
        )
        assert "Test mail sent." in response.text
    assert len(calls) == 1
    subject, body, html = calls[0]
    assert subject == "Audiobook watchlist test"
    assert "Primal Hunter 12" in body
    assert "Primal Hunter 12" in html
    assert "https://covers.example.com/12.jpg" in html
    assert "This is a test email" in html
    assert "Test email" in html

    class FailingMailer(FakeMailer):
        def send(self, subject: str, body: str, html_body: str | None = None) -> None:
            raise MailError("smtp down")

    monkeypatch.setattr("app.main.Mailer", FailingMailer)
    with client_for(settings, user="root", csrf="tok") as client:
        response = client.post(
            "/settings/mail/test",
            data={"csrf": "tok", "next": "/settings"},
            follow_redirects=True,
        )
        assert "Mail test failed: smtp down" in response.text


def test_push_test_route_reports_success_and_failure(settings: Settings, monkeypatch) -> None:
    add_user(settings, "root", "admin")
    calls: list[tuple[str, str]] = []

    def fake_send(settings_arg, title: str, message: str) -> None:
        calls.append((title, message))

    monkeypatch.setattr("app.main.send_ntfy", fake_send)
    with client_for(settings, user="root", csrf="tok") as client:
        response = client.post(
            "/settings/push/test",
            data={"csrf": "tok", "next": "/settings"},
            follow_redirects=True,
        )
        assert "Test push sent." in response.text
        assert len(calls) == 1
        assert calls[0][0] == "Audiobook watchlist test"
        assert "test notification" in calls[0][1]

    def failing_send(settings_arg, title: str, message: str) -> None:
        raise NotifyError("ntfy down")

    monkeypatch.setattr("app.main.send_ntfy", failing_send)
    with client_for(settings, user="root", csrf="tok") as client:
        response = client.post(
            "/settings/push/test",
            data={"csrf": "tok", "next": "/settings"},
            follow_redirects=True,
        )
        assert "Push test failed: ntfy down" in response.text


def test_effective_settings_reads_meta_and_ignores_invalid(settings: Settings) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        db.meta_set(conn, "setting.abs_base_url", "https://stored.example")
        db.meta_set(conn, "setting.smtp_port", "2525")
        db.meta_set(conn, "setting.ntfy_enabled", "true")
        db.meta_set(conn, "setting.audible_max_pages", "not-an-int")
        db.meta_set(conn, "setting.unknown_field", "x")
        active = db.effective_settings(conn, settings)
    finally:
        conn.close()
    assert active.abs_base_url == "https://stored.example"
    assert active.smtp_port == 2525
    assert active.ntfy_enabled is True
    assert active.audible_max_pages == settings.audible_max_pages
    assert not hasattr(active, "unknown_field")
    assert active.audible_region == settings.audible_region
