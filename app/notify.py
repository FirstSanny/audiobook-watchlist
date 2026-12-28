from __future__ import annotations

import httpx

from .config import Settings


class NotifyError(RuntimeError):
    pass


def send_ntfy(
    settings: Settings,
    title: str,
    message: str,
    *,
    client: httpx.Client | None = None,
    timeout: float = 10.0,
) -> None:
    """Send a push notification via ntfy. Raises NotifyError on any failure."""
    if not settings.ntfy_url or not settings.ntfy_topic:
        raise NotifyError("ntfy is not configured")
    url = f"{settings.ntfy_url.rstrip('/')}/{settings.ntfy_topic}"
    headers = {"Title": title}
    if settings.ntfy_token:
        headers["Authorization"] = f"Bearer {settings.ntfy_token}"
    own_client = client is None
    http = client if client is not None else httpx.Client(timeout=timeout)
    try:
        try:
            response = http.post(url, data=message.encode("utf-8"), headers=headers)
        except httpx.HTTPError as exc:
            raise NotifyError(f"ntfy push failed: {exc}") from exc
    finally:
        if own_client:
            http.close()
    if response.status_code >= 400:
        raise NotifyError(f"ntfy push failed: HTTP {response.status_code}")
