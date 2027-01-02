"""A chart's accuracy against its ground truth (review-ui/frontend/src/accuracy.ts scoreChart).

``score_chart(document)`` takes an ImagingDocumentResponse as a dict (``model_dump(mode="json")``) and
returns the TypeScript ChartAccuracy as a dict with the same camelCase keys.

Mode (clientView.ts's module switches, made explicit):
  "final"      Final only -- the UI's default and the client's copy (scoreFinalOnly).
  "extracted"  the Extracted values only -- the Accuracy page's Extracted basis (scoreExtractedOnly).
  "both"       the better of Final and Extracted (the TypeScript keeps it; no switch reaches it today).
Final vs Final (LLM) vs Client is not a scorer switch: it is which table the backend filled the Final
fields from (services/final_source.py).
"""
from __future__ import annotations

import re
from typing import Any, Callable

from ._js import js_number, js_round, is_finite, lower, rx, text, trim
from .confidence import chart_confidence, feature_confidences, is_critical_page_type, is_junk_page, page_confidence
from .final_view import final_view
from .ground_truth import (
    blank_junk_truth,
    ground_truth_bits,
    gt_credentials,
    gt_page_type_label,
    gt_signature,
    has_ground_truth,
    invoice_flag,
)
from .member_match import dob_matches_manifest, name_matches_manifest
from .page_type import DEFAULT_DOS, NON_VISIT_DOS, split_page_type
from .sequencing import chart_sequencing, page_sequence_marks

MODES = ("final", "extracted", "both")

METRIC_IDS = ["member", "dos", "blankJunk", "pageType", "codeable", "signature", "orientation"]
OVERALL_METRICS = METRIC_IDS  # every metric is in the overall (none has inOverall: false)
OVERALL_STREAMS = len(OVERALL_METRICS)

BLANK_JUNK_SCORED = {"blankJunk", "orientation"}
INVOICE_SCORED = {"pageType", "dos", "orientation"}

EMPTY_SECTIONS = {k: False for k in ("member", "dos", "hw", "quality", "rotation", "junk", "codeable", "encounter",
                                     "sequencing", "verification")}
ALL_SECTIONS = {k: True for k in EMPTY_SECTIONS}

_INVOICE = rx(r"^\s*invoice\b", re.I)


def _yes_no(value: Any) -> str | None:
    folded = trim(value).lower()
    if folded in ("yes", "y", "true"):
        return "yes"
    if folded in ("no", "n", "false"):
        return "no"
    return None


def _starts_yes(value: Any) -> bool:
    return trim(value).lower().startswith("yes")


def _gt_blank_junk(gt: dict | None) -> bool:
    return (blank_junk_truth(gt) or "").lower().startswith("yes") if gt else False


NO_VALUE = {"", "na", "n/a", "not available", "not applicable", "not found", "none"}


def no_value(value: Any) -> bool:
    return trim(value).lower() in NO_VALUE


# --- page classes -------------------------------------------------------------------------------

def not_scored_for_people(page: dict) -> bool:
    """2026-11-29 (user): Member, Provider Signature and DOS are not scored only on a page the ground
    truth and the pipeline BOTH call Blank / Junk (2026-12-23: an Invoice type there is a carried label)."""
    gt = page.get("groundTruth")
    pipeline_bj = page.get("isDuplicate") is not True and _starts_yes(page.get("blankOrJunk"))
    return pipeline_bj and _gt_blank_junk(gt)


def _gt_duplicate(value: Any) -> str | None:
    folded = trim(value).lower()
    if folded == "1" or folded.startswith("yes") or folded == "y" or folded == "true":
        return "yes"
    if folded.startswith("partial"):
        return "partial"
    if folded == "0" or folded.startswith("no") or folded == "n" or folded == "false":
        return "no"
    return None


def _algo_duplicate(page: dict) -> str:
    if page.get("isDuplicate") is True:
        return "yes"
    if page.get("isDuplicateContent") is True:
        return "partial"
    return "no"


def _gt_invoice(page: dict) -> bool:
    """2026-12-21 (user): Is Invoice = Yes, or a ground-truth page type that is Invoice."""
    gt = page.get("groundTruth")
    return bool(gt) and (invoice_flag(gt.get("isInvoice")) or bool(_INVOICE.search(text(gt_page_type_label(gt)))))


def _algo_invoice(page: dict) -> bool:
    """2026-12-21 (user): the Final page type only, no Extracted fallback."""
    return bool(_INVOICE.search(text(page.get("finalPageType"))))


def is_invoice_page(page: dict) -> bool:
    """2026-12-02 (user): an Invoice page (either side) is scored as any other page."""
    return _gt_invoice(page) or _algo_invoice(page)


def both_duplicate(page: dict) -> bool:
    """2026-12-17 (user): a page both sides call a Duplicate (Yes) counts for the Duplicate metric only."""
    gt = page.get("groundTruth") or {}
    return _gt_duplicate(gt.get("isDuplicate")) == "yes" and page.get("isDuplicate") is True and not is_invoice_page(page)


def page_type_out(page: dict) -> bool:
    """Page Type (2026-11-16, user): Blank / Junk or Duplicate = Yes on both sides is a Match whatever the
    types; on one side only the types are compared (2026-12-02)."""
    gt = page.get("groundTruth")
    gt_bj = _gt_blank_junk(gt)
    pipe_bj = _starts_yes(page.get("blankOrJunk"))
    return (gt_bj and pipe_bj and page.get("isDuplicate") is not True) or (
        (gt_bj or _gt_duplicate((gt or {}).get("isDuplicate")) == "yes")
        and (pipe_bj or page.get("isDuplicate") is True)
        and not is_invoice_page(page))


def _page_both_blank_junk(page: dict) -> bool:
    gt = page.get("groundTruth")
    return _gt_blank_junk(gt) and page.get("isDuplicate") is not True and _starts_yes(page.get("blankOrJunk"))


def algo_invoice_page(page: dict) -> bool:
    """The algorithm tagged the page Invoice, not Blank / Junk or a duplicate (2026-12-24)."""
    return _algo_invoice(page) and page.get("isDuplicate") is not True and not _starts_yes(page.get("blankOrJunk"))


# --- additional metrics ---------------------------------------------------------------------------

_BLANK_TRUTH = rx(r"^\s*(yes|y|true|blank)", re.I)


