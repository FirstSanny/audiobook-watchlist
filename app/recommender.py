"""Recommendations from the listening history and an optional LLM wish search.

Two building blocks live here:

* :func:`build_history_profile` condenses Audiobookshelf listening sessions into
  the titles, authors, narrators and genres a listener actually spends time on.
* :func:`recommend_with_llm` asks an OpenAI-compatible chat endpoint (Hermes API
  server, LiteLLM, ...) to pick titles. The model never invents recommendations:
  it first chooses categories and search phrases from the Audible category tree
  and the history, the catalogue is queried for real titles, and a second call
  picks from that candidate list only.

The module stays independent of FastAPI so it can be unit tested with fakes.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from . import catalog
from .audible import ProductInfo
from .config import Settings, parse_language_list
from .textnorm import normalize_text, normalize_title

logger = logging.getLogger(__name__)

PROFILE_TITLE_LIMIT = 12
PROFILE_AUTHOR_LIMIT = 3
PROFILE_GENRE_LIMIT = 3
PROFILE_NARRATOR_LIMIT = 3
PLAN_CATEGORY_LIMIT = 4
PLAN_KEYWORD_LIMIT = 3
PLAN_AUTHOR_LIMIT = 3
CATEGORY_FETCH_LIMIT = 24
KEYWORD_FETCH_LIMIT = 12
AUTHOR_FETCH_LIMIT = 12
CANDIDATE_LIMIT = 40
PICK_LIMIT = 8
RAIL_LIMIT = 6
LIBRARY_SHELF_LIMIT = 12
MAX_WISH_LENGTH = 500
DESCRIPTION_CLIP = 200
REASON_CLIP = 240

LANGUAGE_NAMES = {"de": "German", "en": "English"}


class LlmError(RuntimeError):
    """The configured LLM endpoint failed or returned unusable data."""


@dataclass(frozen=True)
class IgnoreRules:
    """Titles, authors and series hidden from a user's recommendations."""

    asins: frozenset[str] = frozenset()
    title_keys: frozenset[tuple[str, str]] = frozenset()
    series_keys: frozenset[str] = frozenset()
    series_asins: frozenset[str] = frozenset()
    author_keys: frozenset[str] = frozenset()

    def matches(
        self,
        *,
        asin: Any = "",
        title: Any = "",
        authors: Any = (),
        series_name: Any = "",
        series_asin: Any = "",
    ) -> bool:
        if asin and str(asin).strip().upper() in self.asins:
            return True
        if title and title_identity(title, authors) in self.title_keys:
            return True
        if series_asin and str(series_asin).strip().upper() in self.series_asins:
            return True
        if series_name and series_key(series_name) in self.series_keys:
            return True
        names = authors if isinstance(authors, (list, tuple, set, frozenset)) else [authors]
        for name in names:
            key = author_key(name)
            if key and key in self.author_keys:
                return True
        return False

    def signature(self) -> tuple[Any, ...]:
        """Hashable fingerprint for caches: changes as soon as the ignore list changes."""
        return (
            tuple(sorted(self.asins)),
            tuple(sorted(self.title_keys)),
            tuple(sorted(self.series_keys)),
            tuple(sorted(self.series_asins)),
            tuple(sorted(self.author_keys)),
        )


def llm_language(lang: str | None) -> str:
    code = (lang or "en").strip().lower()[:2]
    return LANGUAGE_NAMES.get(code, "English")


# --------------------------------------------------------------------------- #
# LLM client
# --------------------------------------------------------------------------- #


