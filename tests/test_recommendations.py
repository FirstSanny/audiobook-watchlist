from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

import httpx
import pytest

from app import db, recommender
from app.audible import parse_product
from app.config import Settings
from app.recommender import LlmClient, LlmError
from tests.conftest import client_for
from tests.test_history import USERS, FakeHistoryAbs, make_session
from tests.test_routes import FakeCatalog, catalog_product, make_title, make_watch

T0 = "2026-12-25T00:00:00Z"
CATEGORY_TREE = [
    {
        "id": "18571910011",
        "name": "Science Fiction & Fantasy",
        "children": [{"id": "18571911011", "name": "Fantasy", "children": []}],
    },
    {
        "id": "18571912011",
        "name": "Krimi & Thriller",
        "children": [{"id": "18571913011", "name": "Krimi", "children": []}],
    },
]


def llm_settings(settings: Settings, **updates: object) -> Settings:
    base: dict[str, object] = {
        "llm_enabled": True,
        "llm_base_url": "https://llm.example.com/v1",
        "llm_model": "hermes-agent",
        "llm_api_key": "llm-secret-key",
    }
    base.update(updates)
    return settings.model_copy(update=base)


class FakeLlm:
    """Records prompts and replays scripted answers."""

    def __init__(self, *replies: str | Exception) -> None:
        self.replies = list(replies)
        self.calls: list[list[dict[str, str]]] = []
        self.closed = False

    def chat(self, messages: list[dict[str, str]], **kwargs: object) -> str:
        self.calls.append(messages)
        reply = self.replies.pop(0) if self.replies else "{}"
        if isinstance(reply, Exception):
            raise reply
        return reply

    def close(self) -> None:
        self.closed = True


def user_prompt(messages: list[dict[str, str]]) -> str:
    return "\n".join(message["content"] for message in messages)


def make_profile() -> recommender.HistoryProfile:
    sessions = [
        make_session(
            "s1",
            title="Dragon Wardens",
            author="Anna Example",
            narrator="Nora Voice",
            asin="B0HEARD001",
            series=[{"name": "Drachenwacht", "sequence": "1"}],
            days_ago=1,
            time_listening=3600,
        ),
        make_session(
            "s2",
            title="Dragon Wardens 2",
            author="Anna Example",
            narrator="Nora Voice",
            asin="B0HEARD002",
            days_ago=3,
            time_listening=1800,
        ),
        make_session(
            "s3",
            title="Tech Talk Daily",
            author="Host Person",
            media_type="podcast",
            days_ago=2,
            time_listening=9000,
        ),
    ]
    return recommender.build_history_profile(sessions)


def fantasy_catalogue() -> FakeCatalog:
    return FakeCatalog(
        categories=CATEGORY_TREE,
        category_results={
            ("18571911011", "AvgRating", 0): [
                catalog_product("B0RANK0001", "Der Kampf des Drachen", release="2024-03-01"),
                catalog_product("B0RANK0002", "Zu viel Krieg", release="2023-01-01"),
                catalog_product("B0WATCH001", "Schon auf der Liste", release="2022-01-01"),
                catalog_product("B0FUTURE01", "Künftiges Buch", release="2099-01-01"),
                catalog_product("B0HEARD009", "Schon gehört", release="2021-01-01"),
            ]
        },
        author_results={
            "Anna Example": [
                catalog_product("B0AUTHOR01", "Neues von Anna", release="2024-06-01"),
            ]
        },
        keyword_results={
            "Fantasy Kampf": [
                catalog_product("B0KEYWORD1", "Fantasy Kampf Band 1", release="2024-02-02")
            ]
        },
    )


def test_build_history_profile_weights_titles_and_ignores_podcasts() -> None:
    profile = make_profile()
    assert [title["title"] for title in profile.titles] == [
        "Dragon Wardens",
        "Dragon Wardens 2",
    ]
    assert profile.titles[0]["series"] == ["Drachenwacht #1"]
    assert profile.titles[0]["genres"] == ["Fantasy"]
    assert profile.asins == {"B0HEARD001", "B0HEARD002"}
    assert profile.authors == [("Anna Example", pytest.approx(5400.0))]
    assert profile.genres == [("Fantasy", pytest.approx(5400.0))]
    assert profile.narrators == [("Nora Voice", pytest.approx(5400.0))]
    assert profile.listen_seconds == pytest.approx(5400.0)
    assert not profile.empty


def test_empty_history_profile_and_summary() -> None:
    profile = recommender.build_history_profile([])
    assert profile.empty
    assert recommender.profile_summary(profile) == "(no listening history yet)"


def test_profile_summary_lists_history() -> None:
    summary = recommender.profile_summary(make_profile())
    assert "Dragon Wardens" in summary
    assert "Most listened authors: Anna Example" in summary
    assert "Most listened genres: Fantasy" in summary


def test_extract_json_tolerates_code_fences_and_think_blocks() -> None:
    text = '<think>hmm</think>\n```json\n{"picks": [{"asin": "B0X", "reason": "ok"}]}\n```'
    assert recommender.extract_json(text) == {"picks": [{"asin": "B0X", "reason": "ok"}]}
    with pytest.raises(LlmError):
        recommender.extract_json("no json here")
    with pytest.raises(LlmError):
        recommender.extract_json("{broken")


def test_parse_plan_caps_lists_and_ignores_noise() -> None:
    plan = recommender.parse_plan(
        json.dumps(
            {
                "categories": ["1", "2", "3", "4", "5"],
                "keywords": ["a", "b", "c", "d"],
                "authors": ["  Anna   Example  ", ""],
                "extra": True,
            }
        )
    )
    assert plan["categories"] == ["1", "2", "3", "4"]
    assert plan["keywords"] == ["a", "b", "c"]
    assert plan["authors"] == ["Anna Example"]
    with pytest.raises(LlmError):
        recommender.parse_plan("[]")


def test_parse_picks_only_keeps_real_candidates() -> None:
    candidates = [
        parse_product(catalog_product("B0AAA00001", "A"), region="de", today=date(2026, 1, 1)),
        parse_product(catalog_product("B0BBB00002", "B"), region="de", today=date(2026, 1, 1)),
    ]
    picks = recommender.parse_picks(
        json.dumps(
            {
                "picks": [
                    {"asin": "b0bbb00002", "reason": "  gut   erklärt "},
                    {"asin": "B0INVENTED", "reason": "erfunden"},
                    {"asin": "B0BBB00002", "reason": "doppelt"},
                    {"asin": "B0AAA00001", "reason": "a" * 500},
                ]
            }
        ),
        candidates,
    )
    assert [pick.info.asin for pick in picks] == ["B0BBB00002", "B0AAA00001"]
    assert picks[0].reason == "gut erklärt"
    assert len(picks[1].reason) == recommender.REASON_CLIP
    with pytest.raises(LlmError):
        recommender.parse_picks('{"picks": "nope"}', candidates)


def test_llm_client_posts_openai_payload_and_strips_reasoning() -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "<think>hm</think>\nHallo"}}]},
        )

    client = LlmClient(
        base_url="https://llm.example.com/v1/",
        model="hermes-agent",
        api_key="secret",
        transport=httpx.MockTransport(handler),
    )
    try:
        reply = client.chat([{"role": "user", "content": "Hi"}])
    finally:
        client.close()
    assert reply == "Hallo"
    assert captured["url"] == "https://llm.example.com/v1/chat/completions"
    assert captured["auth"] == "Bearer secret"
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["model"] == "hermes-agent"
    assert body["messages"] == [{"role": "user", "content": "Hi"}]


def test_llm_client_reports_http_errors_and_empty_answers() -> None:
    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limited")

    client = LlmClient(
        base_url="https://llm.example.com/v1",
        model="m",
        transport=httpx.MockTransport(failing),
    )
    try:
        with pytest.raises(LlmError) as excinfo:
            client.chat([{"role": "user", "content": "Hi"}])
    finally:
        client.close()
    assert "HTTP 429" in str(excinfo.value)
    assert "rate limited" in str(excinfo.value)

    def empty(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})

    client = LlmClient(
        base_url="https://llm.example.com/v1",
        model="m",
        transport=httpx.MockTransport(empty),
    )
    try:
        with pytest.raises(LlmError):
            client.chat([{"role": "user", "content": "Hi"}])
    finally:
        client.close()


