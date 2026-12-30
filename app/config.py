from __future__ import annotations

import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AUDIBLE_DOMAINS: dict[str, str] = {
    "au": "audible.com.au",
    "br": "audible.com.br",
    "ca": "audible.ca",
    "de": "audible.de",
    "es": "audible.es",
    "fr": "audible.fr",
    "gb": "audible.co.uk",
    "in": "audible.in",
    "it": "audible.it",
    "jp": "audible.co.jp",
    "nl": "audible.nl",
    "pl": "audible.pl",
    "se": "audible.se",
    "uk": "audible.co.uk",
    "us": "audible.com",
}

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def audible_domain(region: str) -> str:
    key = region.strip().lower()
    return AUDIBLE_DOMAINS.get(key, f"audible.{key}")


def parse_language_list(value: str) -> frozenset[str]:
    return frozenset(part.strip().lower() for part in value.split(",") if part.strip())


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    public_url: str = "http://localhost:8000"
    secret_key: str
    database_path: str = "/data/watchlist.db"

    audible_region: str = "de"
    audible_languages: str = "german,english"
    audible_max_pages: int = 4
    audible_timeout: float = 15.0
    audible_retry_backoff: float = 1.0
    catalog_cache_seconds: int = 900

    abs_base_url: str = ""
    abs_public_url: str = ""
    abs_api_key: str = ""
    abs_library: str = ""

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    mail_to: str = ""
    smtp_timeout: float = 20.0

    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_scopes: str = "openid profile email"
    oidc_username_claim: str = "preferred_username"

    session_cookie_secure: bool = True
    session_max_age: int = 604800

    scan_enabled: bool = False
    scan_time: str = "06:30"
    scan_timezone: str = "UTC"
    failure_alert_after: int = 3

    admin_users: str = ""
    ntfy_url: str = ""
    ntfy_topic: str = ""
    ntfy_token: str = ""
    ntfy_enabled: bool = False

    llm_enabled: bool = False
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = ""
    llm_timeout: float = 60.0

    @field_validator("secret_key")
    @classmethod
    def _secret_key_length(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 16:
            raise ValueError("SECRET_KEY must be at least 16 characters")
        return value

    @field_validator(
        "public_url", "abs_base_url", "abs_public_url", "oidc_issuer", "ntfy_url", "llm_base_url"
    )
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.strip().rstrip("/")

    @field_validator("audible_region")
    @classmethod
    def _lowercase_region(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("scan_timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        value = value.strip()
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("SCAN_TIMEZONE must be an IANA timezone name such as UTC") from exc
        return value

    @field_validator("scan_time")
    @classmethod
    def _valid_scan_time(cls, value: str) -> str:
        value = value.strip()
        if not _TIME_RE.fullmatch(value):
            raise ValueError("SCAN_TIME must use HH:MM (24h)")
        return value

    @field_validator("audible_max_pages", "failure_alert_after")
    @classmethod
    def _positive_int(cls, value: int) -> int:
        if value < 1:
            raise ValueError("must be at least 1")
        return value

    @field_validator("catalog_cache_seconds")
    @classmethod
    def _non_negative_int(cls, value: int) -> int:
        if value < 0:
            raise ValueError("must be zero or greater")
        return value

    @field_validator("llm_timeout")
    @classmethod
    def _positive_float(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("must be greater than 0")
        return value

    @property
    def oidc_configured(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id and self.oidc_client_secret)

    @property
    def oidc_metadata_url(self) -> str:
        return f"{self.oidc_issuer}/.well-known/openid-configuration"

    @property
    def callback_url(self) -> str:
        return f"{self.public_url}/auth/callback"

    @property
    def abs_configured(self) -> bool:
        return bool(self.abs_base_url or self.abs_api_key)

    @property
    def llm_configured(self) -> bool:
        """True when wish-based recommendations may call the configured endpoint."""
        return bool(self.llm_enabled and self.llm_base_url and self.llm_model)

    @property
    def llm_endpoint_set(self) -> bool:
        return bool(self.llm_base_url and self.llm_model)

    @property
    def abs_link_base_url(self) -> str:
        """Browser-facing Audiobookshelf base URL for links to items."""
        return (self.abs_public_url or self.abs_base_url).rstrip("/")

    @property
    def mail_recipients(self) -> list[str]:
        return [part.strip() for part in self.mail_to.split(",") if part.strip()]

    @property
    def audible_language_set(self) -> frozenset[str]:
        return parse_language_list(self.audible_languages)
