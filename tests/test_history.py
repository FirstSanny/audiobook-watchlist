from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.abs_client import AbsError
from app.config import Settings
from app.main import _fetch_abs_sessions
from tests.conftest import client_for


class FakeHistoryAbs:
    """Minimal AbsClient stand-in for listening-history routes."""

    def __init__(
        self,
        *,
        users: list[dict[str, Any]] | None = None,
        sessions: dict[str, list[dict[str, Any]]] | None = None,
        covers: dict[str, bytes] | None = None,
        items: list[dict[str, Any]] | None = None,
        fail_users: bool = False,
        fail_sessions: bool = False,
        fail_cover: bool = False,
        fail_items: bool = False,
    ) -> None:
        self.users = users or []
        self.sessions = sessions or {}
        self.covers = covers or {}
        self.items = items or []
        self.fail_users = fail_users
        self.fail_sessions = fail_sessions
        self.fail_cover = fail_cover
        self.fail_items = fail_items
        self.user_calls = 0
        self.session_calls: list[tuple[str, int]] = []
        self.cover_calls: list[str] = []
        self.library_calls = 0
        self.item_calls: list[str] = []

    def list_users(self) -> list[dict[str, Any]]:
        self.user_calls += 1
        if self.fail_users:
            raise AbsError("users unavailable")
        return [dict(user) for user in self.users]

    def user_sessions(
        self, user_id: str, *, page: int = 0, items_per_page: int = 100
    ) -> dict[str, Any]:
        self.session_calls.append((user_id, page))
        if self.fail_sessions:
            raise AbsError("sessions unavailable")
        sessions = self.sessions.get(user_id, [])
        start = page * items_per_page
        return {
            "total": len(sessions),
            "page": page,
            "itemsPerPage": items_per_page,
            "sessions": sessions[start : start + items_per_page],
        }

    def resolve_library(self, setting: str) -> dict[str, Any]:
        self.library_calls += 1
        if self.fail_items:
            raise AbsError("library unavailable")
        return {"id": "lib-1", "name": "Books", "mediaType": "book"}

    def list_items(
        self, library_id: str, *, page_size: int = 100, max_pages: int = 100
    ) -> list[dict[str, Any]]:
        self.item_calls.append(library_id)
        if self.fail_items:
            raise AbsError("library items unavailable")
        return [dict(item) for item in self.items]

    def cover(self, item_id: str) -> bytes | None:
        self.cover_calls.append(item_id)
        if self.fail_cover:
            raise AbsError("cover unavailable")
        return self.covers.get(item_id)


def ago_ms(*, days: int = 0, hours: int = 0) -> int:
    return int((datetime.now(UTC) - timedelta(days=days, hours=hours)).timestamp() * 1000)


def make_session(
    session_id: str,
    *,
    title: str,
    author: str = "Author One",
    narrator: str = "Narrator One",
    asin: str = "",
    publisher: str = "Test Publisher",
    series: list[dict[str, str]] | None = None,
    media_type: str = "book",
    device: str = "iPhone",
    days_ago: int = 1,
    time_listening: int = 600,
    start_time: int = 0,
    library_item_id: str | None = None,
) -> dict[str, Any]:
    library_id = library_item_id if library_item_id is not None else f"item-{session_id}"
    started = ago_ms(days=days_ago)
    return {
        "id": session_id,
        "userId": "abs-user-1",
        "libraryId": "lib-1",
        "libraryItemId": library_id,
        "bookId": f"book-{session_id}",
        "episodeId": None,
        "mediaType": media_type,
        "mediaMetadata": {
            "title": title,
            "subtitle": "",
            "authors": [{"id": "author-1", "name": author}],
            "narrators": [narrator],
            "series": series or [],
            "genres": ["Fantasy"],
            "publishedYear": 2024,
            "publisher": publisher,
            "description": "A description.",
            "isbn": "9780000000000",
            "asin": asin,
            "language": "german",
            "explicit": False,
            "abridged": False,
        },
        "displayTitle": title,
        "displayAuthor": author,
        "coverPath": f"/metadata/items/{library_id}/cover.jpg",
        "duration": 40000.0,
        "playMethod": 0,
        "deviceInfo": {"clientName": device, "deviceName": device},
        "serverVersion": "2.17.0",
        "date": datetime.now(UTC).strftime("%Y-%m-%d"),
        "timeListening": time_listening,
        "startTime": start_time,
        "currentTime": start_time + time_listening,
        "startedAt": started,
        "updatedAt": started + time_listening * 1000,
        "user": {"id": "abs-user-1", "username": "akadmin"},
    }