def _add_extra(extra: dict, page: dict) -> None:
    gt = page.get("groundTruth") or {}
    truth = _yes_no(gt.get("isVisible"))
    if truth:
        high = page.get("isReadable") if page.get("isReadable") is not None else page.get("isVisible")
        blank_raw = gt.get("blankPage")
        blank_truth = bool(_BLANK_TRUTH.search("" if blank_raw is None else str(blank_raw)))
        if page.get("readabilityRule") == "R0" or blank_truth or high is None:
            extra["visibility"]["na"] += 1
        else:
            extra["visibility"]["scored"] += 1
            if high == (truth == "yes"):
                extra["visibility"]["match"] += 1
    # 2026-12-21 (user): a page both sides call Blank / Junk is not used for Invoice or Duplicate.
    bj_both = _page_both_blank_junk(page)
    if not bj_both:
        g, a = _gt_invoice(page), _algo_invoice(page)
        key = "both" if g and a else "gtOnly" if g else "algoOnly" if a else "neither"
        extra["invoice"][key] += 1
    dup_truth = None if bj_both else _gt_duplicate(gt.get("isDuplicate"))
    # 2026-12-21 (user): a ground-truth Partial matches whatever the pipeline says.
    if dup_truth:
        algo = "yes" if _algo_duplicate(page) == "yes" else "no"
        key = f"{algo if dup_truth == 'partial' else dup_truth}|{algo}"
        extra["duplicate"][key] = extra["duplicate"].get(key, 0) + 1


# --- service window -------------------------------------------------------------------------------

SERVICE_FAMILIES = ["Progress Note", "Operative Note", "Procedure Note", "Discharge Summary", "Clinical Summary", "Lab Report"]
_SERVICE_FAMILY_KEYS = {f.lower(): f for f in SERVICE_FAMILIES}
LAB_FAMILY = "Lab Report"
_ISO_DATE = rx(r"^(\d{4})-(\d{1,2})-(\d{1,2})")
_US_DATE = rx(r"^(\d{1,2})\/(\d{1,2})\/(\d{2,4})")


def _iso_date(value: Any) -> str:
    t = text(value)
    m = _ISO_DATE.match(t)
    if m:
        return f"{m[1]}-{m[2].zfill(2)}-{m[3].zfill(2)}"
    m = _US_DATE.match(t)
    if m:
        return f"{'20' + m[3] if len(m[3]) == 2 else m[3]}-{m[1].zfill(2)}-{m[2].zfill(2)}"
    return ""


def _service_calls(pages: list[dict], start: str, end: str) -> dict[int, dict]:
    """2026-12-17 / 12-18 (user): on the algorithm's note / lab pages, each side's call: in / out of the
    manifest's service window, or no date. A page of an encounter takes the encounter's date (the first
    date on its note pages); a lab page in no encounter its own date, else its lab document's first."""
    sides = []
    for page in pages:
        gt = page.get("groundTruth")
        fam_raw = split_page_type(text(page.get("finalPageType")) or text(page.get("pageType")))["family"]
        family = _SERVICE_FAMILY_KEYS.get(trim(fam_raw).lower() if fam_raw is not None else "", "")
        gt_on = bool(family) and has_ground_truth(gt)
        algo_date = "" if _final_not_found(page) else _iso_date(_pipeline_date(page.get("finalDosFrom")) or _pipeline_date(page.get("dosFrom")))
        sides.append({"page": page, "family": family, "gtOn": gt_on,
                      "gtDate": _iso_date((gt or {}).get("dosFrom")) if gt_on else "",
                      "algoDate": algo_date if family else ""})
    docs: dict[Any, dict] = {}
    for side in sorted(sides, key=lambda s: s["page"]["pageNumber"]):
        doc = side["page"].get("documentSeq")
        if doc is None or not side["family"]:
            continue
        d = docs.get(doc) or {"note": False, "gtNote": "", "algoNote": "", "gtLab": "", "algoLab": ""}
        if side["family"] == LAB_FAMILY:
            d["gtLab"] = d["gtLab"] or side["gtDate"]
            d["algoLab"] = d["algoLab"] or side["algoDate"]
        else:
            d["note"] = True
            d["gtNote"] = d["gtNote"] or side["gtDate"]
            d["algoNote"] = d["algoNote"] or side["algoDate"]
        docs[doc] = d

    def call(date: str) -> str:
        return "none" if not date else "in" if start <= date <= end else "out"

    out: dict[int, dict] = {}
    for side in sides:
        if not side["family"]:
            continue
        seq = side["page"].get("documentSeq")
        d = docs.get(seq) if seq is not None else None
        in_encounter = bool(d and d["note"])
        if in_encounter:
            gt_date = d["gtNote"] or side["gtDate"]
            algo_date = d["algoNote"] or side["algoDate"]
        else:
            gt_date = side["gtDate"] or (d["gtLab"] if d else "") or ""
            algo_date = side["algoDate"] or (d["algoLab"] if d else "") or ""
        out[side["page"]["pageNumber"]] = {
            "gt": call(gt_date) if side["gtOn"] else None, "algo": call(algo_date), "family": side["family"],
            "gtDated": bool(side["gtDate"]), "algoDated": bool(side["algoDate"]),
        }
    return out


# --- page values (the download's "with values") ---------------------------------------------------

MEMBER_SIDE_TEXT = {"yes": "Yes", "no": "No (another person)", "not_found": "Not Found", "skipped": "Skipped"}


def _cap(word: str) -> str:
    return word[:1].upper() + word[1:]


