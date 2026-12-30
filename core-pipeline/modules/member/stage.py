"""Stage: member extraction + manifest verification.

Runs the ported V1 engine (``modules/member``) — rule-based extraction over
the whole page, NER escalation only where the rules found nothing, the
wrong-member check, and the what-if Accept/Reject threshold. See
``modules/member/engine.py`` for the algorithm and how it maps to the
reference.

This stage is responsible for the plumbing around that engine:

  * pick the manifest row for the chart (by record_id, so a manifest swept
    before ingest still counts),
  * choose which pages to feed it (blank/junk/duplicate pages are excluded),
  * feed it the best OCR text available per page,
  * persist page rows, the summary, and the two CSVs the review UI reads.

Important: the reject path needs the NER layer. ``wrong_member_on_page`` decides
from the names NER read out of the page's patient-name sentences, so with
``MEMBER_NER_ENABLED=false`` no page can be classified wrong_member and no
document can be Rejected. That is recorded on every row (``ner_enabled``) and in
the summary's decision_reason so a rules-only run is never read as a full one.

Confidence (2026-11-14, docs/specials/CONFIDENCE_LOGIC.md section 12): name, DOB and member
ID each have their own (``member_field_confidences``: the KV row's model score, backup or
flipped); the page column keeps the lowest; the chart value is an agreement rate.
"""
from __future__ import annotations

import logging
import re
import sys
from datetime import date, datetime
from typing import Any, Optional

from common.config import MEMBER_NER_ENABLED, MEMBER_NER_MODEL_ID
from common.db import (
    connect,
    get_blank_junk_flags,
    get_ocr_contents,
    get_ocr_texts,
    get_quality_map,
    list_manifest_members,
    upsert_member_extraction,
    upsert_member_summary,
)
from common.db.paths import imaging_csv, write_csv
from modules import confidence as conf
from apps.worker.stages._support import (
    EXTRACT_SKIP,
    best_page_text,
    mark_completed,
    mark_failed,
    mark_processing,
    mark_skipped,
    stage_run,
)

# Imported by its package name only. A second name (a bare ``member`` via a
# sys.path insert) would load the engine twice with separate module state.
from modules.member import (
    DETECTION_SOURCE_DB,
    detect_name_mode,
    expected_from_manifest,
    ner_status,
    page_result_to_v1_row,
    summary_status,
    verify_record,
)

logger = logging.getLogger(__name__)

STAGE = "member_verify"

MEMBER_EXTRACT_COLS = [
    "chart_name",
    "page_name",
    "page_number",
    "extracted_name",
    "extracted_dob",
    "extracted_member_id",
    "detection_source_name",
    "detection_source_dob",
    "detection_source_member_id",
    "ner_key_source_name",
    "ner_key_source_dob",
    "ner_key_source_member_id",
    "page_status",
    "page_verified",
    "confidence",
    "provided_name",
    "provided_dob",
    "provided_external_member_id",
    "matched",
    "ner_enabled",
]

MEMBER_SUMMARY_COLS = [
    "chart_name",
    "final_status",
    "document_decision",
    "matched_name",
    "name_mode",
    "confidence",
    "pages_checked",
    "pages_matched",
    "wrong_member_pages",
    "reject_threshold",
    "decision_reason",
    "ner_enabled",
]

# V1 reports "N/A" for a field it did not find; the DB stores NULL.
NA = {"", "n/a", "na", "none"}


def _clean(value: Optional[str]) -> Optional[str]:
    text = (value or "").strip()
    return None if text.casefold() in NA else text


def _iso_dob(value: Optional[str]) -> Optional[str]:
    """V1 emits DummyDOB as MM/DD/YYYY; the DB column is DATE."""
    text = _clean(value)
    if not text:
        return None
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


MEMBER_FIELDS = (
    # (field id in the extraction staging, PageResult / DB value, source, key source)
    ("name", "name", "detected_name", "detection_source_name", "ner_key_source_name"),
    ("dob", "dob", "detected_dob", "detection_source_dob", "ner_key_source_dob"),
    ("member_id", "member_id", "detected_member_id", "detection_source_member_id", "ner_key_source_member_id"),
)


def _norm(field_id: str, value: Any) -> str:
    text = str(value or "").strip()
    if field_id == "dob":
        from modules.extraction.util.dates import canonical_date

        return canonical_date(text) if text else ""
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def _reads(field_id: str, want: str, text: Any) -> bool:
    """Does ``text`` (a row's value or sentence) read the member value ``want`` (normalised)?
    A name: every word of it, any order ("Phillips Benjamin" = "BENJAMIN J PHILLIPS"); a DOB:
    the same date, or the date written in the text; an ID: the same letters and digits."""
    if field_id == "dob":
        if _norm("dob", text) == want:
            return True
        from modules.extraction.util.dates import canonical_date

        return any(canonical_date(m) == want
                   for m in re.findall(r"\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}", str(text or "")))
    got = _norm(field_id, text)
    if not got:
        return False
    if field_id == "name":
        return set(want.split()) <= set(got.split())
    return want == got or want in got.split()


def _field_row(field_id: str, value: str, staged_page: Any, key: str = "") -> Optional[dict[str, Any]]:
    """The staged key / value row the shown member value came from (2026-11-20, user: the
    confidence of the value on screen, never another row's). Only rows that read the value
    (their value, else their sentence) count:
      1. the row the member stage took it from (``key``, from its key source);
      2. else a row KV Extract accepted and selected (by its value, then by its sentence);
      3. else any row (the same order).
    The highest confidence within the first group that has one. None when no row reads it (the
    rules' whole-page find, 0.60)."""
    if staged_page is None:
        return None
    want = _norm(field_id, value)
    if not want:
        return None
    from modules.extraction.results import row_confidence

    rows = [row for row in staged_page.rows(field_id) if isinstance(row, dict)]
    by_value = [row for row in rows if _reads(field_id, want, row.get("value"))]
    by_sentence = [row for row in rows if row not in by_value and _reads(field_id, want, row.get("sentence"))]
    groups = (
        [row for row in by_value + by_sentence if key and str(row.get("key") or "").strip() == key],
        [row for row in by_value if _chosen(row)],
        [row for row in by_sentence if _chosen(row)],
        by_value,
        by_sentence,
    )
    for group in groups:
        scored = [(row_confidence(row), row) for row in group]
        scored = [(c, row) for c, row in scored if c is not None]
        if scored:
            return max(scored, key=lambda pair: pair[0])[1]
    return None


def _chosen(row: dict[str, Any]) -> bool:
    """A row KV Extract stands behind and chose: ``accepted`` and ``selected`` both true."""
    return bool(row.get("accepted")) and bool(row.get("selected"))


