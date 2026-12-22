"""Duplicate-check helpers (2026-12-23, user: "Duplicates: logic and LLM calls"; the check itself is
``modules/continuity/dup_check.py``, the description docs/specials/DUPLICATE_LOGIC.md).

The page body (header / footer lines repeated on ``repeated_line_pages`` pages, print stamps and "Page x of y"
out), the OCR fold (0/O, 1/l/I, 5/S, 8/B), the page score (word 3-gram overlap over the longer page), the
misread test for a blocked pair, the distance factor, the page-image ink overlap and the per-page Outcome.
The old in-pass duplicate rules (``find``: exact within 3 pages, Rules A / B, Review Conflict) were removed on
2026-12-23: only the duplicates stage marks duplicates.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional, Sequence

# Settings (canon ``duplicate_logic`` overrides any of them).
DEFAULTS: dict[str, float] = {
    # Body text: header / footer lines found on this many pages are left out.
    "repeated_line_pages": 3,
    "head_lines": 4,
    "foot_lines": 3,
    # 2026-12-23 (user: "Duplicates: logic and LLM calls"; canon duplicate_logic).
    "encounter_copy": 0.98,  # Case 1: every page pair of a whole encounter copy at least this
    "standalone_exact": 1.00,  # Case 2: a standalone page is a duplicate in code only at this match
    "llm_low": 0.95,  # Cases 2 / 3: from this to the code band, the LLM decides (DU4 / DU5)
    "junk_copy": 0.98,  # Case 3: a Junk repeat (not short) at least this is a duplicate in code
    "group_min": 0.90,  # Case 4: group score at least this goes to the LLM; under it, No
    "short_words": 100,  # a page with this many body words or fewer is short
    "page_ngram": 3,  # the page score's word n-gram
    "stream_ngram": 5,  # the group score's word n-gram
    "run_min": 20,  # Case 4: a run of this many shared stream n-grams in a row finds two copies
    "length_min": 0.90,  # length block (Cases 1-3): the shorter body under this share of the longer
    "ink_match": 0.90,  # image block: a short / form / handwritten page whose ink overlaps less
    "ink_llm_low": 0.75,  # ink overlap from this to ink_match goes to the LLM (DU7)
    "misread_max_edits": 2,  # a differing date / number / signer within this many characters: DU7
    "llm_apply": 0.90,  # the LLM's answer counts at this confidence or more
    "free_pages": 5,  # distance factor: 1 up to this many pages apart
    "per_page": 0.005,  # then less this a page
    "floor": 0.80,  # never under this
    "reverse": 0.80,  # an earlier page made the copy of a later one
    "min_conf": 0.30,  # every Yes: at least this
    # 2026-12-23 (user): a copy and its original are never more than max(range_pages, range_pct x chart pages)
    # chart pages apart (encounters: their first pages).
    "range_pages": 50,
    "range_pct": 0.10,
}

BLOCK_LENGTH = "length"
BLOCK_NUMBERS = "dates and numbers"
BLOCK_SIGNATURE = "signature"
BLOCK_IMAGE = "image"
BLOCK_DOS = "date of service"
BLOCK_PROVIDER = "provider"  # the header provider differs
BLOCK_SCAN = "same scan, text differs"  # the same image hash, other OCR text (DU7)

# "Page 8 of 11", "Pg 8/11", "Page 8 out of 11" (2026-11-15), or a line "8 of 11" / "8 out of 11".
_PAGINATION = re.compile(r"\b(?:page|pg)\.?\s*[:#]?\s*\d{1,4}\s*(?:(?:out\s+)?of|/)\s*\d{1,4}\b"
                         r"|^\s*\d{1,4}\s+(?:out\s+)?of\s+\d{1,4}\s*$", re.I)
_STAMP = re.compile(
    r"\b(?:printed|print\s+date|printed\s+(?:on|by)|generated(?:\s+on)?|run\s+date|report\s+date|"
    r"date\s+printed|date/time\s+printed)\b.*\d", re.I)
_FAX = re.compile(r"\bfax\b.*\d|\d.*\bfax\b|\bp\.\s*\d{1,4}\s*/\s*\d{1,4}\b|\bpage\s+\d{3}\b", re.I)
_TOKEN = re.compile(r"[a-z0-9]+")
_MONTHS = frozenset({
    "jan", "january", "feb", "february", "mar", "march", "apr", "april", "may", "jun", "june",
    "jul", "july", "aug", "august", "sep", "sept", "september", "oct", "october", "nov",
    "november", "dec", "december", "am", "pm",
})


def settings(overrides: Optional[dict[str, Any]] = None) -> dict[str, float]:
    out = dict(DEFAULTS)
    for key, value in (overrides or {}).items():
        if key in out and isinstance(value, (int, float)):
            out[key] = value
    return out


def _line_key(line: str) -> str:
    return re.sub(r"\s+", " ", line.strip().lower())


def _lines(text: str) -> list[str]:
    return [line for line in (text or "").splitlines() if line.strip()]


# A header / footer line is short; a page no longer than its bands has no header or footer.
BAND_LINE_MAX_CHARS = 150


def _band(lines: list[str], head: int, foot: int) -> set[int]:
    if len(lines) <= head + foot:
        return set()
    return {i for i in (*range(head), *range(len(lines) - foot, len(lines)))
            if len(lines[i].strip()) <= BAND_LINE_MAX_CHARS}


def repeated_band_lines(texts: Sequence[str], cfg: dict[str, float]) -> frozenset[str]:
    """Header / footer lines (normalised) found on ``repeated_line_pages`` or more pages."""
    pages_with: dict[str, int] = {}
    for text in texts:
        lines = _lines(text)
        keys = {_line_key(lines[i]) for i in _band(lines, int(cfg["head_lines"]), int(cfg["foot_lines"]))}
        for key in keys:
            if key:
                pages_with[key] = pages_with.get(key, 0) + 1
    return frozenset(key for key, n in pages_with.items() if n >= int(cfg["repeated_line_pages"]))


def is_boilerplate(line: str) -> bool:
    """A print stamp, "Page x of y" or a fax line."""
    return bool(_PAGINATION.search(line) or _STAMP.search(line) or _FAX.search(line))


def body_text(text: str, repeated: frozenset[str], cfg: dict[str, float]) -> str:
    """The page without its header and footer lines."""
    lines = _lines(text)
    band = _band(lines, int(cfg["head_lines"]), int(cfg["foot_lines"]))
    keep = [line for i, line in enumerate(lines)
            if not is_boilerplate(line) and not (i in band and _line_key(line) in repeated)]
    return "\n".join(keep)


@dataclass
class Body:
    tokens: tuple[str, ...]
    words: frozenset[str]
    exact_key: tuple[str, ...]

    @property
    def count(self) -> int:
        return len(self.tokens)


def body(text: str) -> Body:
    tokens = tuple(_TOKEN.findall((text or "").lower()))
    # Single stray letters (OCR specks, "|" read as "l") do not make two texts different.
    return Body(tokens, frozenset(tokens), tuple(t for t in tokens if not (len(t) == 1 and t.isalpha())))


def score(a: Body, b: Body) -> float:
    """Shared distinct words / all distinct words of the two bodies."""
    union = len(a.words | b.words)
    return len(a.words & b.words) / union if union else 0.0


def is_date_or_number(word: str) -> bool:
    return any(ch.isdigit() for ch in word) or word in _MONTHS


# --- 2026-12-19 (user: "Duplicates: logic and LLM calls") ------------------------------------------
# OCR confusions made the same inside tokens before comparing: 0/O, 1/l/I, 5/S, 8/B.
_FOLD = str.maketrans({"0": "o", "1": "l", "i": "l", "5": "s", "8": "b"})


def fold(token: str) -> str:
    return token.translate(_FOLD)


@dataclass
class Folded:
    """A body on folded tokens. ``raw``: folded word -> the words read (for the date / number test)."""

    tokens: tuple[str, ...]
    words: frozenset[str]
    exact_key: tuple[str, ...]
    grams: frozenset[tuple[str, str, str]]
    raw: dict[str, frozenset[str]]

    @property
    def count(self) -> int:
        return len(self.tokens)

    def numeric(self, word: str) -> bool:
        return any(is_date_or_number(w) for w in self.raw.get(word, (word,)))


def folded(text: str) -> Folded:
    original = _TOKEN.findall((text or "").lower())
    tokens = tuple(fold(t) for t in original)
    raw: dict[str, set[str]] = {}
    for o, t in zip(original, tokens):
        raw.setdefault(t, set()).add(o)
    return Folded(tokens, frozenset(tokens), tuple(t for t in tokens if not (len(t) == 1 and t.isalpha())),
                  frozenset(zip(tokens, tokens[1:], tokens[2:])), {k: frozenset(v) for k, v in raw.items()})


def word_share(a: Any, b: Any) -> float:
    """Shared distinct words / all distinct words (the cheap gate)."""
    union = len(a.words | b.words)
    return len(a.words & b.words) / union if union else 0.0


def gram_score(a: Folded, b: Folded) -> float:
    """Word 3-gram overlap counted over the longer page (order counts); word share for bodies under 3 words."""
    if not a.grams or not b.grams:
        return word_share(a, b)
    return len(a.grams & b.grams) / max(len(a.grams), len(b.grams))


def edits(a: str, b: str, cap: int) -> int:
    """Levenshtein distance, stopped above ``cap``."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        row = [i]
        for j, cb in enumerate(b, 1):
            row.append(min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + (ca != cb)))
        if min(row) > cap:
            return cap + 1
        previous = row
    return previous[-1]


