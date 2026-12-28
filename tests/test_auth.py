from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs, urlparse

from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

from app.config import Settings
from app.main import create_app
from tests.conftest import client_for, session_cookie

OIDC_UPDATES = {
    "oidc_issuer": "https://auth.example.com/application/o/audiobook-watchlist",
    "oidc_client_id": "watchlist-client",
    "oidc_client_secret": "watchlist-secret",
    "oidc_scopes": "openid profile email",
}


def oidc_settings(settings: Settings) -> Settings:
    return settings.model_copy(update=OIDC_UPDATES)


def test_healthz_is_public(settings: Settings) -> None:
    with client_for(settings) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_anonymous_requests_redirect_to_login(settings: Settings) -> None:
    with client_for(settings) as client:
        for path in ("/", "/?state=new"):
            response = client.get(path, follow_redirects=False)
            assert response.status_code == 302
            assert response.headers["location"] == "/auth/login"
        response = client.post("/watches", follow_redirects=False)
        assert response.status_code == 302
        assert response.headers["location"] == "/auth/login"


def test_login_reports_missing_oidc_configuration(settings: Settings) -> None:
    with client_for(settings) as client:
        response = client.get("/auth/login")
    assert response.status_code == 503
    assert "OIDC is not configured" in response.text


def test_login_redirects_to_authorization_endpoint_with_callback(settings: Settings) -> None:
    app = create_app(oidc_settings(settings))
    assert app.state.oauth is not None
    app.state.oauth.oidc.server_metadata = {
        "authorization_endpoint": "https://auth.example.com/application/o/authorize/",
        "token_endpoint": "https://auth.example.com/application/o/token/",
        "userinfo_endpoint": "https://auth.example.com/application/o/userinfo/",
        "issuer": "https://auth.example.com/application/o/audiobook-watchlist/",
        "_loaded_at": 0,
    }
    with TestClient(app) as client:
        response = client.get("/auth/login", follow_redirects=False)
    assert response.status_code == 302
    location = response.headers["location"]
    parsed = urlparse(location)
    query = parse_qs(parsed.query)
    assert location.startswith("https://auth.example.com/application/o/authorize/?")
    assert query["client_id"] == ["watchlist-client"]
    assert query["response_type"] == ["code"]
    assert query["redirect_uri"] == ["https://watchlist.example.com/auth/callback"]
    assert query["scope"] == ["openid profile email"]
    assert query["state"][0]
    assert "watchlist_session" in response.headers.get("set-cookie", "")