def _field_raw(field_id: str, value: Any, source: Any, key_source: Any,
               staged_page: Any, page_text: Optional[str] = None) -> tuple[Optional[float], str]:
    """One member identifier's raw confidence and its source (2026-11-19, user; sources for the
    calibration, 2026-11-23: ``kv_row`` / ``whole_page`` / ``dropped`` / ``not_found``):

    * read from a key / value row (its value, or the member found in its sentence, key
      source "sentence: <key>"): THAT row's rule score x model_score (``row_confidence``),
      never another row's (2026-11-20, user; ``_field_row``);
    * found by searching the whole page (the rules, GLiNER): ``confidence.whole_page`` (0.60);
    * Member ID: the mean of every ID row KV Extract accepted and selected;
    * nothing read: None."""
    value = _clean(value)
    if not value:
        # A DOB post-processing dropped (dob_filter.py, 2026-11-19, user): Not Found, 0.30.
        if str(key_source or "").startswith("dropped:"):
            return conf.dropped(), "dropped"
        return None, "not_found"
    from modules.extraction.results import row_confidence

    if field_id == "member_id" and staged_page is not None:
        # 2026-11-19 (user): the Member ID cell lists every ID KV Extract chose (FIN, MRN, ...);
        # its confidence is the mean of those rows (accepted and selected).
        rows = [r for r in staged_page.rows("member_id") if isinstance(r, dict) and str(r.get("value") or "").strip()]
        found = conf.mean(row_confidence(r) for r in rows if _chosen(r))
        if found is not None:
            return found, "kv_row"
    # The row the member stage took the value from: its key ("Patient Name", or
    # "sentence: Patient Name" when the member was found in that row's sentence).
    key = str(key_source or "").split(":", 1)[1].strip() if str(key_source or "").startswith("sentence:") \
        else str(key_source or "").strip()
    row = _field_row(field_id, value, staged_page, key)
    found = row_confidence(row) if row is not None else None
    if found is None:
        # 2026-12-30 (user): a name / DOB found only by the page search scores by where its line sits.
        return (conf.member_search(page_text, value) if field_id in ("name", "dob") and page_text is not None
                else conf.whole_page()), "whole_page"
    return found, "kv_row"


def member_field_raw(page: Any, staged_page: Any = None, page_text: Optional[str] = None
                     ) -> dict[str, tuple[Optional[float], str]]:
    """``{"name", "dob", "member_id"}`` -> (raw confidence, source) (``_field_raw``). ``page`` is a
    PageResult or a member_extraction_results row (``extracted_*`` / ``detection_source_*`` keys)."""
    def get(obj: Any, *names: str) -> Any:
        for name in names:
            found = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
            if found not in (None, ""):
                return found
        return None

    out: dict[str, Optional[float]] = {}
    for field_id, short, detected, source, key_source in MEMBER_FIELDS:
        value = get(page, detected, f"extracted_{short}")
        if isinstance(value, date):
            value = value.isoformat()
        out[field_id] = _field_raw(field_id, value, get(page, source), get(page, key_source), staged_page, page_text)
    # 2026-12-13 (user: "In case of multiple names extracted - Make it lower of them - 10pp.. same with
    # dob"): another person beside the page's name -- KV Extract's own pick (model_name_conflict) or a
    # key / value name the model scores above flags.M2.model_score_above (0.50 since 2026-12-29) -- makes the name's confidence
    # the highest of theirs less 10 points (2026-12-25, user; the lowest less 10 from 2026-12-13); another DOB
    # above it does the same for the DOB. (Was the average of the two names, 2026-12-02.)
    from common.llm_flags import threshold

    for field_id, others in (("name", _other_names(page, staged_page, get(page, "detected_name", "extracted_name"))),
                             ("dob", _other_dobs(staged_page, get(page, "detected_dob", "extracted_dob")))):
        own, source = out.get(field_id) or (None, "not_found")
        if own is not None and others:
            # 2026-12-29 (user): a weaker second name (weak_second_name) lowers it by flags.M2.weak_drop (0.10).
            drop = (_name_drop(page, staged_page, get(page, "detected_name", "extracted_name"))
                    if field_id == "name" else conf.MULTIPLE_DROP)
            out[field_id] = (conf.highest_less([own, *others], drop), source)
    return out


_PATIENT_KEYS: dict[str, frozenset[str]] = {}


