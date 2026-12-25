from __future__ import annotations

import re
import unicodedata

_EDITION_TOKENS = frozenset({"unabridged", "abridged"})
_EDITION_PHRASES = (" german edition", " english edition")


def normalize_text(value: str) -> str:
    """Lowercase, strip accents, and reduce to space-separated word tokens."""
    decomposed = unicodedata.normalize("NFKD", value or "")
    without_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[\W_]+", " ", without_marks.casefold()).strip()


def normalize_title(value: str) -> str:
    """Normalize a title and drop common edition markers."""
    normalized = normalize_text(value)
    for phrase in _EDITION_PHRASES:
        normalized = normalized.replace(phrase, "")
    tokens = [token for token in normalized.split() if token not in _EDITION_TOKENS]
    return " ".join(tokens)
