"""A new note that starts partway down a page (2026-12-09, user; canon note_start_canon.json).

Epic print-outs run notes together: a page holds the end of one note -- its signed-by line, Visit
Diagnoses, Orders Placed, "Office Visit on ..." -- and, below it, the next note's header: the patient
banner (name, MRN) and the provider block with "Encounter Date: 7/17/2024". Such a page starts a new
encounter (continuity), takes the new note's date (DOS), and the signature above the start belongs
to the note that ends there (imaging_final keeps it).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from modules.canon_store import CANON_DIR, CanonFile

_CANON: CanonFile[dict[str, Any]] = CanonFile(CANON_DIR / "note_start_canon.json")
_DATE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b")


@dataclass(frozen=True)
class NoteStart:
    line_no: int        # the header line's index in the page's non-empty lines
    line: str           # the header line as printed
    dos: Optional[str]  # its date, YYYY-MM-DD


def _words(key: str) -> list[str]:
    return [str(w).casefold() for w in (_CANON.get() or {}).get(key) or []]


def _has(line: str, words: list[str]) -> bool:
    low = line.casefold()
    return any(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", low) for w in words)


def _iso(line: str, after: int = 0) -> Optional[str]:
    match = _DATE.search(line, after)
    if not match:
        return None
    month, day, year = (int(g) for g in match.groups())
    year += 2000 if year < 100 else 0
    if not (1 <= month <= 12 and 1 <= day <= 31 and 1990 <= year <= 2100):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def dos_confidence() -> float:
    """The DOS confidence of a new note's header date (canon ``dos_confidence``)."""
    return float((_CANON.get() or {}).get("dos_confidence", 0.85))


def find(text: str) -> Optional[NoteStart]:
    """The first new-note header below an end-of-note marker, or None."""
    canon = _CANON.get() or {}
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    ends, keys, banner = _words("end_markers"), _words("start_keys"), _words("banner_words")
    above = int(canon.get("banner_lines_above", 4))
    min_before = int(canon.get("min_lines_before", 3))
    ended = False
    for i, line in enumerate(lines):
        if i >= min_before and ended and _has(line, keys):
            key_at = min((m.end() for w in keys for m in re.finditer(re.escape(w), line.casefold())), default=0)
            dos = _iso(line, key_at)
            if dos and any(_has(ln, banner) for ln in lines[max(0, i - above): i + 1]):
                return NoteStart(i, line, dos)
        if _has(line, ends):
            ended = True
    return None
