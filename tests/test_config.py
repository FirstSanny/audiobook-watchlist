from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings, audible_domain, parse_language_list


def base(**overrides):
    values = {
        "public_url": "https://watchlist.example.com/",
        "secret_key": "test-secret-key-1234567890",
    }
    values.update(overrides)
    return Settings(**values)


def test_defaults_and_helpers() -> None:
    settings = base()
    assert settings.public_url == "https://watchlist.example.com"
    assert settings.oidc_metadata_url == "/.well-known/openid-configuration"
    assert settings.oidc_configured is False
    assert settings.abs_configured is False
    assert settings.mail_recipients == []
    assert settings.audible_language_set == frozenset({"german", "english"})
    assert settings.catalog_cache_seconds == 900
    assert parse_language_list(" German , english , ") == frozenset({"german", "english"})
    assert audible_domain("DE") == "audible.de"


def test_derived_urls_and_recipients() -> None:
    settings = base(
        oidc_issuer="https://auth.example.com/application/o/watchlist/",
        oidc_client_id="id",
        oidc_client_secret="secret",
        abs_base_url="https://abs.example.com/",
        abs_public_url="https://books.example.com/",
        abs_api_key="key",
        abs_library="Books",
        mail_to=" one@example.com, two@example.com ",
    )
    assert settings.oidc_configured is True
    assert settings.oidc_metadata_url == (
        "https://auth.example.com/application/o/watchlist/.well-known/openid-configuration"
    )
    assert settings.callback_url == "https://watchlist.example.com/auth/callback"
    assert settings.abs_configured is True
    assert settings.abs_base_url == "https://abs.example.com"
    assert settings.abs_public_url == "https://books.example.com"
    assert settings.abs_link_base_url == "https://books.example.com"
    assert base(abs_base_url="http://audiobookshelf:80").abs_link_base_url == (
        "http://audiobookshelf:80"
    )
    assert settings.mail_recipients == ["one@example.com", "two@example.com"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"secret_key": "short"},
        {"scan_time": "24:00"},
        {"scan_time": "6:30"},
        {"scan_timezone": "europe/berlin"},
        {"audible_max_pages": 0},
        {"failure_alert_after": 0},
        {"catalog_cache_seconds": -1},
    ],
)
def test_invalid_settings_are_rejected(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        base(**overrides)


def test_timezone_keeps_case() -> None:
    settings = base(scan_timezone="Europe/Berlin", audible_region="DE")
    assert settings.scan_timezone == "Europe/Berlin"
    assert settings.audible_region == "de"