def test_llm_client_wraps_network_errors() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = LlmClient(
        base_url="https://llm.example.com/v1",
        model="m",
        transport=httpx.MockTransport(broken),
    )
    try:
        with pytest.raises(LlmError, match="unreachable"):
            client.chat([{"role": "user", "content": "Hi"}])
    finally:
        client.close()


def test_recommend_with_llm_plans_then_picks_real_candidates(settings: Settings) -> None:
    active = llm_settings(settings)
    catalogue = fantasy_catalogue()
    llm = FakeLlm(
        json.dumps(
            {
                "categories": ["18571911011"],
                "keywords": ["Fantasy Kampf"],
                "authors": ["Anna Example"],
            }
        ),
        json.dumps(
            {
                "picks": [
                    {"asin": "B0RANK0001", "reason": "Kampf, aber mit Fokus auf Figuren."},
                    {"asin": "B0INVENTED", "reason": "gibt es nicht"},
                    {"asin": "B0KEYWORD1", "reason": "passt zum Wunsch."},
                ]
            }
        ),
    )
    result = recommender.recommend_with_llm(
        active,
        make_profile(),
        "Fantasy mit Kampf, aber nicht zu kampflastig",
        lang="de",
        llm=llm,
        excluded={"B0WATCH001", "B0HEARD001", "B0HEARD002", "B0HEARD009"},
        client_factory=lambda _settings: catalogue,
        cache=None,
    )
    assert [pick.info.asin for pick in result.picks] == ["B0RANK0001", "B0KEYWORD1"]
    assert result.picks[0].reason == "Kampf, aber mit Fokus auf Figuren."
    assert result.note == ""
    assert len(llm.calls) == 2

    planner = user_prompt(llm.calls[0])
    assert "Fantasy mit Kampf, aber nicht zu kampflastig" in planner
    assert "18571911011 | Fantasy" in planner or "Fantasy [18571911011]" in planner
    assert "Most listened authors: Anna Example" in planner
    assert "German" in planner

    ranker = user_prompt(llm.calls[1])
    assert "B0RANK0001" in ranker
    assert "B0KEYWORD1" in ranker
    assert "B0WATCH001" not in ranker  # already on the watchlist
    assert "B0HEARD001" not in ranker  # already listened
    assert "B0FUTURE01" not in ranker  # preorder
    assert "Zu viel Krieg" in ranker
    assert "German" in ranker

    assert ("category", 0, "18571911011", "AvgRating") in catalogue.calls
    assert ("search", 0, None, None, "Fantasy Kampf") in catalogue.calls
    assert ("search", 0, "Anna Example", None, None) in catalogue.calls


def test_recommend_with_llm_falls_back_to_wish_keywords(settings: Settings) -> None:
    active = llm_settings(settings)
    catalogue = fantasy_catalogue()
    llm = FakeLlm(
        json.dumps({"categories": [], "keywords": [], "authors": []}),
        json.dumps({"picks": [{"asin": "B0KEYWORD1", "reason": "passt"}]}),
    )
    result = recommender.recommend_with_llm(
        active,
        make_profile(),
        "Fantasy Kampf, bitte spannend",
        lang="en",
        llm=llm,
        excluded={"B0WATCH001"},
        client_factory=lambda _settings: catalogue,
        cache=None,
    )
    assert [pick.info.asin for pick in result.picks] == ["B0KEYWORD1"]
    assert ("search", 0, None, None, "Fantasy Kampf") in catalogue.calls


def test_recommend_with_llm_reports_missing_candidates_and_empty_picks(
    settings: Settings,
) -> None:
    active = llm_settings(settings)
    empty_catalogue = FakeCatalog(categories=CATEGORY_TREE)
    llm = FakeLlm(json.dumps({"categories": ["18571911011"], "keywords": [], "authors": []}))
    result = recommender.recommend_with_llm(
        active,
        make_profile(),
        "Nischenthema",
        lang="en",
        llm=llm,
        excluded=set(),
        client_factory=lambda _settings: empty_catalogue,
        cache=None,
    )
    assert result.picks == []
    assert result.note == "no_candidates"
    assert len(llm.calls) == 1  # no ranking call without candidates

    catalogue = fantasy_catalogue()
    llm = FakeLlm(
        json.dumps({"categories": ["18571911011"], "keywords": [], "authors": []}),
        json.dumps({"picks": [{"asin": "B0INVENTED", "reason": "x"}]}),
    )
    result = recommender.recommend_with_llm(
        active,
        make_profile(),
        "Wunsch",
        lang="en",
        llm=llm,
        excluded=set(),
        client_factory=lambda _settings: catalogue,
        cache=None,
    )
    assert result.picks == []
    assert result.note == "no_picks"


def test_recommend_with_llm_survives_catalogue_outage(settings: Settings) -> None:
    active = llm_settings(settings)
    down = FakeCatalog(fail=True)
    llm = FakeLlm(json.dumps({"categories": ["18571911011"], "keywords": [], "authors": []}))
    result = recommender.recommend_with_llm(
        active,
        make_profile(),
        "Fantasy",
        lang="en",
        llm=llm,
        excluded=set(),
        client_factory=lambda _settings: down,
        cache=None,
    )
    assert result.note == "no_candidates"
    planner = user_prompt(llm.calls[0])
    assert "(category tree unavailable)" in planner


def test_history_rails_follow_top_author_and_genre(settings: Settings) -> None:
    active = llm_settings(settings)
    catalogue = fantasy_catalogue()
    rails = recommender.history_rails(
        active,
        make_profile(),
        excluded={"B0WATCH001", "B0HEARD001", "B0HEARD002", "B0HEARD009"},
        client_factory=lambda _settings: catalogue,
        cache=None,
    )
    assert [rail.label for rail in rails] == [
        "Because you listened to {name}",
        "More {genre}",
    ]
    assert rails[0].params == {"name": "Anna Example"}
    assert [info.asin for info in rails[0].titles] == ["B0AUTHOR01"]
    assert rails[1].params == {"genre": "Fantasy"}
    assert [info.asin for info in rails[1].titles] == ["B0RANK0001", "B0RANK0002"]


def test_history_rails_respect_language_filter(settings: Settings) -> None:
    active = llm_settings(settings)
    catalogue = FakeCatalog(
        categories=CATEGORY_TREE,
        author_results={
            "Anna Example": [
                catalog_product("B0GERMAN01", "Deutsch", release="2024-01-01", language="german"),
                catalog_product("B0ENGLISH1", "English", release="2024-01-01", language="english"),
            ]
        },
    )
    rails = recommender.history_rails(
        active,
        make_profile(),
        excluded=set(),
        client_factory=lambda _settings: catalogue,
        cache=None,
        languages=frozenset({"german"}),
    )
    assert [info.asin for info in rails[0].titles] == ["B0GERMAN01"]


def test_composite_abs_genres_are_split_for_prompts_and_rails(settings: Settings) -> None:
    session = make_session("s1", title="Buch", author="Anna Example", time_listening=600)
    session["mediaMetadata"]["genres"] = ["Abenteuer, Fantasy"]
    profile = recommender.build_history_profile([session])
    assert profile.titles[0]["genres"] == ["Abenteuer", "Fantasy"]
    assert ("Fantasy", pytest.approx(600.0)) in profile.genres
    catalogue = FakeCatalog(
        categories=CATEGORY_TREE,
        category_results={
            ("18571911011", "AvgRating", 0): [catalog_product("B0GENRE001", "Genretitel")]
        },
    )
    rails = recommender.history_rails(
        settings,
        profile,
        excluded=set(),
        client_factory=lambda _settings: catalogue,
        cache=None,
    )
    assert rails[-1].label == "More {genre}"
    assert rails[-1].params == {"genre": "Fantasy"}
    assert [info.asin for info in rails[-1].titles] == ["B0GENRE001"]