USERS = [
    {"id": "u-email", "username": "akadmin", "email": "ale.bartsch@gmail.com"},
    {"id": "u-name", "username": "FirstSanny", "email": "other@example.com"},
]


def history_client(
    settings: Settings,
    fake: FakeHistoryAbs,
    *,
    user: str = "alice",
    email: str = "alice@example.com",
):
    return client_for(
        settings,
        user=user,
        csrf="tok",
        email=email,
        abs_factory=lambda _settings: fake,
    )


def test_history_requires_login(settings: Settings) -> None:
    with client_for(settings) as client:
        response = client.get("/history?full=1", follow_redirects=False)
        cover = client.get("/history/cover/item-1", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/auth/login"
    assert cover.status_code == 302


def test_history_not_configured(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        page = client.get("/history?full=1")
        cover = client.get("/history/cover/item-1")
    assert page.status_code == 200
    assert "not configured" in page.text
    assert "Audiobookshelf" in page.text
    assert "Settings" in page.text
    assert cover.status_code == 404


def test_history_page_links_in_nav(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        page = client.get("/")
    assert 'href="/history"' in page.text
    assert ">Listening</a>" in page.text


def test_history_unmapped_explains_looked_up_identity(settings: Settings) -> None:
    fake = FakeHistoryAbs(users=USERS)
    with history_client(settings, fake, user="Stranger", email="stranger@example.com") as client:
        page = client.get("/history?full=1")
    assert page.status_code == 200
    assert "could not be matched to an Audiobookshelf user" in page.text
    assert "stranger@example.com" in page.text
    assert "Stranger" in page.text
    assert fake.session_calls == []


def test_history_email_match_wins_over_username(settings: Settings) -> None:
    fake = FakeHistoryAbs(
        users=USERS,
        sessions={
            "u-email": [make_session("s1", title="Email Match Book")],
            "u-name": [make_session("s2", title="Username Match Book")],
        },
    )
    with history_client(
        settings,
        fake,
        user="FirstSanny",
        email="ALE.BARTSCH@GMAIL.COM",
    ) as client:
        page = client.get("/history?full=1")
    assert "Email Match Book" in page.text
    assert "Username Match Book" not in page.text
    assert fake.session_calls == [("u-email", 0)]


def test_history_username_fallback(settings: Settings) -> None:
    fake = FakeHistoryAbs(
        users=[{"id": "u-name", "username": "FirstSanny", "email": "other@example.com"}],
        sessions={"u-name": [make_session("s1", title="Username Fallback Book")]},
    )
    with history_client(settings, fake, user="firstsanny", email="nobody@example.com") as client:
        page = client.get("/history?full=1")
    assert "Username Fallback Book" in page.text
    assert fake.session_calls == [("u-name", 0)]


def test_history_unavailable_when_users_fail(settings: Settings) -> None:
    fake = FakeHistoryAbs(users=USERS, sessions={"u-email": []}, fail_users=True)
    with history_client(settings, fake) as client:
        page = client.get("/history?full=1")
    assert page.status_code == 200
    assert "unavailable" in page.text
    assert "could not be reached" in page.text


def test_history_unavailable_when_sessions_fail(settings: Settings) -> None:
    fake = FakeHistoryAbs(users=USERS, sessions={"u-email": []}, fail_sessions=True)
    with history_client(settings, fake, user="akadmin", email="ale.bartsch@gmail.com") as client:
        page = client.get("/history?full=1")
    assert page.status_code == 200
    assert "unavailable" in page.text


def test_history_list_summary_and_filters(settings: Settings) -> None:
    sessions = [
        make_session(
            "s1",
            title="The Cradle",
            author="Will Wight",
            narrator="Travis Baldree",
            asin="B0TEST0001",
            publisher="Hidden Gnome",
            series=[{"name": "Cradle", "sequence": "1"}],
            device="iPhone",
            days_ago=1,
            time_listening=3900,
            start_time=3600,
        ),
        make_session(
            "s2",
            title="Tech Talk Daily",
            author="Host Person",
            media_type="podcast",
            device="Web",
            days_ago=10,
            time_listening=300,
        ),
        make_session(
            "s3",
            title="Old Mystery",
            author="Agatha Christie",
            device="Android",
            days_ago=100,
            time_listening=600,
        ),
        make_session(
            "s4",
            title="Cradle Fallback",
            author="Other Writer",
            narrator="Travis Baldree",
            device="iPhone",
            days_ago=2,
            time_listening=1200,
        ),
    ]
    fake = FakeHistoryAbs(
        users=USERS,
        sessions={"u-email": sessions},
        covers={"item-s1": b"\xff\xd8\xffcover"},
    )
    with history_client(settings, fake, user="akadmin", email="ale.bartsch@gmail.com") as client:
        page = client.get("/history?full=1")
        assert page.status_code == 200
        assert "The Cradle" in page.text
        assert "by Will Wight" in page.text
        assert "Cradle #1" in page.text
        assert "1 h 05 min" in page.text
        assert "starts at 1 h" in page.text
        assert "4 sessions · 1 h 40 min listened · 4 different titles" in page.text
        assert 'src="/history/cover/item-s1"' in page.text
        assert 'name="q"' in page.text
        assert 'name="range"' in page.text
        assert 'name="type"' in page.text
        assert 'name="device"' in page.text
        assert 'name="sort"' in page.text
        assert '<option value="iPhone"' in page.text
        assert 'action="/history"' in page.text
        assert 'href="/history"' in page.text  # Reset link

        search = client.get("/history?full=1&q=cradle")
        assert "The Cradle" in search.text
        assert "Cradle Fallback" in search.text
        assert "Tech Talk Daily" not in search.text
        assert "Old Mystery" not in search.text
        assert 'value="cradle"' in search.text

        narrator = client.get("/history?full=1&q=travis")
        assert "The Cradle" in narrator.text
        assert "Cradle Fallback" in narrator.text
        assert "Tech Talk Daily" not in narrator.text

        publisher = client.get("/history?full=1&q=hidden+gnome")
        assert "The Cradle" in publisher.text
        assert "Cradle Fallback" not in publisher.text

        asin_search = client.get("/history?full=1&q=b0test0001")
        assert "The Cradle" in asin_search.text
        assert "Old Mystery" not in asin_search.text

        last_30 = client.get("/history?full=1&range=30")
        assert "The Cradle" in last_30.text
        assert "Tech Talk Daily" in last_30.text
        assert "Cradle Fallback" in last_30.text
        assert "Old Mystery" not in last_30.text
        assert "3 sessions" in last_30.text

        last_7 = client.get("/history?full=1&range=7")
        assert "The Cradle" in last_7.text
        assert "Cradle Fallback" in last_7.text
        assert "Tech Talk Daily" not in last_7.text
        assert "2 sessions" in last_7.text

        podcasts = client.get("/history?full=1&type=podcast")
        assert "Tech Talk Daily" in podcasts.text
        assert "The Cradle" not in podcasts.text
        assert "1 session" in podcasts.text

        iphone = client.get("/history?full=1&device=iPhone")
        assert "The Cradle" in iphone.text
        assert "Cradle Fallback" in iphone.text
        assert "Tech Talk Daily" not in iphone.text
        assert "Old Mystery" not in iphone.text

        oldest = client.get("/history?full=1&sort=oldest")
        assert oldest.text.index("Old Mystery") < oldest.text.index("The Cradle")
        newest = client.get("/history?full=1&sort=newest")
        assert newest.text.index("The Cradle") < newest.text.index("Old Mystery")

        empty = client.get("/history?full=1&q=nothing-matches-this")
        assert "No listening sessions match these filters." in empty.text

    # Sessions are fetched once and reused from the 2-minute cache.
    assert fake.session_calls == [("u-email", 0)]
    assert fake.user_calls == 1


def test_history_pagination(settings: Settings) -> None:
    sessions = [
        make_session(f"s{i}", title=f"Book {i}", days_ago=i, time_listening=600) for i in range(60)
    ]
    fake = FakeHistoryAbs(users=USERS, sessions={"u-email": sessions})
    with history_client(settings, fake, user="akadmin", email="ale.bartsch@gmail.com") as client:
        first = client.get("/history?full=1")
        second = client.get("/history?full=1&page=2")
        sorted_oldest = client.get("/history?full=1&page=1&sort=oldest")
    assert first.status_code == 200
    assert first.text.count('class="history-row"') == 50
    assert "60 sessions" in first.text
    assert "Page 1 of 2" in first.text
    assert "Book 0" in first.text
    assert "Book 59" not in first.text
    assert "page=2" in first.text
    assert 'rel="next"' in first.text
    assert second.status_code == 200
    assert second.text.count('class="history-row"') == 10
    assert "Page 2 of 2" in second.text
    assert "Book 59" in second.text
    assert "Book 0<" not in second.text
    assert "page=1" in second.text
    assert 'rel="prev"' in second.text
    # Page number is clamped and the query is preserved.
    assert "Page 1 of 2" in sorted_oldest.text
    assert "Book 59" in sorted_oldest.text
    assert "sort=oldest" in sorted_oldest.text


def test_history_cover_proxy(settings: Settings) -> None:
    fake = FakeHistoryAbs(
        users=USERS,
        sessions={"u-email": []},
        covers={"item-cover": b"\xff\xd8\xff\xe0jpegdata"},
    )
    with history_client(settings, fake, user="akadmin", email="ale.bartsch@gmail.com") as client:
        response = client.get("/history/cover/item-cover")
        missing = client.get("/history/cover/item-missing")
        invalid = client.get("/history/cover/bad!id")
        too_long = client.get("/history/cover/" + "a" * 65)
    assert response.status_code == 200
    assert response.content == b"\xff\xd8\xff\xe0jpegdata"
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "private, max-age=86400"
    assert missing.status_code == 404
    assert missing.content == b""
    assert invalid.status_code == 404
    assert too_long.status_code == 404
    assert fake.cover_calls == ["item-cover", "item-missing"]


def test_history_cover_proxy_returns_404_on_abs_error(settings: Settings) -> None:
    fake = FakeHistoryAbs(users=USERS, sessions={"u-email": []}, fail_cover=True)
    with history_client(settings, fake, user="akadmin", email="ale.bartsch@gmail.com") as client:
        response = client.get("/history/cover/item-1")
    assert response.status_code == 404
    assert response.content == b""


def test_history_groups_sessions_per_title_and_links_details(settings: Settings) -> None:
    sessions = [
        make_session(
            "s1",
            title="Dungeon Crawler Carl",
            author="Matt Dinniman",
            asin="B0HP21MQ8F",
            days_ago=5,
            time_listening=600,
            library_item_id="item-a",
        ),
        make_session(
            "s2",
            title="Dungeon Crawler Carl",
            author="Matt Dinniman",
            asin="B0HP21MQ8F",
            days_ago=1,
            time_listening=900,
            library_item_id="item-a",
        ),
        make_session("s3", title="Other Book", author="Someone", days_ago=2, time_listening=300),
    ]
    fake = FakeHistoryAbs(users=USERS, sessions={"u-email": sessions})
    with history_client(settings, fake, user="akadmin", email="ale.bartsch@gmail.com") as client:
        page = client.get("/history?full=1")
        assert page.status_code == 200
        assert page.text.count('class="history-row"') == 2
        assert page.text.count("Dungeon Crawler Carl") == 1
        assert 'href="/titles/B0HP21MQ8F"' in page.text
        assert "Last session:" in page.text
        assert "2 sessions · 25 min in total" in page.text
        assert page.text.count('class="history-row-link"') == 2


def test_history_shell_loads_rows_asynchronously(settings: Settings) -> None:
    sessions = [
        make_session(
            "s1",
            title="Async Book",
            days_ago=1,
            time_listening=300,
            asin="B0HP21MQ8F",
            library_item_id="item-x",
        )
    ]
    fake = FakeHistoryAbs(users=USERS, sessions={"u-email": sessions})
    with history_client(settings, fake, user="akadmin", email="ale.bartsch@gmail.com") as client:
        shell = client.get("/history")
        assert shell.status_code == 200
        assert 'id="history-app"' in shell.text
        assert 'data-src="/history/rows?' in shell.text
        assert 'class="history-row"' not in shell.text
        assert "/static/history.js" in shell.text
        fragment = client.get("/history/rows?q=async")
        assert fragment.status_code == 200
        assert "Async Book" in fragment.text
        assert 'class="history-row"' in fragment.text
        assert "<!doctype html>" not in fragment.text.lower()
        assert fake.session_calls == [("u-email", 0)]


def test_listening_history_fetches_every_session_beyond_the_old_cap() -> None:
    sessions = [{"id": f"s{index:05d}"} for index in range(2505)]
    fake = FakeHistoryAbs(users=USERS, sessions={"u-email": sessions})
    fetched = _fetch_abs_sessions(fake, "u-email")
    assert len(fetched) == 2505
    # Five full pages of 500 plus the trailing five sessions.
    assert sorted(fake.session_calls) == [("u-email", page) for page in range(6)]