def _page_values(raw: dict, manifest: dict | None) -> dict[str, str]:
    gt = raw.get("groundTruth")
    gtd = gt or {}
    member = (manifest or {}).get("member")
    dob = (manifest or {}).get("dob")
    conflict = member_name_conflict(raw, manifest)
    name_is_member = (not member or name_matches_manifest(raw.get("memberName"), member)) and not conflict
    dob_is_member = not dob or dob_matches_manifest(raw.get("memberDob"), dob)

    def gt_member(value: Any) -> str:
        side = member_truth(value)
        return MEMBER_SIDE_TEXT[side] if side else text(value)

    final_type = split_page_type(text(raw.get("finalPageType")) or text(raw.get("pageType")))
    own_type = split_page_type(raw.get("pageType"))
    gt_dup = _gt_duplicate(gtd.get("isDuplicate"))
    algo_dup = _algo_duplicate(raw)
    turns = _orientation_turns(raw)
    sig = _yes_no(raw.get("providerSignature"))
    final_none = _final_not_found(raw)
    return {
        "GT_Member Name": gt_member(gtd.get("memberName")),
        # 2026-12-14 (user: "No (Multiple Patients)"): the member and another patient on the page.
        "Algo_Member Name": "No (Multiple Patients)" if conflict
        else MEMBER_SIDE_TEXT[member_pipeline(raw.get("memberName"), name_is_member)],
        "GT_Member DOB": gt_member(gtd.get("memberDob")),
        "Algo_Member DOB": MEMBER_SIDE_TEXT[member_pipeline(raw.get("memberDob"), dob_is_member)],
        "GT_DOS From": text(gtd.get("dosFrom")),
        "Algo_DOS From": "" if final_none else _pipeline_date(raw.get("finalDosFrom")) or _pipeline_date(raw.get("dosFrom")),
        "Algo_Extracted DOS From": _pipeline_date(raw.get("dosFrom")),
        "GT_DOS To": text(gtd.get("dosTo")),
        "Algo_DOS To": "" if final_none else _pipeline_date(raw.get("finalDosTo")) or _pipeline_date(raw.get("dosTo")),
        "Algo_Extracted DOS To": _pipeline_date(raw.get("dosTo")),
        "GT_Blank/Junk": (blank_junk_truth(gt) or "") if gt else "",
        "Algo_Blank/Junk": text(raw.get("blankOrJunk")),
        "GT_Duplicate": _cap(gt_dup) if gt_dup else "",
        "Algo_Duplicate": _cap(algo_dup),
        "GT_Invoice": ("Yes" if _gt_invoice(raw) else "No") if gt else "",
        "Algo_Invoice": "Yes" if _algo_invoice(raw) else "No",
        "GT_Page Type": text(gt_page_type_label(gt) if gt else None),
        "Algo_Page Type": text(final_type["family"]),
        "Algo_Extracted Page Type": text(own_type["family"]),
        "GT_Page Subtype": text(gtd.get("pageSubtype")),
        "Algo_Page Subtype": text(final_type["subtype"]),
        "Algo_Extracted Page Subtype": text(own_type["subtype"]),
        "GT_Codability": text(gtd.get("codeable")),
        "Algo_Codability": text(raw.get("finalCodeable")) or text(raw.get("isCodeable")),
        "Algo_Extracted Codability": text(raw.get("isCodeable")),
        "GT_Provider Signature": gt_signature(gt) or "",
        "Algo_Provider Signature": "Yes" if sig == "yes" else "No" if sig == "no" else "",
        "GT_Provider Credentials": text(gt_credentials(gt)),
        "Algo_Provider Credentials": text(raw.get("providerCredentials")),
        "GT_Orientation": str(turns["expected"]),
        "Algo_Orientation": str(turns["read"]),
        "GT_Readable": _readable_text(readability_truth(raw)),
        "Algo_Readable": _readable_text(readability_algo(raw)),
    }


# --- rates ----------------------------------------------------------------------------------------

def _empty_rates() -> dict:
    return {"tp": 0, "fp": 0, "fn": 0, "tn": 0}


def _add_rates(rates: dict, expected: bool, predicted: bool) -> None:
    key = "tp" if expected and predicted else "fn" if expected else "fp" if predicted else "tn"
    rates[key] += 1


def _quarter_turn(value: Any) -> int | None:
    """0..359 from "270", "270°" or "-90"; None when it is not a number."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        n = float(value)
    else:
        t = trim("" if value is None else value if isinstance(value, str) else str(value))
        n = js_number(t[:-1] if t.endswith("°") else t)
    if not is_finite(n):
        return None
    return ((js_round(n) % 360) + 360) % 360


def sideways(turn: int) -> bool:
    return turn in (90, 270)


def _orientation_turns(page: dict) -> dict:
    """A ground truth of NA / blank is upright, 0°; so is a page with no stored angle. 2026-12-23 (user:
    "Rotation 90 and 270 show as Match"): a sideways page matches either way round."""
    label = (page.get("groundTruth") or {}).get("rotation")
    qt = _quarter_turn(label)
    expected = 0 if no_value(label) else (qt if qt is not None else 0)
    qa = _quarter_turn(page.get("orientationAngle"))
    actual = qa if qa is not None else 0
    return {"expected": expected, "actual": expected if sideways(expected) and sideways(actual) else actual, "read": actual}


_NOT_APPLICABLE = rx(r"not\s*applicable|^n\/?a$")
_READ_NO = rx(r"^(no|n|false|0)\b|not\s*(visible|readable)|non[-\s]?visible|unreadable")
_READ_YES = rx(r"^(yes|y|true|1)\b|visible|readable")


def readability_truth(page: dict) -> str | None:
    """Readability (2026-11-30, user): the ground truth's Is Readable?; NA, a blank page or no label -> None."""
    gt = page.get("groundTruth")
    if not gt:
        return None
    if (blank_junk_truth(gt) or "").lower().startswith("yes (blank"):
        return None
    t = text(gt.get("isVisible")).lower()
    if not t or _NOT_APPLICABLE.search(t):
        return None
    if _READ_NO.search(t):
        return "no"
    if _READ_YES.search(t):
        return "yes"
    return None


def readability_algo(page: dict) -> str | None:
    if trim(page.get("blankOrJunk") or "").lower().startswith("yes (blank"):
        return None
    if page.get("readabilityRule") == "R0":
        return None
    value = page.get("isReadable") if page.get("isReadable") is not None else page.get("isVisible")
    return "yes" if value is True else "no" if value is False else None


def _readable_text(value: str | None) -> str:
    return "Yes" if value == "yes" else "No" if value == "no" else "Not Applicable"


def _add_readability_rates(rates: dict, page: dict) -> None:
    expected, predicted = readability_truth(page), readability_algo(page)
    if expected is None or predicted is None:
        return
    _add_rates(rates, expected == "no", predicted == "no")


def _add_orientation_rates(rates: dict, page: dict) -> None:
    """Class 1 = a rotated page; another angle than the ground truth's = FP + FN."""
    turns = _orientation_turns(page)
    exp, act = turns["expected"], turns["actual"]
    if exp == 0:
        rates["tn" if act == 0 else "fp"] += 1
    elif act == exp:
        rates["tp"] += 1
    elif act == 0:
        rates["fn"] += 1
    else:
        rates["fp"] += 1
        rates["fn"] += 1


def _blank_junk_call(bits: list[dict]) -> dict | None:
    """Blank / junk as Yes / No: blank vs junk does not count; an unjudged page is left out."""
    if not bits or bits[0]["mark"] == "unknown":
        return None
    expected = trim(bits[0]["label"]).lower().startswith("yes")
    right = bits[0]["mark"] == "match"
    return {"expected": expected, "predicted": expected if right else not expected}