def misread_only(mine: Sequence[str], theirs: Sequence[str], cap: int) -> bool:
    """Every differing word has a partner on the other page within ``cap`` characters (a likely misread)."""
    if not mine and not theirs:
        return True
    if not mine or not theirs:
        return False
    return (all(any(edits(w, o, cap) <= cap for o in theirs) for w in mine)
            and all(any(edits(w, o, cap) <= cap for o in mine) for w in theirs))


def distance_factor(apart: int, cfg: dict[str, float]) -> float:
    """1.0 up to ``free_pages`` pages apart, then less ``per_page`` a page, never under ``floor``."""
    free = int(cfg["free_pages"])
    return max(float(cfg["floor"]), 1.0 - float(cfg["per_page"]) * max(0, int(apart) - free))


@dataclass
class Outcome:
    """What one later page is. ``original`` is the earliest matching page."""

    page_id: int
    label: str = ""  # "duplicate", "copy" or ""
    original: Optional[int] = None
    rule: str = ""
    score: float = 0.0
    blocked_by: str = ""
    review: str = ""
    conflict_with: Optional[int] = None
    distance: int = 0
    # The closest page looked at (any score), for blank_junk.json.
    closest: Optional[dict[str, Any]] = None
    # 2026-12-05 (user): every page compared (its 3 most similar earlier pages, plus its earliest
    # exact match), best first: page id, similarity, exact, the hard block that stopped it.
    compared: list[dict[str, Any]] = field(default_factory=list)
    # 2026-12-19 (user: "Duplicates: logic and LLM calls"): the verdict's confidence, who decided it (code / llm),
    # the LLM case (DU1-DU6) when one was asked, and the deciding rule (R1-R7, same scan, E1-E5).
    confidence: Optional[float] = None
    decided_by: str = ""
    case: str = ""
    # 2026-12-22 (user): the best page-to-page match, and the page's encounter's best match to another encounter.
    page_match: Optional[float] = None
    encounter_match: Optional[float] = None
    # 2026-12-23 (user): a Main page copying a Junk page becomes Junk, like its original (Case 3).
    becomes_junk: bool = False
    junk_subtype: Optional[str] = None

    @property
    def is_duplicate(self) -> bool:
        return self.label == "duplicate"


