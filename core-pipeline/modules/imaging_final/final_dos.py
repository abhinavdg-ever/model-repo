"""The Final DOS (2026-12-03/04, user): built from the page's own (Extracted) DOS.

1. Final = the page's Extracted DOS, a date or none (Not Found). The document's date that
   continuity carries to its pages is no longer the Final; it only decides rule 4.
2. On a non-first page of a document (continue / last), when the Extracted DOS is Key/Value
   Extract's accepted + selected date and its rule score x model score is under 0.30: none (Not
   Found), confidence 1 - (score x model score), at most 0.80.
3. The accepted + selected date kept: its model score.
4. Where the document's carried date differs from the Extracted DOS: that confidence x 0.90, at
   most 0.90 (not on rule 2's Not Found).
5. (2026-12-07, user; 10 days since 2026-12-12) On a middle page of an encounter (continue; not the
   last page), a date more than 10 days from the encounter's first page's DOS, when the first page has
   one: none (Not Found), the Not Found confidence -- unless the page's DOS was flagged for LLM assist,
   or it is an Additional page after a Progress Note's note end (the caller then passes no first-page
   date).
6. (2026-12-12, user) Such a middle page whose date is within 10 days but not the first page's:
   confidence x 0.80, at most 0.80 (in place of rule 4's carried-date cut).
"""
from __future__ import annotations

from typing import Any, Optional

WEAK_CONTINUATION_BELOW = 0.30
WEAK_NOT_FOUND_CAP = 0.80
CARRIED_DIFFERS_FACTOR = 0.90
CARRIED_DIFFERS_MAX = 0.90
CONTINUATION_POSITIONS = ("continue", "last")
MIDDLE_POSITIONS = ("continue",)
FAR_FROM_PREVIOUS_DAYS = 10
DIFFERS_FROM_FIRST_FACTOR = 0.80
DIFFERS_FROM_FIRST_MAX = 0.80


def days_apart(a: Optional[str], b: Optional[str]) -> Optional[int]:
    """Whole days between two ISO dates, None when either is missing or not a date."""
    from datetime import date

    try:
        return abs((date.fromisoformat(str(a)[:10]) - date.fromisoformat(str(b)[:10])).days)
    except (TypeError, ValueError):
        return None


def _number(value: Any) -> Optional[float]:
    try:
        return float(value) if value not in (None, "") and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def selected_kv_dos(rows: Any) -> Optional[dict[str, Any]]:
    """Key/Value Extract's DOS row it accepted and selected: its ISO date, rule score and model
    score (None when it has none or no date)."""
    from modules.extraction.util.dates import canonical_date, is_iso_date

    for row in rows if isinstance(rows, list) else []:
        if not (isinstance(row, dict) and row.get("accepted") and row.get("selected")):
            continue
        iso = canonical_date(str(row.get("dos_from") or row.get("value") or ""))
        if is_iso_date(iso):
            return {"iso": iso, "score": _number(row.get("score")), "model_score": _number(row.get("model_score"))}
    return None


def final_dos(
    own_from: Optional[str],
    own_to: Optional[str],
    own_confidence: Optional[float],
    *,
    carried_from: Optional[str],
    carried_to: Optional[str],
    position: Optional[str],
    kv: Optional[dict[str, Any]],
    not_found: float,
    first_from: Optional[str] = None,
) -> tuple[Optional[str], Optional[str], Optional[float], str]:
    """(dos_from, dos_to, confidence, rule): ``own_*`` the page's Extracted DOS (ISO or None),
    ``carried_*`` the document's date continuity carries to the page, ``kv`` selected_kv_dos,
    ``not_found`` the Not Found confidence, ``first_from`` the encounter's first page's DOS (rules 5, 6). ``rule`` names what decided it (for the log)."""
    # 2026-12-18 (user: "DOS can't be less than 2015 atleast", then "put 2020 then", "Lets do 2015 and make it Not Found"): a date before the floor year is none (Not Found).
    from modules.dos.dos_logic import below_floor
    if below_floor(own_from):
        own_from, own_to = None, None
    if below_floor(carried_from):
        carried_from, carried_to = None, None
    own_to = own_to or own_from
    carried_to = carried_to or carried_from
    rule = "extracted"
    final_from, final_to = own_from, own_to
    if own_from:
        apart = days_apart(own_from, first_from)
        if (str(position or "").strip().lower() in MIDDLE_POSITIONS
                and apart is not None and apart > FAR_FROM_PREVIOUS_DAYS):
            return None, None, not_found, "far_from_first_page"
        confidence = own_confidence
        if kv and kv.get("iso") == own_from:
            score, model = kv.get("score"), kv.get("model_score")
            product = score * model if score is not None and model is not None else (model if model is not None else score)
            if (str(position or "").strip().lower() in CONTINUATION_POSITIONS
                    and product is not None and product < WEAK_CONTINUATION_BELOW):
                return None, None, min(WEAK_NOT_FOUND_CAP, 1 - product), "weak_continuation"
            if model is not None:
                confidence, rule = model, "kv_model"
    else:
        confidence = not_found
    if (confidence is not None and own_from and first_from and own_from != first_from
            and str(position or "").strip().lower() in MIDDLE_POSITIONS):
        # Rule 6: a middle page's date that is not the encounter's first page's.
        confidence = min(DIFFERS_FROM_FIRST_MAX, confidence * DIFFERS_FROM_FIRST_FACTOR)
        rule += "+differs_from_first_page"
    elif confidence is not None and carried_from and (carried_from, carried_to) != (own_from, own_to):
        confidence = min(CARRIED_DIFFERS_MAX, confidence * CARRIED_DIFFERS_FACTOR)
        rule += "+carried_differs"
    return final_from, final_to, (round(confidence, 4) if confidence is not None else None), rule


DIAGNOSTIC_STUDY = "Diagnostic Study"
CARRIED_STUDY_FACTOR = 0.90
SET_ASIDE = ("blank", "junk", "duplicate")


def carry_diagnostic_study(rows: dict[int, dict[str, Any]], order: list[int]) -> int:
    """7. (2026-12-14, user: "always carry forward date from diagnostic study") A Diagnostic Study page with
    no DOS takes the date of the Diagnostic Study page before it (a run of Diagnostic Study pages, Main pages
    only; blank / junk pages are skipped, any other page ends the run), confidence x 0.90. The pages it gave
    a date to."""
    from modules.page_classify.arbitration import path_of

    carried = 0
    study: Optional[tuple[str, Optional[str], Optional[float]]] = None
    for pid in order:
        row = rows.get(pid)
        if row is None or row.get("blank_junk_flag") in SET_ASIDE:
            continue
        if not str(path_of(row.get("page_type"), row.get("page_subtype"))[1] or "").startswith(DIAGNOSTIC_STUDY):
            study = None
            continue
        if row.get("dos_from"):
            study = (row["dos_from"], row.get("dos_to") or row["dos_from"], (row.get("confidences") or {}).get("dos"))
            continue
        if study is None:
            continue
        row["dos_from"], row["dos_to"] = study[0], study[1]
        # 2026-12-21: "page", not "diagnostic_study" -- dos_source is VARCHAR(10) with a CHECK of page / document /
        # duplicate, so the longer value failed the chart's whole imaging_final write (rolled back, 32 charts);
        # sequencing keeps dates only for "page". The 0.90 factor still marks the date as carried.
        row["dos_source"] = "page"
        if study[2] is not None:
            row.setdefault("confidences", {})["dos"] = round(float(study[2]) * CARRIED_STUDY_FACTOR, 4)
        carried += 1
    return carried
