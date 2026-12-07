"""A Progress Note page's Final sub-type needs its header (2026-12-07, user).

A page the classifier calls Progress Note keeps its Final sub-type (CC/HPI, Physical Exam, Vitals
...) only when the page heads it: a line that starts with one of the sub-type's headers followed
by ':' or nothing else (``arbitration.heading_regex``). Otherwise it takes the previous page's
sub-type in the same continuity document (a section running over the page break), else the
fallback (Progress Note / Summary). Summary, Others and Signature need no header; Signature is the
note-end page's, set by ``encounter_signature``. Headers: ``resources/canon/page_final_rules.json``.
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping, Optional, Sequence

from modules.canon_store import CANON_DIR, CanonFile
from modules.page_classify.arbitration import heading_regex

PROGRESS_NOTE = "Progress Note"
SET_ASIDE = ("blank", "junk", "duplicate")

_RULES: CanonFile[dict[str, Any]] = CanonFile(CANON_DIR / "page_final_rules.json")
_PATTERNS: dict[str, dict[str, re.Pattern[str]]] = {}


def _settings() -> dict[str, Any]:
    return _RULES.get().get("progress_note_subtype_headers") or {}


def _patterns() -> dict[str, re.Pattern[str]]:
    headers = _settings().get("headers") or {}
    key = json.dumps(headers, sort_keys=True)
    if key not in _PATTERNS:
        _PATTERNS.clear()
        _PATTERNS[key] = {subtype: heading_regex(phrases) for subtype, phrases in headers.items() if phrases}
    return _PATTERNS[key]


def headed(subtype: Optional[str], text: Optional[str]) -> bool:
    """True when ``text`` heads ``subtype`` (a sub-type with no header list counts as headed)."""
    pattern = _patterns().get(subtype or "")
    return pattern is None or bool(text and pattern.search(text))


def decide(subtype: Optional[str], text: Optional[str], previous: Optional[str]) -> tuple[str, str]:
    """(Final sub-type, how): ``kept`` (exempt or headed), ``carried`` (the previous page's), or
    ``fallback``."""
    cfg = _settings()
    if not subtype or subtype in set(cfg.get("exempt") or ()) or headed(subtype, text):
        return subtype or "", "kept"
    if previous and previous not in set(cfg.get("exempt") or ()) and previous in _patterns():
        return previous, "carried"
    return str(cfg.get("fallback") or "Summary"), "fallback"


def apply(rows: dict[int, dict[str, Any]], documents: Mapping[Any, Sequence[int]],
          texts: Mapping[int, Optional[str]], own_family: Mapping[int, Optional[str]]) -> dict[str, int]:
    """Check every Final Progress Note page whose own (Extracted) L1 is Progress Note, in document
    order; a re-placed page (a lab page inside a note) keeps its placement. Returns counts."""
    counts = {"kept": 0, "carried": 0, "fallback": 0}
    document_of = {pid: list(pages) for pages in documents.values() for pid in pages}
    # Document order, so a carried sub-type is the previous page's Final one (a section can run
    # over several pages); pages outside any document after.
    order = [pid for pages in documents.values() for pid in pages if pid in rows]
    order += [pid for pid in rows if pid not in set(order)]
    for pid in order:
        row = rows[pid]
        if row.get("page_type") != PROGRESS_NOTE or own_family.get(pid) != PROGRESS_NOTE:
            continue
        if row.get("blank_junk_flag") in SET_ASIDE:
            continue
        pages = document_of.get(pid) or [pid]
        before = next((rows[q] for q in reversed(pages[:pages.index(pid)])
                       if q in rows and rows[q].get("blank_junk_flag") not in SET_ASIDE), None)
        previous = before.get("page_subtype") if before and before.get("page_type") == PROGRESS_NOTE else None
        subtype, how = decide(row.get("page_subtype"), texts.get(pid), previous)
        row["page_subtype"] = subtype
        counts[how] += 1
    return counts