NOT_FOUND_VALUES = {"", "na", "n/a", "not found", "not available", "none"}


def _found(value: Any) -> bool:
    return text(value).lower() not in NOT_FOUND_VALUES


def member_truth(value: Any) -> str | None:
    folded = text(value).lower()
    if folded == "not found":
        return "not_found"
    if folded == "skipped":
        return "skipped"
    side = _yes_no(value)
    return side if side in ("yes", "no") else None


def member_pipeline(value: Any, matches: bool, skipped: bool = False) -> str:
    if skipped:
        return "skipped"
    if not _found(value):
        return "not_found"
    return "yes" if matches else "no"


def member_name_conflict(page: dict, manifest: dict | None) -> str | None:
    """2026-12-02 / 12-13 / 12-14 (user): the page names the manifest member and another, named patient."""
    member = (manifest or {}).get("member")
    others = [trim(n) for n in (page.get("memberOtherNames") or [])]
    # 2027-01-02 (user: "llm screweup", the member's own name shown as Yes and again as No): an other name that is
    # the manifest member is not a second patient.
    other = next((n for n in others if n and not (member and name_matches_manifest(n, member))), None)
    if page.get("finalMemberMatch") == "No" and member and name_matches_manifest(page.get("memberName"), member):
        return other
    if not other or not member or not name_matches_manifest(page.get("memberName"), member):
        return None
    return other


def as_manifest_member(page: dict, manifest: dict | None) -> dict:
    member = (manifest or {}).get("member")
    dob = (manifest or {}).get("dob")
    if not member and not dob:
        return page
    name = None if member and (not name_matches_manifest(page.get("memberName"), member)
                               or member_name_conflict(page, manifest)) else page.get("memberName")
    return {**page, "memberName": name,
            "memberDob": None if dob and not dob_matches_manifest(page.get("memberDob"), dob) else page.get("memberDob")}


def _member_call(page: dict, manifest: dict | None) -> dict:
    gt = page.get("groundTruth")
    member = (manifest or {}).get("member")
    dob = (manifest or {}).get("dob")
    name_is_member = (not member or name_matches_manifest(page.get("memberName"), member)) \
        and not member_name_conflict(page, manifest)
    dob_is_member = not dob or dob_matches_manifest(page.get("memberDob"), dob)

    # 2026-11-14 (user): Skipped is Not Found, and Not Found = Not Found matches. 2026-12-25 (user): a
    # blank label is not scored.
    def side(value: Any) -> str | None:
        if not gt:
            return None
        t = member_truth(value)
        return "not_found" if t == "skipped" else t

    truth = [side((gt or {}).get("memberName")), side((gt or {}).get("memberDob"))]
    if gt and not_scored_for_people(page):
        return {"expected": [False, False], "predicted": [False, False], "verdict": None, "excluded": True, "cells": []}
    piped = [member_pipeline(page.get("memberName"), name_is_member), member_pipeline(page.get("memberDob"), dob_is_member)]
    labelled = [(t, piped[i]) for i, t in enumerate(truth) if t is not None]
    cells = [f"{field}|{truth[i]}|{piped[i]}" for i, field in enumerate(("name", "dob")) if truth[i] is not None]
    if truth[0] is not None and truth[1] is not None:
        cells.append(f"both|{int(truth[0] == piped[0]) + int(truth[1] == piped[1])}")
    return {
        "expected": [truth[0] == "yes", truth[1] == "yes"],
        "predicted": [piped[0] == "yes", piped[1] == "yes"],
        "verdict": None if not labelled else "yes" if all(t == p for t, p in labelled) else "no",
        "excluded": False,
        "cells": cells,
    }


def _add(tally: dict, verdict: str | None) -> None:
    if not verdict:
        return
    tally[verdict] += 1
    tally["scored"] += 1


def _grade(bits: list[dict]) -> str:
    if any(b["mark"] == "match" for b in bits):
        return "yes"
    if any(b["mark"] == "partial" for b in bits):
        return "maybe"
    return "no"


def _final_not_found(page: dict) -> bool:
    return text(page.get("finalDosFrom")).lower() == "not found"


def _pipeline_date(value: Any) -> str:
    """2222-02-02 (no date) and 2026-12-01 (user) 2222-02-22 are no date."""
    date = text(value)
    return "" if date.startswith(DEFAULT_DOS) or date.startswith(NON_VISIT_DOS) else date


def _dos_verdict(bits: dict) -> str | None:
    grades = [_grade(b) for b in (bits["dosFrom"], bits["dosTo"]) if b]
    if not grades:
        return None
    return "yes" if all(g == "yes" for g in grades) else "no"


def _final_or_extracted(final: str | None, extracted: str | None, mode: str) -> str | None:
    if mode == "final":
        return final
    if mode == "extracted":
        return extracted
    if final is None and extracted is None:
        return None
    if final == "yes" or extracted == "yes":
        return "yes"
    if final == "maybe" or extracted == "maybe":
        return "maybe"
    return "no"


def _final_or_extracted_match(final: str | None, extracted: str | None, mode: str) -> str | None:
    if mode == "final":
        return None if final is None else "yes" if final == "yes" else "no"
    if mode == "extracted":
        return None if extracted is None else "yes" if extracted == "yes" else "no"
    if final is None and extracted is None:
        return None
    return "yes" if final == "yes" or extracted == "yes" else "no"


_NON_NOT = re.compile("non|not")
_COD = re.compile("cod")


def _codable_side(value: Any) -> str:
    t = text(value).lower()
    if not t:
        return "none"
    if "discharge" in t:
        return "discharge"
    return "non_codable" if _NON_NOT.search(t) else "codable" if _COD.search(t) else "none"


def _credential_tokens(value: Any) -> set[str]:
    """"M.D., Ph.D." -> {"MD", "PHD"}."""
    raw = ("" if value is None else str(value)).upper().replace(".", "")
    return {t for t in re.split(r"[^A-Z0-9]+", raw) if t}


def credentials_verdict(expected: Any, actual: Any) -> str | None:
    """Same credentials = yes; some shared = maybe; none = no. A Yes / No / NA label is not scored."""
    folded = trim(expected).lower()
    if not folded or _yes_no(folded) is not None or no_value(folded):
        return None
    want = _credential_tokens(expected)
    if not want:
        return None
    got = _credential_tokens(actual)
    if not got:
        return "no"
    shared = sum(1 for t in want if t in got)
    if shared == len(want) and shared == len(got):
        return "yes"
    return "maybe" if shared > 0 else "no"