def test_callback_creates_session_and_redirects_home(settings: Settings) -> None:
    app = create_app(oidc_settings(settings))
    captured: dict[str, object] = {}

    async def fake_token(request, **kwargs):
        captured.update(kwargs)
        return {"userinfo": {"preferred_username": "alice"}}

    app.state.oauth.oidc.authorize_access_token = fake_token
    with TestClient(app) as client:
        response = client.get("/auth/callback?code=abc&state=xyz", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/"
        assert "redirect_uri" not in captured
        page = client.get("/", follow_redirects=False)
        watched = client.get("/watched")
    assert page.status_code == 200
    assert "alice" in page.text
    assert "Settings" in page.text
    assert "Add a watch" in watched.text


def _signed_session_data(secret_key: str, cookie: str) -> dict:
    signed = cookie.split(";", 1)[0]
    signer = TimestampSigner(secret_key)
    payload = signer.unsign(signed.encode("utf-8"))
    return json.loads(base64.b64decode(payload))


def test_callback_stores_email_in_session(settings: Settings) -> None:
    app = create_app(oidc_settings(settings))

    async def fake_token(request, **kwargs):
        return {
            "userinfo": {
                "preferred_username": "FirstSanny",
                "email": "  Sandro@Example.com ",
            }
        }

    app.state.oauth.oidc.authorize_access_token = fake_token
    with TestClient(app) as client:
        response = client.get("/auth/callback?code=abc&state=xyz", follow_redirects=False)
        assert response.status_code == 303
        cookie = response.headers["set-cookie"].split(";", 1)[0]
        cookie_value = cookie.split("=", 1)[1]
        data = _signed_session_data(settings.secret_key, cookie_value)
    assert data["user"] == "FirstSanny"
    assert data["email"] == "Sandro@Example.com"


def test_callback_without_email_still_logs_in(settings: Settings) -> None:
    app = create_app(oidc_settings(settings))

    async def fake_token(request, **kwargs):
        return {"userinfo": {"preferred_username": "bob"}}

    app.state.oauth.oidc.authorize_access_token = fake_token
    with TestClient(app) as client:
        response = client.get("/auth/callback?code=abc&state=xyz", follow_redirects=False)
        assert response.status_code == 303
        cookie_value = response.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
        data = _signed_session_data(settings.secret_key, cookie_value)
    assert data["user"] == "bob"
    assert data["email"] == ""


def test_callback_rejects_missing_username_claim(settings: Settings) -> None:
    app = create_app(oidc_settings(settings))

    async def fake_token(request, **kwargs):
        return {"userinfo": {"sub": "123"}}

    app.state.oauth.oidc.authorize_access_token = fake_token
    with TestClient(app) as client:
        response = client.get("/auth/callback?code=abc&state=xyz")
        assert response.status_code == 403
        assert "username claim missing" in response.text
        page = client.get("/", follow_redirects=False)
    assert page.status_code == 302
    assert page.headers["location"] == "/auth/login"


def test_callback_token_failure_returns_400(settings: Settings) -> None:
    app = create_app(oidc_settings(settings))

    async def failing_token(request, **kwargs):
        raise RuntimeError("invalid_grant")

    app.state.oauth.oidc.authorize_access_token = failing_token
    with TestClient(app) as client:
        response = client.get("/auth/callback?code=abc&state=xyz")
    assert response.status_code == 400
    assert response.text == "Login failed."


def test_logout_requires_csrf_and_clears_session(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="csrf-token") as client:
        assert client.get("/", follow_redirects=False).status_code == 200
        missing = client.post("/auth/logout", data={})
        assert missing.status_code == 400
        response = client.post("/auth/logout", data={"csrf": "csrf-token"}, follow_redirects=False)
        assert response.status_code == 303
        page = client.get("/", follow_redirects=False)
        assert page.status_code == 302
        assert page.headers["location"] == "/auth/login"


def test_session_cookie_is_signed(settings: Settings) -> None:
    tampered = session_cookie(settings.secret_key, {"user": "alice", "csrf": "x"}) + "broken"
    app = create_app(settings)
    with TestClient(app) as client:
        client.cookies.set("watchlist_session", tampered)
        response = client.get("/", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/auth/login"


def test_secure_cookie_flag_follows_setting(settings: Settings) -> None:
    secure_settings = oidc_settings(settings).model_copy(update={"session_cookie_secure": True})
    app = create_app(secure_settings)
    app.state.oauth.oidc.server_metadata = {
        "authorization_endpoint": "https://auth.example.com/application/o/authorize/",
        "token_endpoint": "https://auth.example.com/application/o/token/",
        "_loaded_at": 0,
    }
    with TestClient(app) as client:
        response = client.get("/auth/login", follow_redirects=False)
    assert response.status_code == 302
    assert "secure" in response.headers["set-cookie"].lower()


def test_fake_authorize_redirect_receives_configured_callback(settings: Settings) -> None:
    app = create_app(oidc_settings(settings))
    captured: dict[str, object] = {}

    async def fake_redirect(request, redirect_uri=None, **kwargs):
        captured["redirect_uri"] = redirect_uri
        return RedirectResponse("https://auth.example.com/authorize?fake=1", status_code=302)

    app.state.oauth.oidc.authorize_redirect = fake_redirect
    with TestClient(app) as client:
        response = client.get("/auth/login", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "https://auth.example.com/authorize?fake=1"
    assert captured["redirect_uri"] == "https://watchlist.example.com/auth/callback"