def patient_key(field: str, row: dict[str, Any]) -> bool:
    """The row is read under the member's own key (the extractor's ``member_name`` / ``member_dob``
    keys.json: Patient, Name, DOB ...) or under none -- not a Provider or another person's key."""
    import json
    from pathlib import Path

    key = " ".join(str(row.get("key") or "").split()).casefold()
    # 2026-12-13 (user; 65247852_55368110 page 3): a keyless read ("near:DOB", "near:MRN") is a name beside
    # the patient's DOB / ID in the header or footer (member_name/extract.py extract_keyless): a patient's.
    if not key or key.startswith("near:"):
        return True
    if field not in _PATIENT_KEYS:
        path = Path(__file__).resolve().parents[1] / "extraction" / f"member_{field}" / "keys.json"
        try:
            _PATIENT_KEYS[field] = frozenset(" ".join(str(k).split()).casefold()
                                             for k in json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            _PATIENT_KEYS[field] = frozenset()
    return not _PATIENT_KEYS[field] or key in _PATIENT_KEYS[field]


def extracted_cut() -> float:
    """2026-12-25 (user: "for second match >0.98 show in Extracted. Second name >0.8 -> goes to LLM for second name
    confirmation"): a second name above this shows in Extracted; flags.M2.extracted_score_above. The LLM cut, which
    also lowers the confidence, is flags.M2.model_score_above (0.50 since 2026-12-29)."""
    from common.llm_flags import threshold

    return float(threshold("M2", "extracted_score_above", 0.98))


def weak_second_name(row: dict[str, Any]) -> bool:
    """2026-12-29 (user: "If another one comes with a lower score - penalize the confidence a bit more"; "that 75 i want
    to make it 50% simple"): a second name the LLM is asked about (model above flags.M2.model_score_above, 0.50) whose
    model score is at most flags.M2.weak_below (0.75): it lowers the name confidence by flags.M2.weak_drop (0.10)."""
    from common.llm_flags import threshold

    try:
        model = float(row.get("model_score"))
    except (TypeError, ValueError):
        return False
    # 2026-12-29 (user: "even for <50% second name - penalize confidence"): no lower bound.
    return model <= float(threshold("M2", "weak_below", 0.75))


def _strong_rows(staged_page: Any, field: str) -> list[dict[str, Any]]:
    """The key / value rows of ``field`` read under a patient key (``patient_key``) that the model
    scores above flags.M2.model_score_above (0.50 since 2026-12-29; 2026-12-25, user: the cut that sends the page to the LLM). A
    name must also read as a person's name (``is_person_name``), as for the M2 contenders."""
    from common.llm_flags import threshold

    if staged_page is None:
        return []
    # 2026-12-25 (user: "Also lower confidence in such cases"): a second name the LLM is asked about (above 0.50)
    # lowers the confidence too, though Extracted shows it only above 0.98.
    above = float(threshold("M2", "model_score_above", 0.50) if field == "name" else threshold("M4", "model_score_above", 0.75))
    return [r for r in staged_page.rows(field) if isinstance(r, dict) and str(r.get("value") or "").strip()
            and r.get("model_score") is not None
            and float(r["model_score"]) > above
            and patient_key(field, r) and (field != "name" or is_person_name(r["value"]))]


def _other_names(page: Any, staged_page: Any, name: Any) -> list[float]:
    """The confidences of the other people named beside ``name`` (model_name_conflict, strong rows)."""
    from modules.extraction.results import row_confidence
    from modules.member.engine import names_conflict

    name = " ".join(str(name or "").split())
    if not name:
        return []
    rows = [r for r in _penalty_rows(staged_page) if names_conflict(" ".join(str(r["value"]).split()), name)]
    model = model_name_conflict(page, staged_page)
    if model is not None and all(model is not r for r in rows):
        rows.append(model)
    return [c for c in (row_confidence(r) for r in rows) if c is not None]


def _penalty_rows(staged_page: Any) -> list[dict[str, Any]]:
    """The name rows that lower the name confidence: the strong rows (``_strong_rows``) and, 2026-12-29 (user: "even for
    <50% second name - penalize confidence"), every other name KV Extract accepted under a patient key, at any model score."""
    rows = _strong_rows(staged_page, "name")
    if staged_page is None:
        return rows
    weak = [r for r in staged_page.rows("name") if isinstance(r, dict) and r.get("accepted")
            and str(r.get("value") or "").strip() and r.get("model_score") is not None
            and patient_key("name", r) and is_person_name(r["value"]) and all(r is not x for x in rows)]
    return rows + weak


def _name_drop(page: Any, staged_page: Any, name: Any) -> float:
    """How far another person beside ``name`` lowers the name confidence (2026-12-29, user), by the strongest of them:
    model above flags.M2.weak_below (0.75) or KV Extract's own pick of another person -> 0.10; above the LLM cut
    (flags.M2.model_score_above, 0.50) -> flags.M2.weak_drop (0.10); an accepted one under the cut, not sent ("<50 - take
    5% off") -> flags.M2.under_cut_drop (0.05)."""
    from common.llm_flags import threshold
    from modules import confidence as conf
    from modules.member.engine import names_conflict

    name = " ".join(str(name or "").split())
    rows = [r for r in _penalty_rows(staged_page) if name and names_conflict(" ".join(str(r["value"]).split()), name)]
    if model_name_conflict(page, staged_page) is not None or any(not weak_second_name(r) for r in rows):
        return conf.MULTIPLE_DROP
    cut = float(threshold("M2", "model_score_above", 0.50))
    if any(float(r["model_score"]) > cut for r in rows):
        return float(threshold("M2", "weak_drop", 0.10))
    return float(threshold("M2", "under_cut_drop", 0.05))


def _other_dobs(staged_page: Any, dob: Any) -> list[float]:
    """The confidences of the other DOBs (strong rows) beside ``dob``."""
    from modules.extraction.results import row_confidence

    own = dob.isoformat()[:10] if hasattr(dob, "isoformat") else _iso_dob(str(dob or "")) if dob else None
    if not own:
        return []
    rows = [r for r in _strong_rows(staged_page, "dob") if (_iso_dob(str(r["value"])) or own) != own]
    return [c for c in (row_confidence(r) for r in rows) if c is not None]


def model_name_conflict(page: Any, staged_page: Any = None) -> Optional[dict[str, Any]]:
    """2026-12-02 (user; engine.verify_record): the page's member name came from the manifest
    search but KV Extract chose another person, kept in other_names. That row (accepted and
    selected, its value the page's other name, the page's own name not among them), else None."""
    if staged_page is None:
        return None
    others = page.get("other_names") if isinstance(page, dict) else getattr(page, "other_names", None)
    name = page.get("extracted_name") if isinstance(page, dict) else getattr(page, "detected_name", None)
    if isinstance(others, str):
        import json

        try:
            others = json.loads(others)
        except ValueError:
            others = []
    others = [" ".join(str(o).split()) for o in others or [] if str(o).strip()]
    name = " ".join(str(name or "").split())
    if not others or not name or name.casefold() in {o.casefold() for o in others}:
        return None
    return next((row for row in staged_page.rows("name")
                 if isinstance(row, dict) and _chosen(row)
                 and " ".join(str(row.get("value") or "").split()).casefold() == others[0].casefold()), None)


def _print_source() -> str:
    from modules.extraction.util.mentions import PRINT_SOURCE

    return PRINT_SOURCE


def print_name_conflict(staged_page: Any = None) -> bool:
    """2026-12-28 (user: "if printed name is there and another is picked with high confidence - LLM is
    triggered to check for 2 names"): the page has a name read beside a print stamp ('... Printed at',
    Extraction drop 2026-12-28, source ``print_line``, unscored) and another person's name that the
    model accepted above flags.M2.model_score_above (0.50 since 2026-12-29): M2, the page goes to the LLM."""
    from common.llm_flags import threshold
    from modules.extraction.util.mentions import PRINT_SOURCE
    from modules.member.engine import names_conflict

    if staged_page is None:
        return False
    rows = [r for r in staged_page.rows("name") if isinstance(r, dict) and r.get("accepted")
            and " ".join(str(r.get("value") or "").split())]
    printed = [" ".join(str(r["value"]).split()) for r in rows
               if r.get("source") == PRINT_SOURCE and is_person_name(r["value"])]
    if not printed:
        return False
    above = float(threshold("M2", "model_score_above", 0.50))
    picked = [" ".join(str(r["value"]).split()) for r in rows
              if r.get("source") != PRINT_SOURCE and r.get("model_score") is not None
              and float(r["model_score"]) > above and is_person_name(r["value"])]
    return any(names_conflict(p, o) for p in printed for o in picked)


# 2026-12-14 (user; 67991985_56071247 page 16: "Patient Consent Form" read as the patient "Consent Form"): a value
# naming a document, not a person, is never a contender or another name.
NOT_A_PERSON = re.compile(
    r"\b(?:form|forms|consent|authori[sz]ation|agreement|report|record|records|note|notes|summary|history|"
    r"information|info|instructions?|questionnaire|registration|statement|notice|policy|letter|results?|"
    r"order|orders|plan|list|chart|page|document|education|insurance|signature|portal|request|release|"
    r"assessment|screening|referral|scheduling|schedule|privacy|financial|billing|medication|medications|"
    # 2026-12-14 (user; 52745170_48221115 page 9, the LLM's "Another Patient"): another patient without a name
    r"patient|patients|person|individual|member|unknown|unnamed|unidentified|redacted|anonymous|none|n/?a|"
    # 2026-12-15 (user; 52752338_46399222 page 2, "Malignant Neoplasm"): a diagnosis is not a person
    r"malignant|benign|neoplasms?|carcinoma|cancer|tumou?r|lymphoma|leukemia|melanoma|sarcoma|disease|disorder|syndrome|"
    r"not\s+(?:provided|stated|given|listed|found)|name\s+(?:not|unknown)|"
    # 2026-12-14 (user; 70097908_56517826: "post falls"): a place or address read as a name
    r"falls|springs|heights|beach|harbou?r|county|avenue|ave|street|blvd|boulevard|suite|ste|road|highway|hwy|"
    r"plaza|clinic|hospital|urology|pllc|llc|inc|"
    # 2026-12-25 (user; 66593523_56318774 page 8, "Cw Historical"): an archive / source label is not a person
    r"historical|archived?|legacy|scanned|imported|documents)\b",
    re.IGNORECASE)


def is_person_name(value: Any) -> bool:
    """False for a document title read as a name ("Consent Form", "Medication List")."""
    text = " ".join(str(value or "").split())
    return bool(text) and not NOT_A_PERSON.search(text)


_NOT_NAME_WORDS = frozenset(['an', 'and', 'apply', 'are', 'as', 'assessment', 'at', 'be', 'bedtime', 'been', 'bid', 'blood', 'but', 'by', 'capsule', 'capsules', 'clinic', 'complete', 'completed', 'daily', 'days', 'denies', 'diagnosis', 'did', 'do', 'does', 'dose', 'doses', 'drink', 'each', 'eat', 'evening', 'every', 'exam', 'food', 'for', 'from', 'give', 'given', 'had', 'has', 'have', 'he', 'heart', 'her', 'him', 'his', 'history', 'hospital', 'hour', 'hours', 'if', 'in', 'inject', 'instructions', 'into', 'is', 'it', 'its', 'left', 'mcg', 'meal', 'meals', 'medication', 'medications', 'mg', 'ml', 'month', 'months', 'morning', 'mouth', 'needed', 'no', 'normal', 'not', 'note', 'noted', 'notes', 'of', 'office', 'on', 'once', 'or', 'our', 'over', 'pain', 'per', 'plan', 'po', 'pressure', 'prn', 'qd', 'qhs', 'qid', 'refill', 'refills', 'report', 'reports', 'result', 'results', 'return', 'right', 'she', 'sig', 'sleep', 'states', 'tablet', 'tablets', 'take', 'takes', 'taking', 'that', 'the', 'their', 'them', 'these', 'they', 'this', 'those', 'tid', 'times', 'to', 'twice', 'under', 'unit', 'units', 'up', 'use', 'visit', 'was', 'we', 'weeks', 'were', 'with', 'without', 'year', 'years', 'yes', 'you', 'your'])


def is_full_name(value: Any) -> bool:
    """2026-12-14 (user: "For Member - It should be taking only when full names are present"): a person's name
    with at least two words of two or more letters ("Tracy Jones", "Hart Stephen R"); "Tracy" or "J Smith" is not."""
    words = re.findall(r"[A-Za-z]+(?:['-][A-Za-z]+)*", str(value or ""))
    # 2026-12-14 (user; 70088443_56513704: "MOUTH EVERY DAY" from "TAKE 1 TABLET BY MOUTH EVERY DAY"): a run of
    # everyday or clinical words is text, not a name.
    if any(w.casefold() in _NOT_NAME_WORDS for w in words):
        return False
    from modules.member.engine import NAME_SUFFIXES

    return sum(len(w) > 1 and w.casefold() not in NAME_SUFFIXES for w in words) >= 2 and is_person_name(value)


def with_contenders(others: Any, name: Any, dob: Any, member_name: Any, member_dob: Any, staged_page: Any
                    ) -> Optional[list[str]]:
    """2026-12-13 (user: "Extracted should show the 2 entries no? why only llm?"): the page's other names plus
    every contender that is not the member (``contenders``: key / value rows above 0.98, ``extracted_cut``, keyless ones
    too; 2026-12-25),
    so Extracted shows a sure second patient (one above 0.75 only goes to the LLM). Names of one person are kept once."""
    from modules.member.engine import names_conflict, sounds_same

    # 2026-12-14 (user; "Barbara Sr contained so should be 1 name"): an other name that is the member's is not another.
    out = [str(n) for n in (others or []) if str(n or "").strip() and is_person_name(n)
           and not (member_name and not names_conflict(str(n), str(member_name)))]
    if staged_page is not None and member_name:
        people, _dates = contenders(name, dob, member_name, member_dob, list(staged_page.rows("name")),
                                    list(staged_page.rows("dob")), above=extracted_cut())
        for person in people:
            if (is_person_name(person) and names_conflict(person, str(member_name))
                    and not any(sounds_same(person, o) for o in out)):
                out.append(person)
    return out or ([] if others is not None else None)


def with_dob_contenders(dob: Any, name: Any, member_name: Any, member_dob: Any, staged_page: Any) -> list[str]:
    """2026-12-30 (user: "Same as member name same logic"): the page's other DOBs, as with_contenders gives other
    names -- every patient-keyed DOB the model scores above the Extracted cut (flags.M2.extracted_score_above, 0.98)
    that is not the page's own DOB, as YYYY-MM-DD. One between 0.75 and the cut only goes to the LLM (M4)."""
    if staged_page is None:
        return []
    own = dob.isoformat()[:10] if hasattr(dob, "isoformat") else _iso_dob(str(dob or "")) if dob else None
    _people, dates = contenders(name, dob, member_name, member_dob, list(staged_page.rows("name")),
                                list(staged_page.rows("dob")), above=extracted_cut())
    return [d for d in dates if d and d != own]


def contenders(name: Any, dob: Any, member_name: Any, member_dob: Any, name_rows: Any, dob_rows: Any,
               above: Optional[float] = None) -> tuple[list[str], list[str]]:
    """2026-12-13 (user: M2 names and M4 DOBs, through key / value and the manifest search): the page's patient contenders --
    the direct match (the name / DOB the page carries when it is the manifest member's) and every key /
    value row the model scores above ``flags.M2.model_score_above`` (0.50, 2026-12-29). (people, dates): names that
    sound the same or are forms of each other are one person, kept as the spelling closest to the
    member's; dates are compared as YYYY-MM-DD."""
    from common.llm_flags import threshold
    from modules.member.engine import distinct_people, names_conflict

    # ``above``: the cut (Extracted passes extracted_cut(), 0.98); else the LLM's, M2.model_score_above (0.50).
    llm_cut = above is None
    above = float(threshold("M2", "model_score_above", 0.50)) if above is None else above

    def iso(value: Any) -> Optional[str]:
        if not value:
            return None
        return value.isoformat()[:10] if hasattr(value, "isoformat") else _iso_dob(str(value))

    # 2026-12-29: a DOB keeps its own cut, flags.M4.model_score_above (0.75), unless Extracted's is asked for.
    dob_above = float(threshold("M4", "model_score_above", 0.75)) if llm_cut else above

    def strong(rows: Any, field: str) -> list[str]:
        cut = above if field == "name" else dob_above
        out = []
        for row in rows or []:
            if not isinstance(row, dict) or not patient_key(field, row):
                continue
            value = " ".join(str(row.get("value") or "").split())
            score = row.get("model_score")
            if field == "name" and not is_person_name(value):
                continue
            if value and score is not None and float(score) > cut:
                out.append(value)
            # 2026-12-30 (user: a footer "<Name> Printed at ..." of another person, "other member
            # not coming"): a name read beside a print stamp is never scored (the key / value model was not trained on
            # stamps) but is already sure -- the name right before 'Printed at / by' in the header or footer, backed by
            # the person model (extract_print_lines). It counts as a contender, so Extracted shows it and M2 tells the
            # LLM there are two people.
            elif field == "name" and value and score is None and row.get("accepted") and row.get("source") == _print_source():
                out.append(value)
        return out

    member_name = " ".join(str(member_name or "").split())
    name = " ".join(str(name or "").split())
    names = [name] if name and member_name and not names_conflict(name, member_name) else []
    names += [n for n in strong(name_rows, "name") if n.casefold() not in {x.casefold() for x in names}]
    dates: list[str] = []
    own, wanted = iso(dob), iso(member_dob)
    if own and wanted and own == wanted:
        dates.append(own)
    for value in strong(dob_rows, "dob"):
        found = iso(value)
        if found and found not in dates:
            dates.append(found)
    return distinct_people(names, member_name), dates


# 2026-12-30 (user: "Keep M5 on only in case KV extract not there; Regex found but there is like Guarantor name and
# other crap on the page"): the labels of a person who is not the patient. M5 needs one on the page.
OTHER_PERSON_LABEL = re.compile(
    r"\b(guarantor|guarantee|subscriber|insured|policy\s*holder|responsible\s+party|emergency\s+contact|"
    r"next\s+of\s+kin|spouse|parent|guardian|caregiver|relationship\s+to\s+patient|referring|ordering|"
    r"attending|recipient|addressee|attn\b|attention\b)", re.IGNORECASE)


def llm_flags_for(page: Any, staged_page: Any = None, *, member_name: Any = None, member_dob: Any = None,
                  page_text: Optional[str] = None) -> list[dict[str, Any]]:
    """M1-M5 (2026-12-06, user; llm_canon.json flags): the unsure member reads, held in the
    page's cart for llm_final (2026-12-12). M1 a name or DOB was read but its confidence is under 0.70;
    M3 2+ names on the page that agree only through an initial ("J Smith" / "Jane Smith"); M5 the manual
    scan found a name and key / value none; M2 two or more people among the contenders (the direct
    match and the key / value names above 0.75, ``contenders``; or KV Extract's own pick of another person,
    ``model_name_conflict``, 2026-12-25), M4 two or more DOBs among them -- both
    always sent (2026-12-13, user; M2 and M4 folded in). ``member_name`` / ``member_dob``: the manifest's
    (a member_extraction_results row carries them as provided_*). Numbers only, never a name."""
    from common.llm_flags import flag, threshold
    from modules.member.engine import names_conflict

    def get(name: str) -> Any:
        return page.get(name) if isinstance(page, dict) else getattr(page, name, None)

    name = " ".join(str(get("detected_name") or get("extracted_name") or "").split())
    dob = get("detected_dob") or get("extracted_dob")
    member_name = member_name if member_name is not None else get("provided_name")
    member_dob = member_dob if member_dob is not None else get("provided_dob")
    confidence = _page_confidence(page, staged_page, page_text)
    out: list[dict[str, Any]] = []
    # 2026-12-14 (user: "Lot of false alerts for member call"): a name counts for M1 / M5 only when it is a full name.
    if (is_full_name(name) or dob) and confidence is not None and confidence < float(threshold("M1", "confidence_below", 0.50)):
        out.append(flag("M1", confidence))
    names = [name] if name else []
    for row in (staged_page.rows("name") if staged_page is not None else []):
        value = " ".join(str((row or {}).get("value") or "").split())
        if isinstance(row, dict) and row.get("accepted") and value and value.casefold() not in {n.casefold() for n in names}:
            names.append(value)
    initial_only = sum(1 for i, a in enumerate(names) for b in names[i + 1:]
                       if not names_conflict(a, b) and _initial_only(a, b))
    if initial_only:
        out.append(flag("M3", confidence, pairs=initial_only))
    rows = (lambda f: staged_page.rows(f)) if staged_page is not None else (lambda f: [])
    people, dates = contenders(name, dob, member_name, member_dob, rows("name"), rows("dob"))
    # 2026-12-25 (user: "compulsory for those pages to be sent to llm"): every page with a second name goes -- the
    # contenders, or KV Extract's own pick of another person beside the member found by the manifest search (that
    # pick already lowers the name's confidence, member_field_raw).
    if len(people) > 1:
        out.append(flag("M2", confidence, people=len(people)))
    elif model_name_conflict(page, staged_page) is not None or print_name_conflict(staged_page):
        out.append(flag("M2", confidence, people=2))
    if len(dates) > 1:
        out.append(flag("M4", confidence, dobs=len(dates)))
        # 2026-12-13 (user: "Page with M4 shouldn't run M1"): the low confidence is the two DOBs' own
        # (member_field_raw: the lower less 10 points); M4 says it already.
        out = [f for f in out if f["code"] != "M1"]
    # M5 the manual scan found a name and key / value none (2026-12-12, user; overhaul doc stage 4).
    if staged_page is not None:
        kv_names = [r for r in staged_page.rows("name") if isinstance(r, dict) and r.get("accepted") and r.get("value")]
        # 2026-12-30 (user): only when the page also names a role that is not the patient's (guarantor, insured,
        # contact ...): there the text-search hit may be that person. No text given: as before.
        cue = page_text is None or bool(OTHER_PERSON_LABEL.search(page_text or ""))
        if is_full_name(name) and not kv_names and cue and not any(f["code"] == "M2" for f in out):
            out.append(flag("M5", confidence))
    # 2026-12-14 (user: "For member i want very rare scenarios of low confidence or 2 names going"): a flag set
    # "enabled": false in llm_canon.json (M3, M4, M5) is not raised.
    out = [f for f in out if threshold(f["code"], "enabled", True)]
    return out


def _initial_only(a: str, b: str) -> bool:
    """The two names are one person only through an initial: one has a one-letter word that the
    other spells out ("J Smith" / "Jane Smith")."""
    import re

    wa = [w.casefold() for w in re.findall(r"[A-Za-z]+", a)]
    wb = [w.casefold() for w in re.findall(r"[A-Za-z]+", b)]
    for short, long_ in ((wa, wb), (wb, wa)):
        if any(len(w) == 1 and any(len(o) > 1 and o.startswith(w) for o in long_) for w in short):
            return True
    return False


def member_field_confidences(page: Any, staged_page: Any = None, page_text: Optional[str] = None
                             ) -> dict[str, Optional[float]]:
    """``{"name", "dob", "member_id"}`` -> each identifier's confidence: its raw value
    (``member_field_raw``) through the member calibration (2026-11-23, ``calibration.apply``; Name
    and DOB, identity until fitted). A field not read has the measured chance "not found" is right
    once fitted, else ``confidence.member_not_found`` (0.80, 2026-11-23, user)."""
    from modules.member import calibration

    out: dict[str, Optional[float]] = {}
    for field_id, (raw, source) in member_field_raw(page, staged_page, page_text).items():
        value = calibration.apply(field_id, source, raw) if field_id in calibration.FIELDS else raw
        if value is None and source == "not_found":
            # 2026-11-23 (user): not found and nothing measured -> 0.80.
            value = conf.member_not_found()
        out[field_id] = value
    return out


def _page_confidence(page: Any, staged_page: Any = None, page_text: Optional[str] = None) -> Optional[float]:
    """``member_extraction_results.confidence`` (2026-11-14): the lowest of the page's name,
    DOB and member ID confidences (``member_field_confidences``), so the column keeps one
    number; None when nothing was read. Final keeps the three apart
    (``imaging_final.confidences.member_name`` / ``member_dob`` / ``member_id``)."""
    raw = member_field_raw(page, staged_page, page_text)
    calibrated = member_field_confidences(page, staged_page, page_text)
    # Only the values read (a calibrated "not found" is not a value on the page).
    return conf.weakest(v for k, v in calibrated.items() if raw[k][1] != "not_found")


def _agreement_rate(result: Any, status: str) -> Optional[float]:
    """The chart's member decision as an agreement rate (2026-11-14, user: not a
    confidence): pages that agree with the decision (wrong-member pages for failed,
    verified pages otherwise) / pages checked. The same number in the database
    (``member_verification_summary.confidence``) and the CSV. None when nothing was checked."""
    if not result.pages_checked:
        return None
    if status == "failed" and not result.pages_verified:
        # requested_member_not_found (2026-11-29): every page checked agrees -- none names the member.
        return 1.0
    agreeing = "wrong_member" if status in ("failed", "split") else "verified"
    backers = sum(1 for p in result.pages if p.db_page_status == agreeing)
    return round(backers / result.pages_checked, 4)


def _ocr_text_map(conn: Any, chart_id: int) -> dict[int, str]:
    """Best available text per page: final2 → final1 → prelim (restricted).

    Read from ocr_results in three queries rather than re-parsing the combined
    text files once per page, which was O(pages²) file parsing in v6.

    Prelim is never used for handwritten / uncertain / mixed / low-quality
    pages. If final2 is empty (skipped or failed), final1 is used.
    """
    prelim = get_ocr_texts(conn, chart_id, "tesseract")
    # 2026-12-26 (memory): the text only, not every page's whole OCR JSON.
    final1 = get_ocr_contents(conn, chart_id, "docling")
    final2 = get_ocr_contents(conn, chart_id, "azuredocintel")
    quality = get_quality_map(conn, chart_id)

    merged: dict[int, str] = {}
    for page_id in set(prelim) | set(final1) | set(final2) | set(quality):
        merged[page_id] = best_page_text(
            final2=final2.get(page_id),
            final1=final1.get(page_id),
            prelim=prelim.get(page_id),
            quality_row=quality.get(page_id),
        )
    return merged


def _pick_manifest_row(rows: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The manifest row to verify against.

    A batch file carries one row per chart, so normally there is exactly one.
    When a chart has several candidates, prefer the most complete one — a row
    with a MemberID and a DOB gives the rules the most to match on.
    """
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]

    def completeness(row: dict[str, Any]) -> tuple[int, int, int, int]:
        return (
            1 if (row.get("external_member_id") or "").strip() else 0,
            1 if row.get("member_dob") else 0,
            1 if (row.get("middle_name") or "").strip() else 0,
            -int(row.get("id") or 0),
        )

    return max(rows, key=completeness)


# 2026-11-04 (user): pages whose name, ID and DOB are read but never verified.
# 2026-12-19 (user: "Dont skip anything except for Blank"): a junk page is verified as any page (was extract-only);
# a blank page is still read only. The chart's decision (chart_decision.py) still sets junk aside.
EXTRACT_ONLY_FLAGS = frozenset({"blank"})


def _extract_only_pages(
    chart_id: int, chart_name: str, ctx: Any, pages: list[dict[str, Any]], texts: dict[int, str],
    staged: Any, expected: Any, name_mode: Any, ner_model_id: Any, manifest: dict[str, Any],
    provided_dob: Any, page_map: dict[int, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Blank and junk pages: the member name, ID and DOB as read, stored for display with
    page_status 'not_verified' and no verification (page_verified NULL, no other names, no
    matched member). The chart's decision is made on the other pages alone."""
    if not pages:
        return []
    engine_pages = [
        {"page_no": p.get("page_number") or 0, "page_name": p["page_name"], "text": texts.get(p["id"], ""),
         "staged": staged.page(p["page_name"]), "_page_id": p["id"]}
        for p in pages
    ]
    try:
        result = verify_record(record_id=chart_name, pages=engine_pages, expected=expected,
                               name_mode=name_mode, model_id=ner_model_id, total_pages=len(ctx.pages))
    except Exception:  # display only: never sinks the chart
        logger.exception("chart %s: member read on blank / junk pages failed", chart_name)
        with connect() as conn:
            mark_skipped(conn, ctx, [p["id"] for p in pages], "blank_junk")
        return []
    by_page_no = {p["page_no"]: p["_page_id"] for p in engine_pages}
    rows: list[dict[str, Any]] = []
    with connect() as conn:
        for page in result.pages:
            page_id = by_page_no.get(page.page_no)
            if page_id is None:
                continue
            try:
                upsert_member_extraction(
                    conn, chart_id=chart_id, page_id=page_id,
                    extracted_name=_clean(page.detected_name),
                    extracted_dob=_iso_dob(page.detected_dob),
                    extracted_member_id=_clean(page.detected_member_id),
                    detection_source_name=DETECTION_SOURCE_DB.get(page.detection_source_name, ""),
                    detection_source_dob=DETECTION_SOURCE_DB.get(page.detection_source_dob, ""),
                    detection_source_member_id=DETECTION_SOURCE_DB.get(page.detection_source_member_id, ""),
                    ner_key_source_name=_clean(page.ner_key_source_name),
                    ner_key_source_dob=_clean(page.ner_key_source_dob),
                    ner_key_source_member_id=_clean(page.ner_key_source_member_id),
                    page_status="not_verified", page_verified=None,
                    confidence=_page_confidence(page, staged.page(page.page_name), texts.get(page_id, "")),
                    provided_name=manifest.get("member_name"), provided_dob=provided_dob,
                    provided_external_member_id=manifest.get("external_member_id"),
                    other_names=None, matched_member_list_id=None,
                    other_dobs=with_dob_contenders(page.detected_dob, page.detected_name, manifest.get("member_name"),
                                                   provided_dob, staged.page(page.page_name)),
                )
                mark_completed(conn, ctx, page_id)
            except Exception as exc:  # one bad page must not sink the chart
                logger.exception("member read failed for %s", page.page_name)
                mark_failed(conn, ctx, page_id, str(exc), page.page_name)
                continue
            row = page_map.get(page_id, {})
            rows.append({
                "chart_name": chart_name, "page_name": page.page_name,
                "page_number": row.get("page_number") or page.page_no,
                "extracted_name": _clean(page.detected_name) or "",
                "extracted_dob": _clean(page.detected_dob) or "",
                "extracted_member_id": _clean(page.detected_member_id) or "",
                "detection_source_name": page.detection_source_name,
                "detection_source_dob": page.detection_source_dob,
                "detection_source_member_id": page.detection_source_member_id,
                "ner_key_source_name": page.ner_key_source_name,
                "ner_key_source_dob": page.ner_key_source_dob,
                "ner_key_source_member_id": page.ner_key_source_member_id,
                "page_status": "not_verified (blank / junk)", "page_verified": "",
                "confidence": _page_confidence(page, staged.page(page.page_name), texts.get(page_id, "")),
                "provided_name": manifest.get("member_name") or "", "provided_dob": provided_dob or "",
                "provided_external_member_id": manifest.get("external_member_id") or "",
                "matched": "", "ner_enabled": result.ner_enabled,
            })
    logger.info("chart %s: member name / ID / DOB read on %d blank / junk page(s), not verified",
                chart_name, len(rows))
    return rows


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    # Say up front what this run can and cannot conclude. Without the NER layer
    # no page can be classified wrong_member, so no document can be Rejected.
    ner = ner_status()
    if ner["ready"]:
        logger.info("member: NER layer active (%s)", ", ".join(ner["enabled_models"]))
    else:
        logger.warning(
            "member: NER layer INACTIVE (%s) — rules-only. No page can be marked "
            "wrong_member, so this chart cannot be Rejected on member evidence.",
            ner["reason"],
        )
    # Honour that warning. Gating on MEMBER_NER_ENABLED alone let the flag be
    # true while the checkpoints were absent, so the engine called NER anyway
    # and ModelLoadError killed the whole chart — after five stages of work —
    # having just logged that it would run rules-only.
    ner_model_id = MEMBER_NER_MODEL_ID if ner["ready"] else None

    with stage_run(chart_id, STAGE, force=force) as ctx:
        chart_name = ctx.chart_name

        with connect() as conn:
            manifest_rows = list_manifest_members(conn, chart_id=chart_id)
            bj_flags = get_blank_junk_flags(conn, chart_id, final_only=True)
            texts = _ocr_text_map(conn, chart_id)

        # Every page blank/junk/duplicate → nothing to verify; skip and complete.
        # A chart of only blank / junk pages still has their member details read (2026-11-04,
        # user) further down; only a chart of nothing but duplicates stops here.
        all_blank_junk = bool(ctx.pages) and all(
            bj_flags.get(p["id"], "not_blank_junk") in EXTRACT_SKIP - EXTRACT_ONLY_FLAGS for p in ctx.pages
        )
        if all_blank_junk:
            logger.info(
                "chart %s: all %d page(s) blank/junk/duplicate — member stage skipped",
                chart_id,
                len(ctx.pages),
            )
            with connect() as conn:
                mark_skipped(conn, ctx, sorted(ctx.todo), "blank_junk")
                # final_status is triage (verified|failed|needs_review|skipped),
                # not chart_list.status. All-junk → skipped; chart still completes.
                upsert_member_summary(
                    conn,
                    chart_id=chart_id,
                    final_status="skipped",
                    document_decision=None,
                    matched_member_list_id=None,
                    matched_name=None,
                    name_mode=None,
                    confidence=None,
                    pages_checked=0,
                    pages_matched=0,
                    wrong_member_pages=0,
                    reject_threshold=None,
                    decision_reason="all_blank_junk",
                )
            write_csv(
                imaging_csv(chart_name, "member_extraction"),
                MEMBER_EXTRACT_COLS,
                [],
            )
            write_csv(
                imaging_csv(chart_name, "member_verification"),
                MEMBER_SUMMARY_COLS,
                [
                    {
                        "chart_name": chart_name,
                        "final_status": "skipped",
                        "decision_reason": "all_blank_junk",
                        "ner_enabled": MEMBER_NER_ENABLED,
                        "pages_checked": 0,
                        "pages_matched": 0,
                    }
                ],
            )
            return {
                "chart_id": chart_id,
                "status": "completed",
                "reason": "all_blank_junk",
                "pages_checked": 0,
                "skipped": ctx.skipped,
            }

        # Manifest rows come only from manifest_member_list, loaded by db-utilities (2026-11-07).
        manifest = _pick_manifest_row(manifest_rows)
        if manifest is None:
            # No roster to verify against. Blank/junk pages are skipped as usual; the
            # other pages are skipped as manifest_missing (2026-11-10, user: was left
            # pending, so the chart never completed and showed Imaging in Progress).
            # Loading the manifest (db-utilities) and re-running member_verify fills it in.
            logger.warning(
                "chart %s: no manifest rows for record_id=%s; member stage skipped (manifest_missing)",
                chart_id, chart_name,
            )
            excluded = [
                pid
                for pid in ctx.todo
                if bj_flags.get(pid, "not_blank_junk") in EXTRACT_SKIP
            ]
            no_roster = [pid for pid in ctx.todo if pid not in set(excluded)]
            with connect() as conn:
                mark_skipped(conn, ctx, excluded, "blank_junk")
                mark_skipped(conn, ctx, no_roster, "manifest_missing")
                upsert_member_summary(
                    conn,
                    chart_id=chart_id,
                    final_status="needs_review",
                    document_decision=None,
                    matched_member_list_id=None,
                    matched_name=None,
                    name_mode=None,
                    confidence=None,
                    pages_checked=0,
                    pages_matched=0,
                    wrong_member_pages=0,
                    reject_threshold=None,
                    decision_reason="manifest_missing",
                )
            write_csv(
                imaging_csv(chart_name, "member_verification"),
                MEMBER_SUMMARY_COLS,
                [
                    {
                        "chart_name": chart_name,
                        "final_status": "needs_review",
                        "decision_reason": "manifest_missing",
                        "ner_enabled": MEMBER_NER_ENABLED,
                    }
                ],
            )
            return {
                "chart_id": chart_id,
                "status": "needs_review",
                "reason": "manifest_missing",
                "pages_checked": 0,
                "skipped": ctx.skipped,
            }

        expected = expected_from_manifest(manifest)
        name_mode = detect_name_mode(expected)
        if not name_mode:
            logger.warning(
                "chart %s: manifest row %s has no usable first/last name; "
                "every page will fail verification",
                chart_id, manifest.get("id"),
            )

        # Blank / junk / duplicate pages never take part in verification. Since 2026-11-04
        # (user) the member name, ID and DOB are still read on blank and junk pages, for
        # display only (EXTRACT_ONLY_FLAGS); a duplicate takes its original's values.
        page_map = ctx.page_map()
        extract_only = [
            p for p in ctx.pages
            if p["id"] in ctx.todo and bj_flags.get(p["id"], "not_blank_junk") in EXTRACT_ONLY_FLAGS
        ]
        extract_only_ids = {p["id"] for p in extract_only}
        excluded = [
            pid for pid in ctx.todo
            if bj_flags.get(pid, "not_blank_junk") in EXTRACT_SKIP and pid not in extract_only_ids
        ]
        with connect() as conn:
            mark_skipped(conn, ctx, excluded, "blank_junk")

        todo_pages = [p for p in ctx.pages if p["id"] in ctx.todo and p["id"] not in extract_only_ids]
        if not todo_pages:
            # Nothing left to verify. An empty page list is Reject in the
            # what-if rules, which stored final_status=failed for a chart
            # whose only page was already blank/junk.
            logger.info(
                "chart %s: no pages left to verify — member stage skipped",
                chart_id,
            )
            if extract_only:
                # Still read the member details on the blank / junk pages (2026-11-04, user).
                from modules.extraction.stage import ensure_staging

                dob = manifest.get("member_dob")
                rows = _extract_only_pages(
                    chart_id, chart_name, ctx, extract_only, texts, ensure_staging(chart_id, chart_name),
                    expected, name_mode, ner_model_id, manifest,
                    dob.isoformat() if isinstance(dob, date) else dob, page_map,
                )
                write_csv(imaging_csv(chart_name, "member_extraction"), MEMBER_EXTRACT_COLS, rows)
            with connect() as conn:
                upsert_member_summary(
                    conn,
                    chart_id=chart_id,
                    final_status="skipped",
                    document_decision=None,
                    matched_member_list_id=None,
                    matched_name=None,
                    name_mode=None,
                    confidence=None,
                    pages_checked=0,
                    pages_matched=0,
                    wrong_member_pages=0,
                    reject_threshold=None,
                    decision_reason="all_blank_junk",
                )
            write_csv(
                imaging_csv(chart_name, "member_verification"),
                MEMBER_SUMMARY_COLS,
                [
                    {
                        "chart_name": chart_name,
                        "final_status": "skipped",
                        "decision_reason": "all_blank_junk",
                        "ner_enabled": MEMBER_NER_ENABLED,
                        "pages_checked": 0,
                        "pages_matched": 0,
                    }
                ],
            )
            return {
                "chart_id": chart_id,
                "status": "completed",
                "reason": "all_blank_junk",
                "pages_checked": 0,
                "skipped": ctx.skipped,
            }

        from modules.extraction.stage import ensure_staging

        staged = ensure_staging(chart_id, chart_name)
        engine_pages = [
            {
                "page_no": p.get("page_number") or 0,
                "page_name": p["page_name"],
                "text": texts.get(p["id"], ""),
                "staged": staged.page(p["page_name"]),
                "_page_id": p["id"],
            }
            for p in todo_pages
        ]

        with connect() as conn:
            for page in todo_pages:
                mark_processing(conn, ctx, page["id"])

        # The reject threshold is a proportion of the whole document, so the
        # engine gets the chart's real page count, not just the subset here.
        result = verify_record(
            record_id=chart_name,
            pages=engine_pages,
            expected=expected,
            name_mode=name_mode,
            model_id=ner_model_id,
            total_pages=len(ctx.pages),
        )

        by_page_no = {p["page_no"]: p["_page_id"] for p in engine_pages}

        provided_dob = manifest.get("member_dob")
        if isinstance(provided_dob, date):
            provided_dob = provided_dob.isoformat()

        csv_rows: list[dict[str, Any]] = []
        flagged: dict[int, list[dict[str, Any]]] = {}
        with connect() as conn:
            for page in result.pages:
                page_id = by_page_no.get(page.page_no)
                if page_id is None:
                    continue
                row = page_map.get(page_id, {})
                try:
                    upsert_member_extraction(
                        conn,
                        chart_id=chart_id,
                        page_id=page_id,
                        extracted_name=_clean(page.detected_name),
                        extracted_dob=_iso_dob(page.detected_dob),
                        extracted_member_id=_clean(page.detected_member_id),
                        detection_source_name=DETECTION_SOURCE_DB.get(
                            page.detection_source_name, ""
                        ),
                        detection_source_dob=DETECTION_SOURCE_DB.get(
                            page.detection_source_dob, ""
                        ),
                        detection_source_member_id=DETECTION_SOURCE_DB.get(
                            page.detection_source_member_id, ""
                        ),
                        ner_key_source_name=_clean(page.ner_key_source_name),
                        ner_key_source_dob=_clean(page.ner_key_source_dob),
                        ner_key_source_member_id=_clean(page.ner_key_source_member_id),
                        page_status=page.db_page_status,
                        page_verified=page.page_verified,
                        confidence=_page_confidence(page, staged.page(page.page_name), texts.get(page_id, "")),
                        provided_name=manifest.get("member_name"),
                        provided_dob=provided_dob,
                        provided_external_member_id=manifest.get("external_member_id"),
                        other_names=with_contenders(page.other_names, page.detected_name, page.detected_dob,
                                                    manifest.get("member_name"), provided_dob,
                                                    staged.page(page.page_name)),
                        other_dobs=with_dob_contenders(page.detected_dob, page.detected_name, manifest.get("member_name"),
                                                       provided_dob, staged.page(page.page_name)),
                        matched_member_list_id=(
                            manifest.get("id") if page.page_verified else None
                        ),
                    )
                    mark_completed(conn, ctx, page_id)
                    found_flags = llm_flags_for(page, staged.page(page.page_name), page_text=texts.get(page_id, ""),
                                                member_name=manifest.get("member_name"), member_dob=provided_dob)
                    if found_flags:
                        flagged[page_id] = found_flags
                except Exception as exc:  # one bad page must not sink the chart
                    logger.exception("member persist failed for %s", page.page_name)
                    mark_failed(conn, ctx, page_id, str(exc), page.page_name)
                    continue

                csv_rows.append(
                    {
                        "chart_name": chart_name,
                        "page_name": page.page_name,
                        "page_number": row.get("page_number") or page.page_no,
                        "extracted_name": _clean(page.detected_name) or "",
                        "extracted_dob": _clean(page.detected_dob) or "",
                        "extracted_member_id": _clean(page.detected_member_id) or "",
                        "detection_source_name": page.detection_source_name,
                        "detection_source_dob": page.detection_source_dob,
                        "detection_source_member_id": page.detection_source_member_id,
                        "ner_key_source_name": page.ner_key_source_name,
                        "ner_key_source_dob": page.ner_key_source_dob,
                        "ner_key_source_member_id": page.ner_key_source_member_id,
                        "page_status": page.db_page_status,
                        "page_verified": page.page_verified,
                        "confidence": _page_confidence(page, staged.page(page.page_name), texts.get(page_id, "")),
                        "provided_name": manifest.get("member_name") or "",
                        "provided_dob": provided_dob or "",
                        "provided_external_member_id": manifest.get("external_member_id") or "",
                        "matched": page.page_verified,
                        "ner_enabled": result.ner_enabled,
                    }
                )

        csv_rows += _extract_only_pages(
            chart_id, chart_name, ctx, extract_only, texts, staged, expected, name_mode,
            ner_model_id, manifest, provided_dob, page_map,
        )

        # A first summary from Extracted; imaging_final replaces it from the Final member values of
        # Main pages (2026-12-06, user; Overview stage 13, modules/member/chart_decision.py).
        final_status, reason = summary_status(result)
        if not result.ner_enabled and reason not in {"manifest_name_incomplete"}:
            # Make the limitation legible wherever the decision is read.
            reason = f"{reason}|ner_disabled"

        with connect() as conn:
            upsert_member_summary(
                conn,
                chart_id=chart_id,
                final_status=final_status,
                document_decision=result.db_document_decision,
                matched_member_list_id=manifest.get("id"),
                matched_name=manifest.get("member_name"),
                name_mode=result.name_mode or None,
                confidence=_agreement_rate(result, final_status),
                pages_checked=result.pages_checked,
                pages_matched=result.pages_verified,
                wrong_member_pages=result.pages_wrong_member,
                reject_threshold=result.reject_threshold,
                decision_reason=reason[:50],
            )

        # 2026-12-06 (user): M1-M3, the very bad, unsure member reads, for the LLM stage.
        from common import llm_flags

        llm_flags.record(chart_name, "member", flagged, {p["id"]: p.get("page_number") for p in ctx.pages})
        write_csv(imaging_csv(chart_name, "member_extraction"), MEMBER_EXTRACT_COLS, csv_rows)
        write_csv(
            imaging_csv(chart_name, "member_verification"),
            MEMBER_SUMMARY_COLS,
            [
                {
                    "chart_name": chart_name,
                    "final_status": final_status,
                    "document_decision": result.db_document_decision,
                    "matched_name": manifest.get("member_name") or "",
                    "name_mode": result.name_mode,
                    # An agreement rate, the database's number (2026-11-14).
                    "confidence": _agreement_rate(result, final_status) if result.pages_checked else "",
                    "pages_checked": result.pages_checked,
                    "pages_matched": result.pages_verified,
                    "wrong_member_pages": result.pages_wrong_member,
                    "reject_threshold": result.reject_threshold,
                    "decision_reason": reason,
                    "ner_enabled": result.ner_enabled,
                }
            ],
        )

        # The reference's own CSV shape, for diffing a port against a V1 run.
        write_csv(
            imaging_csv(chart_name, "member_v1_compare"),
            [
                "RecordId", "Total_Page_Count", "Page_No",
                "Detection_Source_Name", "ner_key_source_Name", "Detected_Full_Name",
                "Detection_Source_DOB", "ner_key_source_DOB", "Detected_DOB",
                "Detection_Source_MemberID", "ner_key_source_MemberID", "Detected_MemberID",
                "Page_Verified", "Document_Verified",
                "Page_Detection_Correct", "Page_Detection_InCorrect",
            ],
            [page_result_to_v1_row(result, p) for p in result.pages],
        )

        return {
            "chart_id": chart_id,
            "final_status": final_status,
            "document_decision": result.db_document_decision,
            "name_mode": result.name_mode,
            "pages_checked": result.pages_checked,
            "pages_verified": result.pages_verified,
            "pages_wrong_member": result.pages_wrong_member,
            "reject_threshold": result.reject_threshold,
            "ner_enabled": result.ner_enabled,
            "decision_reason": reason,
        }
