from __future__ import annotations

import secrets

from authlib.integrations.starlette_client import OAuth

from .config import Settings


def create_oauth(settings: Settings) -> OAuth:
    oauth = OAuth()
    oauth.register(
        name="oidc",
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret,
        server_metadata_url=settings.oidc_metadata_url,
        client_kwargs={"scope": settings.oidc_scopes},
    )
    return oauth


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_matches(request: object, form_token: str) -> bool:
    session = getattr(request, "session", None)
    if session is None:
        return False
    expected = session.get("csrf")
    if not isinstance(expected, str) or not expected or not isinstance(form_token, str):
        return False
    return secrets.compare_digest(expected, form_token)