class LlmClient:
    """Minimal OpenAI-compatible ``/chat/completions`` client."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            headers={"Accept": "application/json"},
        )

    def close(self) -> None:
        self._client.close()

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> str:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        try:
            response = self._client.post("/chat/completions", json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise LlmError(f"LLM endpoint unreachable: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text.strip().replace("\n", " ")[:180]
            raise LlmError(f"LLM returned HTTP {response.status_code}: {detail}")
        try:
            data = response.json()
        except ValueError as exc:
            raise LlmError("LLM did not answer with JSON") from exc
        return _message_text(data)


def _message_text(data: Any) -> str:
    if not isinstance(data, dict):
        raise LlmError("LLM response has an unexpected shape")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LlmError("LLM response has no choices")
    first = choices[0]
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    text = strip_reasoning(str(content or ""))
    if not text.strip():
        raise LlmError("LLM returned an empty answer")
    return text


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def strip_reasoning(text: str) -> str:
    """Drop ``<think>`` blocks some local models prepend to their answer."""
    return _THINK_RE.sub("", text or "").strip()


def extract_json(text: str) -> Any:
    """Parse the first JSON object in a model answer, tolerating code fences."""
    cleaned = strip_reasoning(text or "")
    cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned.strip())
    cleaned = re.sub(r"\s*```$", "", cleaned.strip())
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end <= start:
        raise LlmError("LLM answer contained no JSON object")
    try:
        return json.loads(cleaned[start : end + 1])
    except ValueError as exc:
        raise LlmError("LLM answer was not valid JSON") from exc


def _string_list(value: Any, limit: int) -> list[str]:
    items: list[str] = []
    if isinstance(value, list):
        for entry in value:
            if isinstance(entry, (str, int, float)) and str(entry).strip():
                text = " ".join(str(entry).split())
                if text not in items:
                    items.append(text)
            if len(items) >= limit:
                break
    return items


# --------------------------------------------------------------------------- #
# Listening history profile
# --------------------------------------------------------------------------- #


@dataclass
class HistoryProfile:
    """Aggregated listening history used for prompts and history shelves."""

    titles: list[dict[str, Any]] = field(default_factory=list)
    authors: list[tuple[str, float]] = field(default_factory=list)
    genres: list[tuple[str, float]] = field(default_factory=list)
    narrators: list[tuple[str, float]] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    asins: set[str] = field(default_factory=set)
    listen_seconds: float = 0.0

    @property
    def empty(self) -> bool:
        return not self.titles


def _metadata(session: dict[str, Any]) -> dict[str, Any]:
    meta = session.get("mediaMetadata")
    return meta if isinstance(meta, dict) else {}


def _names(raw: Any) -> list[str]:
    names: list[str] = []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                name = str(entry.get("name") or "").strip()
            else:
                name = str(entry or "").strip()
            if name and name not in names:
                names.append(name)
    return names


def _genre_names(raw: Any) -> list[str]:
    """Split Audiobookshelf genre strings like ``"Fantasy, Belletristik"`` into single names."""
    names: list[str] = []
    for value in _names(raw):
        for part in value.split(","):
            token = " ".join(part.split())
            if token and token not in names:
                names.append(token)
    return names


def _series_names(raw: Any) -> list[str]:
    names: list[str] = []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                name = str(entry.get("name") or "").strip()
                sequence = str(entry.get("sequence") or "").strip()
                if name:
                    names.append(f"{name} #{sequence}" if sequence else name)
    return names


def _seconds(value: Any) -> float:
    try:
        return max(0.0, float(value or 0))
    except (TypeError, ValueError):
        return 0.0


def _stamp(session: dict[str, Any]) -> float:
    for key in ("startedAt", "updatedAt"):
        raw = session.get(key)
        if isinstance(raw, (int, float)) and raw > 0:
            return float(raw) / 1000.0
        if isinstance(raw, str) and raw.strip():
            try:
                return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
    return 0.0


def build_history_profile(
    sessions: list[dict[str, Any]],
    *,
    title_limit: int = PROFILE_TITLE_LIMIT,
    author_limit: int = PROFILE_AUTHOR_LIMIT,
    genre_limit: int = PROFILE_GENRE_LIMIT,
) -> HistoryProfile:
    """Collapse listening sessions into a weighted profile.

    Only book sessions count (podcasts would dominate the genre mix). A title is
    identified by its ASIN when the Audiobookshelf metadata carries one, else by
    library item, book id or title.
    """
    groups: dict[str, dict[str, Any]] = {}
    for session in sessions:
        if not isinstance(session, dict):
            continue
        media_type = str(session.get("mediaType") or "").strip().lower()
        if media_type and media_type != "book":
            continue
        meta = _metadata(session)
        title = str(session.get("displayTitle") or meta.get("title") or "").strip()
        if not title:
            continue
        asin = str(meta.get("asin") or "").strip().upper()
        key = (
            f"asin:{asin}"
            if asin
            else str(session.get("libraryItemId") or session.get("bookId") or title.casefold())
        )
        seconds = _seconds(session.get("timeListening"))
        stamp = _stamp(session)
        entry = groups.get(key)
        if entry is None:
            entry = {
                "key": key,
                "asin": asin,
                "title": title,
                "authors": _names(meta.get("authors")),
                "narrators": _names(meta.get("narrators")),
                "genres": _genre_names(meta.get("genres")),
                "series": _series_names(meta.get("series")),
                "language": str(meta.get("language") or "").strip().lower(),
                "seconds": 0.0,
                "last": 0.0,
            }
            groups[key] = entry
        entry["seconds"] += seconds
        if stamp >= entry["last"]:
            entry["last"] = stamp
            entry["title"] = title
            entry["authors"] = _names(meta.get("authors")) or entry["authors"]
            entry["narrators"] = _names(meta.get("narrators")) or entry["narrators"]
            entry["genres"] = _genre_names(meta.get("genres")) or entry["genres"]
            entry["series"] = _series_names(meta.get("series")) or entry["series"]
            entry["language"] = str(meta.get("language") or "").strip().lower() or entry["language"]

    weights: dict[str, dict[str, float]] = {
        "author": {},
        "genre": {},
        "narrator": {},
        "language": {},
    }
    profile = HistoryProfile()
    for entry in groups.values():
        profile.listen_seconds += entry["seconds"]
        if entry["asin"]:
            profile.asins.add(entry["asin"])
        weight = max(entry["seconds"], 1.0)
        for kind, values in (
            ("author", entry["authors"]),
            ("genre", entry["genres"]),
            ("narrator", entry["narrators"]),
            ("language", [entry["language"]] if entry["language"] else []),
        ):
            for value in values:
                weights[kind][value] = weights[kind].get(value, 0.0) + weight

    ordered = sorted(groups.values(), key=lambda item: item["last"], reverse=True)
    profile.titles = [
        {
            "title": entry["title"],
            "authors": entry["authors"],
            "series": entry["series"],
            "genres": entry["genres"],
            "language": entry["language"],
            "asin": entry["asin"],
            "seconds": entry["seconds"],
        }
        for entry in ordered[:title_limit]
    ]
    profile.authors = _top(weights["author"], author_limit)
    profile.genres = _top(weights["genre"], genre_limit)
    profile.narrators = _top(weights["narrator"], PROFILE_NARRATOR_LIMIT)
    profile.languages = [name for name, _ in _top(weights["language"], 3)]
    return profile


def _top(weights: dict[str, float], limit: int) -> list[tuple[str, float]]:
    return sorted(weights.items(), key=lambda item: (-item[1], item[0].casefold()))[:limit]


def profile_summary(profile: HistoryProfile) -> str:
    """Compact plain-text history block for the LLM prompts."""
    lines: list[str] = []
    if profile.titles:
        titles = []
        for title in profile.titles:
            parts = [title["title"]]
            if title["authors"]:
                parts.append("by " + ", ".join(title["authors"]))
            if title["series"]:
                parts.append("(" + "; ".join(title["series"]) + ")")
            if title["genres"]:
                parts.append("[" + ", ".join(title["genres"]) + "]")
            titles.append(" — ".join(parts))
        lines.append("Recent titles: " + " | ".join(titles))
    if profile.authors:
        lines.append("Most listened authors: " + ", ".join(name for name, _ in profile.authors))
    if profile.genres:
        lines.append("Most listened genres: " + ", ".join(name for name, _ in profile.genres))
    if profile.narrators:
        lines.append("Narrators: " + ", ".join(name for name, _ in profile.narrators))
    if profile.languages:
        lines.append("Languages: " + ", ".join(profile.languages))
    return "\n".join(lines) or "(no listening history yet)"


# --------------------------------------------------------------------------- #
# Prompts
# --------------------------------------------------------------------------- #


def category_lines(categories: list[dict[str, Any]]) -> str:
    """Render the Audible category tree as ``id | name | children`` lines."""
    lines: list[str] = []
    for category in categories or []:
        children = category.get("children") or []
        child_text = ", ".join(
            f"{child.get('name')} [{child.get('id')}]" for child in children if child.get("name")
        )
        line = f"{category.get('id')} | {category.get('name')}"
        if child_text:
            line += f" | {child_text}"
        lines.append(line)
    return "\n".join(lines) or "(category tree unavailable)"


def planner_messages(
    profile: HistoryProfile,
    categories: list[dict[str, Any]],
    wish: str,
    *,
    lang: str = "en",
) -> list[dict[str, str]]:
    system = (
        "You are a search planner for an Audible audiobook catalogue. Given a listener's "
        "Audiobookshelf listening history, the Audible category tree and an optional wish, "
        "decide where the catalogue should be searched.\n"
        "Answer with one JSON object and nothing else:\n"
        '{"categories": ["<category id>"], "keywords": ["<search phrase>"], '
        '"authors": ["<author name>"]}\n'
        "Rules:\n"
        "- categories: at most 4 ids copied verbatim from the category tree; prefer the most "
        "specific level that fits the wish; never invent ids.\n"
        "- keywords: at most 3 short phrases (1-3 words) that an audiobook shop search would "
        "match, in the language of the catalogue.\n"
        "- authors: at most 3 author names taken from the wish or the listening history.\n"
        "- Use empty lists when nothing fits. No prose, no explanations."
    )
    wish_text = wish.strip() or "(no wish — recommend from the listening history)"
    categories_text = category_lines(categories)
    user = (
        "LISTENING HISTORY\n"
        f"{profile_summary(profile)}\n\n"
        "AUDIBLE CATEGORY TREE (id | name | child name [child id], ...)\n"
        f"{categories_text}\n\n"
        "WISH\n"
        f"{wish_text}\n\n"
        f"Write reasons in {llm_language(lang)}."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_plan(text: str) -> dict[str, list[str]]:
    data = extract_json(text)
    if not isinstance(data, dict):
        raise LlmError("LLM search plan is not an object")
    return {
        "categories": _string_list(data.get("categories"), PLAN_CATEGORY_LIMIT),
        "keywords": _string_list(data.get("keywords"), PLAN_KEYWORD_LIMIT),
        "authors": _string_list(data.get("authors"), PLAN_AUTHOR_LIMIT),
    }


def candidate_line(info: ProductInfo) -> str:
    """One candidate as ``ASIN | title | author | series | rating | length | description``."""
    parts = [info.asin, info.title]
    parts.append(", ".join(info.authors) or "?")
    if info.series_name:
        parts.append(info.series_name + (f" #{info.sequence}" if info.sequence else ""))
    if info.release_date:
        parts.append(info.release_date[:4])
    rating = getattr(info, "rating_average", None)
    if rating:
        count = getattr(info, "rating_count", None)
        parts.append(f"{rating:.1f}/5" + (f" ({count})" if count else ""))
    if info.runtime_length_min:
        hours, minutes = divmod(int(info.runtime_length_min), 60)
        parts.append(f"{hours} h {minutes:02d} min" if hours else f"{minutes} min")
    if info.language:
        parts.append(info.language)
    description = " ".join(str(info.description or "").split())[:DESCRIPTION_CLIP]
    if description:
        parts.append(description)
    return " | ".join(parts)


def ranker_messages(
    profile: HistoryProfile,
    candidates: list[ProductInfo],
    wish: str,
    *,
    lang: str = "en",
    count: int = PICK_LIMIT,
) -> list[dict[str, str]]:
    language = llm_language(lang)
    system = (
        "You recommend audiobooks to one listener. Pick up to "
        f"{count} titles from the CANDIDATES list that best fit the wish and the listening "
        "history. Only use ASINs that appear in the CANDIDATES list; never invent titles.\n"
        "Answer with one JSON object and nothing else:\n"
        '{"picks": [{"asin": "<ASIN>", "reason": "<one short sentence>"}]}\n'
        "Rules:\n"
        "- Best match first. Take the wish seriously, including what the listener does NOT want.\n"
        f"- Write every reason in {language} (max 25 words) and say why the title fits.\n"
        '- Return {"picks": []} when no candidate fits.'
    )
    wish_text = wish.strip() or "(no wish — recommend from the listening history)"
    lines = "\n".join(candidate_line(info) for info in candidates)
    user = (
        f"WISH\n{wish_text}\n\n"
        "LISTENER\n"
        f"{profile_summary(profile)}\n\n"
        "CANDIDATES (ASIN | title | author | series | year | rating | length | language | "
        "description)\n"
        f"{lines}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


@dataclass
class Pick:
    info: ProductInfo
    reason: str = ""


@dataclass
class LlmResult:
    picks: list[Pick] = field(default_factory=list)
    note: str = ""
    plan: dict[str, list[str]] = field(default_factory=dict)


def parse_picks(text: str, candidates: list[ProductInfo]) -> list[Pick]:
    """Keep only picks whose ASIN is a real candidate."""
    data = extract_json(text)
    entries = data.get("picks") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise LlmError("LLM answer has no picks list")
    by_asin = {info.asin.upper(): info for info in candidates}
    picks: list[Pick] = []
    seen: set[str] = set()
    for entry in entries:
        if isinstance(entry, dict):
            asin = str(entry.get("asin") or "").strip().upper()
            reason = " ".join(str(entry.get("reason") or "").split())
        else:
            asin = str(entry or "").strip().upper()
            reason = ""
        if asin not in by_asin or asin in seen:
            continue
        seen.add(asin)
        picks.append(Pick(info=by_asin[asin], reason=reason[:REASON_CLIP]))
        if len(picks) >= PICK_LIMIT:
            break
    return picks


# --------------------------------------------------------------------------- #
# Catalogue work
# --------------------------------------------------------------------------- #


def _usable(
    info: ProductInfo | None,
    excluded: set[str],
    ignore_rules: IgnoreRules | None = None,
) -> bool:
    if info is None or not info.asin:
        return False
    if info.asin.upper() in excluded:
        return False
    if ignore_rules is not None and ignore_rules.matches(
        asin=info.asin,
        title=info.title,
        authors=info.authors,
        series_name=info.series_name,
        series_asin=info.series_asin,
    ):
        return False
    return not info.is_preorder


def _collect_infos(
    sources: list[list[ProductInfo] | None],
    *,
    excluded: set[str],
    limit: int,
    ignore_rules: IgnoreRules | None = None,
) -> list[ProductInfo]:
    result: list[ProductInfo] = []
    seen: set[str] = set()
    for items in sources:
        for info in items or []:
            if not _usable(info, excluded, ignore_rules):
                continue
            asin = info.asin.upper()
            if asin in seen:
                continue
            seen.add(asin)
            result.append(info)
            if len(result) >= limit:
                return result
    return result


def collect_candidates(
    settings: Settings,
    plan: dict[str, list[str]],
    *,
    excluded: set[str],
    client_factory: Any,
    cache: Any,
    limit: int = CANDIDATE_LIMIT,
    ignore_rules: IgnoreRules | None = None,
) -> list[ProductInfo]:
    """Fetch real catalogue titles for the categories, keywords and authors in ``plan``."""
    sources: list[list[ProductInfo] | None] = []
    for category_id in plan.get("categories", [])[:PLAN_CATEGORY_LIMIT]:
        sources.append(
            catalog.browse_titles(
                settings,
                category_id=category_id,
                sort="AvgRating",
                limit=CATEGORY_FETCH_LIMIT,
                client_factory=client_factory,
                cache=cache,
            )
        )
    for keyword in plan.get("keywords", [])[:PLAN_KEYWORD_LIMIT]:
        sources.append(
            catalog.discover_titles(
                settings,
                keyword,
                limit=KEYWORD_FETCH_LIMIT,
                client_factory=client_factory,
                cache=cache,
            )
        )
    for author in plan.get("authors", [])[:PLAN_AUTHOR_LIMIT]:
        sources.append(
            catalog.author_titles(
                settings,
                author,
                limit=AUTHOR_FETCH_LIMIT,
                client_factory=client_factory,
                cache=cache,
            )
        )
    return _collect_infos(sources, excluded=excluded, limit=limit, ignore_rules=ignore_rules)


def fallback_plan(profile: HistoryProfile, wish: str) -> dict[str, list[str]]:
    """Plan used when no category ids are available: keywords from the wish, top authors."""
    phrases = [part.strip() for part in re.split(r"[,.;:!?]", wish) if part.strip()]
    keywords = [" ".join(phrase.split()[:4]) for phrase in phrases[:PLAN_KEYWORD_LIMIT]]
    return {
        "categories": [],
        "keywords": [keyword[:60] for keyword in keywords if keyword],
        "authors": [name for name, _ in profile.authors[:1]],
    }


def recommend_with_llm(
    settings: Settings,
    profile: HistoryProfile,
    wish: str,
    *,
    lang: str = "en",
    llm: Any,
    excluded: set[str],
    client_factory: Any,
    cache: Any,
    limit: int = PICK_LIMIT,
    ignore_rules: IgnoreRules | None = None,
) -> LlmResult:
    """Two-step recommendation: plan the catalogue search, then pick from real candidates."""
    categories = catalog.category_tree(settings, client_factory=client_factory, cache=cache) or []
    reply = llm.chat(planner_messages(profile, categories, wish, lang=lang))
    plan = parse_plan(reply)

    candidates = collect_candidates(
        settings,
        plan,
        excluded=excluded,
        client_factory=client_factory,
        cache=cache,
        ignore_rules=ignore_rules,
    )
    if not candidates and (wish.strip() or not plan.get("categories")):
        fallback = fallback_plan(profile, wish)
        if fallback["keywords"] or fallback["authors"]:
            extra = collect_candidates(
                settings,
                fallback,
                excluded=excluded,
                client_factory=client_factory,
                cache=cache,
                ignore_rules=ignore_rules,
            )
            candidates = _collect_infos(
                [candidates, extra],
                excluded=excluded,
                limit=CANDIDATE_LIMIT,
                ignore_rules=ignore_rules,
            )
    if not candidates:
        return LlmResult(note="no_candidates", plan=plan)

    ranked = llm.chat(ranker_messages(profile, candidates, wish, lang=lang, count=limit))
    picks = parse_picks(ranked, candidates)[:limit]
    if not picks:
        return LlmResult(note="no_picks", plan=plan)
    return LlmResult(picks=picks, plan=plan)


@dataclass
class Rail:
    """Titles that follow from one part of the listening history."""

    label: str
    params: dict[str, str]
    titles: list[ProductInfo]


def history_rails(
    settings: Settings,
    profile: HistoryProfile,
    *,
    excluded: set[str],
    client_factory: Any,
    cache: Any,
    languages: frozenset[str] | None = None,
    ignore_rules: IgnoreRules | None = None,
) -> list[Rail]:
    """Deterministic recommendations: more from the top author and the top genre."""
    rails: list[Rail] = []
    seen = {asin.upper() for asin in excluded}
    lang_filter = (
        languages if languages is not None else parse_language_list(settings.audible_languages)
    )

    def keep(items: list[ProductInfo] | None) -> list[ProductInfo]:
        kept: list[ProductInfo] = []
        for info in items or []:
            if not _usable(info, seen, ignore_rules):
                continue
            if lang_filter and info.language and info.language.strip().lower() not in lang_filter:
                continue
            seen.add(info.asin.upper())
            kept.append(info)
            if len(kept) >= RAIL_LIMIT:
                break
        return kept

    if profile.authors:
        author = profile.authors[0][0]
        titles = keep(
            catalog.author_titles(
                settings,
                author,
                limit=AUTHOR_FETCH_LIMIT,
                client_factory=client_factory,
                cache=cache,
            )
        )
        if titles:
            rails.append(
                Rail(
                    label="Because you listened to {name}",
                    params={"name": author},
                    titles=titles,
                )
            )

    if profile.genres:
        categories = (
            catalog.category_tree(settings, client_factory=client_factory, cache=cache) or []
        )
        chosen: tuple[dict[str, Any], bool, str] | None = None
        for genre, _ in profile.genres:
            for token in [part.strip() for part in genre.split(",") if part.strip()]:
                found = category_matches(categories, token)
                if not found:
                    continue
                category, specific = found[0]
                if chosen is None or (specific and not chosen[1]):
                    chosen = (category, specific, genre)
                break
            if chosen is not None and chosen[1]:
                break
        if chosen is not None:
            category, _specific, genre = chosen
            titles = keep(
                catalog.browse_titles(
                    settings,
                    category_id=category["id"],
                    sort="AvgRating",
                    limit=CATEGORY_FETCH_LIMIT,
                    client_factory=client_factory,
                    cache=cache,
                )
            )
            if titles:
                rails.append(Rail(label="More {genre}", params={"genre": genre}, titles=titles))
    return rails


@dataclass(frozen=True)
class LibraryItem:
    """One Audiobookshelf library title (minified ``/api/libraries/<id>/items`` shape)."""

    item_id: str
    title: str
    authors: tuple[str, ...] = ()
    asin: str = ""
    series_name: str = ""
    added_at: float = 0.0
    has_cover: bool = False
    duration_seconds: float = 0.0


def _split_names(value: Any) -> list[str]:
    text = str(value or "").strip()
    if not text:
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


def library_items_from_abs(items: list[dict[str, Any]]) -> list[LibraryItem]:
    """Parse Audiobookshelf library items (minified) into :class:`LibraryItem` rows."""
    result: list[LibraryItem] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        media_type = str(item.get("mediaType") or "").strip().lower()
        if media_type and media_type != "book":
            continue
        item_id = str(item.get("id") or "").strip()
        media = item.get("media") if isinstance(item.get("media"), dict) else {}
        meta = media.get("metadata") if isinstance(media.get("metadata"), dict) else {}
        title = str(meta.get("title") or "").strip()
        if not item_id or not title:
            continue
        authors = _names(meta.get("authors")) or _split_names(meta.get("authorName"))
        added = item.get("addedAt")
        added_at = float(added) / 1000.0 if isinstance(added, (int, float)) and added > 0 else 0.0
        result.append(
            LibraryItem(
                item_id=item_id,
                title=title,
                authors=tuple(authors),
                asin=str(meta.get("asin") or "").strip().upper(),
                series_name=str(meta.get("seriesName") or "").strip(),
                added_at=added_at,
                has_cover=bool(str(media.get("coverPath") or "").strip()),
                duration_seconds=_seconds(media.get("duration")),
            )
        )
    return result


def heard_keys(sessions: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    """Library item ids and ASINs the listener already has sessions for."""
    item_ids: set[str] = set()
    asins: set[str] = set()
    for session in sessions or []:
        if not isinstance(session, dict):
            continue
        media_type = str(session.get("mediaType") or "").strip().lower()
        if media_type and media_type != "book":
            continue
        item_id = str(session.get("libraryItemId") or "").strip()
        if item_id:
            item_ids.add(item_id.casefold())
        asin = str(_metadata(session).get("asin") or "").strip().upper()
        if asin:
            asins.add(asin)
    return item_ids, asins


def author_key(name: Any) -> str:
    """Normalized author identity used by the ignore list."""
    return normalize_text(" ".join(str(name or "").split()))


def title_identity(title: Any, authors: Any = ()) -> tuple[str, str]:
    """Rough identity of a book across Audiobookshelf and the Audible catalogue."""
    names = [str(name) for name in (authors or []) if str(name or "").strip()]
    return (
        normalize_title(str(title or "")),
        normalize_text(names[0]) if names else "",
    )


def series_key(name: Any) -> str:
    return " ".join(str(name or "").split()).split(" #")[0].strip().casefold()


def profile_series_names(profile: HistoryProfile) -> set[str]:
    """Series names from the listened titles, lower-cased and without sequence."""
    names: set[str] = set()
    for title in profile.titles:
        for entry in title.get("series") or []:
            key = series_key(entry)
            if key:
                names.add(key)
    return names


def unheard_items(
    library: list[LibraryItem],
    sessions: list[dict[str, Any]],
    *,
    series_names: set[str] | frozenset[str] = frozenset(),
    limit: int = LIBRARY_SHELF_LIMIT,
    ignore_rules: IgnoreRules | None = None,
) -> tuple[list[LibraryItem], int]:
    """Library titles without any listening session.

    Series the listener is already into come first, then the most recently added
    titles. Returns the shelf and the total number of unlistened library titles.
    """
    heard_ids, heard_asins = heard_keys(sessions)
    unheard: list[LibraryItem] = []
    for item in library:
        if item.item_id.casefold() in heard_ids:
            continue
        if item.asin and item.asin.upper() in heard_asins:
            continue
        if ignore_rules is not None and ignore_rules.matches(
            asin=item.asin or "",
            title=item.title,
            authors=item.authors,
            series_name=item.series_name or "",
        ):
            continue
        unheard.append(item)

    def sort_key(item: LibraryItem) -> tuple[int, float, str]:
        continuation = bool(item.series_name) and series_key(item.series_name) in series_names
        return (0 if continuation else 1, -item.added_at, item.title.casefold())

    unheard.sort(key=sort_key)
    return unheard[:limit], len(unheard)


def unheard_title_keys(
    library: list[LibraryItem], sessions: list[dict[str, Any]]
) -> set[tuple[str, str]]:
    """Identities of every unlistened library title (not just the capped shelf)."""
    heard_ids, heard_asins = heard_keys(sessions)
    keys: set[tuple[str, str]] = set()
    for item in library:
        if item.item_id.casefold() in heard_ids:
            continue
        if item.asin and item.asin.upper() in heard_asins:
            continue
        keys.add(title_identity(item.title, item.authors))
    return keys


def category_matches(
    categories: list[dict[str, Any]], name: str
) -> list[tuple[dict[str, Any], bool]]:
    """Categories matching a genre name, most specific first.

    The boolean marks a child (subcategory) match: ``Fantasy`` is a child of
    ``Science Fiction & Fantasy`` and therefore the better target for a genre shelf.
    """
    wanted = " ".join(str(name or "").split()).casefold()
    if not wanted:
        return []
    exact_child: list[tuple[dict[str, Any], bool]] = []
    exact_top: list[tuple[dict[str, Any], bool]] = []
    partial_child: list[tuple[dict[str, Any], bool]] = []
    partial_top: list[tuple[dict[str, Any], bool]] = []
    for category in categories or []:
        top_name = _category_name(category)
        if top_name == wanted:
            exact_top.append((category, False))
        elif wanted in top_name or (top_name and top_name in wanted):
            partial_top.append((category, False))
        for child in category.get("children") or []:
            child_name = _category_name(child)
            if child_name == wanted:
                exact_child.append((child, True))
            elif wanted in child_name or (child_name and child_name in wanted):
                partial_child.append((child, True))
    return exact_child + exact_top + partial_child + partial_top


def find_category_by_name(categories: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    """Match a genre name against top-level and child category names."""
    matches = category_matches(categories, name)
    return matches[0][0] if matches else None


def _category_name(category: dict[str, Any]) -> str:
    return " ".join(str(category.get("name") or "").split()).casefold()
