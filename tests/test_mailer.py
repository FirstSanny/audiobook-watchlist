from __future__ import annotations

import pytest

from app.mailer import (
    Mailer,
    MailError,
    format_digest_body,
    format_digest_subject,
    format_error_body,
    format_error_subject,
)


class FakeSMTP:
    instances: list[FakeSMTP] = []

    def __init__(self, host: str, port: int, timeout: float, context=None) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.context = context
        self.calls: list[object] = []
        self.message = None
        FakeSMTP.instances.append(self)

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *exc: object) -> None:
        self.calls.append("exit")

    def ehlo(self) -> None:
        self.calls.append("ehlo")

    def starttls(self, context=None) -> None:
        self.calls.append("starttls")
        self.tls_context = context

    def login(self, user: str, password: str) -> None:
        self.calls.append(("login", user, password))

    def send_message(self, message) -> None:
        self.calls.append("send")
        self.message = message


class FakeSMTPSSL(FakeSMTP):
    pass


@pytest.fixture(autouse=True)
def reset_instances() -> None:
    FakeSMTP.instances.clear()


def mail_settings(settings, **updates):
    base = {
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "smtp_user": "watchlist@example.com",
        "smtp_password": "secret",
        "smtp_from": "watchlist@example.com",
        "mail_to": "one@example.com, two@example.com",
    }
    base.update(updates)
    return settings.model_copy(update=base)


def test_send_starttls_login(settings) -> None:
    mailer = Mailer(mail_settings(settings), smtp_cls=FakeSMTP, smtp_ssl_cls=FakeSMTPSSL)
    assert mailer.configured is True
    mailer.send("Subject line", "Body text")
    assert len(FakeSMTP.instances) == 1
    smtp = FakeSMTP.instances[0]
    assert smtp.host == "smtp.example.com" and smtp.port == 587
    assert smtp.calls[:3] == ["ehlo", "starttls", "ehlo"]
    assert smtp.calls[3] == ("login", "watchlist@example.com", "secret")
    assert smtp.calls[4] == "send"
    assert smtp.message["From"] == "watchlist@example.com"
    assert smtp.message["To"] == "one@example.com, two@example.com"
    assert smtp.message["Subject"] == "Subject line"
    assert smtp.message.get_content().strip() == "Body text"


def test_send_uses_ssl_on_port_465_without_login_when_no_user(settings) -> None:
    mailer = Mailer(
        mail_settings(settings, smtp_port=465, smtp_user="", smtp_password=""),
        smtp_cls=FakeSMTP,
        smtp_ssl_cls=FakeSMTPSSL,
    )
    mailer.send("S", "B")
    smtp = FakeSMTP.instances[0]
    assert isinstance(smtp, FakeSMTPSSL)
    assert smtp.context is not None
    assert smtp.calls == ["send", "exit"]


def test_unconfigured_or_failing_smtp_raises(settings) -> None:
    mailer = Mailer(mail_settings(settings, smtp_host=""), smtp_cls=FakeSMTP)
    assert mailer.configured is False
    with pytest.raises(MailError, match="not configured"):
        mailer.send("S", "B")

    def broken(*args, **kwargs):
        raise OSError("connection refused")

    mailer = Mailer(mail_settings(settings), smtp_cls=broken)
    with pytest.raises(MailError, match="connection refused"):
        mailer.send("S", "B")


def sample_title(**overrides):
    base = {
        "asin": "B0TEST0001",
        "title": "Primal Hunter 12",
        "subtitle": "Teil 12",
        "authors": ["Zogarth"],
        "series_name": "Primal Hunter",
        "sequence": "12",
        "release_date": "2027-03-01",
        "is_preorder": True,
        "language": "german",
        "audible_url": "https://www.audible.de/pd/B0TEST0001",
        "state": "new",
    }
    base.update(overrides)
    return base


def test_digest_subject_pluralization() -> None:
    assert format_digest_subject(1, 0) == "Audiobook watchlist: 1 new title"
    assert format_digest_subject(2, 1) == (
        "Audiobook watchlist: 2 new titles, 1 title arrived in Audiobookshelf"
    )
    assert format_digest_subject(0, 0) == "Audiobook watchlist digest"
    assert format_digest_subject(0, 0, 1) == "Audiobook watchlist: 1 title now available"
    assert format_digest_subject(1, 1, 2) == (
        "Audiobook watchlist: 1 new title, 2 titles now available,"
        " 1 title arrived in Audiobookshelf"
    )


def test_digest_body_contains_details_and_links() -> None:
    body = format_digest_body(
        [sample_title()],
        [sample_title(title="Arrived Book", state="present", is_preorder=False)],
        "https://watchlist.example.com",
    )
    assert "New titles (1)" in body
    assert "- Primal Hunter 12" in body
    assert "Series: Primal Hunter #12" in body
    assert "Release: 2027-03-01 (preorder) | Language: german" in body
    assert "Audible: https://www.audible.de/pd/B0TEST0001" in body
    assert "Watchlist: https://watchlist.example.com/titles/B0TEST0001" in body
    assert "Arrived in Audiobookshelf (1)" in body
    assert "Arrived Book" in body
    assert "Release: 2027-03-01 | Language: german" in body
    assert body.endswith("Open the watchlist: https://watchlist.example.com/\n")


def test_watchlist_link_falls_back_to_home_without_asin() -> None:
    body = format_digest_body([sample_title(asin=None)], [], "https://watchlist.example.com")
    assert "Watchlist: https://watchlist.example.com/\n" in body
    assert "/titles/" not in body


def test_digest_body_reports_now_available_titles() -> None:
    released = sample_title(title="Released Book", release_date="2027-03-01", is_preorder=False)
    body = format_digest_body(
        [],
        [],
        "https://watchlist.example.com",
        released_titles=[released],
    )
    assert "New titles (" not in body
    assert "Now available (1)" in body
    assert "- Released Book" in body
    assert "Release: 2027-03-01 | Language: german" in body
    assert "Arrived in Audiobookshelf (" not in body


def test_error_mail_format() -> None:
    assert format_error_subject(1) == "Audiobook watchlist scan problem: 1 failing watch"
    assert format_error_subject(2) == "Audiobook watchlist scan problem: 2 failing watches"
    body = format_error_body(['Author watch "Zogarth": HTTP 503'], "https://watchlist.example.com")
    assert '- Author watch "Zogarth": HTTP 503' in body
    assert "Open the watchlist: https://watchlist.example.com/" in body