def _signature_call(page: dict) -> dict:
    """2026-12-10 (user): Cred. M only where both sides found the signature and the ground truth gives
    credentials; a match is any one credential shared."""
    gt = page.get("groundTruth")
    verdict = credentials_verdict(gt_credentials(gt), page.get("providerCredentials"))
    expected = gt_signature(gt) == "Yes"
    signed_in_gt = _yes_no((gt or {}).get("providerSignature")) == "yes"
    predicted = _yes_no(page.get("providerSignature")) == "yes"
    cred_case = signed_in_gt and predicted and verdict is not None
    return {"expected": expected, "predicted": predicted, "credCase": cred_case,
            "credMatch": cred_case and verdict in ("yes", "maybe")}


def _add_presence_rates(rates: dict, call: dict | None) -> None:
    if not call:
        return
    if call["expected"] and call["verdict"] == "yes":
        rates["tp"] += 1
    elif call["expected"] and not call["predicted"]:
        rates["fn"] += 1
    elif call["expected"]:
        rates["fp"] += 1
        rates["fn"] += 1
    elif call["predicted"]:
        rates["fp"] += 1
    else:
        rates["tn"] += 1


# --- one page -------------------------------------------------------------------------------------

def _page_scores(page: dict, sections: dict, manifest: dict | None, mode: str, read: dict | None = None) -> dict:
    read = page if read is None else read
    final_only = mode == "final"
    extracted_only = mode == "extracted"
    gt = page.get("groundTruth")
    parts = split_page_type(page.get("pageType"))
    is_codeable = page.get("isCodeable")
    inp = {
        "gt": gt,
        "memberName": page.get("memberName"), "memberDob": page.get("memberDob"), "memberId": page.get("memberId"),
        "memberKnown": bool(sections.get("member")),
        "orientationAngle": page.get("orientationAngle"), "rotationKnown": bool(sections.get("rotation")),
        "dosFrom": _pipeline_date(page.get("dosFrom")) or None, "dosTo": _pipeline_date(page.get("dosTo")) or None,
        "dosKnown": bool(sections.get("dos")),
        "blankOrJunk": page.get("blankOrJunk"), "isDuplicate": page.get("isDuplicate"),
        # 2027-01-01 (user): known from the page's own value too, when the stage tables hold no rows (as accuracy.ts).
        "junkKnown": bool(sections.get("junk")) or trim(str(page.get("blankOrJunk") or "")) != "",
        "pageType": parts["family"], "pageSubtype": parts["subtype"],
        "pageTypeKnown": bool(sections.get("junk") or sections.get("codeable")) or trim(str(page.get("pageType") or "")) != "",
        "pageTypeSemantic": page.get("pageTypeSemantic"), "pageSpecialty": page.get("specialty"),
        "isCodeable": is_codeable,
        "codeableKnown": bool(sections.get("codeable")) or (is_codeable is not None and trim(str(is_codeable)) != ""),
        "actualSequence": page.get("actualSequence"), "sequenceKnown": bool(sections.get("sequencing")),
    }
    bits = ground_truth_bits(inp)
    # Final (imaging_final) where the run has one; a field it left empty is the Extracted value.
    final_type = text(page.get("finalPageType")) or text(page.get("pageType"))
    final_parts = split_page_type(final_type)
    # 2026-12-04 (user): a Final DOS of Not Found is no date, not the Extracted one.
    final_none = _final_not_found(page)
    final_from = "" if final_none else _pipeline_date(page.get("finalDosFrom")) or _pipeline_date(page.get("dosFrom"))
    final_to = "" if final_none else (
        _pipeline_date(page.get("finalDosTo"))
        or (_pipeline_date(page.get("finalDosFrom")) if _pipeline_date(page.get("finalDosFrom")) else _pipeline_date(page.get("dosTo"))))
    final_specialty = page.get("finalSpecialty") if page.get("finalSpecialty") is not None else page.get("specialty")
    final_bits = ground_truth_bits({
        **inp,
        "pageType": final_parts["family"], "pageSubtype": final_parts["subtype"],
        "pageTypeSemantic": page.get("pageTypeSemantic") if final_type == text(page.get("pageType")) else None,
        "pageSpecialty": final_specialty,
        "isCodeable": text(page.get("finalCodeable")) or is_codeable,
        "dosFrom": final_from or None, "dosTo": final_to or None,
    })

    member_calls = _member_call(read, manifest)
    blank_junk_calls = _blank_junk_call(bits["blankJunk"])
    blank_or_junk = _gt_blank_junk(gt)
    # A duplicate carries its original's values and is scored on them (2026-10-26, user).
    pipeline_bj = page.get("isDuplicate") is not True and _starts_yes(page.get("blankOrJunk"))

    # DOS: a labelled date matches when the Final (or the Extracted) DOS equals it; no labelled date
    # matches no pipeline date. 2222-02-02 is no date; a non-visit 2222-02-22 matches a labelled one.
    pipeline_dated = bool(final_from or final_to) and not final_from.startswith(NON_VISIT_DOS)
    extracted_dated = bool(_pipeline_date(page.get("dosFrom")) or _pipeline_date(page.get("dosTo")))
    gtd = gt or {}
    gt_dated = not blank_or_junk and (not no_value(gtd.get("dosFrom")) or not no_value(gtd.get("dosTo")))
    non_visit_final = final_from.startswith(NON_VISIT_DOS)
    if extracted_only:
        dos_call = ({"expected": True, "predicted": extracted_dated, "verdict": "yes" if _dos_verdict(bits) == "yes" else "no"}
                    if gt_dated else
                    {"expected": False, "predicted": extracted_dated, "verdict": "no" if extracted_dated else "yes"})
    elif final_only:
        if gt_dated:
            dos_call = {
                "expected": True,
                "predicted": pipeline_dated or (non_visit_final and extracted_dated),
                "verdict": "yes" if _dos_verdict(final_bits) == "yes" or (non_visit_final and _dos_verdict(bits) == "yes") else "no",
            }
        else:
            dos_call = {"expected": False, "predicted": pipeline_dated, "verdict": "no" if pipeline_dated else "yes"}
    elif gt_dated:
        dos_call = {"expected": True, "predicted": pipeline_dated or extracted_dated,
                    "verdict": "yes" if _dos_verdict(final_bits) == "yes" or _dos_verdict(bits) == "yes" else "no"}
    else:
        both = extracted_dated and pipeline_dated
        dos_call = {"expected": False, "predicted": both, "verdict": "no" if both else "yes"}
    # 2026-12-14 (user): DOS is not scored when either side calls the page Blank / Junk.
    dos_skipped = bool(gt) and (blank_or_junk or pipeline_bj)
    # 2026-12-01 (user): a ground truth of 2222-02-22 matches whatever the page shows.
    gt_non_visit = any(text(v).startswith(NON_VISIT_DOS) for v in (gtd.get("dosFrom"), gtd.get("dosTo")))
    dos = None if dos_skipped else "yes" if gt_non_visit else dos_call["verdict"]
    # 2026-12-21 (user): a page both sides call Blank / Junk is not scored for Duplicate.
    dup_truth = None if blank_or_junk and pipeline_bj else _gt_duplicate(gtd.get("isDuplicate"))
    dup_algo = _algo_duplicate(page)

    # DOS Stats (2026-11-14, user): each labelled field Match / No Match / Not Found; Not Found = Not
    # Found matches; an unlabelled field with a pipeline date is left out when the other is labelled.
    dos_cells: list[str] = []
    if not dos_skipped and gt:
        fields = (("from", bits["dosFrom"], final_bits["dosFrom"], final_from, _pipeline_date(page.get("dosFrom"))),
                  ("to", bits["dosTo"], final_bits["dosTo"], final_to, _pipeline_date(page.get("dosTo"))))
        counted = matches = 0
        for field, own, fin, final_date, own_date in fields:
            found = bool(final_date) if final_only else bool(own_date) if extracted_only else bool(final_date or own_date)
            if own or fin:
                hit = True if (not extracted_only and fin and _grade(fin) == "yes") else (not final_only and bool(own) and _grade(own) == "yes")
                cell: str | None = "match" if hit else "no_match"
            elif not found:
                cell = "match"
            else:
                cell = None if gt_dated else "no_match"
            if cell is None:
                continue
            counted += 1
            if cell == "match":
                matches += 1
            dos_cells.append(f"{field}|{cell}")
        if counted == 2:
            dos_cells.append(f"both|{matches}")
        gt_has, pipe_has = dos_call["expected"], dos_call["predicted"]
        page_cell = ("match" if dos_call["verdict"] == "yes" else "wrong") if gt_has and pipe_has \
            else "gt_only" if gt_has else "pipe_only" if pipe_has else "none"
        dos_cells.append(f"page|{page_cell}")

    # 2026-12-30 (user: "Something is off with DOS accuracy in the confidence report"): DOS From / To / Year by the
    # DOS metric's own rule -- an unlabelled side is not graded, the Final / Extracted view is honoured -- so neither
    # side nor the year scores below DOS itself (as accuracy.ts).
    dos_sides: dict | None = None
    if not dos_skipped and dos is not None:
        if gt_non_visit or not gt_dated:
            dos_sides = {"from": dos, "to": dos, "year": dos}
        else:
            def dos_side(own: list[dict], fin: list[dict]) -> str:
                if not own and not fin:
                    return "yes"
                final_yes = bool(fin) and _grade(fin) == "yes"
                own_yes = bool(own) and _grade(own) == "yes"
                return "yes" if (own_yes if extracted_only else final_yes if final_only else final_yes or own_yes) else "no"

            def year_in(value: Any) -> str:
                m = re.search(r"\b((?:19|20)\d{2})\b", text(value))
                return m.group(1) if m else ""

            gt_year = next((y for y in (year_in(b.get("label")) for b in [*bits["dosFrom"], *bits["dosTo"]]) if y), "")
            own_dates = [_pipeline_date(page.get("dosFrom")), _pipeline_date(page.get("dosTo"))]
            algo_dates = own_dates if extracted_only else [final_from, final_to] if final_only else [final_from, final_to, *own_dates]
            year = dos if not gt_year else "yes" if any(year_in(d) == gt_year for d in algo_dates) else "no"
            dos_sides = {"from": dos_side(bits["dosFrom"], final_bits["dosFrom"]),
                         "to": dos_side(bits["dosTo"], final_bits["dosTo"]), "year": year}

    def single(field: list[dict]) -> str | None:
        return _grade(field) if field else None

    page_type_labelled = bool(bits["pageType"]) or bool(final_bits["pageType"])
    type_out = page_type_out(page)

    # Codability (2026-11-30, user): pipeline Codable or Discharge vs ground truth Codable = Match;
    # Non-Codable vs Non-Codable = Match; else No Match. A Blank / Junk side with no value of its own is
    # Non-Codable (2026-11-14 / 12-02).
    gt_codeable = "Non-Codable" if gt and blank_or_junk and no_value(gt.get("codeable")) else gtd.get("codeable")
    gt_codable = _codable_side(gt_codeable)

    def pipe_side(value: Any) -> str:
        own = _codable_side(value)
        return "non_codable" if pipeline_bj and (own == "none" or blank_or_junk) else own

    final_side = pipe_side(text(page.get("finalCodeable")) or is_codeable)
    own_side = pipe_side(is_codeable)

    def codable_verdict(side: str) -> str | None:
        if side == "none" and not (inp["codeableKnown"] or pipeline_bj):
            return None
        right = (gt_codable == "codable" and side in ("codable", "discharge")) or (gt_codable == "non_codable" and side == "non_codable")
        return "yes" if right else "no"

    codeable = None if gt_codable == "none" else _final_or_extracted_match(codable_verdict(final_side), codable_verdict(own_side), mode)
    pipe_codable = own_side if codable_verdict(final_side) != "yes" and codable_verdict(own_side) == "yes" else final_side
    codable_cell = f"cod|{gt_codable}|{pipe_codable}" if gt_codable != "none" and pipe_codable != "none" else None

    # 2026-11-14 / 11-29 (user): Provider Signature as Member: not scored where both call it Blank / Junk.
    signature_called = None if not_scored_for_people(page) else _signature_call(page)

    if type_out:
        page_type = "yes"
    elif not page_type_labelled:
        page_type = None
    else:
        page_type = _final_or_extracted(single(final_bits["pageType"]), single(bits["pageType"]), mode)

    turns = _orientation_turns(page)

    extracted_only_keys: list[str] = []
    if gt and not final_only:
        def better(own: str | None, fin: str | None) -> bool:
            return (own == "yes" and fin != "yes") or (own == "maybe" and fin not in ("yes", "maybe"))
        if page_type_labelled and not type_out and better(single(bits["pageType"]), single(final_bits["pageType"])):
            extracted_only_keys.append("page_type")
        if gt_codable != "none" and codable_verdict(own_side) == "yes" and codable_verdict(final_side) != "yes":
            extracted_only_keys.append("codability")
        if not dos_skipped and _dos_verdict(bits) == "yes" and _dos_verdict(final_bits) != "yes":
            extracted_only_keys.append("dos")

    if dup_truth:
        algo_yes = dup_algo == "yes"
        dup_cell = f"dup|{('yes' if algo_yes else 'no') if dup_truth == 'partial' else dup_truth}|{'yes' if algo_yes else 'no'}"
        dup_call = {"expected": algo_yes if dup_truth == "partial" else dup_truth == "yes", "predicted": algo_yes}
    else:
        dup_cell = dup_call = None

    return {
        "scores": {
            "member": member_calls["verdict"],
            "dos": dos,
            "blankJunk": None if not blank_junk_calls else
            ("yes" if blank_junk_calls["expected"] == blank_junk_calls["predicted"] else "no"),
            "pageType": page_type,
            "codeable": codeable,
            "signature": None if not signature_called else
            ("yes" if signature_called["expected"] == signature_called["predicted"] else "no"),
            "orientation": "yes" if turns["expected"] == turns["actual"] else "no",
        },
        "invoiceCall": {"expected": _gt_invoice(page), "predicted": _algo_invoice(page)}
        if gt and not _page_both_blank_junk(page) else None,
        "dupCell": dup_cell,
        "dupCall": dup_call,
        "blankJunk": blank_junk_calls,
        "member": member_calls,
        "dos": None if dos_skipped else dos_call,
        "dosCells": dos_cells,
        "dosSides": dos_sides,
        "codableCell": codable_cell,
        "signature": signature_called,
        "extractedOnly": extracted_only_keys,
    }