# ---- page images (block 6) -------------------------------------------------------------

IMAGE_SIDE = 96


@lru_cache(maxsize=512)
def _ink(path: str) -> Optional[Any]:
    """The page's ink, cropped to where it is and scaled to IMAGE_SIDE square (numpy bool)."""
    try:
        import numpy as np
        from PIL import Image, ImageOps

        with Image.open(path) as image:
            gray = ImageOps.autocontrast(image.convert("L"))
        gray.thumbnail((800, 800))
        mask = np.asarray(gray) < 128
        rows, cols = np.where(mask)
        if not len(rows):
            return np.zeros((IMAGE_SIDE, IMAGE_SIDE), dtype=bool)
        crop = gray.crop((int(cols.min()), int(rows.min()), int(cols.max()) + 1, int(rows.max()) + 1))
        small = crop.resize((IMAGE_SIDE, IMAGE_SIDE), Image.BILINEAR)
        return np.asarray(small) < 160
    except Exception:  # noqa: BLE001 -- an unreadable image never matches
        return None


def _grow(mask: Any) -> Any:
    import numpy as np

    out = mask.copy()
    out[1:, :] |= mask[:-1, :]
    out[:-1, :] |= mask[1:, :]
    out[:, 1:] |= mask[:, :-1]
    out[:, :-1] |= mask[:, 1:]
    return np.asarray(out)


def image_similarity(a: Optional[Path], b: Optional[Path]) -> Optional[float]:
    """The share of the two pages' ink that lies on the other's (one pixel of give), or None."""
    if a is None or b is None:
        return None
    ink_a, ink_b = _ink(str(a)), _ink(str(b))
    if ink_a is None or ink_b is None:
        return None
    total = int(ink_a.sum()) + int(ink_b.sum())
    if not total:
        return 1.0
    hit = int((ink_a & _grow(ink_b)).sum()) + int((ink_b & _grow(ink_a)).sum())
    return hit / total


def images_match(a: Optional[Path], b: Optional[Path], minimum: float = DEFAULTS["ink_match"]) -> bool:
    found = image_similarity(a, b)
    return found is not None and found >= minimum