def test_genre_rail_prefers_the_specific_subcategory(settings: Settings) -> None:
    tree = [
        {
            "id": "999",
            "name": "Literatur & Belletristik",
            "children": [{"id": "998", "name": "Klassiker", "children": []}],
        },
        {
            "id": "18571910011",
            "name": "Science Fiction & Fantasy",
            "children": [{"id": "18571911011", "name": "Fantasy", "children": []}],
        },
    ]
    session = make_session("s1", title="Buch", author="Anna Example", time_listening=600)
    session["mediaMetadata"]["genres"] = ["Belletristik, Fantasy"]
    profile = recommender.build_history_profile([session])
    assert [name for name, _ in profile.genres][:2] == ["Belletristik", "Fantasy"]
    catalogue = FakeCatalog(
        categories=tree,
        category_results={
            ("18571911011", "AvgRating", 0): [catalog_product("B0GENRE001", "Genretitel")],
            ("999", "AvgRating", 0): [catalog_product("B0GENERIC1", "Belletristik-Titel")],
        },
    )
    rails = recommender.history_rails(
        settings,
        profile,
        excluded=set(),
        client_factory=lambda _settings: catalogue,
        cache=None,
    )
    assert rails[-1].params == {"genre": "Fantasy"}
    assert [info.asin for info in rails[-1].titles] == ["B0GENRE001"]


def test_find_category_by_name_matches_children_and_fuzzy() -> None:
    assert recommender.find_category_by_name(CATEGORY_TREE, "Fantasy")["id"] == "18571911011"
    assert (
        recommender.find_category_by_name(CATEGORY_TREE, "science fiction & fantasy")["id"]
        == "18571910011"
    )
    assert recommender.find_category_by_name(CATEGORY_TREE, "Krimi")["id"] == "18571913011"
    assert recommender.find_category_by_name(CATEGORY_TREE, "Sachbuch") is None


def history_fake() -> FakeHistoryAbs:
    sessions = [
        make_session(
            "s1",
            title="Dragon Wardens",
            author="Anna Example",
            narrator="Nora Voice",
            asin="B0HEARD001",
            series=[{"name": "Drachenwacht", "sequence": "1"}],
            days_ago=1,
            time_listening=3600,
        )
    ]
    return FakeHistoryAbs(users=USERS, sessions={"u-email": sessions})


def history_client(settings: Settings, *, llm_factory=None, abs_fake=None):
    return client_for(
        settings,
        user="akadmin",
        csrf="tok",
        email="ale.bartsch@gmail.com",
        audible_factory=lambda _settings: fantasy_catalogue(),
        abs_factory=lambda _settings: abs_fake or history_fake(),
        llm_factory=llm_factory,
    )


def abs_item(
    item_id: str,
    title: str,
    *,
    author: str = "Anna Example",
    asin: str = "",
    series: str = "",
    added_at: int = 1_700_000_000_000,
    cover: bool = True,
) -> dict[str, Any]:
    return {
        "id": item_id,
        "mediaType": "book",
        "addedAt": added_at,
        "media": {
            "coverPath": f"/metadata/items/{item_id}/cover.jpg" if cover else None,
            "duration": 36000.0,
            "metadata": {
                "title": title,
                "authorName": author,
                "asin": asin,
                "seriesName": series,
            },
        },
    }