def _extracted_matches_for(mode: str) -> Callable[[dict], frozenset]:
    """2026-12-03 (user): where only the Extracted value matches the ground truth, the metric's
    confidence is the Extracted value's. Final only: always the Final value's."""
    cache: dict[int, tuple[dict, frozenset]] = {}

    def extracted_matches(page: dict) -> frozenset:
        if not page.get("groundTruth") or mode == "final":
            return frozenset()
        hit = cache.get(id(page))
        if hit is not None and hit[0] is page:
            return hit[1]
        keys = frozenset(_page_scores(page, ALL_SECTIONS, None, mode)["extractedOnly"])
        cache[id(page)] = (page, keys)  # the page is held, so its id is not reused
        return keys
    return extracted_matches


def _overall_verdict(scores: dict) -> tuple[str, int] | None:
    """All seven streams match = yes, none = no, else maybe; a stream with no ground truth is not a miss."""
    if not any(scores[m] is not None for m in OVERALL_METRICS):
        return None
    misses = sum(1 for m in OVERALL_METRICS if scores[m] == "no")
    matches = OVERALL_STREAMS - misses
    return ("yes" if misses == 0 else "no" if matches == 0 else "maybe"), matches


def _empty_tally() -> dict:
    return {"yes": 0, "no": 0, "maybe": 0, "scored": 0, "na": 0}


