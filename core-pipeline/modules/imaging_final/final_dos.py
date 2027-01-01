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


# --- 8 / 9: keyed dates in an encounter (2026-12-31, user) ------------------------------------------
#
# 8. "An admit or disc should never be used if the encounter doesn't seem IP": a page whose DOS came from an Admit /
#    Discharge key, in an encounter that is not Inpatient, is Not Found ("Always Not Found", not the next candidate).
# 9. "In an encounter -- if a date has been found with a key, in that encounter don't use the same key or other keys"
#    (answered: "Only first keyed page counts"): the encounter's first page with a keyed DOS keeps it; every later page
#    of the encounter whose DOS also came from a key is Not Found. Signature / keyless dates are not keyed.
# A DOS the LLM answered keeps it (both rules); an Additional page after a note end and an Invoice page take none of
# the encounter's rules (9), as for rules 5 and 6.
INPATIENT = "inpatient"
STAY_TIERS = ("admit", "discharge")


def key_tier(dos_row: Optional[dict[str, Any]], dos_from: Optional[str]) -> Optional[str]:
    """The DOS key tier (service / weak / admit / discharge / ...) of the key that gave the page's date, from the
    DOS row's dates (the entry with that date, else the first); None for a signature or keyless date."""
    from modules.extraction.util.keys import load_key_tiers

    dates = (dos_row or {}).get("dates") or []
    if isinstance(dates, str):
        import json

        try:
            dates = json.loads(dates)
        except ValueError:
            dates = []
    entries = [d for d in dates if isinstance(d, dict)]
    entry = next((d for d in entries if str(d.get("date_of_service_from") or d.get("dos_from") or "")[:10]
                  == str(dos_from or "")[:10]), entries[0] if entries else None)
    keyword = str((entry or {}).get("source_keyword") or "").strip().rstrip(":").casefold()
    return load_key_tiers("dos").get(keyword) if keyword else None


def encounter_key_rules(rows: dict[int, dict[str, Any]], documents: list[list[int]], tiers: dict[int, Optional[str]],
                        own_from: dict[int, Optional[str]], *, llm_kept: set[int], no_document_rules: set[int],
                        not_found: float) -> dict[str, int]:
    """Rules 8 and 9 over the Final rows (in place): ``documents`` each encounter's pages in order, ``tiers`` each
    page's key_tier, ``own_from`` its Extracted DOS (a rule touches only a page still showing its own date)."""
    counts = {"stay_key_not_inpatient": 0, "later_keyed_page": 0}

    def clear(pid: int, rule: str) -> None:
        row = rows[pid]
        row["dos_from"] = row["dos_to"] = None
        row["dos_source"] = None
        if isinstance(row.get("confidences"), dict):
            row["confidences"]["dos"] = not_found
        counts[rule] += 1

    def keyed(pid: int) -> bool:
        row = rows.get(pid)
        return bool(row and row.get("dos_from") and row["dos_from"] == own_from.get(pid) and tiers.get(pid))

    for pid, row in rows.items():
        if pid in llm_kept or not keyed(pid):
            continue
        if tiers.get(pid) in STAY_TIERS and str(row.get("encounter_type") or "").strip().casefold() != INPATIENT:
            clear(pid, "stay_key_not_inpatient")
    for pages in documents:
        seen = False
        for pid in pages:
            if pid in no_document_rules or pid in llm_kept or not keyed(pid):
                continue
            if seen:
                clear(pid, "later_keyed_page")
            else:
                seen = True
    return counts


# --- E1-E8: the encounter rule (2026-12-31, user: DOS overhaul doc section 3) -------------------------------
#
# Replaces rules 2, 4, 5, 6 and 9 above for encounters whose first page is in the Notes or Discharge group (the DOS
# stage's page groups, read from the Final page type). E1 the encounter's DOS is its first page's date; E2 a first page
# with no date takes the first service-key date on the encounter's first 2 pages (model score x 0.90), else Not Found
# (the LLM asks dos.missed_first); E3 every later page is Not Found; E4 (a key the first page did not choose never comes
# through) follows from E3; E5 a later page with a strong body date of its own is Not Found too, and the LLM asks
# dos.later_strong (later_strong_date); E6 admit / discharge dates only in an Inpatient encounter (rule 8, every
# encounter); E7 in an Inpatient encounter a later Progress Note page dated by its own service key keeps it (a daily
# note in a stay); E8 a Lab / Diagnostic page inside the encounter keeps its own Collected / Performed date.
# Outside the rule: Additional pages after a note end, Invoice and Diagnostic Study pages (``exempt``), and every page
# of a Lab, Diagnostic, Lists and forms or Rest encounter. A first page whose date is a print date -- a header date
# repeated on 3+ pages (the DOS stage's sticky mark) that also dates a page of another encounter -- loses it first (E2).
RULE_ENCOUNTER_GROUPS = ("note", "discharge")
E_NOT_FOUND = 0.90
E2_FACTOR = 0.90
STRONG_LATER_SCORE = 0.80
OWN_DATE_GROUPS = ("collected", "performed")


