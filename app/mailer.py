from __future__ import annotations

import smtplib
import ssl
from collections.abc import Iterable
from email.message import EmailMessage
from typing import Any

from .config import Settings


class MailError(RuntimeError):
    pass


def _plural(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def format_digest_subject(new_count: int, arrived_count: int, released_count: int = 0) -> str:
    parts: list[str] = []
    if new_count:
        parts.append(_plural(new_count, "new title", "new titles"))
    if released_count:
        parts.append(f"{_plural(released_count, 'title', 'titles')} now available")
    if arrived_count:
        parts.append(f"{_plural(arrived_count, 'title', 'titles')} arrived in Audiobookshelf")
    if not parts:
        return "Audiobook watchlist digest"
    return "Audiobook watchlist: " + ", ".join(parts)


def format_error_subject(count: int) -> str:
    return f"Audiobook watchlist scan problem: {_plural(count, 'failing watch', 'failing watches')}"


def _title_lines(title: dict[str, Any], public_url: str) -> list[str]:
    lines = [f"- {title['title']}"]
    if title.get("subtitle"):
        lines.append(f"  {title['subtitle']}")
    authors = title.get("authors") or []
    if authors:
        lines.append(f"  Authors: {', '.join(str(author) for author in authors)}")
    if title.get("series_name"):
        series = str(title["series_name"])
        if title.get("sequence"):
            series += f" #{title['sequence']}"
        lines.append(f"  Series: {series}")
    details: list[str] = []
    if title.get("release_date"):
        release = str(title["release_date"])
        if title.get("is_preorder"):
            release += " (preorder)"
        details.append(f"Release: {release}")
    if title.get("language"):
        details.append(f"Language: {title['language']}")
    if details:
        lines.append("  " + " | ".join(details))
    if title.get("audible_url"):
        lines.append(f"  Audible: {title['audible_url']}")
    if title.get("asin"):
        lines.append(f"  Watchlist: {public_url}/titles/{title['asin']}")
    else:
        lines.append(f"  Watchlist: {public_url}/")
    return lines


def format_digest_body(
    new_titles: Iterable[dict[str, Any]],
    arrived_titles: Iterable[dict[str, Any]],
    public_url: str,
    released_titles: Iterable[dict[str, Any]] = (),
) -> str:
    new_list = list(new_titles)
    arrived_list = list(arrived_titles)
    released_list = list(released_titles)
    lines: list[str] = []
    if new_list:
        lines.append(f"New titles ({len(new_list)})")
        lines.append("")
        for title in new_list:
            lines.extend(_title_lines(title, public_url))
            lines.append("")
    if released_list:
        lines.append(f"Now available ({len(released_list)})")
        lines.append("")
        for title in released_list:
            lines.extend(_title_lines(title, public_url))
            lines.append("")
    if arrived_list:
        lines.append(f"Arrived in Audiobookshelf ({len(arrived_list)})")
        lines.append("")
        for title in arrived_list:
            lines.extend(_title_lines(title, public_url))
            lines.append("")
    lines.append(f"Open the watchlist: {public_url}/")
    return "\n".join(lines) + "\n"


def format_error_body(entries: Iterable[str], public_url: str) -> str:
    lines = ["The following watched entries failed repeatedly:", ""]
    lines.extend(f"- {entry}" for entry in entries)
    lines.extend(["", f"Open the watchlist: {public_url}/"])
    return "\n".join(lines) + "\n"


class Mailer:
    def __init__(
        self,
        settings: Settings,
        *,
        smtp_cls: type[smtplib.SMTP] = smtplib.SMTP,
        smtp_ssl_cls: type[smtplib.SMTP_SSL] = smtplib.SMTP_SSL,
    ) -> None:
        self.settings = settings
        self._smtp_cls = smtp_cls
        self._smtp_ssl_cls = smtp_ssl_cls

    @property
    def configured(self) -> bool:
        return bool(
            self.settings.smtp_host and self.settings.smtp_from and self.settings.mail_recipients
        )

    def send(self, subject: str, body: str) -> None:
        if not self.configured:
            raise MailError("SMTP is not configured")
        settings = self.settings
        message = EmailMessage()
        message["From"] = settings.smtp_from
        message["To"] = ", ".join(settings.mail_recipients)
        message["Subject"] = subject
        message.set_content(body)
        context = ssl.create_default_context()
        try:
            if settings.smtp_port == 465:
                server: Any = self._smtp_ssl_cls(
                    settings.smtp_host,
                    settings.smtp_port,
                    timeout=settings.smtp_timeout,
                    context=context,
                )
            else:
                server = self._smtp_cls(
                    settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout
                )
            with server:
                if settings.smtp_port != 465:
                    server.ehlo()
                    server.starttls(context=context)
                    server.ehlo()
                if settings.smtp_user:
                    server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(message)
        except (OSError, smtplib.SMTPException) as exc:
            raise MailError(f"SMTP delivery failed: {exc}") from exc