def test_recs_fragment_requires_login(settings: Settings) -> None:
    with client_for(settings) as client:
        response = client.get("/recommendations", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/auth/login"


def test_discover_page_loads_recommendations_fragment_at_the_top(settings: Settings) -> None:
    with history_client(settings) as client:
        page = client.get("/discover")
        wished = client.get("/discover?wish=Fantasy")
        search = client.get("/discover?q=Primal")
    assert 'id="discover-recs"' in page.text
    assert 'data-recs-src="/recommendations"' in page.text
    assert "recs.js" in page.text
    assert page.text.index("discover-recs") < page.text.index("search-page-form")
    assert 'data-recs-src="/recommendations?wish=Fantasy"' in wished.text
    assert "discover-recs" not in search.text
    assert "recs.js" not in search.text


def test_history_page_has_no_recommendations_panel(settings: Settings) -> None:
    with history_client(settings) as client:
        page = client.get("/history")
        full = client.get("/history?full=1")
    assert "history-recs" not in page.text
    assert "recs.js" not in page.text
    assert "discover-recs" not in full.text


def test_recs_fragment_shows_history_rails_without_llm(settings: Settings) -> None:
    with history_client(settings) as client:
        fragment = client.get("/recommendations")
    assert fragment.status_code == 200
    assert "Recommendations" in fragment.text
    assert "Because you listened to Anna Example" in fragment.text
    assert "More Fantasy" in fragment.text
    assert "B0AUTHOR01" in fragment.text
    assert "B0RANK0001" in fragment.text
    assert "Wish-based recommendations need an LLM connection." in fragment.text
    assert 'name="wish"' not in fragment.text
    assert "Picked for you" not in fragment.text


def test_recs_fragment_without_history_explains_the_missing_connection(
    settings: Settings,
) -> None:
    unconfigured = settings.model_copy(update={"abs_base_url": "", "abs_api_key": ""})
    with client_for(unconfigured, user="akadmin", csrf="tok") as client:
        fragment = client.get("/recommendations")
    assert fragment.status_code == 200
    assert "Recommendations" in fragment.text
    assert 'name="wish"' not in fragment.text
    assert "Connect Audiobookshelf" in fragment.text


def test_recs_fragment_renders_llm_picks_with_reasons(settings: Settings) -> None:
    active = llm_settings(settings)
    llm = FakeLlm(
        json.dumps({"categories": ["18571911011"], "keywords": [], "authors": ["Anna Example"]}),
        json.dumps(
            {
                "picks": [
                    {"asin": "B0RANK0001", "reason": "Genau dein Wunsch: Kampf mit Figuren."},
                    {"asin": "B0AUTHOR01", "reason": "Vom Autor deines letzten Buchs."},
                ]
            }
        ),
    )
    with history_client(active, llm_factory=lambda _settings: llm) as client:
        fragment = client.get("/recommendations?wish=Fantasy%20mit%20Kampf")
    assert fragment.status_code == 200
    assert "Picked for you" in fragment.text
    assert "Genau dein Wunsch: Kampf mit Figuren." in fragment.text
    assert "Vom Autor deines letzten Buchs." in fragment.text
    assert 'class="reco-reason"' in fragment.text
    assert "For: Fantasy mit Kampf" in fragment.text
    assert len(llm.calls) == 2
    assert "Fantasy mit Kampf" in user_prompt(llm.calls[0])
    # Picked titles are not repeated in the history shelves.
    rails = fragment.text.split("More Fantasy")[-1]
    assert "B0RANK0001" not in rails


def test_recs_fragment_caches_llm_results_per_wish(settings: Settings) -> None:
    active = llm_settings(settings)
    llm = FakeLlm(
        json.dumps({"categories": ["18571911011"], "keywords": [], "authors": []}),
        json.dumps({"picks": [{"asin": "B0RANK0001", "reason": "passt"}]}),
    )
    with history_client(active, llm_factory=lambda _settings: llm) as client:
        first = client.get("/recommendations?wish=Fantasy")
        second = client.get("/recommendations?wish=Fantasy")
    assert "passt" in first.text
    assert "passt" in second.text
    assert len(llm.calls) == 2  # second request served from the cache


def test_recs_fragment_reports_llm_errors_and_keeps_rails(settings: Settings) -> None:
    active = llm_settings(settings)
    llm = FakeLlm(LlmError("LLM returned HTTP 500: kaputt"))
    with history_client(active, llm_factory=lambda _settings: llm) as client:
        fragment = client.get("/recommendations?wish=Fantasy")
    assert "The LLM request failed: LLM returned HTTP 500: kaputt" in fragment.text
    assert "Because you listened to Anna Example" in fragment.text


def test_recs_fragment_reports_empty_picks(settings: Settings) -> None:
    active = llm_settings(settings)
    llm = FakeLlm(
        json.dumps({"categories": ["18571911011"], "keywords": [], "authors": []}),
        json.dumps({"picks": []}),
    )
    with history_client(active, llm_factory=lambda _settings: llm) as client:
        fragment = client.get("/recommendations?wish=Unmoeglich")
    assert "The model did not pick any of the candidates" in fragment.text


def test_empty_wish_runs_history_only_recommendation(settings: Settings) -> None:
    active = llm_settings(settings)
    llm = FakeLlm(
        json.dumps({"categories": ["18571911011"], "keywords": [], "authors": []}),
        json.dumps({"picks": [{"asin": "B0RANK0001", "reason": "aus dem Verlauf"}]}),
    )
    with history_client(active, llm_factory=lambda _settings: llm) as client:
        fragment = client.get("/recommendations?wish=")
    assert "aus dem Verlauf" in fragment.text
    assert "no wish" in user_prompt(llm.calls[0]).lower()


def test_library_items_from_abs_parses_minified_items() -> None:
    items = [
        abs_item(
            "item-1",
            "Band 1",
            asin="b0lib00001",
            series="Drachenwacht",
            added_at=1_700_000_000_000,
        ),
        abs_item("item-2", "Ohne Cover", cover=False),
        {"id": "item-3", "mediaType": "podcast", "media": {"metadata": {"title": "Cast"}}},
        {"id": "item-4", "mediaType": "book", "media": {"metadata": {"title": ""}}},
        {"id": "", "mediaType": "book", "media": {"metadata": {"title": "Kein Id"}}},
    ]
    parsed = recommender.library_items_from_abs(items)
    assert [entry.item_id for entry in parsed] == ["item-1", "item-2"]
    first = parsed[0]
    assert first.title == "Band 1"
    assert first.authors == ("Anna Example",)
    assert first.asin == "B0LIB00001"
    assert first.series_name == "Drachenwacht"
    assert first.has_cover is True
    assert first.added_at == pytest.approx(1_700_000_000.0)
    assert first.duration_seconds == pytest.approx(36000.0)
    assert parsed[1].has_cover is False


def test_unheard_items_skips_listened_titles_by_item_and_asin() -> None:
    sessions = [
        make_session("s1", title="Gehoert per ID", asin="B0HEARD001", library_item_id="item-heard"),
        make_session(
            "s2", title="Gehoert per ASIN", asin="B0HEARD002", library_item_id="item-other"
        ),
    ]
    library = [
        recommender.LibraryItem(item_id="item-heard", title="Gehoert per ID"),
        recommender.LibraryItem(item_id="item-x", title="Gehoert per ASIN", asin="B0HEARD002"),
        recommender.LibraryItem(item_id="item-a", title="Neu", added_at=200.0),
        recommender.LibraryItem(item_id="item-b", title="Alt", added_at=100.0),
    ]
    shelf, total = recommender.unheard_items(library, sessions)
    assert total == 2
    assert [item.item_id for item in shelf] == ["item-a", "item-b"]

    shelf, total = recommender.unheard_items(library, sessions, limit=1)
    assert total == 2
    assert [item.item_id for item in shelf] == ["item-a"]


def test_unheard_items_prefers_series_continuations() -> None:
    profile = recommender.build_history_profile(
        [
            make_session(
                "s1",
                title="Band 1",
                author="Anna Example",
                series=[{"name": "Drachenwacht", "sequence": "1"}],
            )
        ]
    )
    names = recommender.profile_series_names(profile)
    assert names == {"drachenwacht"}
    library = [
        recommender.LibraryItem(item_id="item-new", title="Ganz neu", added_at=900.0),
        recommender.LibraryItem(
            item_id="item-s",
            title="Band 2",
            series_name="Drachenwacht",
            added_at=10.0,
        ),
    ]
    shelf, total = recommender.unheard_items(library, [], series_names=names)
    assert total == 2
    assert [item.item_id for item in shelf] == ["item-s", "item-new"]


def test_unheard_title_keys_covers_the_whole_library() -> None:
    sessions = [
        make_session("s1", title="Gehoert", asin="B0HEARD001", library_item_id="item-heard")
    ]
    library = [
        recommender.LibraryItem(item_id="item-heard", title="Gehoert", authors=("Anna Example",)),
        recommender.LibraryItem(
            item_id="item-a", title="Der Kampf des Drachen", authors=("Zogarth",), asin="B0X"
        ),
        recommender.LibraryItem(item_id="item-b", title="Gehoert per ASIN", asin="B0HEARD001"),
    ]
    keys = recommender.unheard_title_keys(library, sessions)
    assert keys == {recommender.title_identity("Der Kampf des Drachen", ["Zogarth"])}
    assert recommender.title_identity("  Der  Kampf-des Drachen! ", ["Zogarth"]) in keys


def test_heard_keys_ignores_podcasts() -> None:
    sessions = [
        make_session("p1", title="Cast", media_type="podcast", library_item_id="item-pod"),
        make_session("b1", title="Buch", asin="B0HEARD001", library_item_id="item-book"),
    ]
    item_ids, asins = recommender.heard_keys(sessions)
    assert item_ids == {"item-book"}
    assert asins == {"B0HEARD001"}


def test_recs_fragment_lists_unheard_library_titles(settings: Settings) -> None:
    active = settings.model_copy(
        update={
            "abs_base_url": "http://abs.example.com",
            "abs_api_key": "abs-key",
            "abs_public_url": "https://books.example.com",
        }
    )
    sessions = [
        make_session(
            "s1",
            title="Dragon Wardens",
            author="Anna Example",
            asin="B0HEARD001",
            series=[{"name": "Drachenwacht", "sequence": "1"}],
            days_ago=1,
            time_listening=3600,
        )
    ]
    fake_abs = FakeHistoryAbs(
        users=USERS,
        sessions={"u-email": sessions},
        items=[
            abs_item("item-heard", "Dragon Wardens", asin="B0HEARD001"),
            abs_item(
                "item-next",
                "Drachenwacht 2",
                series="Drachenwacht",
                asin="B0LIB00002",
                added_at=1_700_000_000_000,
            ),
            abs_item(
                "item-fresh",
                "Frisches Regal",
                asin="B0LIB00003",
                added_at=1_800_000_000_000,
            ),
            {"id": "item-pod", "mediaType": "podcast", "media": {"metadata": {"title": "Cast"}}},
        ],
    )
    with history_client(active, abs_fake=fake_abs) as client:
        fragment = client.get("/recommendations")
    assert fragment.status_code == 200
    assert "In Audiobookshelf, not listened yet" in fragment.text
    assert "2 unlistened titles in your library" in fragment.text
    shelf = fragment.text.split("not listened yet", 1)[1]
    assert "Drachenwacht 2" in shelf
    assert "Frisches Regal" in shelf
    assert shelf.index("Drachenwacht 2") < shelf.index("Frisches Regal")
    assert "item-heard" not in shelf
    assert "item-pod" not in shelf
    assert 'src="/history/cover/item-next"' in shelf
    assert 'href="/titles/B0LIB00002"' in shelf
    assert "https://books.example.com/item/" not in shelf
    assert "Anna Example" in shelf
    assert fake_abs.item_calls == ["lib-1"]


def test_recs_fragment_library_shelf_links_to_detail_page_without_public_url(
    settings: Settings,
) -> None:
    active = settings.model_copy(
        update={"abs_base_url": "http://abs.example.com", "abs_api_key": "abs-key"}
    )
    fake_abs = history_fake()
    fake_abs.items = [abs_item("item-plain", "Ohne ABS-URL", asin="B0LIB00009")]
    with history_client(active, abs_fake=fake_abs) as client:
        fragment = client.get("/recommendations")
    shelf = fragment.text.split("not listened yet", 1)[1]
    # Covers always open the title detail page first; Audiobookshelf is linked there.
    assert 'href="/titles/B0LIB00009"' in shelf
    assert "http://abs.example.com/item/item-plain" not in shelf


def test_recs_fragment_survives_library_failure(settings: Settings) -> None:
    fake_abs = history_fake()
    fake_abs.fail_items = True
    with history_client(settings, abs_fake=fake_abs) as client:
        fragment = client.get("/recommendations")
    assert fragment.status_code == 200
    assert "Because you listened to Anna Example" in fragment.text
    assert "not listened yet" not in fragment.text


def test_recs_fragment_without_history_hides_library_shelf(settings: Settings) -> None:
    unconfigured = settings.model_copy(update={"abs_base_url": "", "abs_api_key": ""})
    with client_for(unconfigured, user="akadmin", csrf="tok") as client:
        fragment = client.get("/recommendations")
    assert fragment.status_code == 200
    assert "not listened yet" not in fragment.text
    assert "unlistened titles" not in fragment.text


def test_recs_fragment_drops_titles_already_in_the_library_shelf(settings: Settings) -> None:
    active = llm_settings(settings)
    sessions = [
        make_session(
            "s1",
            title="Dragon Wardens",
            author="Anna Example",
            asin="B0HEARD001",
            series=[{"name": "Drachenwacht", "sequence": "1"}],
            days_ago=1,
            time_listening=3600,
        )
    ]
    fake_abs = FakeHistoryAbs(
        users=USERS,
        sessions={"u-email": sessions},
        items=[
            abs_item("item-heard", "Dragon Wardens", asin="B0HEARD001"),
            abs_item("item-dup", "Der Kampf des Drachen", author="Zogarth", asin="B0LIBP0001"),
        ],
    )
    llm = FakeLlm(
        json.dumps({"categories": ["18571911011"], "keywords": [], "authors": ["Anna Example"]}),
        json.dumps(
            {
                "picks": [
                    {"asin": "B0RANK0001", "reason": "steht schon im Regal"},
                    {"asin": "B0AUTHOR01", "reason": "wirklich neu"},
                ]
            }
        ),
    )
    with history_client(active, llm_factory=lambda _settings: llm, abs_fake=fake_abs) as client:
        fragment = client.get("/recommendations?wish=Fantasy")
    assert "wirklich neu" in fragment.text
    assert "steht schon im Regal" not in fragment.text
    # The library title is shown once, in the shelf, not again as a pick.
    assert fragment.text.count("Der Kampf des Drachen") == 1
    shelf = fragment.text.split("not listened yet", 1)[1]
    assert "Der Kampf des Drachen" in shelf
    assert "Neues von Anna" in fragment.text


def test_recs_fragment_drops_rail_titles_that_sit_in_the_library(settings: Settings) -> None:
    fake_abs = history_fake()
    fake_abs.items = [
        abs_item("item-heard", "Dragon Wardens", asin="B0HEARD001"),
        abs_item("item-dup", "Neues von Anna", author="Zogarth", asin="B0LIBR0001"),
    ]
    with history_client(settings, abs_fake=fake_abs) as client:
        fragment = client.get("/recommendations")
    assert "Because you listened to Anna Example" not in fragment.text
    assert "Der Kampf des Drachen" in fragment.text
    assert fragment.text.count("Neues von Anna") == 1


def test_settings_page_shows_llm_section(settings: Settings) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        db.upsert_login(conn, "root", T0)
    finally:
        conn.close()
    with client_for(settings, user="root", csrf="tok") as client:
        page = client.get("/settings")
    assert page.status_code == 200
    assert 'id="llm"' in page.text
    assert 'action="/settings/llm"' in page.text
    assert 'action="/settings/llm/test"' in page.text
    assert 'name="llm_model"' in page.text
    assert 'name="llm_timeout"' in page.text
    assert "Test connection" in page.text


def test_llm_settings_roundtrip(settings: Settings) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        db.upsert_login(conn, "root", T0)
    finally:
        conn.close()
    with client_for(settings, user="root", csrf="tok") as client:
        saved = client.post(
            "/settings/llm",
            data={
                "csrf": "tok",
                "llm_enabled": "1",
                "llm_base_url": "https://llm.example.com/v1/",
                "llm_model": "hermes-agent",
                "llm_api_key": "llm-secret-key",
                "llm_timeout": "45",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." in saved.text
        assert "llm-secret-key" not in saved.text
        assert 'API key <span class="muted">(configured)</span>' in saved.text
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
        finally:
            conn.close()
        assert active.llm_configured
        assert active.llm_base_url == "https://llm.example.com/v1"
        assert active.llm_model == "hermes-agent"
        assert active.llm_timeout == 45.0
        assert active.llm_api_key == "llm-secret-key"

        kept = client.post(
            "/settings/llm",
            data={
                "csrf": "tok",
                "llm_base_url": "https://llm.example.com/v1",
                "llm_model": "other-model",
                "llm_api_key": "",
                "llm_timeout": "60",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." in kept.text
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
        finally:
            conn.close()
        assert active.llm_enabled is False
        assert active.llm_api_key == "llm-secret-key"
        assert active.llm_model == "other-model"

        invalid = client.post(
            "/settings/llm",
            data={
                "csrf": "tok",
                "llm_base_url": "https://llm.example.com/v1",
                "llm_model": "other-model",
                "llm_timeout": "0",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." not in invalid.text

        cleared = client.post(
            "/settings/llm",
            data={
                "csrf": "tok",
                "llm_base_url": "https://llm.example.com/v1",
                "llm_model": "other-model",
                "clear_llm_api_key": "1",
                "llm_timeout": "60",
                "next": "/settings",
            },
            follow_redirects=True,
        )
        assert "Settings saved." in cleared.text
        conn = db.connect(settings.database_path)
        try:
            active = db.effective_settings(conn, settings)
        finally:
            conn.close()
        assert active.llm_api_key == ""


def test_llm_test_route_reports_success_and_failure(settings: Settings) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        db.upsert_login(conn, "root", T0)
        db.meta_set(conn, "setting.llm_base_url", "https://llm.example.com/v1")
        db.meta_set(conn, "setting.llm_model", "hermes-agent")
    finally:
        conn.close()
    good = FakeLlm("OK")
    with client_for(settings, user="root", csrf="tok", llm_factory=lambda _s: good) as client:
        response = client.post(
            "/settings/llm/test",
            data={"csrf": "tok", "next": "/settings"},
            follow_redirects=True,
        )
    assert "LLM connection works: OK" in response.text
    assert len(good.calls) == 1

    bad = FakeLlm(LlmError("LLM returned HTTP 401: unauthorized"))
    with client_for(settings, user="root", csrf="tok", llm_factory=lambda _s: bad) as client:
        response = client.post(
            "/settings/llm/test",
            data={"csrf": "tok", "next": "/settings"},
            follow_redirects=True,
        )
    assert "LLM test failed: LLM returned HTTP 401: unauthorized" in response.text


def test_llm_test_route_needs_endpoint(settings: Settings) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        db.upsert_login(conn, "root", T0)
    finally:
        conn.close()
    with client_for(settings, user="root", csrf="tok") as client:
        response = client.post(
            "/settings/llm/test",
            data={"csrf": "tok", "next": "/settings"},
            follow_redirects=True,
        )
    assert "Configure an LLM base URL and model first." in response.text


def test_llm_settings_route_requires_admin(settings: Settings) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        db.upsert_login(conn, "root", T0)
        db.upsert_login(conn, "alice", T0)
    finally:
        conn.close()
    with client_for(settings, user="alice", csrf="tok") as client:
        response = client.post(
            "/settings/llm",
            data={"csrf": "tok", "llm_enabled": "1", "next": "/settings"},
        )
        test_response = client.post("/settings/llm/test", data={"csrf": "tok", "next": "/settings"})
    assert response.status_code == 403
    assert test_response.status_code == 403


def test_default_llm_factory_requires_endpoint(settings: Settings) -> None:
    from app.main import default_llm_factory

    assert default_llm_factory(settings) is None
    client = default_llm_factory(llm_settings(settings))
    assert client is not None
    client.close()


def test_recommendations_template_translations_exist() -> None:
    from app.i18n import TRANSLATIONS

    for key in (
        "Recommendations",
        "Recommendations (LLM)",
        "What do you feel like listening to?",
        "Get recommendations",
        "Picked for you",
        "Because you listened to {name}",
        "More {genre}",
        "Connect Audiobookshelf to personalise recommendations with your listening history.",
        "LLM connection works: {reply}",
        "Save LLM settings",
        "Test connection",
        "Ignore list",
        "Already read/listened",
        "Didn't like it",
        "Hide from recommendations",
        "Ignored titles",
        "Ignored series",
        "Ignored authors",
        "Ignore author",
        "Ignore series",
        "Stop ignoring",
        "Hidden from recommendations",
        "Titles, authors and series here are hidden from your recommendations.",
        "Reading your listening history…",
        "Recommendations could not be loaded right now. Reload the page to retry.",
    ):
        assert key in TRANSLATIONS, key


def test_german_ui_translates_recommendations(settings: Settings) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        db.upsert_login(conn, "akadmin", T0)
        db.set_user_preferences(conn, "akadmin", language="de", audiobook_languages="german")
    finally:
        conn.close()
    with history_client(settings) as client:
        fragment = client.get("/recommendations")
    assert "Empfehlungen" in fragment.text
    assert "Weil du Anna Example gehört hast" in fragment.text
    assert "Mehr Fantasy" in fragment.text


def test_discover_search_switch_serves_both_modes(settings: Settings) -> None:
    fake = FakeCatalog(
        categories=CATEGORY_TREE,
        keyword_results={"primal": [catalog_product("B0CAT00001", "Primal Hunter 13")]},
    )
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        landing = client.get("/discover")
        assert 'id="search-combined"' in landing.text
        assert 'data-mode="catalog"' in landing.text
        assert 'id="unified-mode" value="catalog"' in landing.text
        assert 'class="seg-btn" data-mode="catalog" aria-pressed="true"' in landing.text
        assert 'class="seg-btn" data-mode="ai" aria-pressed="false"' in landing.text
        assert 'name="wish"' not in landing.text
        assert 'id="unified-chips"' in landing.text
        assert "discover-search.js" in landing.text

        results = client.get("/discover", params={"q": "primal"})
        assert 'id="unified-mode" value="catalog"' in results.text
        assert 'value="primal"' in results.text
        assert "Primal Hunter 13" in results.text
        assert 'id="discover-recs"' not in results.text

        calls_before = len(fake.calls)
        ai = client.get("/discover", params={"q": "Fantasy mit Kampf", "mode": "ai"})
        assert ai.status_code == 200
        assert 'data-mode="ai"' in ai.text
        assert 'class="seg-btn" data-mode="ai" aria-pressed="true"' in ai.text
        assert 'id="unified-mode" value="ai"' in ai.text
        assert 'value="Fantasy mit Kampf"' in ai.text
        assert "Get recommendations" in ai.text
        assert 'data-recs-src="/recommendations?wish=Fantasy+mit+Kampf"' in ai.text
        assert 'id="discover-recs"' in ai.text
        assert 'id="unified-chips" hidden' in ai.text
        assert len(fake.calls) == calls_before  # AI mode does not search the catalogue


def test_discover_search_ai_mode_with_empty_wish_asks_history_only(settings: Settings) -> None:
    fake = FakeCatalog(categories=CATEGORY_TREE)
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/discover", params={"q": "", "mode": "ai"})
    assert page.status_code == 200
    assert 'data-mode="ai"' in page.text
    assert 'data-recs-src="/recommendations?wish="' in page.text
    assert 'id="discover-recs"' in page.text


def test_wish_deep_link_still_selects_the_ai_mode(settings: Settings) -> None:
    fake = FakeCatalog(categories=CATEGORY_TREE)
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        page = client.get("/discover", params={"wish": "Weltraum"})
    assert 'data-mode="ai"' in page.text
    assert 'value="Weltraum"' in page.text
    assert 'data-recs-src="/recommendations?wish=Weltraum"' in page.text


def test_header_search_looks_the_same_on_discover_and_uses_the_page_search(
    settings: Settings,
) -> None:
    fake = FakeCatalog(categories=CATEGORY_TREE)
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        home = client.get("/")
        watched = client.get("/watched")
        discover = client.get("/discover")
    assert 'action="/discover"' in home.text
    assert 'action="/search"' not in home.text
    assert 'id="header-search"' in home.text
    assert 'id="header-search"' in watched.text
    assert 'id="header-search"' in discover.text
    assert 'id="header-search-mobile"' in discover.text
    assert discover.text.count('action="/discover"') == 3  # header desktop + mobile + search card
    assert "discover-search.js" in discover.text
    assert 'id="search-combined"' in discover.text


def test_discover_search_lists_watched_titles_missing_from_the_catalogue(
    settings: Settings,
) -> None:
    fake = FakeCatalog(categories=CATEGORY_TREE)
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        watch_id = make_watch(settings, kind="author", name="Sondria", asin=None, owner="alice")
        make_title(
            settings,
            "B0LOCAL001",
            watch_id=watch_id,
            title="Sondria Sonderband",
            authors=("Sondria",),
            watch_owner="alice",
            release="2027-01-01",
        )
        page = client.get("/discover", params={"q": "sonderband"})
    assert page.status_code == 200
    assert 'class="result-item result-title"' in page.text
    assert "Sondria Sonderband" in page.text
    assert 'href="/titles/B0LOCAL001"' in page.text


def add_ignored(
    settings: Settings,
    *,
    asin: str,
    title: str,
    authors: tuple[str, ...] = ("Zogarth",),
    series_name: str | None = None,
    reason: str = "already_read",
    user: str = "akadmin",
) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        db.add_ignored_title(
            conn,
            user,
            asin=asin,
            title=title,
            authors=list(authors),
            series_name=series_name,
            reason=reason,
            now=T0,
        )
        if reason == "disliked" and series_name:
            db.add_ignored_series(
                conn,
                user,
                series_key=recommender.series_key(series_name),
                series_name=series_name,
                now=T0,
            )
    finally:
        conn.close()


def ignored_rows(settings: Settings, user: str = "akadmin") -> list[Any]:
    conn = db.connect(settings.database_path)
    try:
        return db.list_ignored_titles(conn, user)
    finally:
        conn.close()


def test_ignore_rules_match_asin_title_series_and_author() -> None:
    rules = recommender.IgnoreRules(
        asins=frozenset({"B0AAA00001"}),
        title_keys=frozenset({recommender.title_identity("Der Titel", ["Anna Example"])}),
        series_keys=frozenset({recommender.series_key("Drachenwacht #2")}),
        series_asins=frozenset({"B0SERIES01"}),
        author_keys=frozenset({recommender.author_key("  Anna   Example ")}),
    )
    assert rules.matches(asin="b0aaa00001")
    assert rules.matches(title="  Der  Titel! ", authors=["Anna Example"])
    assert rules.matches(series_name="Drachenwacht")
    assert rules.matches(series_name="Andere Schreibweise", series_asin="b0series01")
    assert rules.matches(authors=["Anna Example"])
    assert rules.matches(authors=("Anna Example", "Co Author"))
    assert not rules.matches(
        asin="B0OTHER001", title="Anderes Buch", authors=["X"], series_name="Andere Reihe"
    )
    assert rules.signature() == rules.signature()


def test_db_ignore_list_keeps_users_apart_and_upserts(settings: Settings) -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        db.add_ignored_title(
            conn,
            "alice",
            asin="b0aaa00001",
            title="Buch",
            authors=["Autor"],
            reason="already_read",
            now=T0,
        )
        db.add_ignored_title(
            conn,
            "alice",
            asin="B0AAA00001",
            title="Buch",
            authors=["Autor"],
            series_name="Reihe",
            reason="disliked",
            now=T0,
        )
        db.add_ignored_title(
            conn,
            "bob",
            asin="B0BOB00001",
            title="Bobs Buch",
            authors=["Bob"],
            reason="already_read",
            now=T0,
        )
        alice = db.list_ignored_titles(conn, "alice")
        assert [(row["asin"], row["reason"], row["series_name"]) for row in alice] == [
            ("B0AAA00001", "disliked", "Reihe")
        ]
        db.add_ignored_series(
            conn,
            "alice",
            series_key="Reihe",
            series_name="Reihe",
            series_asin="B0SERIES01",
            now=T0,
        )
        series = db.list_ignored_series(conn, "alice")
        assert [(row["series_key"], row["series_asin"]) for row in series] == [
            ("reihe", "B0SERIES01")
        ]
        db.add_ignored_author(
            conn,
            "alice",
            author_key=recommender.author_key("Anna Example"),
            author_name="Anna Example",
            now=T0,
        )
        assert [row["author_name"] for row in db.list_ignored_authors(conn, "alice")] == [
            "Anna Example"
        ]
        assert db.list_ignored_authors(conn, "bob") == []
        assert db.remove_ignored_title(conn, "alice", "B0AAA00001") is True
        assert db.remove_ignored_title(conn, "alice", "B0AAA00001") is False
        assert db.remove_ignored_series(conn, "alice", "REIHE") is True
        assert (
            db.remove_ignored_author(conn, "alice", recommender.author_key("Anna Example")) is True
        )
        assert db.remove_ignored_author(conn, "alice", "anna example") is False
        assert [row["asin"] for row in db.list_ignored_titles(conn, "bob")] == ["B0BOB00001"]
    finally:
        conn.close()


def test_ignore_list_page_searches_adds_and_removes_titles(settings: Settings) -> None:
    products = [
        catalog_product(
            "B0PRIMAL01",
            "Primal Hunter 1",
            series_asin="B0PRIMALSR",
            series_name="Primal Hunter",
            sequence="1",
        ),
        catalog_product(
            "B0PRIMAL02",
            "Primal Hunter 2",
            series_asin="B0PRIMALSR",
            series_name="Primal Hunter",
            sequence="2",
        ),
    ]
    fake = FakeCatalog(categories=CATEGORY_TREE, keyword_results={"primal": products})
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        redirect = client.get("/ignored", follow_redirects=False)
        assert redirect.status_code == 303
        assert redirect.headers["location"] == "/preferences?tab=ignore"
        page = client.get("/preferences", params={"tab": "ignore"})
        assert page.status_code == 200
        assert "Ignore list" in page.text
        assert "No ignored titles yet." in page.text
        assert "No ignored authors yet." in page.text
        assert "No ignored series yet." in page.text
        assert 'action="/preferences"' in page.text

        results = client.get("/preferences", params={"q": "primal"})
        assert results.status_code == 200
        assert 'name="asin" value="B0PRIMAL01"' in results.text
        assert 'name="asin" value="B0PRIMAL02"' in results.text
        assert 'name="reason" value="already_read"' in results.text
        assert 'name="reason" value="disliked"' in results.text
        assert 'action="/ignored/authors/add"' in results.text
        assert 'action="/ignored/series/add"' in results.text
        assert "Ignore author: Zogarth" in results.text
        assert "Ignore series: Primal Hunter" in results.text
        metas = re.findall(r'name="meta" value="([^"]+)"', results.text)
        assert len(metas) == 2

        added = client.post(
            "/ignored/add",
            data={
                "csrf": "tok",
                "next": "/preferences?tab=ignore",
                "asin": ["B0PRIMAL01", "B0PRIMAL02"],
                "meta": metas,
                "reason": "disliked",
            },
            follow_redirects=True,
        )
        assert added.status_code == 200
        assert "Added 2 titles to the ignore list." in added.text
        assert "Primal Hunter 1" in added.text
        assert "Primal Hunter 2" in added.text
        assert "Ignored series" in added.text
        assert 'value="primal hunter"' in added.text
        assert "B0PRIMALSR" in added.text
        assert "badge-disliked" in added.text
        assert "badge-series" in added.text

        with client_for(
            settings, user="bob", csrf="tok", audible_factory=lambda _settings: fake
        ) as bob:
            bob_page = bob.get("/preferences", params={"tab": "ignore"})
        assert "No ignored titles yet." in bob_page.text
        assert "Primal Hunter 1" not in bob_page.text

        removed = client.post(
            "/ignored/remove",
            data={"csrf": "tok", "next": "/preferences?tab=ignore", "asin": "B0PRIMAL01"},
            follow_redirects=True,
        )
        assert "Removed from the ignore list." in removed.text
        assert "Primal Hunter 1" not in removed.text
        assert "Primal Hunter 2" in removed.text

        series_removed = client.post(
            "/ignored/series/remove",
            data={"csrf": "tok", "next": "/preferences?tab=ignore", "series_key": "primal hunter"},
            follow_redirects=True,
        )
        assert "Removed series from the ignore list." in series_removed.text
        assert "No ignored series yet." in series_removed.text
        assert 'value="primal hunter"' not in series_removed.text
    rows = ignored_rows(settings, "alice")
    assert [row["asin"] for row in rows] == ["B0PRIMAL02"]
    assert rows[0]["reason"] == "disliked"


def test_preferences_ignore_list_edits_authors_and_series(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        author_added = client.post(
            "/ignored/authors/add",
            data={"csrf": "tok", "next": "/preferences?tab=ignore", "name": "Anna Example"},
            follow_redirects=True,
        )
        assert author_added.status_code == 200
        assert "Added author to the ignore list." in author_added.text
        assert "Ignored authors" in author_added.text
        assert "Anna Example" in author_added.text
        assert 'action="/ignored/authors/remove"' in author_added.text

        series_added = client.post(
            "/ignored/series/add",
            data={
                "csrf": "tok",
                "next": "/preferences?tab=ignore",
                "name": "Drachenwacht",
                "asin": "B0SER01XXX",
            },
            follow_redirects=True,
        )
        assert "Added series to the ignore list." in series_added.text
        assert "Ignored series" in series_added.text
        assert "Drachenwacht" in series_added.text
        assert "B0SER01XXX" in series_added.text
        assert 'action="/ignored/series/remove"' in series_added.text

        author_removed = client.post(
            "/ignored/authors/remove",
            data={
                "csrf": "tok",
                "next": "/preferences?tab=ignore",
                "author_key": recommender.author_key("Anna Example"),
            },
            follow_redirects=True,
        )
        assert "Removed author from the ignore list." in author_removed.text
        assert "Anna Example" not in author_removed.text

        series_removed = client.post(
            "/ignored/series/remove",
            data={"csrf": "tok", "next": "/preferences?tab=ignore", "series_key": "drachenwacht"},
            follow_redirects=True,
        )
        assert "Removed series from the ignore list." in series_removed.text
    conn = db.connect(settings.database_path)
    try:
        assert db.list_ignored_authors(conn, "alice") == []
        assert db.list_ignored_series(conn, "alice") == []
    finally:
        conn.close()


def test_author_and_series_pages_offer_direct_ignore(settings: Settings) -> None:
    db.init_db(settings.database_path)
    watch_id = make_watch(settings, kind="series", name="Primal Hunter", asin="B0F7587KQG")
    make_title(
        settings,
        "B0TEST0001",
        watch_id=watch_id,
        title="Primal Hunter 1",
        authors=("Zogarth",),
        series_name="Primal Hunter",
        series_asin="B0F7587KQG",
        sequence="1",
    )
    with client_for(settings, user="alice", csrf="tok") as client:
        author_page = client.get("/authors/Zogarth")
        assert author_page.status_code == 200
        assert 'action="/ignored/authors/add"' in author_page.text
        assert 'name="name" value="Zogarth"' in author_page.text
        ignored_author = client.post(
            "/ignored/authors/add",
            data={"csrf": "tok", "next": "/authors/Zogarth", "name": "Zogarth"},
            follow_redirects=True,
        )
        assert "Added author to the ignore list." in ignored_author.text
        assert 'action="/ignored/authors/remove"' in ignored_author.text
        assert "Stop ignoring" in ignored_author.text

        series_page = client.get("/series/B0F7587KQG")
        assert series_page.status_code == 200
        assert 'action="/ignored/series/add"' in series_page.text
        assert 'name="name" value="Primal Hunter"' in series_page.text
        assert 'name="asin" value="B0F7587KQG"' in series_page.text
        ignored_series = client.post(
            "/ignored/series/add",
            data={
                "csrf": "tok",
                "next": "/series/B0F7587KQG",
                "name": "Primal Hunter",
                "asin": "B0F7587KQG",
            },
            follow_redirects=True,
        )
        assert "Added series to the ignore list." in ignored_series.text
        assert 'action="/ignored/series/remove"' in ignored_series.text
        assert "Stop ignoring" in ignored_series.text


def test_ignore_list_add_requires_reason_and_selection(settings: Settings) -> None:
    with client_for(settings, user="alice", csrf="tok") as client:
        no_reason = client.post(
            "/ignored/add",
            data={
                "csrf": "tok",
                "next": "/preferences?tab=ignore",
                "asin": "B0AAA00001",
                "reason": "",
            },
            follow_redirects=True,
        )
        no_title = client.post(
            "/ignored/add",
            data={"csrf": "tok", "next": "/preferences?tab=ignore", "reason": "already_read"},
            follow_redirects=True,
        )
    assert "Choose a reason." in no_reason.text
    assert "Select at least one title." in no_title.text
    assert ignored_rows(settings, "alice") == []


def test_recs_fragment_hides_ignored_title_and_whole_series(settings: Settings) -> None:
    def build_catalogue() -> FakeCatalog:
        return FakeCatalog(
            categories=CATEGORY_TREE,
            category_results={
                ("18571911011", "AvgRating", 0): [
                    catalog_product(
                        "B0SERIES01",
                        "Band 1",
                        series_asin="B0SER01XXX",
                        series_name="Drachenwacht",
                        sequence="1",
                    ),
                    catalog_product(
                        "B0SERIES02",
                        "Band 2",
                        series_asin="B0SER01XXX",
                        series_name="Drachenwacht",
                        sequence="2",
                    ),
                    catalog_product("B0FREE0001", "Freies Buch", release="2024-01-01"),
                ]
            },
        )

    def fetch() -> str:
        with client_for(
            settings,
            user="akadmin",
            csrf="tok",
            email="ale.bartsch@gmail.com",
            audible_factory=lambda _settings: build_catalogue(),
            abs_factory=lambda _settings: history_fake(),
        ) as client:
            fragment = client.get("/recommendations")
        assert fragment.status_code == 200
        return fragment.text

    base = fetch()
    assert "Band 1" in base
    assert "Band 2" in base
    assert "Freies Buch" in base
    assert 'action="/ignored/add"' not in base
    assert 'action="/ignored/authors/add"' not in base
    assert 'action="/ignored/series/add"' not in base
    assert 'class="ignore-menu"' not in base
    assert 'value="already_read"' not in base
    assert 'value="disliked"' not in base

    add_ignored(
        settings,
        asin="B0SERIES01",
        title="Band 1",
        series_name="Drachenwacht",
        reason="disliked",
    )
    after_series = fetch()
    assert "Band 1" not in after_series
    assert "Band 2" not in after_series
    assert "Freies Buch" in after_series

    conn = db.connect(settings.database_path)
    try:
        db.remove_ignored_title(conn, "akadmin", "B0SERIES01")
        db.remove_ignored_series(conn, "akadmin", "drachenwacht")
    finally:
        conn.close()
    add_ignored(
        settings,
        asin="B0SERIES01",
        title="Band 1",
        series_name="Drachenwacht",
        reason="already_read",
    )
    after_read = fetch()
    assert "Band 1" not in after_read
    assert "Band 2" in after_read


def test_recs_fragment_skips_ignored_titles_for_the_llm(settings: Settings) -> None:
    active = llm_settings(settings)
    add_ignored(
        settings,
        asin="B0RANK0001",
        title="Der Kampf des Drachen",
        authors=("Zogarth",),
        reason="already_read",
    )
    llm = FakeLlm(
        json.dumps({"categories": ["18571911011"], "keywords": [], "authors": []}),
        json.dumps(
            {
                "picks": [
                    {"asin": "B0RANK0001", "reason": "darf nicht erscheinen"},
                    {"asin": "B0RANK0002", "reason": "guter Tipp"},
                ]
            }
        ),
    )
    with history_client(active, llm_factory=lambda _settings: llm) as client:
        fragment = client.get("/recommendations?wish=Fantasy")
    assert fragment.status_code == 200
    assert "guter Tipp" in fragment.text
    assert "darf nicht erscheinen" not in fragment.text
    assert "B0RANK0001" not in fragment.text
    assert "B0RANK0001" not in user_prompt(llm.calls[1])


def test_recs_fragment_library_shelf_skips_ignored_titles(settings: Settings) -> None:
    fake_abs = FakeHistoryAbs(
        users=USERS,
        sessions={
            "u-email": [
                make_session(
                    "s1",
                    title="Dragon Wardens",
                    author="Anna Example",
                    asin="B0HEARD001",
                    days_ago=1,
                )
            ]
        },
        items=[
            abs_item("item-a", "Bleibt im Regal", asin="B0LIBK0001", added_at=2_000_000_000_000),
            abs_item("item-b", "Doch ignoriert", asin="B0LIBK0002", added_at=1_900_000_000_000),
        ],
    )
    add_ignored(settings, asin="B0LIBK0002", title="Doch ignoriert", reason="already_read")
    with history_client(settings, abs_fake=fake_abs) as client:
        fragment = client.get("/recommendations")
    assert "Bleibt im Regal" in fragment.text
    assert "Doch ignoriert" not in fragment.text
    assert "1 unlistened titles in your library" in fragment.text


def test_discover_loading_uses_skeleton_and_progress_steps(settings: Settings) -> None:
    fake = FakeCatalog(categories=CATEGORY_TREE)
    with client_for(
        settings, user="alice", csrf="tok", audible_factory=lambda _settings: fake
    ) as client:
        landing = client.get("/discover")
        ai = client.get("/discover", params={"q": "Fantasy", "mode": "ai"})
    assert 'class="reco-loading"' in landing.text
    assert 'class="skeleton' in landing.text
    assert 'data-ai="0"' in landing.text
    assert 'data-ai="1"' in ai.text
    assert 'data-step-1="Reading your listening history…"' in landing.text
    assert 'data-step-2="Searching the Audible catalogue…"' in landing.text
    assert 'data-step-3="Asking the AI for its picks…"' in landing.text
    assert "data-loading-error=" in landing.text
    assert "Loading recommendations…" in landing.text


def add_ignored_author(settings: Settings, name: str, user: str = "akadmin") -> None:
    db.init_db(settings.database_path)
    conn = db.connect(settings.database_path)
    try:
        db.add_ignored_author(
            conn,
            user,
            author_key=recommender.author_key(name),
            author_name=name,
            now=T0,
        )
    finally:
        conn.close()


def test_recs_fragment_hides_ignored_author_from_rails_and_llm(settings: Settings) -> None:
    active = llm_settings(settings)

    def build_catalogue() -> FakeCatalog:
        return FakeCatalog(
            categories=CATEGORY_TREE,
            category_results={
                ("18571911011", "AvgRating", 0): [
                    catalog_product("B0AUTH0001", "Buch von Anna", authors=("Anna Example",)),
                    catalog_product("B0AUTH0002", "Buch von Zogarth", authors=("Zogarth",)),
                ]
            },
            author_results={
                "Anna Example": [
                    catalog_product("B0AUTH0003", "Noch ein Anna Buch", authors=("Anna Example",))
                ]
            },
        )

    add_ignored_author(settings, "Anna Example")
    llm = FakeLlm(
        json.dumps({"categories": ["18571911011"], "keywords": [], "authors": []}),
        json.dumps(
            {
                "picks": [
                    {"asin": "B0AUTH0001", "reason": "ignorierter Autor"},
                    {"asin": "B0AUTH0002", "reason": "guter Tipp"},
                ]
            }
        ),
    )
    with client_for(
        active,
        user="akadmin",
        csrf="tok",
        email="ale.bartsch@gmail.com",
        audible_factory=lambda _settings: build_catalogue(),
        abs_factory=lambda _settings: history_fake(),
        llm_factory=lambda _settings: llm,
    ) as client:
        fragment = client.get("/recommendations?wish=Fantasy")
    assert fragment.status_code == 200
    assert "Buch von Anna" not in fragment.text
    assert "Noch ein Anna Buch" not in fragment.text
    assert "Because you listened to Anna Example" not in fragment.text
    assert "guter Tipp" in fragment.text
    assert "ignorierter Autor" not in fragment.text
    assert "B0AUTH0001" not in user_prompt(llm.calls[1])


def test_title_detail_page_carries_the_ignore_options_only(settings: Settings) -> None:
    db.init_db(settings.database_path)
    watch_id = make_watch(settings, kind="author", name="Zogarth", asin=None)
    make_title(
        settings,
        "B0TEST0001",
        watch_id=watch_id,
        title="Primal Hunter 1",
        authors=("Zogarth",),
        series_name="Primal Hunter",
        series_asin="B0F7587KQG",
        sequence="1",
    )
    with client_for(settings, user="alice", csrf="tok") as client:
        detail = client.get("/titles/B0TEST0001")
        home = client.get("/")
    assert detail.status_code == 200
    assert 'action="/ignored/add"' in detail.text
    assert 'value="already_read"' in detail.text
    assert 'value="disliked"' in detail.text
    assert 'action="/ignored/authors/add"' in detail.text
    assert 'value="Zogarth"' in detail.text
    assert 'action="/ignored/series/add"' in detail.text
    assert 'value="Primal Hunter"' in detail.text
    assert 'href="/preferences?tab=ignore"' in detail.text
    assert 'action="/ignored/add"' not in home.text
    assert 'action="/ignored/authors/add"' not in home.text
    assert 'action="/ignored/series/add"' not in home.text