def _bump(cells: dict, key: str) -> None:
    cells[key] = cells.get(key, 0) + 1


def score_chart(
    document: dict,
    *,
    chart_id: str | None = None,
    chart_name: str | None = None,
    confidence_pages: list[dict] | None = None,
    mode: str = "final",
) -> dict:
    """The chart's accuracy (accuracy.ts scoreChart). ``confidence_pages``: the chart's pages with no
    ground truth -- its confidence counts every page (2026-12-10, user)."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, not {mode!r}")
    final_only = mode == "final"
    matches_fn = _extracted_matches_for(mode)

    def features(page: dict) -> dict:
        return feature_confidences(page, final_only=final_only, extracted_matches=matches_fn)

    raw_pages = document.get("pages") or []
    sequencing = chart_sequencing(raw_pages)
    # 2026-12-09 (user): scored on the page's imaging_final values (finalView).
    pages_in = [final_view(p) for p in raw_pages]
    manifest = document.get("manifest")
    sections = document.get("sectionsProcessed") or EMPTY_SECTIONS
    metrics = {m: _empty_tally() for m in METRIC_IDS}
    blank_junk_rates, orientation_rates, readability_rates = _empty_rates(), _empty_rates(), _empty_rates()
    member_rates, invoice_rates, duplicate_rates, dos_rates = _empty_rates(), _empty_rates(), _empty_rates(), _empty_rates()
    member_matrix = {"cells": {}, "excluded": 0}
    dos_matrix = {"cells": {}, "excluded": 0}
    codable_matrix = {"cells": {}, "excluded": 0}
    dup_matrix = {"cells": {}, "excluded": 0}
    signature_rates = {**_empty_rates(), "credCases": 0, "credMatch": 0}
    overall = {**_empty_tally(), "matched": [], "fullOnly": True}
    extra = {"visibility": {"match": 0, "scored": 0, "na": 0},
             "invoice": {"both": 0, "gtOnly": 0, "algoOnly": 0, "neither": 0}, "duplicate": {}}
    pages: list[dict] = []
    seq_marks = page_sequence_marks(pages_in)

    def calls(raw: dict, dup_call: dict | None) -> dict:
        mark = seq_marks.get(raw["pageNumber"])
        return {
            "invoiceCall": None if _page_both_blank_junk(raw) else
            {"expected": _gt_invoice(raw), "predicted": _algo_invoice(raw), "confidence": features(raw).get("page_type")},
            "duplicateCall": {**dup_call, "confidence": raw.get("duplicateConfidence")} if dup_call else None,
            "sequenceCall": {**mark, "confidence": None if mark["algoJunk"] else raw.get("sequenceConfidence")} if mark else None,
        }

    window = None
    if manifest and manifest.get("serviceFrom") and manifest.get("serviceTo"):
        window = _service_calls(pages_in, manifest["serviceFrom"], manifest["serviceTo"])

    def page_head(raw: dict) -> dict:
        return {
            "pageNumber": raw["pageNumber"],
            "fileName": raw.get("fileName"),
            "values": _page_values(raw, manifest),
            "confidence": page_confidence(raw, final_only=final_only, extracted_matches=matches_fn),
            "features": features(raw),
            "tier": raw.get("classificationTier"),
            "critical": is_critical_page_type(raw.get("finalPageType")),
            "junk": is_junk_page(raw),
        }

    for raw in pages_in:
        if not has_ground_truth(raw.get("groundTruth")):
            continue
        page = as_manifest_member(raw, manifest)
        scored = _page_scores(page, sections, manifest, mode, raw)
        if both_duplicate(raw):
            # Duplicate on both sides: counted for the Duplicate metric only.
            if scored["dupCall"]:
                _add_rates(duplicate_rates, scored["dupCall"]["expected"], scored["dupCall"]["predicted"])
            if scored["dupCell"]:
                _bump(dup_matrix["cells"], scored["dupCell"])
            member_matrix["excluded"] += 1
            dos_matrix["excluded"] += 1
            codable_matrix["excluded"] += 1
            pages.append({**page_head(raw), "scores": {m: None for m in METRIC_IDS}, "overall": None, "matches": None,
                          "blankJunkCall": None, **calls(raw, scored["dupCall"])})
            continue
        # 2026-12-17 (user): a page both sides call Blank / Junk is scored on Blank / Junk and Orientation only.
        bj_call = scored["blankJunk"]
        if bj_call and bj_call["expected"] and bj_call["predicted"]:
            for m in METRIC_IDS:
                if m not in BLANK_JUNK_SCORED:
                    scored["scores"][m] = None
            scored.update(codableCell=None, dosCells=[], signature=None, dos=None, invoiceCall=None,
                          member={**scored["member"], "verdict": None})
        elif algo_invoice_page(raw):
            # 2026-12-24 (user): an algorithm Invoice page is scored on Page Type (Invoice = the ground truth
            # calls it an Invoice), DOS and Orientation only.
            for m in METRIC_IDS:
                if m not in INVOICE_SCORED:
                    scored["scores"][m] = None
            if raw.get("groundTruth"):
                scored["scores"]["pageType"] = "yes" if _gt_invoice(raw) else "no"
            scored.update(codableCell=None, signature=None,
                          member={**scored["member"], "verdict": None, "cells": [], "excluded": True})
        for m in METRIC_IDS:
            _add(metrics[m], scored["scores"][m])
        sig = scored["signature"]
        if sig:
            _add_rates(signature_rates, sig["expected"], sig["predicted"])
            if sig["credCase"]:
                signature_rates["credCases"] += 1
            if sig["credMatch"]:
                signature_rates["credMatch"] += 1
        _add_presence_rates(dos_rates, scored["dos"])
        for cell in scored["dosCells"]:
            _bump(dos_matrix["cells"], cell)
        if scored["codableCell"]:
            _bump(codable_matrix["cells"], scored["codableCell"])
        if scored["invoiceCall"]:
            _add_rates(invoice_rates, scored["invoiceCall"]["expected"], scored["invoiceCall"]["predicted"])
        if scored["dupCall"]:
            _add_rates(duplicate_rates, scored["dupCall"]["expected"], scored["dupCall"]["predicted"])
        if scored["dupCell"]:
            _bump(dup_matrix["cells"], scored["dupCell"])

        page_overall = _overall_verdict(scored["scores"])
        entry = {**page_head(raw), "scores": scored["scores"],
                 "dosSides": None if scored["dos"] is None else scored["dosSides"],
                 "overall": ("yes" if page_overall[0] == "yes" else "no") if page_overall else None,
                 "matches": page_overall[1] if page_overall else None,
                 "blankJunkCall": scored["blankJunk"], **calls(raw, scored["dupCall"])}
        if window is not None and raw["pageNumber"] in window:
            entry["service"] = window[raw["pageNumber"]]
        pages.append(entry)
        if page_overall:
            _add(overall, page_overall[0])
            k = page_overall[1]
            matched = overall["matched"]
            while len(matched) <= k:
                matched.append(None)
            matched[k] = (matched[k] or 0) + 1
        if scored["blankJunk"]:
            _add_rates(blank_junk_rates, scored["blankJunk"]["expected"], scored["blankJunk"]["predicted"])
        _add_orientation_rates(orientation_rates, page)
        _add_readability_rates(readability_rates, page)
        _add_extra(extra, raw)
        member = scored["member"]
        if member["verdict"] is not None:
            _add_rates(member_rates, all(member["expected"]), all(member["predicted"]))
        if member["excluded"]:
            member_matrix["excluded"] += 1
        for cell in member["cells"]:
            _bump(member_matrix["cells"], cell)

    every_page = sorted([*pages_in, *(confidence_pages or [])], key=lambda p: p["pageNumber"])
    return {
        "chartId": chart_id if chart_id is not None else document.get("folder_id"),
        "chartName": chart_name if chart_name is not None else document.get("folder_id"),
        "metrics": metrics,
        "overall": overall,
        "blankJunkRates": blank_junk_rates,
        "orientationRates": orientation_rates,
        "readabilityRates": readability_rates,
        "memberRates": member_rates,
        "memberMatrix": member_matrix,
        "dosMatrix": dos_matrix,
        "codableMatrix": codable_matrix,
        "invoiceRates": invoice_rates,
        "duplicateRates": duplicate_rates,
        "dupMatrix": dup_matrix,
        "signatureRates": signature_rates,
        "dosRates": dos_rates,
        "pages": pages,
        "extra": extra,
        "sequencing": sequencing,
        "confidence": chart_confidence(every_page, final_only=final_only, extracted_matches=matches_fn),
    }


def page_values(document: dict) -> dict[str, dict[str, str]]:
    """File name (lower case) -> the page's ``values`` as score_chart gives them (the download's value columns),
    for a stored score that leaves them out (store/cosmos/scores.py)."""
    manifest = document.get("manifest")
    return {str(p.get("fileName") or "").lower(): _page_values(final_view(p), manifest)
            for p in document.get("pages") or []}


def report_input(document: dict) -> dict:
    """The document as the browser scores it (frontend api.ts withDuplicateValues): a page with no blank / junk
    verdict whose image stage saw no ink (documentType or handwrittenOrPrinted "blank") is "Yes (Blank)"."""
    def page(p: dict) -> dict:
        if trim(str(p.get("blankOrJunk") or "")):
            return p
        kind = lower(trim(str(p.get("documentType") or p.get("handwrittenOrPrinted") or "")))
        return {**p, "blankOrJunk": "Yes (Blank)"} if kind == "blank" else p
    return {**document, "pages": [page(p) for p in document.get("pages") or []]}
