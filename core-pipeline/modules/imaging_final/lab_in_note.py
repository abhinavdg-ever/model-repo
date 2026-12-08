"""A lab page inside an unsigned Progress Note stays in the note (2026-12-09, user).

"A progress note can't suddenly turn to lab report if no signature found -- especially if we have the
subtype under Progress Note." An ED note printed with its lab tables: page 25 Progress Note / Lab and
Imaging Results, pages 26-27 Lab Report, all under the running header "ED Note - Physician".

A Final Lab Report page becomes Progress Note / Lab and Imaging Results, Codable, when the page before
it (blank / junk / duplicate pages skipped) is Final Progress Note and
  * that page is not signed (a signature ends the note),
  * both pages carry the same note title line near the top ("ED Note - Physician"), and
  * their dates of service do not differ (one or both missing is fine).
Pages are taken in page order, so a run of lab pages follows the note until a signed page.

A Final step on its own (not in ``page_classify.arbitration``): continuity's breaks are left as they
are -- forcing a join there was measured on the 89 reviewed Progress Note -> Lab Report meeting points
and broke right breaks while fixing none.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Optional

PROGRESS_NOTE = "Progress Note"
LAB_REPORT = "Lab Report"
SUBTYPE = "Lab and Imaging Results"
RULE = "lab_in_note"
SET_ASIDE = ("blank", "junk", "duplicate")
TOP_LINES = 12
# A title line of a note (not the patient block): "ED Note - Physician", "Progress Notes", "H&P".
TITLE = re.compile(r"\b(notes?|progress|physician|provider|visit|encounter|consult(ation)?|h\s*&\s*p|"
                   r"history and physical)\b", re.IGNORECASE)


def _norm(line: str) -> str:
    return re.sub(r"[^a-z0-9&]+", " ", line.casefold()).strip()


def note_titles(text: Optional[str]) -> set[str]:
    """The note title lines among the page's first lines, normalised."""
    found = set()
    lines = [ln for ln in (text or "").splitlines() if ln.strip()][:TOP_LINES]
    for line in lines:
        norm = _norm(line)
        if 6 <= len(norm) <= 60 and TITLE.search(norm) and not re.search(r"\d{3,}", norm):
            found.add(norm)
    return found


def _family(row: Mapping[str, Any]) -> str:
    return str(row.get("page_type") or "")


def apply(rows: dict[int, dict[str, Any]], order: Iterable[int], texts: Mapping[int, Optional[str]]) -> int:
    """The rule on the Final rows (in place), pages in ``order``. The pages moved into a note."""
    moved = 0
    prev: Optional[int] = None
    for pid in order:
        row = rows.get(pid)
        if row is None or row.get("blank_junk_flag") in SET_ASIDE:
            continue
        before_id, prev = prev, pid
        before = rows.get(before_id) if before_id is not None else None
        if before is None or _family(row) != LAB_REPORT or _family(before) != PROGRESS_NOTE:
            continue
        if before.get("signature_present"):
            continue
        if row.get("dos_from") and before.get("dos_from") and row["dos_from"] != before["dos_from"]:
            continue
        if not note_titles(texts.get(pid)) & note_titles(texts.get(before_id)):
            continue
        row.update(page_type=PROGRESS_NOTE, page_subtype=SUBTYPE, codability="Codable",
                   classification_category="codeable", continuation_rule=RULE, page_type_source=RULE)
        moved += 1
    return moved
