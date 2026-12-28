from __future__ import annotations

import httpx
import pytest

from app.notify import NotifyError, send_ntfy


class FakeResponse:
    def __init__(self, status_code: int = 200) -> None:
        self.status_code = status_code


class FakeClient:
    def __init__(self, *, status_code: int = 200, error: Exception | None = None) -> None:
        self.status_code = status_code
        self.error = error
        self.calls: list[tuple[str, dict]] = []
        self.closed = False

    def post(self, url: str, **kwargs) -> FakeResponse:
        self.calls.append((url, kwargs))
        if self.error is not None:
            raise self.error
        return FakeResponse(self.status_code)

    def close(self) -> None:
        self.closed = True


def ntfy_settings(settings, **overrides):
    base = {
        "ntfy_url": "https://ntfy.example/",
        "ntfy_topic": "watchlist",
        "ntfy_token": "secret-token",
        "ntfy_enabled": True,
    }
    base.update(overrides)
    return settings.model_copy(update=base)


def test_send_ntfy_posts_title_body_and_bearer_token(settings) -> None:
    client = FakeClient()
    send_ntfy(ntfy_settings(settings), "Hello", "World", client=client)
    assert len(client.calls) == 1
    url, kwargs = client.calls[0]
    assert url == "https://ntfy.example/watchlist"
    assert kwargs["headers"] == {
        "Title": "Hello",
        "Authorization": "Bearer secret-token",
    }
    assert kwargs["data"] == b"World"
    assert client.closed is False


def test_send_ntfy_without_token_omits_authorization(settings) -> None:
    client = FakeClient()
    send_ntfy(ntfy_settings(settings, ntfy_token=""), "T", "M", client=client)
    _url, kwargs = client.calls[0]
    assert kwargs["headers"] == {"Title": "T"}


def test_send_ntfy_requires_url_and_topic(settings) -> None:
    client = FakeClient()
    with pytest.raises(NotifyError, match="not configured"):
        send_ntfy(ntfy_settings(settings, ntfy_url=""), "T", "M", client=client)
    with pytest.raises(NotifyError, match="not configured"):
        send_ntfy(ntfy_settings(settings, ntfy_topic=""), "T", "M", client=client)
    assert client.calls == []


def test_send_ntfy_raises_on_http_error(settings) -> None:
    client = FakeClient(status_code=503)
    with pytest.raises(NotifyError, match="HTTP 503"):
        send_ntfy(ntfy_settings(settings), "T", "M", client=client)


def test_send_ntfy_raises_on_transport_error(settings) -> None:
    error = httpx.ConnectError(
        "connection refused", request=httpx.Request("POST", "https://ntfy.example/watchlist")
    )
    client = FakeClient(error=error)
    with pytest.raises(NotifyError, match="connection refused"):
        send_ntfy(ntfy_settings(settings), "T", "M", client=client)


def test_send_ntfy_uses_own_client_and_closes_it(settings, monkeypatch) -> None:
    captured: dict[str, object] = {}

    class PatchClient(FakeClient):
        def __init__(self, timeout: float | None = None) -> None:
            super().__init__()
            captured["timeout"] = timeout

        def post(self, url: str, **kwargs) -> FakeResponse:
            captured["url"] = url
            captured["headers"] = kwargs["headers"]
            return super().post(url, **kwargs)

        def close(self) -> None:
            super().close()
            captured["closed"] = True

    monkeypatch.setattr("app.notify.httpx.Client", PatchClient)
    send_ntfy(ntfy_settings(settings), "T", "M")
    assert captured["url"] == "https://ntfy.example/watchlist"
    assert captured["closed"] is True
    assert captured["headers"] == {"Title": "T", "Authorization": "Bearer secret-token"}
