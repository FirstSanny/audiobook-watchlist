from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

from app.audible import AudibleError
from app.config import Settings
from app.main import create_app


class OfflineAudible:
    """Test default that keeps page routes off the network."""

    def search_products(self, **kwargs: object) -> list[dict]:
        raise AudibleError("catalogue offline in tests")

    def product(self, asin: str) -> dict:
        raise AudibleError(f"catalogue offline in tests ({asin})")

    def close(self) -> None:
        pass


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        public_url="https://watchlist.example.com",
        secret_key="test-secret-key-1234567890",
        database_path=str(tmp_path / "watchlist.db"),
        audible_region="de",
        audible_languages="german,english",
        audible_max_pages=2,
        audible_retry_backoff=0.0,
        abs_base_url="",
        abs_api_key="",
        abs_library="",
        smtp_host="",
        smtp_port=587,
        smtp_user="",
        smtp_password="",
        smtp_from="",
        mail_to="",
        oidc_issuer="",
        oidc_client_id="",
        oidc_client_secret="",
        scan_enabled=False,
        session_cookie_secure=False,
    )


def session_cookie(secret_key: str, data: dict) -> str:
    payload = base64.b64encode(json.dumps(data).encode("utf-8")).decode("utf-8")
    return TimestampSigner(secret_key).sign(payload).decode("utf-8")


def set_session(
    client: TestClient,
    settings: Settings,
    *,
    user: str,
    csrf: str = "test-csrf-token",
    email: str = "",
) -> None:
    client.cookies.clear()
    data: dict[str, str] = {"user": user, "csrf": csrf}
    if email:
        data["email"] = email
    client.cookies.set(
        "watchlist_session",
        session_cookie(settings.secret_key, data),
        domain="testserver.local",
    )


@contextmanager
def client_for(
    settings: Settings,
    *,
    user: str | None = None,
    csrf: str = "test-csrf-token",
    email: str = "",
    audible_factory: Callable[[Settings], Any] | None = None,
    abs_factory: Callable[[Settings], Any] | None = None,
    llm_factory: Callable[[Settings], Any] | None = None,
) -> Iterator[TestClient]:
    factory: Callable[[Settings], Any] = audible_factory or (lambda _settings: OfflineAudible())
    app = create_app(
        settings,
        audible_factory=factory,
        abs_factory=abs_factory,
        llm_factory=llm_factory,
    )
    with TestClient(app) as client:
        if user is not None:
            data: dict[str, str] = {"user": user, "csrf": csrf}
            if email:
                data["email"] = email
            client.cookies.set(
                "watchlist_session",
                session_cookie(settings.secret_key, data),
                domain="testserver.local",
            )
        yield client