def encounter_first_only() -> bool:
    """dos_canon ``encounter_first_only`` (2027-01-01, user: off until the GT is consistent): the encounter rule E1-E8."""
    return bool(_FIRST_ONLY.get())


def _first_only(data: dict[str, Any]) -> bool:
    return bool(data.get("encounter_first_only", False))


from modules.canon_store import CANON_DIR, CanonFile  # noqa: E402

_FIRST_ONLY: CanonFile[bool] = CanonFile(CANON_DIR / "dos_canon.json", _first_only)


def path_of_row(row: dict[str, Any]) -> str:
    """A Final row's page type as "L1 > L2" (L1 alone without an L2), for the DOS page groups."""
    l1, l2 = str(row.get("page_type") or ""), str(row.get("page_subtype") or "")
    return f"{l1} > {l2}" if l1 and l2 and l2 != "Others" else l1


def group_of_row(row: dict[str, Any]) -> str:
    from modules.dos.dos_logic import page_kind, profile

    return page_kind(path_of_row(row), profile())


def _entries(dos_row: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    dates = (dos_row or {}).get("dates") or []
    if isinstance(dates, str):
        import json

        try:
            dates = json.loads(dates)
        except ValueError:
            dates = []
    return [d for d in dates if isinstance(d, dict)]


def _entry(dos_row: Optional[dict[str, Any]], dos_from: Optional[str]) -> Optional[dict[str, Any]]:
    entries = _entries(dos_row)
    return next((d for d in entries if str(d.get("date_of_service_from") or d.get("dos_from") or "")[:10]
                 == str(dos_from or "")[:10]), entries[0] if entries else None)


def key_group(dos_row: Optional[dict[str, Any]], dos_from: Optional[str]) -> Optional[str]:
    """The DOS-stage group of the key that gave the page's date (service, collected, performed, received, weak,
    admit, discharge ...); None for a signature or keyless date."""
    from modules.dos.dos_logic import profile

    tier = key_tier(dos_row, dos_from)
    if tier is None:
        return None
    keyword = str((_entry(dos_row, dos_from) or {}).get("source_keyword") or "").strip().rstrip(":").casefold()
    for group, keys in profile().group_keys.items():
        if keyword in keys:
            return group
    return tier


def is_print_date(dos_row: Optional[dict[str, Any]], dos_from: Optional[str]) -> bool:
    return bool((_entry(dos_row, dos_from) or {}).get("sticky"))


def service_dates(staged_rows: Any) -> list[dict[str, Any]]:
    """Key/Value Extract's accepted service-key dates on a page (not a Collected / Performed / Received key), each
    {iso, model_score, key, region}, best model score first."""
    from modules.dos.dos_logic import below_floor, profile
    from modules.extraction.util.dates import canonical_date, is_iso_date
    from modules.extraction.util.keys import load_key_tiers

    tiers = load_key_tiers("dos")
    grouped = {k for keys in profile().group_keys.values() for k in keys}
    out = []
    for row in staged_rows if isinstance(staged_rows, list) else []:
        if not (isinstance(row, dict) and row.get("accepted")):
            continue
        key = str(row.get("key") or "").strip().rstrip(":").casefold()
        if tiers.get(key) != "service" or key in grouped:
            continue
        iso = canonical_date(str(row.get("dos_from") or row.get("value") or ""))
        if is_iso_date(iso) and not below_floor(iso):
            out.append({"iso": iso, "model_score": _number(row.get("model_score")), "key": row.get("key"),
                        "region": str(row.get("region") or "")})
    return sorted(out, key=lambda r: -(r["model_score"] if r["model_score"] is not None else 0.0))


def later_strong_date(staged_rows: Any, encounter_dos: Optional[str]) -> Optional[dict[str, Any]]:
    """E5: a later page's strong date of its own -- an accepted keyed date in the body (not header / footer), model
    score 0.80 or more, different from the encounter's DOS. The best one, or None."""
    from modules.dos.dos_logic import below_floor
    from modules.extraction.util.dates import canonical_date, is_iso_date
    from modules.extraction.util.keys import load_key_tiers

    tiers = load_key_tiers("dos")
    best = None
    for row in staged_rows if isinstance(staged_rows, list) else []:
        if not (isinstance(row, dict) and row.get("accepted")):
            continue
        region = str(row.get("region") or "")
        key = str(row.get("key") or "").strip().rstrip(":").casefold()
        score = _number(row.get("model_score"))
        if "header" in region or "footer" in region or "keyless" in region or not tiers.get(key):
            continue
        if tiers.get(key) in STAY_TIERS or score is None or score < STRONG_LATER_SCORE:
            continue
        iso = canonical_date(str(row.get("dos_from") or row.get("value") or ""))
        if not is_iso_date(iso) or below_floor(iso) or iso == str(encounter_dos or "")[:10]:
            continue
        if best is None or score > best["model_score"]:
            best = {"iso": iso, "model_score": score, "key": row.get("key"), "line": str(row.get("sentence") or "")[:160]}
    return best


def encounter_rules(rows: dict[int, dict[str, Any]], documents: list[list[int]], dos_rows: dict[int, dict[str, Any]],
                    own_from: dict[int, Optional[str]], staged: dict[int, Any], *, exempt: set[int],
                    llm_new_visit: frozenset = frozenset()) -> dict[str, Any]:
    """E1-E8 over the Final rows (in place). ``documents`` each encounter's pages in order (Main pages only),
    ``dos_rows`` each page's DOS row, ``own_from`` its DOS-stage date, ``staged`` its Key/Value Extract DOS rows,
    ``exempt`` Additional / Invoice / Diagnostic Study pages, ``llm_new_visit`` later pages an LLM answer found to
    start a new visit (Final (LLM) only). Returns the counts and the pages for the LLM (missed_first, later_strong)."""
    out: dict[str, Any] = {"E2": 0, "E3": 0, "E7": 0, "E8": 0, "print_date": 0, "missed_first": [], "later_strong": {}}

    def clear(pid: int) -> None:
        row = rows[pid]
        row["dos_from"] = row["dos_to"] = None
        row["dos_source"] = None
        row.setdefault("confidences", {})["dos"] = E_NOT_FOUND

    # The print dates: a sticky header date that dates pages of 2+ encounters.
    doc_of = {pid: i for i, doc in enumerate(documents) for pid in doc}
    sticky_docs: dict[str, set[int]] = {}
    for pid, row in rows.items():
        iso = own_from.get(pid)
        if iso and pid in doc_of and is_print_date(dos_rows.get(pid), iso):
            sticky_docs.setdefault(iso, set()).add(doc_of[pid])
    for pages in documents:
        pages = [pid for pid in pages if pid in rows]
        if not pages:
            continue
        first = pages[0]
        if group_of_row(rows[first]) not in RULE_ENCOUNTER_GROUPS:
            continue
        first_row = rows[first]
        if first_row.get("dos_from") and len(sticky_docs.get(first_row["dos_from"], ())) >= 2 \
                and is_print_date(dos_rows.get(first), own_from.get(first)):
            clear(first)
            out["print_date"] += 1
        if not first_row.get("dos_from"):
            # E2: the first service-key date on the encounter's first 2 pages.
            for pid in pages[:2]:
                found = service_dates(staged.get(pid))
                if found:
                    best = found[0]
                    first_row["dos_from"] = first_row["dos_to"] = best["iso"]
                    first_row["dos_source"] = "page"
                    score = best["model_score"] if best["model_score"] is not None else 0.6
                    first_row.setdefault("confidences", {})["dos"] = round(max(0.30, score * E2_FACTOR), 4)
                    out["E2"] += 1
                    break
            else:
                out["missed_first"].append(first)
        encounter_dos = first_row.get("dos_from")
        inpatient = str(first_row.get("encounter_type") or "").strip().casefold() == INPATIENT
        for pid in pages[1:]:
            row = rows[pid]
            if pid in exempt or pid in llm_new_visit:
                continue
            strong = later_strong_date(staged.get(pid), encounter_dos)
            if strong is not None:
                out["later_strong"][pid] = strong
            if not row.get("dos_from"):
                continue
            group = key_group(dos_rows.get(pid), own_from.get(pid)) if row["dos_from"] == own_from.get(pid) else None
            if inpatient and str(row.get("page_type") or "") == "Progress Note" and group == "service":
                out["E7"] += 1
                continue
            if group_of_row(row) in ("lab", "diagnostic", "pathology") and group in OWN_DATE_GROUPS:
                out["E8"] += 1
                continue
            clear(pid)
            out["E3"] += 1
    return out


def stay_key_rule(rows: dict[int, dict[str, Any]], dos_rows: dict[int, dict[str, Any]],
                  own_from: dict[int, Optional[str]]) -> int:
    """E6 (was rule 8): a page whose DOS came from an Admit / Discharge key, in an encounter that is not Inpatient, is
    Not Found -- on every page, the LLM's answers included (Final (LLM) reruns it)."""
    cleared = 0
    for pid, row in rows.items():
        iso = row.get("dos_from")
        if not iso or iso != own_from.get(pid):
            continue
        if key_tier(dos_rows.get(pid), iso) in STAY_TIERS \
                and str(row.get("encounter_type") or "").strip().casefold() != INPATIENT:
            row["dos_from"] = row["dos_to"] = None
            row["dos_source"] = None
            row.setdefault("confidences", {})["dos"] = E_NOT_FOUND
            cleared += 1
    return cleared
