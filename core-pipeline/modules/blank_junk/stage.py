"""Stage: blank / junk / duplicate classification.

Two passes, as the pipeline spec requires:

  pass 1  on preliminary (Tesseract) text, for printed + non-low-quality
          pages only. Handwritten and low-quality pages are skipped —
          prelim text is not trusted to judge them.
  pass 2  on final2 (Azure) text when present, else final1 (Docling /
          RapidOCR), for handwritten + low-quality pages plus any printed
          page pass 1 did not already rule out. A Visual page pass 1 judged
          is not judged again.

The verdict is ``method.decide``: rules R1-R4, then DistilBERT
alone (no keyword vote). Pass 1 removes blank pages, R1-R3 junk (R3: strong cards) and the pages DistilBERT is
sure are junk (p(junk) > 0.95); every page it settles still gets Final OCR 1, which changes
nothing (no quality re-grade, no Final OCR 2, no later stage reads it). It also settles the
pages it is sure to keep (p(keep) > 0.95: pass 2 skips them);
every other page stays Main, gets final OCR, and DistilBERT decides it in pass 2. DistilBERT's
probabilities and the deciding rule go to ``<chart>/staging/blank_junk.json`` beside the
key/value extraction's ``extraction.json`` (not the database).

Duplicates are not decided here (2026-12-23, user: "one decider"): the duplicates stage after
continuity (modules/continuity/dup_check.py) alone marks them.

Also: one final verdict per page (``mark_blank_junk_final``), and the junk CSV
is fully rewritten from the database after each pass.
"""
from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, Optional

from common.config import CORE_ROOT, page_image_path, staging_dir
from common.staging_files import drop_empty, pct, pct_of_100, with_summary, write_json, yes_no
from common.db import (
    NO_INK_HW_METHODS,
    connect,
    delete_blank_junk,
    get_blank_junk_flags,
    get_ocr_texts,
    get_quality_map,
    list_manifest_members,
    non_printed_page_ids,
    mark_blank_junk_final,
    page_blocks_prelim,
    page_type,
    upsert_blank_junk,
)
from common.db.paths import imaging_csv, write_csv
from modules import confidence as conf
from apps.worker.stages._support import (
    BJ_EXCLUDE,
    best_page_text,
    mark_completed,
    mark_failed,
    mark_skipped as _mark_skipped,
    stage_run,
    unwrap_ocr_content,
)

logger = logging.getLogger(__name__)

_JUNK_LIB = CORE_ROOT / "modules" / "blank_junk"
if str(_JUNK_LIB) not in sys.path:
    sys.path.insert(0, str(_JUNK_LIB))

from classify import (  # noqa: E402
    CLASSIFICATION_LABELS,
    CODE_BLANK,
    CODE_DUPLICATE,
    CODE_JUNK,
    CODE_MAIN,
    CODE_OTHERS,
    JUNK_CODES,
    classification_confidence,
    unique_words,
)
import dup_rules  # noqa: E402
import method  # noqa: E402
from model_bridge import model_scores  # noqa: E402

STAGE = "blank_junk"

# Every rule and the vote live in method.py.


JUNK_CSV_COLS = [
    "chart_name",
    "page_name",
    "page_number",
    "page_classification",
    "page_classification_confidence",
    "page_group",
    "reason",
    "ocr_source",
    "pass_no",
    "is_final",
    "duplicate_of_page",
]

# classify.py's label -> the constrained junk_subtype values in schema v7.
SUBTYPE_DB = {
    # 2026-12-21 (user: "All Junk Invoice - please verify - make them either Junk with category or Main"): there is
    # no Junk / Invoice -- an invoice is Main (Page Type Invoice, the invoice step / bj_invoice); anything still
    # junked as an invoice (the LLM's subtype, a code the invoice step did not see) is Junk / Others.
    "invoice": "Others",
    "cover": "Cover Page",
    "cover page": "Cover Page",
    "cover_page": "Cover Page",
    "record request": "Record Request/Transmittal",
    "record_request": "Record Request/Transmittal",
    "record request/transmittal": "Record Request/Transmittal",
    "transmittal": "Record Request/Transmittal",
    "instructions": "Instructions",
    "letter": "Letter/Fax",
    "fax": "Letter/Fax",
    "letter/fax": "Letter/Fax",
    "cards": "Cards",
    "letter_fax": "Letter/Fax",
    "others": "Others",
}


def _to_db_flag(code: int) -> tuple[str, Optional[str]]:
    label = CLASSIFICATION_LABELS.get(code, "Main")
    if code == CODE_BLANK:
        return "blank", None
    if code == CODE_DUPLICATE:
        return "duplicate", None
    if code == CODE_JUNK:
        return "junk", None
    if code in JUNK_CODES:
        return "junk", SUBTYPE_DB.get(label.strip().casefold(), "Others")
    return "not_blank_junk", None


def _page_group(code: int) -> str:
    if code == CODE_BLANK:
        return "blank"
    if code == CODE_DUPLICATE:
        return "duplicate"
    if code in JUNK_CODES:
        return "junk"
    return "main"


def _confidence(code: int) -> float:
    """A row given no confidence: nothing judged it with a model (2026-11-14): backup."""
    return conf.backup()


def _strength(code: int) -> float:
    """The pre-2026-11-14 stand-in (classify.classification_confidence), kept as the weight."""
    raw = classification_confidence(code)
    try:
        if raw is not None:
            return float(raw)
    except (TypeError, ValueError):
        pass
    return 0.85 if code != CODE_MAIN else 0.7


def _row_for(
    page: dict[str, Any],
    *,
    code: int,
    reason: str,
    duplicate_of: Optional[int] = None,
    confidence: Optional[float] = None,
    votes: Optional[dict[str, Any]] = None,
    strength: Optional[float] = None,
) -> dict[str, Any]:
    flag, subtype = _to_db_flag(code)
    return {
        "page_id": page["id"],
        "page_name": page["page_name"],
        "page_number": page.get("page_number"),
        "code": code,
        "flag": flag,
        "subtype": subtype,
        "duplicate_of": duplicate_of,
        "confidence": float(confidence) if confidence is not None else _confidence(code),
        # The pre-2026-11-14 confidence: continuity's junk-run weight (decision_confidence in
        # blank_junk.json), so the new confidences change no document break.
        "strength": float(strength) if strength is not None else (
            float(confidence) if confidence is not None else _strength(code)),
        "label": CLASSIFICATION_LABELS.get(code, "Main"),
        "group": _page_group(code),
        "reason": reason,
        "votes": votes,
    }


def _ultimate_original(dup_of: dict[int, int], page_id: int) -> int:
    seen: set[int] = set()
    cur = page_id
    while cur in dup_of and cur not in seen:
        seen.add(cur)
        cur = dup_of[cur]
    return cur


def _docling_page(raw: Optional[str]) -> Optional[dict[str, Any]]:
    """The stored Final OCR 1 page object (``{"markdown", "document", ...}``), or None."""
    text = (raw or "").strip()
    if not text.startswith("{"):
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _prior_main_ids(conn: Any, chart_id: int) -> set[int]:
    """Pages already judged main in an earlier pass (eligible duplicate targets)."""
    existing = get_blank_junk_flags(conn, chart_id)
    return {pid for pid, flag in existing.items() if flag == "not_blank_junk"}


# The reason a short page carries (2026-11-08, user; continuity keeps its junk inside a note).
# Was "short_page_contained_in_page_id:" (2026-11-03), which continuity still reads on old rows.
SHORT_MARK = "short_page:"
# A page that is a Copy of an earlier one: Main, pointing at it (2026-11-11, user: "Copy of N",
# a 100% text match a hard block kept from being a duplicate). review-ui reads the mark.
SAME_CONTENT_MARK = "duplicate_content_of_page_id:"
# Two partial matches to one original (2026-11-11, user): neither a duplicate, both for review.
REVIEW_MARK = "duplicate_review: "

# The short page's pre-2026-11-14 confidence, now only its weight; its confidence is a backup.
CONTAINED_CONFIDENCE = 0.90

def _signature_key(signature: Optional[dict[str, str]]) -> tuple[str, str]:
    """kv_extract's signature block, compared between two pages: (provider name, signature date)."""
    if not signature:
        return ("", "")
    # 2026-11-29 (user): spacing aside ("ByPeter Hale" / "By Peter Hale" / "Peter Hale" are one signer).
    name = re.sub(r"[^a-z0-9]+", "", str(signature.get("provider_name") or "").lower())
    name = re.sub(r"^by(?=[a-z]{3})", "", name)
    return (name, str(signature.get("signature_date") or "").strip())


def duplicate_record(out: "dup_rules.Outcome", page_by_id: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """The fields recorded for each page (Duplicate_Logic.md section 8)."""
    number = (page_by_id.get(out.original) or {}).get("page_number") if out.original is not None else None
    label = (f"Duplicate of {number}" if out.is_duplicate
             else f"Copy of {number}" if out.label == "copy" else "")
    return {
        "label": label,
        "duplicate": out.is_duplicate,
        "copy_of": number if out.label in ("duplicate", "copy") else None,
        "rule": out.rule if out.is_duplicate else "",
        "score": round(out.score, 4) if out.label else (out.closest or {}).get("similarity"),
        "blocked_by": out.blocked_by or ("" if out.label else (out.closest or {}).get("blocked_by", "")),
        "review": out.review,
        "decision": duplicate_decision(out, number),
        # 2026-12-05 (user): the 3 most similar earlier pages and what each comparison decided.
        "top_matches": [
            {"page_number": (page_by_id.get(item["page_id"]) or {}).get("page_number"),
             "page_name": (page_by_id.get(item["page_id"]) or {}).get("page_name"),
             "similarity": item["similarity"], "exact": item["exact"],
             "result": _match_result(item, out)}
            for item in out.compared[:TOP_MATCHES_SHOWN]
        ],
    }


TOP_MATCHES_SHOWN = 3


def _match_result(item: dict[str, Any], out: "dup_rules.Outcome") -> str:
    """One compared page's result, in words: what the duplicate check made of it."""
    if out.original == item["page_id"] and out.is_duplicate:
        return f"duplicate ({out.rule})"
    if out.original == item["page_id"] and out.label == "copy":
        return f"100% match, blocked: {out.blocked_by}"
    if item["blocked_by"]:
        return f"blocked: {item['blocked_by']}"
    if item["exact"]:
        return "exact match"
    return "below the duplicate thresholds"


def duplicate_decision(out: "dup_rules.Outcome", number: Any) -> str:
    """The duplicate check's verdict on the page, in words (2026-12-05, user)."""
    if out.is_duplicate:
        return f"Duplicate of page {number} ({out.rule}, {out.score:.0%}, {out.distance} pages apart)"
    if out.label == "copy":
        return f"Not a duplicate: Copy of page {number} (100% match, blocked by {out.blocked_by})"
    if out.review:
        return f"Not a duplicate: {out.review}"
    if not out.compared:
        return "Not compared (no earlier Main page with body text)"
    return "Not a duplicate"


def _classify(
    pages: list[dict[str, Any]],
    texts: dict[int, str],
    todo: set[int],
    prior_main_ids: Optional[set[int]] = None,
    *,
    inputs: Optional[dict[int, "method.PageInputs"]] = None,
    docling_pages: Optional[dict[int, dict[str, Any]]] = None,
    best_matches: Optional[dict[str, dict[str, Any]]] = None,
    signed_ids: Optional[set[int]] = None,
    signatures: Optional[dict[int, dict[str, str]]] = None,
    needs_image: Optional[set[int]] = None,
    image_paths: Optional[dict[int, Path]] = None,
    find_duplicates: bool = True,
    exact_near: bool = False,
    duplicates: bool = True,
    headers_by_id: Optional[dict[int, tuple[str, ...]]] = None,
    engine_texts: Optional[dict[int, dict[str, str]]] = None,
    chart_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Classify ``todo`` pages, then look for duplicates among Main pages (dup_rules.find).
    ``chart_id``: unused since 2026-12-06 (the LLM stage asks the flagged pages; kept for callers).
    ``engine_texts``: each page's text per OCR engine, for the short page's comparisons.

    ``inputs`` carries each page's method.PageInputs without the model scores, which
    are added here. ``prior_main_ids`` are pages already ``not_blank_junk`` from an earlier
    pass: they are compared too, and may become a duplicate or a Copy of an earlier page.

    ``signed_ids`` / ``signatures``: kv_extract's Electronic Signature per page (blocks 4 and 5);
    ``needs_image``: form and handwritten pages, ``image_paths``: the page images (block 6).
    ``best_matches`` (page name -> its closest page and duplicate record, see _write_votes) is
    filled for every page compared.

    ``exact_near`` / ``duplicates``: no longer used -- since 2026-12-23 (user: "one decider") no page is
    compared for duplicates here; the duplicates stage (modules/continuity/dup_check.py) alone marks them.
    ``find_duplicates``: pass 2's contents-page step. ``headers_by_id``: each page's section headers (stage 6; texts and canon names,
    in page order) for the short page.
    """
    prior = set(prior_main_ids or ())
    signed = set(signed_ids or ())
    # The previous / next non-blank page of each page (2026-11-08, user): a page with no text,
    # or one stage 1 found no ink on, is skipped over.
    order = [page["id"] for page in pages]

    def _blank(page_id: int) -> bool:
        return (not re.search(r"[A-Za-z0-9]", texts.get(page_id) or "")
                or bool(getattr((inputs or {}).get(page_id), "no_ink", False)))

    around: dict[int, tuple[Optional[int], Optional[int]]] = {}
    last: Optional[int] = None
    for page_id in order:
        around[page_id] = (last, None)
        if not _blank(page_id):
            last = page_id
    following: Optional[int] = None
    for page_id in reversed(order):
        around[page_id] = (around[page_id][0], following)
        if not _blank(page_id):
            following = page_id

    # A signature in the same spot on the previous or next non-blank page (2026-11-15, user): the same
    # region (header / mid / footer) and the same sentence or signer -- a stamp the record repeats,
    # not a page's own signing. It replaces "the previous / next page is signed too" (2026-11-08):
    # only a repeated signature stops the signature keep, on every page.
    sigs = signatures or {}
    near = [pid for pid in order if not _blank(pid)]
    place = {pid: i for i, pid in enumerate(near)}

    def _stamp(page_id: Optional[int]) -> str:
        """The signature sentence with its date and time, letters and digits only ("electronically
        signed by peter hale md on 2 17 2026 10 11 42"); "" without one or without a digit."""
        sig = sigs.get(page_id) if page_id is not None and page_id in signed else None
        found = " ".join(re.findall(r"[a-z0-9]+", ((sig or {}).get("sentence") or "").lower()))
        return found if re.search(r"\d", found) else ""

    def _spot(page_id: Optional[int]) -> Optional[tuple[str, frozenset[str], str]]:
        sig = sigs.get(page_id) if page_id is not None and page_id in signed else None
        if not sig:
            return None
        words = frozenset(w for w in re.findall(r"[a-z]+", (sig.get("sentence") or "").lower()) if len(w) > 1)
        return ((sig.get("region") or "").strip().casefold(), words,
                " ".join(re.findall(r"[a-z]+", (sig.get("provider_name") or "").lower())))

    def _repeated_signature(page_id: Optional[int]) -> Optional[int]:
        """The previous / next non-blank page whose signature sits in the same spot, or None."""
        mine = _spot(page_id)
        if mine is None or page_id not in place:
            return None
        i = place[page_id]
        stamp = _stamp(page_id)
        for other in near[max(0, i - 1): i] + near[i + 1: i + 2]:
            # 2026-11-23 (user): the same signature sentence with the same date and time on the
            # previous / next page is that page's signing repeated, whatever region each was filed in.
            if stamp and stamp == _stamp(other):
                return other
            theirs = _spot(other)
            if theirs is None or theirs[0] != mine[0]:
                continue
            same_sentence = bool(mine[1]) and len(mine[1] & theirs[1]) >= 0.8 * max(len(mine[1]), len(theirs[1]))
            if same_sentence or (mine[2] and mine[2] == theirs[2]):
                return other
        return None

    page_by_number = {page["id"]: page.get("page_number") for page in pages}
    words_of: dict[int, frozenset[str]] = {}

    def _words(page_id: Optional[int]) -> frozenset[str]:
        if page_id is None:
            return frozenset()
        if page_id not in words_of:
            words_of[page_id] = frozenset(unique_words(texts.get(page_id) or ""))
        return words_of[page_id]

    def _short_verdict(pid: int) -> Optional[dict[str, Any]]:
        return short_verdict(pid, texts=texts, inputs=inputs or {}, around=around,
                             headers=headers_by_id or {}, signed=signed,
                             repeated=_repeated_signature(pid) is not None, words=_words,
                             engine_texts=engine_texts)

    by_id: dict[int, dict[str, Any]] = {}
    for page in pages:
        page_id = page["id"]
        if page_id not in todo:
            continue
        text = texts.get(page_id) or ""
        page_inputs = (inputs or {}).get(page_id) or method.PageInputs(text=text, pass_no=1)
        page_inputs.text = text
        repeated_sig = _repeated_signature(page_id)
        # neighbour_signed = the signature repeats in the same spot nearby: no signature keep.
        page_inputs.neighbour_signed = repeated_sig is not None
        # 2026-11-04 (user): pass 1 is rules only; the model runs in pass 2.
        scores = (model_scores(text, docling=(docling_pages or {}).get(page_id))
                  if text.strip() and page_inputs.pass_no == 2 else {})
        page_inputs.bert = scores.get("bert")
        if page_inputs.pass_no == 2:
            # 2026-11-20 (user): a Progress Note page on each side (2+ note sections on each);
            # the fax header rule leaves such a page to the model.
            from modules.blank_junk import pn_headers

            prev_id, next_id = around.get(page_id, (None, None))
            page_inputs.flanked_by_notes = prev_id is not None and next_id is not None and all(
                len(pn_headers.clinical_sections_on(texts.get(n) or "", (headers_by_id or {}).get(n) or ())) >= 2
                for n in (prev_id, next_id))
        if page_inputs.pass_no == 2:
            page_inputs.frame = frame_split(page_id, texts=texts, around=around, engine_texts=engine_texts)
        if page_inputs.pass_no == 2 and find_duplicates:
            page_inputs.short_verdict = _short_verdict(page_id)
            if (page_inputs.document_type in method.CARD_DOCUMENT_TYPES
                    and len(_words(page_id)) <= CARD_BARCODE_MAX_WORDS and (image_paths or {}).get(page_id)):
                page_inputs.barcode = read_barcode((image_paths or {})[page_id])
        # 2026-12-30 (user): the page's own lines vs its FRAME (rules, the LLM's guard and facts), set above.
        frame = page_inputs.frame if page_inputs.pass_no == 2 else None
        # 2026-11-29 (user): the route + four-tier ladder (docs/specials/BLANK_JUNK_V2_LOGIC.md) is
        # the only logic; the old chain and its switch are gone.
        verdict = method.post_process(method.decide(page_inputs), page_inputs)
        if page_inputs.short_verdict:
            # 2026-12-02 (user): a short page is never High in the page confidence (imaging_final
            # flags it in review_fields from blank_junk.json pass_2.short_page).
            verdict.votes["is_short"] = True
            # 2026-11-23 (user): a short page's verdict reads at most short_page.confidence_cap (90%).
            cap = float(method.canon().raw["short_page"].get("confidence_cap", 0.9))
            if verdict.confidence is not None and verdict.confidence > cap:
                verdict.votes["short_page_confidence_cap"] = f"{verdict.confidence:.4f} -> {cap}"
                verdict.confidence = cap
        if page_inputs.pass_no == 2:
            # 2026-12-12 (user; overhaul doc stage 3): what the LLM's case detection reads
            # (modules/blank_junk/llm_cases.py): the deciding rule, the model's p(junk), the short rule.
            verdict.votes["rule"] = verdict.rule
            if (page_inputs.bert or {}).get("p_junk") is not None:
                verdict.votes["p_junk"] = round(float(page_inputs.bert["p_junk"]), 4)
            if page_inputs.short_verdict:
                verdict.votes["short_rule"] = page_inputs.short_verdict.get("rule")
        if repeated_sig is not None:
            verdict.votes["signature_repeated"] = (
                f"same signature spot as page {page_by_number.get(repeated_sig, repeated_sig)}")
        if frame is not None:
            verdict.votes["frame"] = frame_counts(frame)
        by_id[page_id] = _row_for(
            page, code=verdict.code, reason=verdict.reason, confidence=verdict.confidence,
            votes=verdict.votes, strength=verdict.strength,
        )
        if frame is not None:
            by_id[page_id]["own_lines"] = frame["own_lines"]  # in memory only: never written to staging

    def _main(page_id: int) -> bool:
        if page_id in by_id:
            return by_id[page_id]["code"] == CODE_MAIN
        return page_id in prior

    # 2026-12-23 (user: "Duplicates: logic and LLM calls" -- "one decider"): no page is compared here; the
    # duplicates stage (modules/continuity/dup_check.py) alone marks duplicates.
    dup_of: dict[int, int] = {}
    partial: set[int] = set()
    best: dict[int, dict[str, Any]] = {}
    page_by_id = {p["id"]: p for p in pages}

    # A contents page's next page carrying on its list (2026-11-15, user): the page before is a
    # contents page (INDEX) and this one is 2+ entry lines (dates / page numbers), at most
    # 120 distinct words, with nothing that kept it earlier -> Junk / Others.
    contained: set[int] = set()
    if find_duplicates:
        for pid in order:
            own = by_id.get(pid) or {}
            if pid in dup_of or not (own.get("votes") or {}).get("reached_classifier"):
                continue
            prev_id = around.get(pid, (None, None))[0]
            prev_row = by_id.get(prev_id) if prev_id is not None else None
            # R4d contents page (2026-11-28 ID; "INDEX" on rows written before).
            if not prev_row or not str(prev_row.get("reason") or "").startswith(("R4d", "INDEX")):
                continue
            # 2026-12-05 (user): an EMR record cover (also R4d) lists sections, not entries: the
            # page after it is the first encounter.
            if "EMR record cover" in str(prev_row.get("reason") or ""):
                continue
            body = texts.get(pid) or ""
            if method.index_entries(body) >= 2 and len(_words(pid)) <= 120:
                note = (f"R4d contents page continued: page {page_by_id[prev_id].get('page_number')} is a contents page and "
                        f"this page carries its list on ({method.index_entries(body)} entry lines) -> Junk / Others")
                earlier = own.get("votes")
                p_keep, p_junk, p_blank = method._model_probs((inputs or {}).get(pid) or method.PageInputs(text=""))
                by_id[pid] = _row_for(page_by_id[pid], code=CODE_OTHERS, reason=note,
                                      confidence=method.verdict_confidence(CODE_OTHERS, p_keep, p_junk, p_blank),
                                      strength=CONTAINED_CONFIDENCE,
                                      votes={**earlier, "short_page": note} if earlier else None)
                partial.discard(pid)
                contained.add(pid)

    named = best
    for page_id, row in by_id.items():
        row["best_match"] = named.get(page_id)
        # The score review-ui's Duplicate confidence is built from: its best match.
        match = best.get(page_id)
        row["duplicate_confidence"] = None if match is None else match["similarity"]
    if best_matches is not None:
        best_matches.update({page_by_id[pid]["page_name"]: match for pid, match in named.items()})

    rows: list[dict[str, Any]] = []
    emitted: set[int] = set()
    for page in pages:
        pid = page["id"]
        if pid in todo and pid in by_id:
            rows.append(by_id[pid])
            emitted.add(pid)
    for page in pages:
        pid = page["id"]
        if pid in emitted or pid not in by_id:
            continue
        if pid in dup_of or pid in partial or pid in contained:
            rows.append(by_id[pid])
    return rows


CARD_BARCODE_MAX_WORDS = 150  # a card's page is short; longer pages are never read for a barcode
SAME_ORDER_SHARE = 0.98  # S5: this share of a short page's words, in order, on a neighbour
FEW_NEW_WORDS = 5  # S6
NOTE_HEADER_EXTRA_WORDS = 3  # S2
MEASUREMENT = re.compile(
    # 2026-11-20 (user): lab units too -- a lab table carried onto a short page ("WBC 6.2
    # x10(3)/mcL 4.5-11.0x10(3)/mcL") is measurements.
    r"(?<![\w.])\d+(?:[.,]\d+)?\s*(?:mg/dl|mmol/l|ng/ml|pg/ml|iu/l|u/l|g/dl|meq/l|mm\s*hg|mmhg|bpm|%|kg|lbs?|°f|°c"
    r"|x\s*10\s*\(?\d+\)?\s*/\s*(?:mcl|ul|µl|l)|(?:cells\s*)?/\s*(?:mcl|ul|µl|hpf|lpf)|fl|pg|ml/min(?:/1\.73\s*m2)?|mosm/kg|mg/l|ug/l|mcg/l|ng/dl)(?![A-Za-z])"
    r"|(?<![A-Za-z])(?:glucose|a1c|hba1c|vitamin\s*[a-z0-9]{1,3}|bmi|blood\s+pressure|bp|pulse|temp(?:erature)?|weight|spo2|o2\s+sat"
    r"|wbc|rbc|hgb|hct|mcv|mch|mchc|rdw|platelets?|sodium|potassium|chloride|creatinine|bun|egfr|calcium)"
    r"\W{0,3}\d", re.IGNORECASE)


def is_short(inputs: "method.PageInputs") -> bool:
    """A short page (2026-11-19, user): text lines, none in the middle of the page
    (contained_page.top_fraction..bottom_fraction, 25%-75%), and no ink there when measured --
    its text sits at the top, at the bottom, or both. No line positions: never short."""
    lines = inputs.lines or []
    cfg = method.canon().raw.get("contained_page") or {}
    top, bottom = float(cfg.get("top_fraction", 0.25)), float(cfg.get("bottom_fraction", 0.75))
    if not lines:
        # Only where the content ends is known: short when it ends in the top band.
        if inputs.content_bottom is None:
            return False
        return inputs.content_bottom <= top and inputs.body_ink is not True
    if any(line.bottom > top and line.top < bottom for line in lines):
        return False
    return inputs.body_ink is not True


def _in_order_share(mine: list[str], theirs: list[str]) -> float:
    """The share of ``mine`` (a page's words) found in the same order in ``theirs``."""
    from difflib import SequenceMatcher

    if not mine or not theirs:
        return 0.0
    matcher = SequenceMatcher(None, mine, theirs, autojunk=False)
    return sum(block.size for block in matcher.get_matching_blocks()) / len(mine)


# The short checks' order (2026-11-28, user; the only order since 2026-11-29)
# (docs/specials/BLANK_JUNK_V2_LOGIC.md): tier 1 strong junk (S-A1 S4, S-A2 S5, S-A3 S6, S-A4 S1,
# S-A5 S2, S-A6 S3), tier 2 keeps (S-K1 S11, S-K2 S12, S-K3 S7, S-K4 S8, S-K5 S9), tier 3 weak junk
# (S-W1 S10, S-W2 S13, S-W3 S16 tiny page, S-W4 S14), then the model.
SHORT_ORDER = method.SHORT_CHECKS[:-1]  # S15 is the "no rule fired" outcome
SHORT_V2_TIER = {"S4": 1, "S5": 1, "S6": 1, "S17": 1, "S1": 1, "S2": 1, "S3": 1, "S11": 2, "S12": 2, "S7": 2, "S8": 2,
                 "S9": 2, "S10": 3, "S13": 3, "S18": 3, "S16": 3, "S14": 3}

# 2026-11-28 (user): a page is compared with its neighbour on one OCR engine, in this order --
# since 2026-12-06 the one same-engine rule (modules/ocr/same_engine.py): Doc Intel, Docling, Tesseract.
from modules.ocr.same_engine import ORDER as SAME_ENGINE_ORDER  # noqa: E402


RETRIEVAL_SHEET = re.compile(r"\b(?:retrieved\s+by|records?\s+retrieval|retrieval\s+(?:request|cover|vendor))\b",
                             re.IGNORECASE)
CARE_TIMELINE_TITLE = re.compile(r"\bcare\s+timeline\b", re.IGNORECASE)
TIMELINE_EVENT = re.compile(r"^\W*\d{1,2}/\d{1,2}(?:/\d{2,4})?\b.{0,12}?\b(?:admitted|discharged|transferred|arrived|"
                            r"departed|admission|discharge)\b", re.IGNORECASE)


def care_timeline_tail(page_lines: list[str], previous_text: str) -> Optional[str]:
    """2026-12-13 (user): the page's first care-timeline event line that the previous page does not
    have, when a "Care Timeline" title is on this page or in the previous page's last 8 lines; else None."""
    previous_lines = [line for line in (previous_text or "").splitlines() if line.strip()]
    titled = any(CARE_TIMELINE_TITLE.search(line) for line in page_lines) or any(
        CARE_TIMELINE_TITLE.search(line) for line in previous_lines[-8:])
    if not titled:
        return None
    seen = {_line_key(line) for line in previous_lines}
    for line in page_lines:
        cells = " ".join(part.strip() for part in line.split("|") if part.strip())
        if TIMELINE_EVENT.search(cells) and _line_key(line) not in seen:
            return cells.strip()
    return None


# 2026-12-16 (user): a document title in a header box -- "Operative Note", "Office Note", "Infusion Billing Report".
# 2026-12-30 (user): singular or plural ("Office Note(s)", "Reports", "Summaries", "Consults").
TITLE_BOX = re.compile(r"(?i)^\W*(?:[A-Za-z/&]+\s+){0,4}(?:notes?|note\(s\)|reports?|summary|summaries|consultations?|"
                       r"consults?)\W*$")
# 2026-12-16 (user: "Wasn't infusion billing report not meant to be Junked?"): a billing / invoice page is never junked
# (every invoice is Main, 2026-12-14), so its title never makes a title box.
BILLING_TITLE = re.compile(r"(?i)\b(?:bill(?:ing)?|invoice|statement|charges?|payments?|account|claims?|financial)\b")
TITLE_BOX_FOOTER_FROM = 0.75  # below this a line is the page's footer


def title_box_page(page_lines: list[str], own_lines: list[str], text: str, *, signed: bool,
                   position: Any = None) -> Optional[str]:
    """The title line of an unsigned short page that ends in a note / report title: the title is the page's last line
    but for its footer (2026-12-16, user: "Note should end with the header and nothing below it except footer..
    should just be for any short"). ``position(line)`` -> the line's top (0-1) or None; a line under the title is
    footer when it sits in the bottom band (FOOTER_FROM) or is a running line (page number, fax / print stamp)."""
    from modules.blank_junk import llm_cases

    if signed or llm_cases.provider_signed(text):
        return None
    for i in range(len(page_lines) - 1, -1, -1):
        line = page_lines[i]
        body = line.strip().strip("#*|").strip()
        top = position(line) if position else None
        if (top is not None and top >= TITLE_BOX_FOOTER_FROM) or running_marker_line(line):
            continue  # footer: below the title is allowed
        if TITLE_BOX.match(body) and len(body.split()) <= 5 and not BILLING_TITLE.search(body):
            return body
        return None  # the last line above the footer is not a title
    return None


HEADER_ONLY_MAX_WORDS = 100  # canon contained_page.repeated_only_max_words


def header_only(pid: int, *, texts: dict[int, str], around: dict[int, tuple[Optional[int], Optional[int]]],
                signed: set[int], engine_texts: Optional[dict[int, dict[str, str]]] = None) -> bool:
    """A page that is only the previous / next page's lines (2026-12-27, user; 56173906_50752705
    page 7): every text line repeats a neighbour (repeated_lines, same OCR engine when both have
    one), at most repeated_only_max_words words, not signed. It goes to the short-page rules even
    when a tall running header ends past the top band or a stray mark leaves ink in the body."""
    if pid in signed:
        return False
    text = texts.get(pid) or ""
    if not text.strip():
        return False
    cfg = method.canon().raw.get("contained_page") or {}
    if len(re.findall(r"[A-Za-z0-9]+", text)) > int(cfg.get("repeated_only_max_words", HEADER_ONLY_MAX_WORDS)):
        return False
    mine_by = (engine_texts or {}).get(pid) or {}
    for other_id in around.get(pid, (None, None)):
        if other_id is None:
            continue
        theirs_by = (engine_texts or {}).get(other_id) or {}
        engine = next((e for e in SAME_ENGINE_ORDER
                       if (mine_by.get(e) or "").strip() and (theirs_by.get(e) or "").strip()), None)
        mine, theirs = (mine_by[engine], theirs_by[engine]) if engine else (text, texts.get(other_id) or "")
        flags = repeated_lines(mine, theirs)
        if flags and all(flags):
            return True
    return False


def llm_cases_signed(text: str) -> bool:
    from modules.blank_junk import llm_cases

    return llm_cases.provider_signed(text)


FRAME_MIN_WORDS = 3  # 2026-12-30 (user): an own line under this many words is no content of its own


def frame_split(pid: int, *, texts: dict[int, str], around: dict[int, tuple[Optional[int], Optional[int]]],
                engine_texts: Optional[dict[int, dict[str, str]]] = None) -> dict[str, Any]:
    """2026-12-30 (user): the page's own lines and its FRAME, the short route's own-lines logic (short_verdict): one
    OCR engine for the page and its neighbours (SAME_ENGINE_ORDER), a line is the FRAME when it is the previous /
    next page's running header / footer (repeated_lines, edges_only), and a placeholder value is no content.
    {"own_lines": [...], "total", "shared_prev", "shared_next"}; the lines stay in memory only (never logged)."""
    prev_id, next_id = around.get(pid, (None, None))
    neighbours = [n for n in (prev_id, next_id) if n is not None]
    mine_by = (engine_texts or {}).get(pid) or {}
    have = [e for e in SAME_ENGINE_ORDER if (mine_by.get(e) or "").strip()]
    shared = [e for e in have if all(((engine_texts or {}).get(n) or {}).get(e, "").strip() for n in neighbours)]
    base_engine = (shared or have or [None])[0]
    base_text = mine_by[base_engine] if base_engine else (texts.get(pid) or "")
    page_lines = [line for line in base_text.splitlines() if _line_key(line)]
    per_side: dict[str, list[bool]] = {}
    for side, other_id in (("prev", prev_id), ("next", next_id)):
        flags = [False] * len(page_lines)
        if other_id is not None:
            theirs_by = (engine_texts or {}).get(other_id) or {}
            if base_engine and (theirs_by.get(base_engine) or "").strip():
                others = [theirs_by[base_engine]]
            else:
                others = [texts.get(other_id) or "", *theirs_by.values()]
            for other_text in others:
                edges = repeated_lines(base_text, other_text, edges_only=True)
                flags = [a or b for a, b in zip(flags, edges)]
        per_side[side] = flags
    own = [line for line, a, b in zip(page_lines, per_side["prev"], per_side["next"])
           if not a and not b and not EMPTY_VALUE_LINE.match(line.strip())]
    return {"own_lines": own, "total": len(page_lines), "shared_prev": sum(per_side["prev"]),
            "shared_next": sum(per_side["next"])}


def frame_counts(frame: dict[str, Any]) -> dict[str, Any]:
    """The numbers of frame_split, no text (staging / votes)."""
    own = frame.get("own_lines") or []
    return {"total": frame.get("total", 0), "own": len(own),
            "own_max_words": max((len(re.findall(r"[A-Za-z0-9]+", line)) for line in own), default=0),
            "shared_prev": frame.get("shared_prev", 0), "shared_next": frame.get("shared_next", 0)}


def short_verdict(
    pid: int,
    *,
    texts: dict[int, str],
    inputs: dict[int, "method.PageInputs"],
    around: dict[int, tuple[Optional[int], Optional[int]]],
    headers: dict[int, tuple[str, ...]],
    signed: set[int],
    repeated: bool,
    words: Any,
    engine_texts: Optional[dict[int, dict[str, str]]] = None,
) -> Optional[dict[str, Any]]:
    """The short page's outcome (2026-11-19, user), or None when the page is not short:
    {"code": a CODE_* (or None: on to the classifier), "rule": "S1".., "why": "..."}.

    The page's own lines (2026-11-21, user): a line is the neighbour's when it is part of a run of
    2+ lines in the same order there, or a single line matching one there in the same band of the
    page (top / middle / bottom; repeated_lines); placeholder values ("None recorded.") are no
    content either.

      SC a document cover sheet: its own lines only label / value fields (Date, Type, Subject,
         Approved By, Comments ...), 3+, one naming the document -> Junk / Cover Page
      SH (2026-11-23, user) nothing but a running header / footer: every OCR line in the header or
         footer band, each a running line (page number, fax header, Patient / DOB / Visit labels,
         dates, times, numbers, at most 2 other words), no signature / provider / credentials ->
         Junk / Others
      S1 the previous page ends in a Progress Note header: in its bottom third, one of its last
         3 headers -> Main (this page carries that section on) -- only with 2+ words of its own
      S2 a Progress Note header and 3+ other words on the page -> Main
      SF a fax routing block (a fax number and a To / Attn / From line), no note content ->
         Junk / Letter/Fax, even with a provider on it (2026-11-19, user)
      S3 an Electronic Signature, or a provider, not repeated on the previous / next page -> Main
      S4 its content is measurements, doses or ICD codes -> Main
      S5 98% of its words, in order, on the previous or next page -> Junk / Others
      S6 (2026-11-20 / 21, user) each line is removed when it matches a line of the previous or
         next page (each pair on the same OCR engine: Doc Intel vs Doc Intel, else Docling vs
         Docling), and so are the page's own section headers; the unique words left, dates and
         numbers left out: 1 or none -> Junk / Others; only a title or header words -> Junk /
         Others; 2-4 -> Main; 5+ -> the classifier
      otherwise the classifier decides."""
    from modules.blank_junk import evidence, pn_headers

    own = inputs.get(pid)
    if own is None:
        return None
    if not is_short(own) and not header_only(pid, texts=texts, around=around, signed=signed,
                                             engine_texts=engine_texts):
        return None
    # A handwritten (> 30%) or visual page keeps its own keeps (HW, R3V): OCR words of handwriting
    # or a picture say little about what the page adds.
    hw_limit = float(method.canon().raw["handwritten_veto"]["min_handwritten_area_pct"])
    if (own.hw_area_pct is not None and own.hw_area_pct > hw_limit) or own.document_type == "visual":
        return None
    text = texts.get(pid) or ""
    prev_id, next_id = around.get(pid, (None, None))
    # 2026-11-23 (user): a "Financials" / "Financial Summary" page is Junk: the method's RF decides
    # it, not the short page's keeps.
    if method.financial_heading(text, own.headings):
        return None

    neighbours = [n for n in (prev_id, next_id) if n is not None]

    def pair(other_id: int) -> tuple[str, str]:
        """This page's and the neighbour's text from the same OCR engine, the first both read in
        SAME_ENGINE_ORDER (Doc Intel, Docling, Tesseract; 2026-12-06), else the best text of each."""
        mine_by, theirs_by = (engine_texts or {}).get(pid) or {}, (engine_texts or {}).get(other_id) or {}
        for engine in SAME_ENGINE_ORDER:
            if (mine_by.get(engine) or "").strip() and (theirs_by.get(engine) or "").strip():
                return mine_by[engine], theirs_by[engine]
        return text, texts.get(other_id) or ""

    def same_engine(other_id: int) -> bool:
        mine_by, theirs_by = (engine_texts or {}).get(pid) or {}, (engine_texts or {}).get(other_id) or {}
        return any((mine_by.get(e) or "").strip() and (theirs_by.get(e) or "").strip()
                   for e in SAME_ENGINE_ORDER)

    checks: list[dict[str, Any]] = []

    def step(name: str) -> None:
        """2026-11-28 (user): each short-page check in order, for blank_junk.json."""
        if checks and checks[-1]["result"] == "checking":
            checks[-1]["result"] = "no"
        checks.append({"check": name, "result": "checking"})

    def out(code: Optional[int], rule: str, why: str, margin: Optional[float] = None) -> dict[str, Any]:
        """The outcome, with its evidence (2026-11-21, user): ``margin`` how far past the rule's cut
        (evidence.py), and the support -- both neighbours compared or one, the same OCR engine
        on both sides, and for a Junk verdict the share of its lines that are the neighbours'
        (for Main, the share that are its own)."""
        support: dict[str, Optional[float]] = {
            "neighbours_compared": len(neighbours) / 2 if neighbours else None,
            "same_ocr_engine": (sum(1 for n in neighbours if same_engine(n)) / len(neighbours))
                               if neighbours and engine_texts else None,
        }
        if page_lines and code is not None:
            theirs_share = sum(theirs_flags) / len(page_lines)
            support["lines_theirs" if code != CODE_MAIN else "lines_own"] = (
                theirs_share if code != CODE_MAIN else 1.0 - theirs_share)
        rule = method.SHORT_IDS.get(rule, rule)  # 2026-11-28 (user): S1 ... S15
        if code is None:
            step("S15")
        if checks and checks[-1]["result"] == "checking":
            checks[-1]["result"] = f"fired: {why}" if code is not None else f"to the model: {why}"
        return {"code": code, "rule": rule, "why": why, "checks": checks,
                "evidence": {"margin": None if margin is None else round(float(margin), 4), "support": support}}
    # 2026-11-20 (user): the page's own stage 6 section headers ("EKG/Stress Test") are not
    # content: a line that is one of them (or only its words) is removed too.
    heading_texts = [str(h) for h in (own.headings or ())] + [str(h) for h in headers.get(pid) or ()]
    heading_keys = {_line_key(h) for h in heading_texts if _line_key(h)}
    heading_words = set().union(*(unique_words(h) for h in heading_texts)) if heading_texts else set()

    def a_heading(line: str) -> bool:
        key = _line_key(line)
        return key in heading_keys or (bool(heading_words) and set(unique_words(line)) <= heading_words)

    # The page's own lines (2026-11-21, user): not the previous / next page's (repeated_lines:
    # a running header / footer in the same band, or a block carried over), not a placeholder
    # value ("None recorded."). Measured on every text of the neighbours (each OCR engine).
    # 2026-11-23 (user): compared on the same OCR engine -- the page's Docling lines against the
    # neighbour's Docling text, else Doc Intel against Doc Intel (``pair``); only when the two have
    # no engine in common, the page's best text against every text of the neighbour.
    mine_by = (engine_texts or {}).get(pid) or {}
    # 2026-11-28 (user): one engine for the page and both neighbours -- the first in
    # SAME_ENGINE_ORDER they all have (Tesseract always), else the page's first.
    have = [e for e in SAME_ENGINE_ORDER if (mine_by.get(e) or "").strip()]
    shared = [e for e in have if all(((engine_texts or {}).get(n) or {}).get(e, "").strip() for n in neighbours)]
    base_engine = (shared or have or [None])[0]
    base_text = mine_by[base_engine] if base_engine else text
    page_lines = [line for line in base_text.splitlines() if _line_key(line)]
    theirs_flags = [False] * len(page_lines)
    # 2026-12-05 (user, page 28 "Visit Diagnoses"): the running header / footer only, matched
    # from the page's edges. A block repeated in the middle of a neighbour (Epic reprints a
    # visit's diagnoses on each of its notes) is the page's own content for the tier-1 rules and
    # the keeps; S18 (tier 3, after the keeps) junks a page whose own lines are all such a block.
    edge_flags = [False] * len(page_lines)
    for other_id in neighbours:
        theirs_by = (engine_texts or {}).get(other_id) or {}
        if base_engine and (theirs_by.get(base_engine) or "").strip():
            others = [theirs_by[base_engine]]
        else:
            others = [texts.get(other_id) or "", *theirs_by.values()]
        for other_text in others:
            flags = repeated_lines(base_text, other_text, own, inputs.get(other_id))
            theirs_flags = [a or b for a, b in zip(theirs_flags, flags)]
            edges = repeated_lines(base_text, other_text, own, inputs.get(other_id), edges_only=True)
            edge_flags = [a or b for a, b in zip(edge_flags, edges)]
    own_lines = [line for line, theirs in zip(page_lines, edge_flags)
                 if not theirs and not EMPTY_VALUE_LINE.match(line.strip())]
    block_lines = [line for line, theirs, edge in zip(page_lines, theirs_flags, edge_flags)
                   if theirs and not edge and not EMPTY_VALUE_LINE.match(line.strip())]
    repeated_keys = [_line_key(line) for line, theirs in zip(page_lines, edge_flags) if theirs]
    own_words = set().union(*(_plain_words(line) for line in own_lines if not a_heading(line))) if own_lines else set()

    def added_over_previous() -> set[str]:
        """2026-11-23 (user): the words this page adds of its own -- its lines that are not the
        previous page's (repeated_lines, Docling vs Docling by ``pair``), not its section headings and
        not a running header / footer line; their words without dates and numbers."""
        if prev_id is None:
            return set()
        mine_text, prev_text = pair(prev_id)
        mine_lines = [line for line in mine_text.splitlines() if _line_key(line)]
        flags = repeated_lines(mine_text, prev_text, own, inputs.get(prev_id))
        kept = [line for line, theirs in zip(mine_lines, flags)
                if not theirs and not EMPTY_VALUE_LINE.match(line.strip()) and not a_heading(line)
                and not running_marker_line(line)]
        return set().union(*(_plain_words(line) for line in kept)) if kept else set()

    added = added_over_previous()
    unsigned = pid not in signed and not own.provider and not method.CREDENTIAL.search(text)
    own_text = "\n".join(own_lines)
    repeated_joined = _joined(repeated_keys)
    own_headings = tuple(h for h in own.headings or ()
                         if not _line_on(_line_key(str(h)), set(repeated_keys), repeated_joined))

    # 2026-12-13 (user: "Still marked junk"; 65242907_55368110 pages 32 and 52): a care timeline carried
    # over -- an event line of its own ("06/10 Discharged 1612") under a "Care Timeline" title on this
    # page or at the foot of the previous one -- is the note's content: Main, before every junk rule
    # (the words of "Discharged" are on the previous page's "Admission (Discharged) on ...").
    # 2026-12-14 (user: "Just something related to retrieval primarily or cover pages and all will be junk";
    # 66945142_55331561 page 34): a short records-retrieval sheet ("Retrieved by Scanning Sherpas", the patient's
    # name / DOB / provider under it) is Junk / Cover Page, before every keep.
    def carried_section(lines: list[str]) -> Optional[tuple[str, str]]:
        if prev_id is None:
            return None
        prev_text = texts.get(prev_id) or ""
        prev_lines = [line for line in prev_text.splitlines() if line.strip()]
        seen = {_line_key(line) for line in prev_lines}
        new = [line for line in lines if _line_key(line) and _line_key(line) not in seen
               and not running_marker_line(line) and re.search(r"[A-Za-z]{3}", line)]
        if not new:
            return None
        if any(CARE_TIMELINE_TITLE.search(line) for line in prev_lines[-8:]):
            return "Care Timeline", new[0].strip()
        found = pn_headers.header_lines(prev_text, headers.get(prev_id) or ())
        positioned = [(i, line, section) for i, line, section in found if i >= 0][-1:]
        prev_inputs = inputs.get(prev_id)
        for i, line, section in positioned:
            low = _line_position(prev_inputs, line)
            if low is None and prev_lines:
                low = (i + 1) / max(1, len(prev_text.splitlines()))
            if low is not None and low >= 2 / 3:
                return section, new[0].strip()
        # 2026-12-20 (user: 52745472_45728400 page 7, "Neurocognitive disorder" under page 6's boxed "Visit Diagnoses":
        # "Why is this page junked ... given Visit Diagnoses in previous"): a section header in a box comes through as
        # a table cell ("| Visit Diagnoses |"), which header_lines does not count. One of the previous page's last 3
        # lines (and its running footer) that is a boxed section name -- a table cell alone on its line -- carries on.
        for line in reversed(prev_lines[-4:]):
            cells = [c.strip() for c in line.split("|") if c.strip()]
            if "|" not in line or len(cells) != 1:
                continue
            bare = pn_headers._LIST_ITEM.sub("", cells[0]).strip().rstrip(":").strip()
            section = pn_headers.section_of(bare) if bare else None
            if section:
                return section, new[0].strip()
        return None

    retrieval = RETRIEVAL_SHEET.search(text)
    if retrieval:
        step("SVa")
        return out(method.CODE_COVER_PAGE, "SVa", f"records-retrieval sheet ('{retrieval.group(0)}') -> Junk / Cover Page", 1.0)
    # 2026-12-15 (user: "Note not downloaded in short page with electronic signature is also junk"): a placeholder
    # for a note not in the chart is junk, its signature line notwithstanding.
    missing = method.note_not_here(text)
    if missing:
        step("SVb")
        return out(method._junk_code("Others"), "SVb", f"placeholder for a note not in the chart ('{missing}') -> Junk / Others", 1.0)
    # 2026-12-15 (user: "word advantmed is a junk word ... will make it junk"): the records vendor's page, short too.
    if method.vendor_page(text):
        step("SVc")
        return out(method._junk_code("Record Request/Transmittal"), "SVc",
                   "the records vendor's page ('Advantmed') -> Junk / Record Request/Transmittal", 1.0)
    # 2026-12-30 (user): a records vendor's release page ("download your records", "record locator" ...).
    release = method.vendor_release(text)
    if release:
        step("SVc")
        return out(method._junk_code("Record Request/Transmittal"), "SVc",
                   f"records vendor's release page ('{release}') -> Junk / Record Request/Transmittal", 1.0)
    # 2026-12-30 (user): a covering / transmittal letter with no clinical content, before the signature / provider
    # keep (S11).
    letter = method.covering_letter(own)
    if letter:
        step("SL")
        return out(method.CODE_LETTER_FAX, "SL", f"covering letter ('{letter}') -> Junk / Letter/Fax", 1.0)
    # 2026-12-30 (user: "Printed by provider Credentials -> Junk"): only a print stamp.
    stamp = method.print_stamp_only(text, own.frame)
    if stamp and not own.patient_signed:
        step("SP")
        return out(CODE_OTHERS, "SP", f"only a print stamp ('{stamp}') -> Junk / Others", 1.0)
    # 2026-12-16 (user: "page having a headerbox with Operative Note or Office Note and header and then blank. Marked as
    # Junk -> Sent for test"; "this should be marked Cover"; "Note should end with the header and nothing below it except
    # footer"): an unsigned short page whose last line above the footer is a note / report title -> Junk / Cover Page;
    # the blank / junk LLM checks it is a cover (bj_title_cover).
    titled = title_box_page(page_lines, own_lines, text, signed=pid in signed,
                            position=lambda line: _line_position(own, line))
    if titled:
        step("SX")
        return out(method.CODE_COVER_PAGE, "SX", f"title box '{titled[:60]}' over a blank page -> Junk / Cover Page", 1.0)
    # 2026-12-30 (user): a filled section bar ("Encounters and Procedures" + a subtitle) -- at most 2 own lines, each
    # 6 words or fewer -- under a header that repeats on the next page.
    bar = method.title_bar_cover(own.frame, signed=pid in signed or llm_cases_signed(text))
    if bar:
        step("SX")
        return out(method.CODE_COVER_PAGE, "SX", f"section bar '{bar}' under the running header -> Junk / Cover Page", 1.0)
    timeline = care_timeline_tail(page_lines, texts.get(prev_id) or "" if prev_id is not None else "")
    if timeline:
        step("ST")
        return out(CODE_MAIN, "ST", f"care timeline carried over ('{timeline[:60]}') -> Main", 1.0)
    # 2026-12-15 (user: "Care timeline in previous page for short page.. same with care time overflow by 1 line..
    # like previous page last header"; 65236163_55150200 page 26 "Trauma Documentation End", 65269618_55449873
    # page 59 under "Visit Diagnoses"): the previous page ends in a section (its last header in its bottom third,
    # or a Care Timeline title in its last 8 lines) and this page has a line of its own that the previous page
    # does not have -- even one line whose words are all on the previous page -- the box runs on: Main, before
    # every junk rule (S1 needed 2+ new words).
    carried = carried_section(own_lines)
    if carried:
        step("S1")
        section, line = carried
        return out(CODE_MAIN, "S1", f"the previous page ends in its '{section}' section and this page carries "
                                    f"'{line[:60]}' on -> Main", 1.0)

    # 2026-12-16 (user: "pblank = 100% not taken care of"; a short page with a provider's name and the member's, kept
    # by S11 at model p(blank) 100%; "p(blank) > 99.5% = Yes (Blank)"): the model's p(blank) over
    # low_content.model_blank_is_blank_above (99.5%) makes a short page Blank, before its keeps -- unless it is signed.
    _, _, p_blank = method._model_probs(own)
    blank_at = float((method.canon().raw.get("low_content") or {}).get("model_blank_is_blank_above", 0.995))
    if p_blank is not None and p_blank > blank_at and pid not in signed:
        step("RB")
        return out(CODE_BLANK, "RB", f"model p(blank) {p_blank:.1%} > {blank_at:.1%} -> Blank", 1.0)

    # 2026-11-28 (user, Blank / Junk v2): each check is its own function; v1 runs them in today's
    # order (first that fires decides), v2 in tiers -- strong junk, keeps, weak junk, then the model.
    def check_S1() -> Optional[dict[str, Any]]:
        # SC (2026-11-21, user): a document cover sheet -- "Document Details / Date: / Type: EKG /
        # Subject: EKG / Approved By: / Comments: No", nothing else of its own -> Junk / Cover Page.
        fields = cover_sheet_fields(own_lines)
        if fields:
            field_lines = sum(1 for line in own_lines if META_FIELD.match(line.strip().strip("#*|").strip()))
            margin = evidence.past_cut(len(fields), META_MIN_FIELDS - 1, META_MIN_FIELDS + 3) * field_lines / max(1, len(own_lines))
            return out(method.CODE_COVER_PAGE, "SC", f"document cover sheet ({', '.join(fields)}) -> Junk / Cover Page", margin)
        # SE (2026-11-21, user): "End of Report" is all the page has of its own (the running header and
        # footer aside) -> Junk / Cover Page, as pass 1's R1E on a page of few words.
        return None

    def check_S2() -> Optional[dict[str, Any]]:
        report_end = [line for line in own_lines if method.END_OF_REPORT.search(line)]
        if report_end and all(method.END_OF_REPORT.search(line) or a_heading(line) for line in own_lines):
            return out(method.CODE_COVER_PAGE, "SE", f"'{report_end[0].strip()}' is all of its own -> Junk / Cover Page", 1.0)

        # SN (2026-11-23, user): its only content of its own is a pointer to another page ("Content on
        # next page", "Continued on the following page", "See next page") -> Junk / Others.
        return None

    def check_S3() -> Optional[dict[str, Any]]:
        pointers = [line for line in own_lines if NEXT_PAGE_NOTE.search(line)]
        if pointers and all(NEXT_PAGE_NOTE.search(line) or a_heading(line) or running_marker_line(line) for line in own_lines):
            return out(CODE_OTHERS, "SN", f"'{pointers[0].strip()[:60]}' is all of its own -> Junk / Others", 1.0)
        # SH (2026-11-23, user): nothing but a running header and footer -- every text line at the
        # page's top or bottom edge, each a running line (a page number, a fax header, "Patient: /
        # DOB: / Visit:" labels, a date / time, a number) -- and no signature, provider or credentials:
        # Junk / Others, before the keeps that a date on it would otherwise trigger (S1S, S6).
        # SB (2026-11-28, user): a blank page with only its header / footer -- every OCR line in the
        # header or footer band, at most EDGE_BLANK_MAX_LINES at the top and at the bottom, each a
        # running line or repeated on the previous / next page -- is Blank, not Junk.
        return None

    def check_S4() -> Optional[dict[str, Any]]:
        blank_edge = edge_blank(own, page_lines, theirs_flags)
        if blank_edge and unsigned:
            return out(CODE_BLANK, "SB", f"only a header / footer ({blank_edge}) -> Blank", 1.0)
        return None

    def check_S5() -> Optional[dict[str, Any]]:
        edge = edge_only(own, text)
        if edge and unsigned:
            # 2026-12-12 (user; overhaul doc stage 3): a header page empty below its header band is a
            # cover (Junk / Cover Page), not Others.
            return out(method.CODE_COVER_PAGE, "SH", f"only a running header / footer at the page edges ({edge}) -> Junk / Cover Page", 1.0)
        # S1: the previous page's last headers, one of its last 3 in its bottom third -- for a page
        # with content of its own (2026-11-21, user: a page with only the running header and the
        # page number carries nothing on).
        # 2026-11-23 (user): carrying a section on needs 2+ words the previous page does not have.
        return None

    def check_S6() -> Optional[dict[str, Any]]:
        # SR (2026-11-28, user): every line of the page is the previous / next page's (its running
        # header and footer, however many lines) -- nothing of its own -> Junk / Others. A provider or
        # date in that header / footer does not keep it, nor (2026-11-29, user) an Electronic Signature:
        # every line being the neighbour's, its signature line is the neighbour's too.
        if page_lines and all(edge_flags):
            return out(CODE_OTHERS, "SR", f"all {len(page_lines)} lines are on the previous / next page "
                                          "(running header / footer only) -> Junk / Others", 1.0)
        return None

    def check_S17() -> Optional[dict[str, Any]]:
        # S-A9 (2026-11-29, user): the previous / next page's header block plus a title bar
        # ("Scanned Administrative Forms") -- 3+ lines shared with a neighbour, and of its own nothing
        # or one title-like line. Not with its own Electronic Signature or a handwritten region; a
        # date, name or provider inside the shared header never keeps it.
        cfg = _short_canon().get("header_plus_title") or {}
        least = int(cfg.get("min_shared_lines", 3))
        shared = sum(edge_flags)
        if shared < least or (pid in signed and not repeated) or method.handwriting_found(own.hw_area_pct):
            return None
        left = [line for line in own_lines if not running_marker_line(line)]
        if len(left) > 1 or (left and not header_title_line(left[0], cfg)):
            return None
        what = "and a title" if left else "and nothing else"
        return out(CODE_OTHERS, "S17", f"{shared} lines shared with the previous / next page {what} -> Junk / Others",
                   evidence.past_cut(shared, least - 1, least + 4))

    def check_S7() -> Optional[dict[str, Any]]:
        if prev_id is not None and len(added) >= ADDED_WORDS_TO_CARRY:
            prev_text = texts.get(prev_id) or ""
            prev_lines = [line for line in prev_text.splitlines() if line.strip()]
            found = pn_headers.header_lines(prev_text, headers.get(prev_id) or ())
            positioned = [(i, line, section) for i, line, section in found if i >= 0][-3:]
            prev_inputs = inputs.get(prev_id)
            for i, line, section in positioned:
                low = _line_position(prev_inputs, line)
                if low is None and prev_lines:
                    low = (i + 1) / max(1, len((prev_text or "").splitlines()))
                if low is not None and low >= 2 / 3:
                    margin = (evidence.past_cut(low, 2 / 3, 1.0) + evidence.past_cut(len(own_words), 1, 10)) / 2
                    return out(CODE_MAIN, "S1", f"the previous page ends in its '{section}' section "
                                                f"({low:.0%} down the page): this page carries it on -> Main", margin)
        # S1S (2026-11-21, user): the previous page ends in a signature ("Signed By ...", "Signed",
        # "Electronically signed") and this page's own text is its signer and date ("Rajinder Grover
        # on 7/30/2025 at 1:12 PM"): the signature carries on -> Main.
        # 2026-11-23 (user): the date must be on a line of its own content, not in a running header /
        # footer ("Patient: ... DOB: ... Visit: 06/02/2025 Page: 3" is no signer carried over).
        return None

    def check_S8() -> Optional[dict[str, Any]]:
        if prev_id is not None and len(added) >= ADDED_WORDS_TO_CARRY and any(
                method.ANY_DATE.search(line) and not running_marker_line(line) for line in own_lines):
            prev_tail = [line for line in (texts.get(prev_id) or "").splitlines() if line.strip()][-SIGNATURE_TAIL_LINES:]
            signing = next((line for line in prev_tail if SIGNATURE_LINE.search(line)), None)
            if signing is not None:
                at = prev_tail.index(signing)
                return out(CODE_MAIN, "S1S", "the previous page ends in a signature and this page carries its signer / "
                                             "date on -> Main", evidence.past_cut(at, 0, len(prev_tail) - 1))
        # S2: its own Progress Note header and 3+ other words -- on its own lines only (2026-11-20,
        # user: a running "Labs (continued)" header repeated from the previous page is not the page's).
        return None

    def check_S9() -> Optional[dict[str, Any]]:
        sections = pn_headers.sections_on(own_text, own_headings)
        if sections:
            other = [w for w in re.findall(r"[a-z]+", own_text.lower())
                     if len(w) > 1 and w not in pn_headers.header_words(own_text, own_headings)]
            if len(other) >= NOTE_HEADER_EXTRA_WORDS:
                return out(CODE_MAIN, "S2", f"'{sections[0]}' header and {len(other)} other words -> Main",
                           evidence.past_cut(len(other), NOTE_HEADER_EXTRA_WORDS - 1, 12))
        # SF (2026-11-19, user): "To: Dr ... Fax: (555) ..." on a short page is fax routing, Junk even
        # with the provider it names; a page with note content (header, ICD codes, doses) is not.
        return None

    def check_S10() -> Optional[dict[str, Any]]:
        routing = method.fax_routing(text)
        if routing and not method.note_content(own):
            labels = len(method.FAX_ROUTING.findall(text)) + len(method.FAX_NUMBER.findall(text))
            return out(method.CODE_LETTER_FAX, "SF", f"fax routing ({routing}) -> Junk / Letter/Fax",
                       evidence.past_cut(labels, 1, 4))
        # S3: an Electronic Signature (not in the same spot nearby) or a provider not on the neighbours.
        return None

    def check_S11() -> Optional[dict[str, Any]]:
        if pid in signed and not repeated:
            # The signature was compared on both neighbours or one.
            return out(CODE_MAIN, "S3", "Electronic Signature, not repeated on the previous / next page -> Main",
                       len(neighbours) / 2 if neighbours else None)
        # The provider: 2026-11-19 (user), like the signature -- a provider printed in the same spot
        # (region and name) on the previous / next page is a running line, not this page's own.
        # Without a provider position, a provider the neighbours do not have at all.
        neighbour_inputs = [inputs.get(n) for n in (prev_id, next_id) if n is not None]
        # 2026-11-29 (user): a "Provider:" field inside a document details box is not the page's
        # provider (the box names who the document was filed under).
        if own.provider and provider_in_cover_box(own_lines):
            return None
        # 2026-12-30 (user): a "Dear <name>" addressee, or the name in a "Printed by" stamp, is not the page's provider.
        if own.provider and pid not in signed and (method.addressee_only_provider(text)
                                                   or method.print_stamp_only(text, own.frame)):
            return None
        if own.provider:
            if own.provider_spot is not None:
                repeated_provider = any(same_spot(own.provider_spot, getattr(n, "provider_spot", None)) for n in neighbour_inputs)
            else:
                repeated_provider = any(getattr(n, "provider", False) for n in neighbour_inputs)
            if not repeated_provider:
                # Compared by position (the box) or by name only.
                return out(CODE_MAIN, "S3", "provider name / credentials, not in the same spot on the previous / "
                                            "next page -> Main", 1.0 if own.provider_spot is not None else 0.5)
        # S4: measurements, doses or ICD codes -- on its own lines (2026-11-20, user).
        return None

    def check_S12() -> Optional[dict[str, Any]]:
        from dataclasses import replace as _replace

        found = (method.medication_doses(own_text)
                 or (" / ".join(method.lab_result_words(_replace(own, text=own_text)) or []) or None)
                 or ("ICD-10 codes" if method.ICD10_CODE.search(own_text) else None)
                 or ("measurements" if len(MEASUREMENT.findall(own_text)) >= 2 else None))
        if found:
            hits = (len(MEASUREMENT.findall(own_text)) + len(method.ICD10_CODE.findall(own_text))
                    + len(re.findall(r"\d\s*(?:mg|mcg|ml|units?)\b", own_text, re.IGNORECASE)))
            return out(CODE_MAIN, "S4", f"its content is {found} -> Main", evidence.past_cut(hits, 1, 6))
        return None

    def check_S13() -> Optional[dict[str, Any]]:
        # S5: the same words in the same order on a neighbour.
        for other_id in neighbours:
            mine_text, other_text = pair(other_id)
            share = _in_order_share(re.findall(r"[a-z0-9]+", mine_text.lower()),
                                    re.findall(r"[a-z0-9]+", other_text.lower()))
            if share >= SAME_ORDER_SHARE:
                return out(CODE_OTHERS, "S5", f"{share:.0%} of its words, in order, are on the page "
                                              f"{'before' if other_id == prev_id else 'after'} -> Junk / Others",
                           evidence.past_cut(share, SAME_ORDER_SHARE, 1.0))
        # S6 (2026-11-20, user): what it adds. Each line of the page is removed only when the whole
        # line matches a line of the previous or next page exactly (each pair on one OCR engine); the
        # words of the lines left are counted.
        return None

    def check_S14() -> Optional[dict[str, Any]]:
        left: Optional[set[str]] = None
        titles_only: list[bool] = []
        removed_headings = False
        for other_id in neighbours:
            mine_text, other_text = pair(other_id)
            mine_lines = [line for line in mine_text.splitlines() if _line_key(line)]
            flags = repeated_lines(mine_text, other_text, own, inputs.get(other_id))
            kept = [line for line, theirs in zip(mine_lines, flags)
                    if not theirs and not EMPTY_VALUE_LINE.match(line.strip())]
            if any(a_heading(line) for line in kept):
                removed_headings = True
                kept = [line for line in kept if not a_heading(line)]
            found = set().union(*(_plain_words(line) for line in kept)) if kept else set()
            left = found if left is None else left & found
            titles_only.append(bool(kept) and all(_title_like(line) for line in kept))
        if left is None:
            lines = [line for line in text.splitlines() if _line_key(line)]
            left = set().union(*(_plain_words(line) for line in lines)) if lines else set()
        if len(left) >= FEW_NEW_WORDS:
            return out(None, "S7", f"{len(left)} words on lines of its own, no short-page rule: the classifier decides")
        header_vocab = pn_headers.header_words(text, own.headings) | set(
            w for h in headers.get(pid) or () for w in re.findall(r"[a-z0-9]+", str(h).lower()))
        # 2026-11-21 (user): dates and numbers are left out of the words counted (above); more than
        # one unique word of its own keeps the page, one or none is junk.
        # The margin: how far the word count is from the cut between 1 (Junk) and 2 (Main); a Junk by
        # header / title words, how far from the classifier's 5.
        junk_margin = evidence.past_cut(len(left), 1.5, 0)
        if not left and removed_headings:
            return out(CODE_OTHERS, "S6", "only section header(s) of its own -> Junk / Others", junk_margin)
        if len(left) <= 1:
            return out(CODE_OTHERS, "S6", f"{len(left)} word(s) of its own (dates and numbers left out) -> Junk / Others",
                       junk_margin)
        if left <= header_vocab:
            return out(CODE_OTHERS, "S6", f"{len(left)} word(s) on lines of its own, all header words -> Junk / Others",
                       evidence.past_cut(len(left), FEW_NEW_WORDS, 0))
        if titles_only and all(titles_only):
            return out(CODE_OTHERS, "S6", f"only a title of its own ({', '.join(sorted(left)[:5])}) -> Junk / Others",
                       evidence.past_cut(len(left), FEW_NEW_WORDS, 0))
        # v2 S-M1: 2-4 words of its own no longer default to Main -- the model decides.
        return out(None, "S7", f"{len(left)} word(s) on lines of its own: the model decides")

    def check_S16() -> Optional[dict[str, Any]]:
        # v2 S-W3 (was pass 1's R2c): a tiny page -- under MIN_TEXT_CHARS characters of text, no
        # provider and no date -> Junk / Others.
        chars = len(re.sub(r"\s", "", text))
        if chars < method.MIN_TEXT_CHARS and not own.provider and not method.ANY_DATE.search(text):
            return out(CODE_OTHERS, "S16", f"tiny page: {chars} characters (< {method.MIN_TEXT_CHARS}) -> Junk / Others",
                       evidence.past_cut(chars, method.MIN_TEXT_CHARS, 0))
        return None

    def check_S18() -> Optional[dict[str, Any]]:
        # S-W5 (2026-12-05, user): every line of its own (the running header / footer aside) is a
        # block repeated on the previous / next page, and no keep fired -> Junk / Others.
        if block_lines and len(block_lines) == len(own_lines):
            return out(CODE_OTHERS, "S18", f"its {len(block_lines)} own line(s) are repeated as a block on the "
                                           "previous / next page -> Junk / Others",
                       evidence.past_cut(len(block_lines), 1, 4))
        return None

    sequence = SHORT_ORDER
    table = {name: fn for name, fn in locals().items() if name.startswith("check_S")}
    for name in sequence:
        step(name)
        result = table[f"check_{name}"]()
        if result is not None:
            return result
    return out(None, "S15", "no short-page rule fired: the model decides")


# A page number in a line ("Page 13", "Page 2 of 4", "pg. 3", "13 of 20"): it changes on every
# page, so it is left out when lines are compared (2026-11-20, user: a footer "Printed on ...
# Page 13" is page 12's "... Page 12").
PAGE_NUMBER_IN_LINE = re.compile(r"\b(?:page|pg)\.?\s*[:#]?\s*\d+(?:\s*(?:of|/)\s*\d+)?\b|\b\d+\s+of\s+\d+\b", re.IGNORECASE)


# SN (2026-11-23, user): a line pointing to another page, with at most a few words around it.
NEXT_PAGE_NOTE = re.compile(
    r"(?i)^\W*(?:\(?\s*)?(?:(?:the\s+)?(?:content|contents|text|report|note|results?|document|form|information)s?\s+)?"
    r"(?:is\s+|are\s+)?(?:continued|continues|continue|cont'?d?\.?|see|please\s+see|refer\s+to|turn\s+to|"
    r"(?:is\s+)?on|(?:printed\s+)?on)\s+(?:on\s+|to\s+)?(?:the\s+)?(?:next|following|reverse|other|back)\s+"
    r"(?:page|side|sheet)s?\W*$"
    r"|^\W*(?:please\s+)?turn\s+over\W*$|^\W*p\.?t\.?o\.?\W*$"
    r"|^\W*\(?\s*continued\s*\)?\W*$"
    r"|^\W*(?:content|contents|text)\s+(?:on|in)\s+(?:the\s+)?(?:next|following)\s+page\W*$")


# SH (2026-11-23): a running header / footer line -- page numbers, fax headers, patient labels.
RUNNING_LABEL = re.compile(
    r"(?i)\b(?:patient(?:\s+name)?|pt|name|dob|d\.o\.b|birth\s*date|mrn|med\s*rec|acct|account|fin|visit|"
    r"encounter|enc|from|to|fax|printed|print\s+date|received|sent|page|pg)\b\s*[:#.]?")
TIME_OF_DAY = re.compile(r"(?i)\b\d{1,2}:\d{2}(?::\d{2})?\s*(?:am|pm)?\b")
RUNNING_FREE_WORDS = 2  # words a running line may carry besides its labels (a name, a time zone)
STAMP_FREE_WORDS = 6  # a fax / print stamp (page number + date or time) also carries its sender


def running_line(line: str) -> bool:
    """A line of a running header / footer: its labels, dates, times and numbers out, leave at
    most RUNNING_FREE_WORDS (a patient's name, "PDT"); a fax / print stamp -- a page number with a
    date or time -- at most STAMP_FREE_WORDS (the sender's name)."""
    stamp = bool(PAGE_NUMBER_IN_LINE.search(line or "")) and bool(
        method.ANY_DATE.search(line or "") or TIME_OF_DAY.search(line or ""))
    text = PAGE_NUMBER_IN_LINE.sub(" ", line or "")
    text = method.ANY_DATE.sub(" ", text)
    text = TIME_OF_DAY.sub(" ", text)
    text = RUNNING_LABEL.sub(" ", text)
    words = [w for w in re.findall(r"[A-Za-z]+", text) if len(w) > 1]
    return len(words) <= (STAMP_FREE_WORDS if stamp else RUNNING_FREE_WORDS)


def running_marker_line(line: str) -> bool:
    """A running header / footer line by its content alone (no position): a running line that
    carries a page number or a running label (Patient / DOB / Visit / Printed / Fax ...). A short
    content line ("Hypertension", "Dr Grover 7/30/2025") is not one."""
    return running_line(line) and bool(PAGE_NUMBER_IN_LINE.search(line or "") or RUNNING_LABEL.search(line or ""))


EDGE_BLANK_MAX_LINES = 2  # SB: lines at the top, and at the bottom, of a header / footer-only blank page


def edge_blank(page: Optional["method.PageInputs"], lines: list[str], theirs: list[bool]) -> Optional[str]:
    """SB (2026-11-28, user): every OCR line of the page sits in its header band (top) or footer
    band (bottom), at most EDGE_BLANK_MAX_LINES in each, and every text line is a running line with
    a page number or running label (running_marker_line) or one the previous / next page repeats
    (``theirs``). The measured line positions decide;
    without them, no verdict. Returns a short description."""
    if page is None or not page.lines or not lines:
        return None
    zones = method.canon().raw["zones"]
    header, footer = float(zones["header_band"]), float(zones["footer_band"])
    if not all(line.top < header or line.bottom > 1.0 - footer for line in page.lines):
        return None
    top = sum(1 for line in page.lines if line.top < header)
    bottom = len(page.lines) - top
    # 2026-12-30 (user): any number of edge lines when EVERY one repeats on a neighbour (two stacked headers: a fax
    # header over an EHR print header).
    if (top > EDGE_BLANK_MAX_LINES or bottom > EDGE_BLANK_MAX_LINES) and not all(theirs):
        return None
    # A running line needs its page number or running label (Patient / DOB / Page / Printed / Fax):
    # "DME Orders / None recorded." is a section with nothing in it, not a header.
    if not all(flag or running_marker_line(line) for line, flag in zip(lines, theirs)):
        return None
    return f"{top} line(s) at the top, {bottom} at the bottom"


def edge_only(page: Optional["method.PageInputs"], text: str) -> Optional[str]:
    """SH: every OCR line of the page sits in its header band (top) or footer band (bottom) and
    every text line is a running line, with at least one page number / label among them. The
    measured line positions decide; without them, no verdict. Returns a short description."""
    if page is None or not page.lines:
        return None
    zones = method.canon().raw["zones"]
    header, footer = float(zones["header_band"]), float(zones["footer_band"])
    if not all(line.top < header or line.bottom > 1.0 - footer for line in page.lines):
        return None
    lines = [line for line in (text or "").splitlines() if _line_key(line)]
    if not lines or not all(running_line(line) for line in lines):
        return None
    if not any(PAGE_NUMBER_IN_LINE.search(line) or RUNNING_LABEL.search(line) for line in lines):
        return None
    top = sum(1 for line in page.lines if line.top < header)
    return f"{top} line(s) at the top, {len(page.lines) - top} at the bottom"


def _plain_words(line: str) -> set[str]:
    """A line's unique words without its dates and numbers (2026-11-21, user)."""
    text = method.ANY_DATE.sub(" ", line or "")
    return {w for w in unique_words(text) if not any(ch.isdigit() for ch in w)}


TITLE_SMALL_WORDS = {"of", "and", "the", "for", "to", "in", "on", "a", "an", "or", "by", "with", "&"}


def header_title_line(line: str, cfg: Optional[dict[str, Any]] = None) -> bool:
    """S-A9's title (2026-11-29, user): at most title_max_words (6) words, each capitalised (small
    words aside), no date, number, sign-off word or clinical term (canon
    short.header_plus_title.clinical_terms, or a Progress Note section name)."""
    from modules.blank_junk.pn_headers import clinical_sections_on

    cfg = cfg if cfg is not None else (_short_canon().get("header_plus_title") or {})
    text = re.sub(r"[#*|_=\-]", " ", line or "").strip()
    words = re.findall(r"[A-Za-z']+", text)
    if not words or len(words) > int(cfg.get("title_max_words", 6)) or text.endswith((".", "?", "!", ":")):
        return False
    if re.search(r"\d", text) or method.ANY_DATE.search(text) or method.sign_off_word(text):
        return False
    # The more specific short rules keep theirs: End of Report (S2, Cover Page), a next-page pointer
    # (S3), a label / value field (S1).
    if method.END_OF_REPORT.search(text) or NEXT_PAGE_NOTE.search(text) or META_FIELD.search(text):
        return False
    if not all(w[0].isupper() or w.lower() in TITLE_SMALL_WORDS for w in words):
        return False
    low = " ".join(w.lower() for w in words)
    terms = [str(t).lower() for t in cfg.get("clinical_terms") or ()]
    if any(re.search(rf"(?<![a-z]){re.escape(t)}(?![a-z])", low) for t in terms):
        return False
    return not clinical_sections_on(text, ())


def _title_like(line: str) -> bool:
    """A section title rather than content (2026-11-20, user: "EKG/Stress Test" alone under the
    running header is junk): 1-5 words, no digits, every word capitalised, no sentence end."""
    text = re.sub(r"[#*|]", " ", line or "").strip()
    words = re.findall(r"[A-Za-z0-9']+", text)
    if not 1 <= len(words) <= 5 or re.search(r"\d", text) or text.endswith((".", "?", "!")):
        return False
    return all(word[0].isupper() for word in words)


NUMBER_WORD = re.compile(r"\d+(?:[.,:]\d+)*")


def _joined(keys: Any) -> str:
    """The neighbour's lines (their _line_keys) run together, letters and digits only."""
    return "|" + "|".join(re.sub(r"[^a-z0-9]", "", key) for key in keys) + "|"


def _line_on(key: str, theirs: set[str], joined: Optional[str] = None) -> bool:
    """Is the line (its _line_key) on the neighbour: the same line (spacing aside, 2026-11-29); or
    (2026-11-20, user) the
    same words but one, where both are numbers ("11:43" / "11:44", "0443" / "0442"; not a
    date such as 01/28/26); or, for a line of 3+ words, its text in the neighbour's text with
    only the line breaks different (OCR joined or split the same header lines: "Admit Date:
    n/a Disch Date: n/a Physician: ..." on one line here, four lines there)."""
    if key in theirs:
        return True
    # 2026-11-29 (user): the same line with only the spacing different -- "Electronically Signed
    # ByPeter Hale" there, "Electronically Signed By Peter Hale" here (one OCR ran two words together).
    compact_key = _compact(key)
    if len(compact_key) >= 8 and any(_compact(other) == compact_key for other in theirs):
        return True
    if joined is not None and len(key.split()) >= 3:
        compact = re.sub(r"[^a-z0-9]", "", key)
        if len(compact) >= 8 and compact in joined.replace("|", ""):
            return True
    words = key.split()
    for other in theirs:
        other_words = other.split()
        if len(other_words) != len(words):
            continue
        diff = [(a, b) for a, b in zip(words, other_words) if a != b]
        if len(diff) == 1 and _number_pair(*diff[0]):
            return True
    return _fuzzy_on(key, theirs)


def _short_canon() -> dict[str, Any]:
    return method.canon().raw.get("short") or {}


def _fuzzy_key(key: str) -> str:
    return re.sub(r"\d", "#", key or "")


def _fuzzy_on(key: str, theirs: Any) -> bool:
    """2026-11-29 (user): an OCR-noisy copy of the neighbour's line -- the _line_keys with digits as
    '#' match at canon short.line_match_at (0.85, difflib ratio) or more; lines of at least
    short.line_match_min_chars letters / digits only."""
    from difflib import SequenceMatcher

    cfg = _short_canon()
    at = float(cfg.get("line_match_at", 0.85))
    least = int(cfg.get("line_match_min_chars", 8))
    if at >= 1.0 or len(_compact(key)) < least:
        return False
    mine = _fuzzy_key(key)
    matcher = SequenceMatcher(None, autojunk=False)
    matcher.set_seq2(mine)
    for other in theirs:
        if len(_compact(other)) < least:
            continue
        matcher.set_seq1(_fuzzy_key(other))
        if matcher.real_quick_ratio() >= at and matcher.quick_ratio() >= at and matcher.ratio() >= at:
            return True
    return False


def _line_key(line: str) -> str:
    """A line as compared between pages: lower case, spacing and markup (#, *, |) evened out,
    page numbers left out."""
    text = PAGE_NUMBER_IN_LINE.sub(" page# ", line or "")
    return " ".join(re.sub(r"[#*|]", " ", text).lower().split())


# 2026-11-21 (user): a document cover sheet -- an EHR's "Document Details" page: label / value
# fields only (Date, Type, Subject, Approved By, Comments ...), at least 3, one of them naming
# the document (Type / Document Type / Subject / Category), each value a few words.
# 2026-11-29 (user): an upload details box -- Document Name, Provider, Upload(ed) Date, Size, File
# Name, Pages -- is a cover sheet too (70071191 p20).
META_LABEL = (r"(?:document\s+name|document\s+type|document\s+date|file\s+name|type|subject|category|description"
              r"|approved\s+by|reviewed\s+by|author|created\s+by|status|comments?|received(?:\s+date)?"
              r"|scanned\s+(?:by|date)|uploaded\s+by|uploaded\s+date|upload\s+date|provider|size|pages"
              r"|filed\s+by|date)")
META_FIELD = re.compile(rf"(?:^|(?<=\s)){META_LABEL}\s*:", re.IGNORECASE)
META_NAMING = {"type", "document type", "subject", "category", "document name"}
META_MIN_FIELDS = 3
META_MAX_VALUE_WORDS = 6


def provider_in_cover_box(lines: list[str]) -> bool:
    """A "Provider:" label / value field among the page's own lines that sit in a document details
    box: META_MIN_FIELDS+ label fields on those lines, one naming the document (2026-11-29, user)."""
    labels: list[str] = []
    for line in lines or ():
        body = line.strip().strip("#*|").strip()
        labels += [" ".join(m.group(0).rstrip(": ").lower().split()) for m in META_FIELD.finditer(body)]
    return "provider" in labels and len(labels) >= META_MIN_FIELDS and bool(META_NAMING & set(labels))


# A print stamp line: a date with a time of day ("5/19/2025 7:38 AM"), as a printed record's header or footer.
PRINT_STAMP_LINE = re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:[AP]M)?\b", re.IGNORECASE)


def cover_sheet_fields(lines: list[str]) -> Optional[list[str]]:
    """The labels of a document cover sheet, or None: every line a label / value field (a title
    line aside), 3+ fields, one naming the document, no value over 6 words."""
    labels: list[str] = []
    for line in lines or ():
        body = line.strip().strip("#*|").strip()
        found = list(META_FIELD.finditer(body))
        if not found:
            # 2026-12-14 (user; 70089103_56514439 page 35 "this wasn't junk - similar pages were"): a print
            # header / footer the edge check kept (its time or page number differs page to page) is not content.
            if _title_like(body) or running_marker_line(body) or PRINT_STAMP_LINE.search(body):
                continue
            return None
        if found[0].start() != 0:
            return None
        for k, match in enumerate(found):
            end = found[k + 1].start() if k + 1 < len(found) else len(body)
            if len(re.findall(r"[A-Za-z0-9]+", body[match.end():end])) > META_MAX_VALUE_WORDS:
                return None
            labels.append(" ".join(match.group(0).rstrip(": ").lower().split()))
    if len(labels) >= META_MIN_FIELDS and META_NAMING & set(labels):
        return labels
    return None


# S1S: a signature in the previous page's last lines (its footer included).
SIGNATURE_LINE = re.compile(r"(?i)\b(?:electronically\s+signed|e-?signed|signed\s+by|signed|signature)\b")
SIGNATURE_TAIL_LINES = 4
# S1 / S1S (2026-11-23, user): a page carries the previous page's section or signature on only
# when it adds this many words the previous page does not have (dates and numbers left out).
ADDED_WORDS_TO_CARRY = 2

# 2026-11-21 (user): placeholder values ("None recorded.", "No information", "N/A") are no
# content of the page's own.
EMPTY_VALUE_LINE = re.compile(
    r"^\W*(?:none(?:\s+(?:recorded|documented|reported|noted|on\s+file))?|no\s+(?:information|data|records?)"
    r"(?:\s+(?:available|found|recorded))?|not\s+(?:recorded|documented|available|applicable|on\s+file)"
    r"|n\s*/\s*a|unknown)\W*$", re.IGNORECASE)


def _band(position: Optional[float]) -> Optional[str]:
    """top / middle / bottom of the page (contained_page 25% / 75%), None when unknown."""
    if position is None:
        return None
    cfg = method.canon().raw.get("contained_page") or {}
    top, bottom = float(cfg.get("top_fraction", 0.25)), float(cfg.get("bottom_fraction", 0.75))
    return "top" if position < top else "bottom" if position >= bottom else "middle"


def _line_top(page_inputs: Optional["method.PageInputs"], line: str) -> Optional[float]:
    """Where ``line`` sits on its page (its top, a share of the height): the OCR line with the
    same words, else the OCR line that contains it; None when not found."""
    want = " ".join(re.findall(r"[a-z0-9]+", (line or "").lower()))
    if not want or page_inputs is None or not page_inputs.lines:
        return None
    texts = [(" ".join(re.findall(r"[a-z0-9]+", (o.text or "").lower())), float(o.top)) for o in page_inputs.lines]
    for got, top in texts:
        if got == want:
            return top
    for got, top in texts:
        if got and want in got:
            return top
    return None


def _same_line_keys(key: str, their_keys: list[str]) -> list[int]:
    """The neighbour's lines that are this line: the same key, or the same words but one number."""
    words = key.split()
    found = []
    for j, other in enumerate(their_keys):
        if other == key:
            found.append(j)
            continue
        other_words = other.split()
        if len(other_words) != len(words):
            continue
        diff = [(a, b) for a, b in zip(words, other_words) if a != b]
        if len(diff) == 1 and _number_pair(*diff[0]):
            found.append(j)
    return found


def _number_pair(a: str, b: str) -> bool:
    """Two words that are the same number field: both numbers ("11:43" / "11:44"), or a page
    count with the same total ("30/43" / "31/43"; not a reading such as 120/80 vs 130/85)."""
    if NUMBER_WORD.fullmatch(a) and NUMBER_WORD.fullmatch(b):
        return True
    ma, mb = PAGE_COUNT.fullmatch(a), PAGE_COUNT.fullmatch(b)
    return bool(ma and mb and ma.group(2) == mb.group(2))


PAGE_COUNT = re.compile(r"(\d{1,4})/(\d{1,4})")


def _compact(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key or "")


def _edge_walk(keys: list[str], their_keys: list[str], out: list[bool]) -> None:
    """Mark the page's lines that repeat the neighbour's from one edge, in the same order: the
    page's i-th line from the edge against the neighbour's j-th (a match: the same line, one
    number different, or the same text with the line breaks different -- one line here, several
    there, or the other way round). The first line that does not match ends the run."""
    i = j = 0
    while i < len(keys) and j < len(their_keys):
        key, theirs = keys[i], their_keys[j]
        if _line_on(key, {theirs}):
            out[i] = True
            i, j = i + 1, j + 1
            continue
        mine_c, theirs_c = _compact(key), _compact(theirs)
        step = None
        # One line here, several there.
        for span in range(2, 7):
            if j + span <= len(their_keys) and mine_c and mine_c == "".join(_compact(k) for k in their_keys[j:j + span]):
                step = (1, span)
                break
        # Several lines here, one there.
        if step is None:
            for span in range(2, 7):
                if i + span <= len(keys) and theirs_c and theirs_c == "".join(_compact(k) for k in keys[i:i + span]):
                    step = (span, 1)
                    break
        if step is None:
            return
        for at in range(i, i + step[0]):
            out[at] = True
        i, j = i + step[0], j + step[1]


def repeated_lines(mine_text: str, other_text: str,
                   mine_inputs: Optional["method.PageInputs"] = None,
                   other_inputs: Optional["method.PageInputs"] = None,
                   edges_only: bool = False) -> list[bool]:
    """For each non-empty line of ``mine_text``: is it the neighbour's line (2026-11-21, user)?
    ``edges_only`` (2026-12-05, user): only the running header / footer, from the edges.
    A running header / footer or a block carried over, not the page's own content:
      - a run of 2+ lines that follow each other in the same order on the neighbour, anywhere; or
      - the page's lines from its top edge that repeat the neighbour's from its top, in the same
        order, and likewise from the bottom edge (_edge_walk): the running header and footer.
        "Chronic kidney disease" right under the header there and after "Diagnosis" here is not
        the neighbour's line; nor is a diagnosis that sits in the middle of the neighbour's
        problem list."""
    del mine_inputs, other_inputs  # the order from the edges, not the measured position, decides
    mine = [line for line in (mine_text or "").splitlines() if _line_key(line)]
    their_lines = [line for line in (other_text or "").splitlines() if _line_key(line)]
    keys = [_line_key(line) for line in mine]
    their_keys = [_line_key(line) for line in their_lines]
    pairs = set(zip(their_keys, their_keys[1:]))
    out = [False] * len(mine)
    # Which of the neighbour's lines each line matches (_line_on: exact, spacing, a number, or
    # 2026-11-29 fuzzy at canon short.line_match_at).
    matches = [{j for j, theirs in enumerate(their_keys) if _line_on(key, {theirs})} for key in keys]
    for i in range(0 if not edges_only else len(mine), len(mine) - 1):
        if (keys[i], keys[i + 1]) in pairs or any(j + 1 in matches[i + 1] for j in matches[i]):
            out[i] = out[i + 1] = True
    _edge_walk(keys, their_keys, out)
    bottom = [False] * len(mine)
    _edge_walk(keys[::-1], their_keys[::-1], bottom)
    return [a or b for a, b in zip(out, bottom[::-1])]


def member_name_words(manifest_rows: list[dict[str, Any]]) -> list[frozenset[str]]:
    """Each manifest member's name as its words (2+ letters, lower case): "Reynolds, David" ->
    {"reynolds", "david"}."""
    out = []
    for row in manifest_rows or ():
        words = frozenset(w for w in re.findall(r"[a-z]+", str(row.get("member_name") or "").lower()) if len(w) > 1)
        if len(words) >= 2:
            out.append(words)
    return out


def patient_signed(texts: Any, names: list[frozenset[str]]) -> Optional[str]:
    """2026-11-29 (user): the patient signed the page -- a sign-off line (canon signed_undo.phrases:
    "Electronically signed ... by David Reynolds", "Signature: ...") naming the member, first and
    last name, on that line, the next, or the two above it (the signature block's printed name). Counts like kv_extract's Electronic Signature (G3 / S11).
    Returns the phrase, else None (no page text)."""
    if not names:
        return None
    pattern = method.sign_off_pattern()
    for text in texts or ():
        lines = [line for line in (text or "").splitlines() if line.strip()]
        for k, line in enumerate(lines):
            found = pattern.search(line)
            if not found:
                continue
            # The signer's name on the sign-off line, the line after it, or the two above it (a
            # signature block prints the name over "Electronically signed ...").
            words = set(re.findall(r"[a-z]+", " ".join(lines[max(0, k - 2):k + 2]).lower()))
            if any(name <= words for name in names):
                return found.group(0).lower()
    return None


def _line_position(page_inputs: Optional["method.PageInputs"], line: str) -> Optional[float]:
    """Where ``line`` sits on its page (its top, a share of the height), from the OCR lines."""
    want = " ".join(re.findall(r"[a-z0-9]+", (line or "").lower()))
    if not want or page_inputs is None or not page_inputs.lines:
        return None
    for ocr_line in page_inputs.lines:
        got = " ".join(re.findall(r"[a-z0-9]+", (ocr_line.text or "").lower()))
        if got and (want in got or got in want):
            return float(ocr_line.top)
    return None


def read_barcode(path: Path) -> Optional[str]:
    """The first barcode on the page image (zxing-cpp: PDF417 on licences, 1-D and QR codes on
    cards), as its format name; None when there is none, the image cannot be read or the
    library is not installed (2026-11-19, user)."""
    try:
        import zxingcpp
        from PIL import Image

        with Image.open(path) as image:
            found = zxingcpp.read_barcodes(image.convert("L"))
    except Exception as exc:  # noqa: BLE001 - no barcode reader is no barcode, the rules go on
        logger.debug("barcode not read for %s (%s)", path.name, type(exc).__name__)
        return None
    for barcode in found or ():
        return str(getattr(barcode.format, "name", barcode.format))
    return None


def signature_details(chart_name: str) -> dict[str, dict[str, str]]:
    """Page name -> kv_extract's Electronic Signature on it (provider_signature.csv, signed rows):
    region (header / mid / footer), the signature sentence, provider name / credentials, date."""
    import csv

    from common.db.paths import imaging_csv

    path = imaging_csv(chart_name, "provider_signature")
    if not path.is_file():
        return {}
    keep = ("region", "sentence", "provider_name", "provider_credentials", "signature_date")
    with path.open(newline="", encoding="utf-8") as handle:
        return {str(row.get("page_name") or "").strip(): {k: str(row.get(k) or "") for k in keep}
                for row in csv.DictReader(handle)
                if str(row.get("signature_present") or "").strip().casefold() == "y"}


def new_lines(text: str, before: frozenset[str]) -> str:
    """The page's lines with a word not on the page before (``before``: its unique_words);
    a line repeated from it -- a running header or footer -- is left out."""
    return "\n".join(line for line in (text or "").splitlines()
                     if unique_words(line) - before)


def signature_ends_page(signature: dict[str, str], text: str, share: float = 0.6) -> bool:
    """kv_extract's signature is at the end of the page: in the footer band, or most of its
    signature sentence's words are in the page's last paragraph."""
    if "footer" in (signature.get("region") or "").casefold():
        return True
    sentence = set(re.findall(r"[a-z0-9]+", (signature.get("sentence") or "").lower()))
    if not sentence:
        return False
    tail = set(re.findall(r"[a-z0-9]+", last_paragraph(text).lower()))
    return len(sentence & tail) >= share * len(sentence)


def last_paragraph(text: str, max_lines: int = 6) -> str:
    """The page's last paragraph: the lines after its last blank line, at most ``max_lines``."""
    blocks = [b for b in re.split(r"\n\s*\n", (text or "").strip()) if b.strip()]
    lines = (blocks[-1] if blocks else "").splitlines()
    return "\n".join(lines[-max_lines:])


def _rewrite_csv(conn: Any, chart_id: int, chart_name: str) -> Path:
    """Rebuild the junk CSV from the stored verdicts.

    Always a full rewrite, so re-running either pass converges instead of
    appending duplicate rows.
    """
    from common.db import list_blank_junk_for_csv

    rows = list_blank_junk_for_csv(conn, chart_id)

    out: list[dict[str, Any]] = []
    for row in rows:
        flag = row["blank_junk_flag"]
        label = row["junk_subtype"] or (
            "Blank" if flag == "blank"
            else "Duplicate" if flag == "duplicate"
            else "Main"
        )
        out.append(
            {
                "chart_name": row["chart_name"],
                "page_name": row["page_name"],
                "page_number": row["page_number"],
                "page_classification": label,
                "page_classification_confidence": row["confidence"],
                "page_group": "main" if flag == "not_blank_junk" else flag,
                "reason": row["reason"] or "",
                "ocr_source": row["ocr_source"],
                "pass_no": row["pass_no"],
                "is_final": row["is_final"],
                "duplicate_of_page": row.get("duplicate_of_page") or "",
            }
        )
    return write_csv(imaging_csv(chart_name, "junk"), JUNK_CSV_COLS, out)


# HW-stage methods that mean "no ink on the page" (image_preprocess/hw_printed.py).
NO_INK_METHODS = NO_INK_HW_METHODS
PAGE_TAG_METHOD = "convnext_page_tags"


def _ocr_json(raw: Optional[str]) -> Optional[dict[str, Any]]:
    text = (raw or "").strip()
    if not text.startswith("{"):
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _add_card_shape(rows: list[dict[str, Any]], pages_by_id: dict[int, dict[str, Any]],
                    image_paths: dict[int, Any], final2: dict[int, str], final1: dict[int, str],
                    chart_name: str) -> None:
    """card_profile.shape_image (OpenCV: card-shaped regions) and shape_text (OCR word blocks) on
    every row whose page has a card profile. A failure measures nothing; the page is unchanged."""
    from modules.blank_junk import card_shape
    from modules.extraction.ocr_input import page_for_extraction

    for row in rows:
        profile = (row.get("votes") or {}).get("card_profile")
        page = pages_by_id.get(row.get("page_id"))
        if not isinstance(profile, dict) or page is None:
            continue
        try:
            profile["shape_image"] = card_shape.image_shapes(image_paths.get(page["id"]))
            found = page_for_extraction(
                _ocr_json(final2.get(page["id"])), _ocr_json(final1.get(page["id"])),
                page_name=page["page_name"], page_number=page.get("page_number"),
                image_path=page_image_path(chart_name, page["page_name"]),
            )
            profile["shape_text"] = (card_shape.text_blocks(found["words"], found.get("width"), found.get("height"))
                                     if found else None)
        except Exception as exc:  # noqa: BLE001 - a measurement must never fail the stage
            logger.warning("card shape not measured for %s/%s: %s", chart_name, page["page_name"], type(exc).__name__)


def _page_lines(
    final2: Optional[str], final1: Optional[str], *, page: dict[str, Any], chart_name: str
) -> tuple[Optional[list["method.Line"]], Optional[float]]:
    """The page's text lines with their height on the page (final2 word boxes, else final1),
    the share of the page inside the box round the text (method.text_area)."""
    from modules.extraction.ocr_input import page_for_extraction

    found = page_for_extraction(
        _ocr_json(final2), _ocr_json(final1),
        page_name=page["page_name"], page_number=page.get("page_number"),
        image_path=page_image_path(chart_name, page["page_name"]),
    )
    if not found or not found.get("height"):
        return None, None
    return (method.lines_from_words(found["words"], float(found["height"])) or None,
            method.text_area(found["words"], found.get("width"), found.get("height")))


def edge_text_lines(chart_name: str, page_name: str) -> Optional[dict[str, Any]]:
    """EB (pass 1, 2026-11-28, user): the text lines in the header band and the footer band of the
    page image (rows of dark ink, runs of rows split by a blank gap), and whether there is ink
    between the bands (_body_ink). None when the image cannot be read."""
    try:
        import numpy as np
        from PIL import Image, ImageOps

        zones = method.canon().raw["zones"]
        header, footer = float(zones["header_band"]), float(zones["footer_band"])
        with Image.open(page_image_path(chart_name, page_name)) as image:
            gray = np.asarray(ImageOps.autocontrast(image.convert("L")))
        height, width = gray.shape
        rows = (gray < 128).sum(axis=1) > max(2, int(width * 0.002))

        def count(start: int, end: int) -> int:
            gap, min_gap, min_height = 0, max(2, int(height * 0.004)), max(2, int(height * 0.002))
            runs, run = 0, 0
            for flag in rows[start:end]:
                if flag:
                    run, gap = run + 1, 0
                    continue
                gap += 1
                if run and gap >= min_gap:
                    runs += int(run >= min_height)
                    run = 0
            return runs + int(run >= min_height)

        top = count(0, int(header * height))
        bottom = count(int((1.0 - footer) * height), height)
    except Exception as exc:  # noqa: BLE001 - an unreadable image only switches the rule off
        logger.warning("edge line check failed for %s/%s: %s", chart_name, page_name, exc)
        return None
    body_ink, fraction = _body_ink(chart_name, page_name)
    return {"top": top, "bottom": bottom, "body_ink": body_ink, "body_ink_fraction": fraction}


def _body_ink(chart_name: str, page_name: str, start: Optional[float] = None,
              end: Optional[float] = None) -> tuple[Optional[bool], Optional[float]]:
    """(ink below the short-page band, the share of that band that is ink): a picture,
    handwriting or stamp OCR did not read. ``start``: where the band begins (the content's
    bottom, at least the header band). (None, None) when the image cannot be read."""
    try:
        from PIL import Image

        from modules.image_preprocess.hw_printed import _image_bgr, page_marks

        short = method.canon().raw["short_page"]
        zones = method.canon().raw["zones"]
        top, bottom = max(float(zones["header_band"]), float(start or 0.0)), 1.0 - float(zones["footer_band"])
        if end is not None:
            bottom = min(bottom, float(end))
        with Image.open(page_image_path(chart_name, page_name)) as image:
            width, height = image.size
            band = image.convert("RGB").crop((0, int(top * height), width, int(bottom * height)))
        marks = page_marks(_image_bgr(band))
        fraction = float(marks["strong_fraction"])
        return fraction >= float(short["body_ink_max_fraction"]), round(fraction, 6)
    except Exception as exc:  # noqa: BLE001 - a missing image only switches the rule off
        logger.warning("short-page ink check failed for %s/%s: %s", chart_name, page_name, exc)
        return None, None


def extracted_page_names(chart_name: str, *fields: str, accepted: bool = False) -> set[str]:
    """Page names kv_extract selected any of ``fields`` on (staging/extraction.json); with
    ``accepted``, any row of them kv_extract accepted (or selected)."""
    from modules.extraction import staging

    staged = staging.read(chart_name)
    if staged is None:
        return set()
    if accepted:
        return {page.name for page in staged
                if any(row.get("accepted") or row.get("selected") for field in fields for row in page.rows(field)
                       if isinstance(row, dict))}
    return {page.name for page in staged if any(page.selected(field) for field in fields)}


# Two provider boxes are "the same spot" when their centres are this close, as a share of the
# page's width and height (2026-11-20, user: "almost the same box").
SAME_BOX_SHARE = 0.05


def _box_centre(row: dict[str, Any], width: Any, height: Any) -> Optional[tuple[float, float]]:
    """A row's box ([left, top, right, bottom], pixels) as its centre, a share of the page."""
    box = row.get("box")
    try:
        left, top, right, bottom = (float(v) for v in box)
        w, h = float(width), float(height)
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    return ((left + right) / 2 / w, (top + bottom) / 2 / h)


def provider_spots(chart_name: str) -> dict[str, tuple[str, frozenset[str], Optional[tuple[float, float]]]]:
    """Page name -> (region, name words, box centre) of kv_extract's selected provider on it:
    where the provider is printed, so the short page can tell a running provider line (same spot
    on the previous / next page) from the page's own (2026-11-19, user). The provider name row,
    else the selected credentials row naming its provider, which carries a box ("Roberto Velasco
    MD"; 2026-11-20, user)."""
    from modules.extraction import staging

    staged = staging.read(chart_name)
    if staged is None:
        return {}
    out: dict[str, tuple[str, frozenset[str], Optional[tuple[float, float]]]] = {}
    for page in staged:
        rows = [(row, str(row.get("value") or "")) for row in page.selected("provider_name")]
        rows += [(row, str(row.get("provider_name") or "")) for row in page.selected("provider_credentials")
                 if str(row.get("provider_name") or "").strip()]
        if rows:
            row, name = rows[0]
            words = frozenset(w for w in re.findall(r"[a-z]+", name.lower()) if len(w) > 1)
            out[page.name] = (str(row.get("region") or "").strip().casefold(), words,
                              _box_centre(row, page.width, page.height))
    return out


def same_spot(a: Optional[tuple], b: Optional[tuple]) -> bool:
    """Two provider spots are one running line: (nearly) the same name, at almost the same box
    (centres within SAME_BOX_SHARE of the page) when both have one, else in the same region."""
    if not a or not b:
        return False
    box_a = a[2] if len(a) > 2 else None
    box_b = b[2] if len(b) > 2 else None
    if box_a is not None and box_b is not None:
        if abs(box_a[0] - box_b[0]) > SAME_BOX_SHARE or abs(box_a[1] - box_b[1]) > SAME_BOX_SHARE:
            return False
    elif a[0] != b[0]:
        return False
    if not a[1] or not b[1]:
        return not a[1] and not b[1]
    return len(a[1] & b[1]) >= 0.8 * max(len(a[1]), len(b[1]))


def extracted_dos(chart_name: str) -> dict[str, frozenset[str]]:
    """Page name -> the dates of kv_extract's selected DOS on it (from and to, ISO form)."""
    from modules.extraction import staging
    from modules.extraction.util.dates import canonical_date

    staged = staging.read(chart_name)
    if staged is None:
        return {}
    out: dict[str, frozenset[str]] = {}
    for page in staged:
        dates = {canonical_date(value) for row in page.selected("dos")
                 for value in (row.get("dos_from"), row.get("dos_to")) if value}
        if dates:
            out[page.name] = frozenset(dates)
    return out


def _page_inputs(
    ctx: Any,
    pass_no: int,
    quality: dict[int, dict[str, Any]],
    *,
    final2: Optional[dict[int, str]] = None,
    final1: Optional[dict[int, str]] = None,
    prelim: Optional[dict[int, str]] = None,
) -> dict[int, "method.PageInputs"]:
    """Everything method.decide needs per page except the text and the model scores."""
    signed: set[str] = set()
    with_provider: set[str] = set()
    with_name: set[str] = set()
    spots: dict[str, tuple[str, frozenset[str]]] = {}
    signature_known = False
    # 2026-12-06: one pass (stored as pass 2)
    from common.db.paths import imaging_csv
    from modules.continuity.signature import signed_page_names

    signed = signed_page_names(ctx.chart_name)
    signature_known = imaging_csv(ctx.chart_name, "provider_signature").is_file()
    # 2026-11-20 (user): any accepted provider name / credentials row counts.
    with_provider = extracted_page_names(ctx.chart_name, "provider_name", "provider_credentials", accepted=True)
    spots = provider_spots(ctx.chart_name)
    with_name = extracted_page_names(ctx.chart_name, "name")
    headings = section_heading_texts(ctx.chart_name)
    header_canon = section_heading_canon(ctx.chart_name)
    top = float(method.canon().raw["zones"]["header_band"])
    # 2026-11-19 (user): the short page reaches 25% of the page (canon contained_page.top_fraction).
    short_top = float((method.canon().raw.get("contained_page") or {}).get("top_fraction", 0.25))
    short_end = float((method.canon().raw.get("contained_page") or {}).get("bottom_fraction", 0.75))
    out: dict[int, method.PageInputs] = {}
    for page in ctx.pages:
        pid = page["id"]
        if pid not in ctx.todo:
            continue
        q = quality.get(pid) or {}
        area = q.get("handwritten_area_pct")
        inputs = method.PageInputs(
            text="",
            pass_no=pass_no,
            document_type=page_type(q),
            page_tags=str(q.get("hw_method") or "") == PAGE_TAG_METHOD,
            hw_area_pct=float(area) if area is not None else None,
            signed=page["page_name"] in signed,
            signature_known=signature_known,
            provider=page["page_name"] in with_provider,
            member_name_found=page["page_name"] in with_name,
            no_ink=str(q.get("hw_method") or "") in NO_INK_METHODS,
        )
        # R1d (2026-11-28, user): a page of a few final-OCR lines is measured.
        final_text = unwrap_ocr_content((final2 or {}).get(pid)) or unwrap_ocr_content((final1 or {}).get(pid))
        if 0 < len([line for line in final_text.splitlines() if line.strip()]) <= method.EDGE_BLANK_MAX_TEXT_LINES:
            inputs.edge_lines = edge_text_lines(ctx.chart_name, page["page_name"])
        inputs.provider_spot = spots.get(page["page_name"])
        inputs.headings = headings.get(page["page_name"], ())
        inputs.header_canon = header_canon.get(page["page_name"], ())
        inputs.lines, inputs.text_area = _page_lines(
            (final2 or {}).get(pid), (final1 or {}).get(pid), page=page, chart_name=ctx.chart_name
        )
        bottom = method.content_bottom(inputs.lines) if inputs.lines else None
        inputs.content_bottom = bottom
        if bottom is not None and bottom <= max(top, short_top):
            inputs.body_ink, inputs.body_ink_fraction = _body_ink(ctx.chart_name, page["page_name"], start=bottom)
        elif inputs.lines and not any(line.bottom > short_top and line.top < short_end for line in inputs.lines):
            # 2026-11-28 (user): text only at the top and bottom (a header AND a footer): the
            # middle band (short_top..short_end) is measured too, so a page of drawings / a
            # body map / a photo between them is not short (it was junked as header-only).
            inputs.body_ink, inputs.body_ink_fraction = _body_ink(
                ctx.chart_name, page["page_name"], start=short_top, end=short_end)
        inputs.ocr_match_rate = _match_rate(q)
        # Docling markdown, for the invoice rule's dollar table (2026-11-14, user).
        inputs.final1_text = unwrap_ocr_content((final1 or {}).get(pid))
        # Tesseract's text for the junk terms the final OCR missed; only where prelim is
        # trusted (printed, not low quality).
        if not page_blocks_prelim(q):
            inputs.prelim_text = unwrap_ocr_content((prelim or {}).get(pid))
        out[pid] = inputs
    return out


def _match_rate(quality_row: dict[str, Any]) -> Optional[float]:
    """The page's OCR match rate from its routing record (quality_detail.routing), None when
    the page was not routed or the rate not stored."""
    from modules.ocr.routing import final_match_rate

    detail = quality_row.get("quality_detail") or {}
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except ValueError:
            return None
    try:
        rate = final_match_rate((detail or {}).get("routing"))
        return None if rate is None else max(0.0, min(1.0, float(rate)))
    except (TypeError, ValueError, AttributeError):
        return None


def _headers_by_id(ctx: Any) -> dict[int, tuple[str, ...]]:
    """Each page's section header texts by page id, in page order, for the short page
    (2026-11-15). The last one also carries stage 6's canon name ("Dx: / Visit Diagnosis"), so
    the run-on list matches either."""
    texts = section_heading_texts(ctx.chart_name)
    canon_names = section_heading_canon(ctx.chart_name)
    out: dict[int, tuple[str, ...]] = {}
    for page in ctx.pages:
        name = page["page_name"]
        found = texts.get(name) or canon_names.get(name) or ()
        if not found:
            continue
        last_canon = (canon_names.get(name) or ("",))[-1]
        last = found[-1] if not last_canon or last_canon == found[-1] else f"{found[-1]} / {last_canon}"
        out[page["id"]] = tuple(found[:-1]) + (last,)
    return out


def section_heading_canon(chart_name: str) -> dict[str, tuple[str, ...]]:
    """Each page's section headers as stage 6's canon names (matched_canonical, else the text),
    Final OCR 2's when the page has them, else Final OCR 1's (the card rule's header check)."""
    from modules.continuity.layout import load_pages, section_headers

    out: dict[str, tuple[str, ...]] = {}
    for engine in ("final1", "final2"):
        for name, page in load_pages(chart_name, engine).items():
            names = tuple(h.get("matched_canonical") or h["text"] for h in section_headers(page)
                          if h.get("matched_canonical") or h.get("text"))
            if names:
                out[name] = names
    return out


def section_heading_texts(chart_name: str) -> dict[str, tuple[str, ...]]:
    """Each page's section header texts (stage 6, in the Final OCR JSON): Final OCR 2's when the
    page has them, else Final OCR 1's (2026-11-03, user: the fax rule reads these)."""
    from modules.continuity.layout import load_pages, section_headers

    out: dict[str, tuple[str, ...]] = {}
    for engine in ("final1", "final2"):  # final2 last: it wins where it has headers
        for name, page in load_pages(chart_name, engine).items():
            texts = tuple(h["text"] for h in section_headers(page) if h.get("text"))
            if texts:
                out[name] = texts
    return out


def similarity_matrix_path(chart_name: str, pass_no: int) -> Path:
    """The old page x page CSV (2026-11-15 to 2026-12-04), removed on every run since."""
    return staging_dir(chart_name) / f"duplicate_similarity_pass{pass_no}.csv"


VOTES_FILE = "blank_junk.json"
VOTES_VERSION = 3


def votes_path(chart_name: str) -> Path:
    return staging_dir(chart_name) / VOTES_FILE


# The old second file (every ballot); since 2026-11-28 everything is in blank_junk.json.
DETAIL_FILE = "blank_junk_detail.json"

SKIP_REASONS = {
    "handwritten": "skipped: handwritten / mixed / form / visual page -- judged in pass 2 on the final OCR",
    "low_quality": "skipped: low-quality page -- judged in pass 2 on the final OCR",
    "blank_junk_pass1": "skipped: settled in pass 1",
    "final_keep_pass1": "skipped: a final keep in pass 1",
    "no_final_ocr_text": "skipped: no final OCR text yet",
}


def _duplicate_view(row: dict[str, Any]) -> dict[str, Any]:
    """The page's duplicate record (Duplicate_Logic.md section 8) and its closest page."""
    match = row.get("best_match") or {}
    record = (row.get("votes") or {}).get("duplicate_check") or match.get("record") or {}
    out: dict[str, Any] = {
        "label": record.get("label") or "",
        "duplicate": bool(record.get("duplicate")),
        "copy_of": record.get("copy_of"),
        "rule": record.get("rule") or "",
        "score": record.get("score"),
        "blocked_by": record.get("blocked_by") or "",
        "review": record.get("review") or "",
        "decision": record.get("decision") or "",
        "top_matches": record.get("top_matches") or [],
    }
    if match:
        out["closest_page"] = match.get("page_name")
        for key in ("similarity", "overlap", "contained_share", "contained"):
            if match.get(key) is not None:
                out[key] = match.get(key)
    return out


def _checks_view(trace: list[dict[str, Any]], order: tuple[str, ...]) -> list[dict[str, str]]:
    """Every check of the pass in order: its result where it ran, "not reached" after the one that
    fired, "not run" for one its branch skipped (2026-11-28, user)."""
    ran = {c["check"]: c["result"] for c in trace or ()}
    fired_at = next((i for i, name in enumerate(order) if str(ran.get(name, "")).startswith(("fired", "to the"))), None)
    out = []
    for i, name in enumerate(order):
        if name in ran:
            result = "no" if ran[name] == "checking" else ran[name]
        elif fired_at is not None and i > fired_at:
            result = "not reached"
        else:
            result = "not run (not for this page / pass / route)"
        out.append({"check": method.check_label(name), "result": result})
    return out


def _pass_entry(row: dict[str, Any], pass_no: int) -> dict[str, Any]:
    """One judged pass of one page: its checks, the short page's checks, the model, the verdict."""
    votes = row.get("votes") or {}
    entry: dict[str, Any] = {
        "verdict": row["label"],
        "rule": votes.get("rule") or ("duplicate" if row["flag"] == "duplicate" else None),
        "why": row["reason"],
        "confidence": round(float(row["confidence"]), 4),
        "decision_confidence": round(float(row.get("strength", row["confidence"])), 4),
        "checks": _checks_view(votes.get("checks") or [], method.PASS2_CHECKS),
    }
    if pass_no == 2:
        # 2026-11-28 (user): the route the page took after the common checks (short / visual / general),
        # and "others" when it went on to the model.
        entry["route"] = votes.get("route") or ("common" if not votes.get("reached_classifier") else "general")
        if votes.get("reached_classifier"):
            entry["route"] = f"{entry['route']} -> others"
        entry["model"] = votes.get("bert")
        entry["short_page"] = bool(votes.get("is_short"))
        service = votes.get("service")
        if isinstance(service, dict):
            entry["model_service"] = {k: service.get(k) for k in (
                "flag", "subclass", "confidence", "decision_reason", "review_required")}
        if votes.get("short_page_checks"):
            entry["short_page"] = {"result": votes.get("short_page"),
                                   "checks": _checks_view(votes["short_page_checks"], method.SHORT_CHECKS)}
        else:
            entry["short_page"] = "not a short page (text in the middle of the page, or a visual / handwritten page)"
    if votes.get("tier"):
        entry["tier"] = votes.get("tier")
    extra = {k: votes[k] for k in (
        "card", "card_near_miss", "index_page", "fax_cover", "emr_document_cover", "signature_log", "edge_lines", "keep_veto",
        "flipped_model", "not_blank_provider", "not_blank_date", "stage1_blank_overruled", "llm",
        "r4_not_alone", "r4_overruled", "protocol_keep_overruled", "fax_unsigned", "invoice_kept",
        "invoice_not_kept", "signature_repeated", "short_page_confidence_cap", "signed_undo", "pass1_signed_guard", "patient_signed", "card_profile",
        "review_required") if votes.get(k)}
    if extra:
        entry["notes"] = extra
    return entry


MODEL_MARK = " | model: "


def reason_with_model(reason: Optional[str], votes: Optional[dict[str, Any]]) -> Optional[str]:
    """2026-12-29 (user: "Debug Tab - Add blank Junk Reasoning too please! With model Details"): the stored reason
    ends with the blank / junk model's chances, " | model: keep 85% / junk 12% / blank 2% (Others)", when it ran."""
    bert = (votes or {}).get("bert") or {}
    if not isinstance(bert, dict) or bert.get("p_keep") is None:
        return reason
    tail = (f"keep {float(bert['p_keep']):.0%} / junk {float(bert.get('p_junk') or 0):.0%} / "
            f"blank {float(bert.get('p_blank') or 0):.0%}")
    if bert.get("label"):
        tail += f" ({bert['label']})"
    return f"{reason or ''}{MODEL_MARK}{tail}"


BLANK_JUNK_ABOUT = {
    "what": "Is each page Blank, Junk, a Duplicate, or a content page kept for coding? 'summary' has one "
            "plain-English row per page; 'pages' below has every check of both passes for debugging.",
    "fields": {
        "status": "Kept (content page) | Blank | Junk (<kind>) | Duplicate of page N | Not judged",
        "rule": "the check that decided (R = common checks, S = short page, V = visual page, G = general page, "
                "O = model / others); see check_order",
        "rule_meaning": "that check in words",
        "probability": "how sure the decision is (the confidence written to the database)",
        "review": "review_llm_bj: rules and model disagree, low confidence or flagged -- for "
                  "python -m modules.blank_junk.llm_review; ok otherwise",
        "decided_in": "pass 1 (Tesseract text) or pass 2 (final OCR text), and the pass-2 route",
        "model_says": "the blank/junk model's chance that the page is a keep / junk / blank",
        "why": "the reason text stored with the page",
        "undid": "U1 only: the pass-1 rule (e.g. R1d) a signed page's undo overturned",
        "features": "the page measurements the checks look at",
    },
}

_STATUS = {"Main": "Kept (content page)", "Blank": "Blank"}


def _rule_meaning(rule: Optional[str]) -> Optional[str]:
    if not rule:
        return None
    if rule == "duplicate":
        return "same text as an earlier page"
    rule = method.RULE_IDS.get(rule, method.SHORT_IDS.get(rule, rule)) if rule not in method.CHECK_NAMES else rule
    return method.CHECK_NAMES.get(rule)


def _page_features(stats: dict[str, Any]) -> dict[str, Any]:
    """The page's measurements in words (no page text: the first / last line stay in 'pages')."""
    ink = stats.get("ink") or {}
    text = stats.get("text") or {}
    if ink.get("no_ink"):
        ink_words = "none"
    elif ink.get("body_ink") is False:
        ink_words = "only at the top / bottom edge"
    elif ink:
        ink_words = "yes, in the body"
    else:
        ink_words = None
    match = stats.get("ocr_match_rate")
    return drop_empty({
        "Words": text.get("words"),
        "Lines of text": text.get("lines"),
        "Text covers (% of page)": pct_of_100(text.get("text_area_pct")),
        "Text ends at (% down the page)": pct_of_100(text.get("content_ends_at_pct")),
        "Ink on the page": ink_words,
        "Handwritten area": pct_of_100(stats.get("handwritten_area_pct"), 1),
        "Visual page (form / picture)": yes_no(stats.get("visual")),
        "Signed": yes_no(stats.get("signed")),
        "Neighbour page signed": yes_no(stats.get("neighbour_signed")),
        "Provider named": yes_no(stats.get("provider")) if stats.get("provider") is not None else None,
        "Member name found": yes_no(stats.get("member_name_found")),
        "OCR engines agree": pct(match),
        "Page type from stage 1": stats.get("document_type"),
        "Headings found": len(text.get("headings") or []) or None,
    })


REVIEW_LLM_STATUS = "review_llm_bj"


def review_llm_reasons(entry: dict[str, Any]) -> list[str]:
    """Why a judged page goes to the LLM review (2026-12-05, user; canon review_llm), [] when it
    does not: the rules and the model disagree, the confidence is low, or a check flagged it."""
    cfg = method.canon().raw.get("review_llm") or {}
    if (entry.get("rule") or "") in set(cfg.get("measured_rules") or ()) or entry.get("verdict") == "Duplicate":
        return []
    at = float(cfg.get("disagree_at", 0.9))
    model = entry.get("model") if isinstance(entry.get("model"), dict) else {}
    p_keep, p_junk = model.get("p_keep"), model.get("p_junk")
    out: list[str] = []
    main = entry.get("verdict") == "Main"
    if not main and p_keep is not None and float(p_keep) >= at:
        out.append(f"rules say {entry.get('verdict')}, the model says keep ({float(p_keep):.0%})")
    if main and p_junk is not None and float(p_junk) >= at:
        out.append(f"rules say Main, the model says junk ({float(p_junk):.0%})")
    low = float(cfg.get("low_confidence_below", 0.5))
    if entry.get("confidence") is not None and float(entry["confidence"]) < low:
        out.append(f"confidence {float(entry['confidence']):.0%} (under {low:.0%})")
    if (entry.get("notes") or {}).get("review_required"):
        out.append("a check flagged it for review")
    return out


def _summary_rows(pages: dict[str, Any]) -> list[dict[str, Any]]:
    """blank_junk.json 'summary' (2026-11-29, user): one plain-English row per page."""
    out: list[dict[str, Any]] = []
    for name, page in pages.items():
        final = page.get("final") or {}
        n = final.get("pass")
        entry = page.get(f"pass_{n}") if n else None
        entry = entry if isinstance(entry, dict) else {}
        dup = page.get("duplicate") or {}
        decision = final.get("decision")
        if decision == "Duplicate" or (dup.get("duplicate") and decision in (None, "Duplicate")):
            status = f"Duplicate of page {dup.get('copy_of')}" if dup.get("copy_of") is not None else "Duplicate"
        elif decision:
            status = _STATUS.get(decision, f"Junk ({decision})")
        else:
            status = "Not judged"
        decided_in = None
        if n:
            decided_in = f"pass {n}"
            if n == 2 and entry.get("route"):
                decided_in += f", {entry['route']} route"
        model = entry.get("model") if isinstance(entry.get("model"), dict) else None
        why = final.get("why")
        if not final:
            why = next((page[k] for k in ("pass_2", "pass_1") if isinstance(page.get(k), str)), None)
        out.append(drop_empty({
            "page": name,
            "page_number": page.get("page_number"),
            "status": status,
            "rule": final.get("rule"),
            "rule_meaning": _rule_meaning(final.get("rule")),
            "probability": pct(final.get("confidence")),
            "review": final.get("review"),
            "decided_in": decided_in,
            "model_says": drop_empty({"keep": pct(model.get("p_keep")), "junk": pct(model.get("p_junk")),
                                      "blank": pct(model.get("p_blank"))}) if model else None,
            # 2026-12-05 (user): the duplicate decision, then the top 3 pages compared.
            "copy_check": dup.get("decision") or dup.get("label") or (
                f"closest page {dup['closest_page']} ({pct(dup.get('similarity'))} alike)"
                if dup.get("closest_page") and dup.get("similarity") is not None else None),
            "compared_with": [f"page {m.get('page_number')}: {pct(m.get('similarity'))} alike, {m.get('result')}"
                              for m in dup.get("top_matches") or []] or None,
            "why": why,
            # U1 (2026-11-29, user): the pass-1 rule a signed page's undo overturned.
            "undid": ((entry.get("notes") or {}).get("signed_undo") or {}).get("undid"),
            "features": _page_features(page.get("stats") or {}),
        }))
    return out


def _write_votes(
    chart_name: str,
    pass_no: int,
    rows: list[dict[str, Any]],
    best_matches: Optional[dict[str, dict[str, Any]]] = None,
    skipped: Optional[dict[str, str]] = None,
) -> Optional[Path]:
    """``staging/blank_junk.json`` (2026-11-28, user: one file for debugging). Per page:

    * ``stats`` -- ink (no ink, ink in the body, pass 1's edge lines), text (characters, words,
      lines, text area %, where the text ends, first and last line, headings), handwritten %,
      page type, visual, signed, provider;
    * ``pass_1`` / ``pass_2`` -- every check in order (no / fired / not reached / not run), the
      short page's checks, the model's probabilities, the verdict, rule, why and confidence;
      or "skipped: <why>";
    * ``duplicate`` -- the duplicate record and the closest page (similarity, overlap);
    * ``final`` -- decision, rule, why, pass, decision_confidence.

    This pass's entries are replaced and the other pass's kept; blank_junk_detail.json is removed.
    """
    from datetime import datetime, timezone

    path = votes_path(chart_name)
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        existing = {}
    if existing.get("version") != VOTES_VERSION:
        existing = {}
    pages: dict[str, Any] = existing.get("pages") or {}
    passes_run = [pass_no]
    key = f"pass_{pass_no}"
    for page in pages.values():
        page.pop(key, None)
        page.pop("pass_1", None)  # 2026-12-06: no pass 1 any more (an earlier run's entry goes)
        if (page.get("duplicate") or {}).get("checked"):
            page.pop("duplicate", None)  # an earlier duplicate check after continuity
    for row in rows:
        page = pages.setdefault(row["page_name"], {})
        page["page_number"] = row.get("page_number")
        page[key] = _pass_entry(row, pass_no)
        stats = (row.get("votes") or {}).get("stats")
        if stats and (pass_no == 2 or "stats" not in page):
            page["stats"] = stats
        if row.get("best_match") or (row.get("votes") or {}).get("duplicate_check"):
            page["duplicate"] = _duplicate_view(row)
    for page_name, match in (best_matches or {}).items():
        page = pages.setdefault(page_name, {})
        if "duplicate" not in page or pass_no == 2:
            page["duplicate"] = _duplicate_view({"best_match": match})
    for page_name, why in (skipped or {}).items():
        pages.setdefault(page_name, {})[key] = SKIP_REASONS.get(why, f"skipped: {why}")
    for page in pages.values():
        judged = [(n, page[f"pass_{n}"]) for n in (2, 1) if isinstance(page.get(f"pass_{n}"), dict)]
        if judged:
            n, entry = judged[0]
            page["final"] = {"decision": entry["verdict"], "rule": entry["rule"], "why": entry["why"], "pass": n,
                             "confidence": entry["confidence"],
                             # The weight continuity gives a junk run (the pre-2026-11-14 confidence).
                             "decision_confidence": entry["decision_confidence"]}
            reasons = review_llm_reasons(entry)
            page["final"]["review"] = REVIEW_LLM_STATUS if reasons else "ok"
            if reasons:
                page["final"]["review_reasons"] = reasons
    order = ("page_number", "stats", "pass_1", "pass_2", "duplicate", "final")
    pages = {name: {k: page[k] for k in order if k in page} for name, page in sorted(
        pages.items(), key=lambda item: (item[1].get("page_number") is None, item[1].get("page_number") or 0, item[0]))}
    body = {
        "version": VOTES_VERSION,
        "chart_name": chart_name,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "passes_run": passes_run,
        "check_order": {
            "pass_2_common": [method.check_label(c) for c in method.PASS2_COMMON],
            "pass_2_short": [method.check_label(c) for c in method.SHORT_CHECKS],
            "pass_2_visual": [method.check_label(c) for c in method.PASS2_ROUTES["visual"]],
            "pass_2_general": [method.check_label(c) for c in method.PASS2_ROUTES["general"]],
            "pass_2_others": [method.check_label(c) for c in ("O1", "O2", "O3", "O4")],
        },
        "pages": pages,
    }
    try:
        summary = _summary_rows(pages)
    except Exception as exc:  # noqa: BLE001 - the summary is for people; never lose the file over it
        logger.warning("blank_junk.json summary skipped: %s", exc)
        summary = []
    body = with_summary(body, BLANK_JUNK_ABOUT, summary)
    if write_json(path, body) is None:
        return None
    try:
        path.with_name(DETAIL_FILE).unlink(missing_ok=True)
    except OSError:
        pass
    return path


def record_duplicate_check(chart_name: str, records: dict[str, dict[str, Any]]) -> Optional[Path]:
    """2026-12-05 (user): the duplicate check after continuity (modules/continuity/dup_check.py) in
    ``staging/blank_junk.json``: each compared page's ``duplicate`` record (``checked``: found after
    continuity) and, for a duplicate, its ``final`` (pass "duplicate check"). Other pages' entries are
    kept; an earlier run's after-continuity entries are replaced."""
    path = votes_path(chart_name)
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        existing = {}
    if existing.get("version") != VOTES_VERSION:
        return None
    pages: dict[str, Any] = existing.get("pages") or {}
    for page in pages.values():
        if (page.get("duplicate") or {}).get("checked"):
            page.pop("duplicate", None)
        if (page.get("final") or {}).get("pass") == "duplicate check":
            judged = [(n, page[f"pass_{n}"]) for n in (2, 1) if isinstance(page.get(f"pass_{n}"), dict)]
            if judged:
                n, entry = judged[0]
                page["final"] = {"decision": entry["verdict"], "rule": entry["rule"], "why": entry["why"],
                                 "pass": n, "confidence": entry["confidence"],
                                 "decision_confidence": entry["decision_confidence"]}
    for page_name, item in records.items():
        page = pages.setdefault(page_name, {})
        view = _duplicate_view({"best_match": {**(item.get("closest") or {}), "record": item["record"]}})
        view["checked"] = item["record"].get("checked")
        page["duplicate"] = view
        if item.get("flag") == "duplicate":
            page["final"] = {"decision": "Duplicate", "rule": item["record"].get("rule") or "",
                             "why": item.get("reason") or "", "pass": "duplicate check",
                             "confidence": item.get("confidence"), "decision_confidence": item.get("confidence")}
    order = ("page_number", "stats", "pass_1", "pass_2", "duplicate", "final")
    existing["pages"] = {name: {k: page[k] for k in order if k in page} for name, page in pages.items()}
    existing["duplicate_check"] = "after continuity (DUPLICATE_CHECK_AT=continuity)"
    try:
        summary = _summary_rows(existing["pages"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("blank_junk.json summary skipped: %s", exc)
        summary = []
    body = {k: v for k, v in existing.items() if k not in ("summary", "about")}
    return write_json(path, with_summary(body, BLANK_JUNK_ABOUT, summary))


def record_unjunked(chart_name: str, made: dict[str, str]) -> Optional[Path]:
    """2026-12-17 (user: "some contradiction here"; 56203266_49089246 p15): a page made Main after the stage (the
    Progress Note signature unjunk) gets its ``final`` in ``staging/blank_junk.json`` -- Main, with the reason --
    so the record says what the database says. ``made``: page name -> the reason. Other pages untouched."""
    path = votes_path(chart_name)
    try:
        existing = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return None
    pages: dict[str, Any] = existing.get("pages") or {}
    if existing.get("version") != VOTES_VERSION or not pages:
        return None
    for name, why in made.items():
        page = pages.get(name)
        if not isinstance(page, dict):
            continue
        before = page.get("final") or {}
        page["final"] = {"decision": "Main", "rule": "PN-SIG", "why": f"{why} (was {before.get('rule') or '-'}: "
                         f"{before.get('why') or before.get('decision') or '-'})", "pass": "page type",
                         "confidence": before.get("confidence"), "decision_confidence": before.get("decision_confidence")}
    try:
        summary = _summary_rows(pages)
    except Exception as exc:  # noqa: BLE001
        logger.warning("blank_junk.json summary skipped: %s", exc)
        summary = []
    body = {k: v for k, v in existing.items() if k not in ("summary", "about")}
    return write_json(path, with_summary(body, BLANK_JUNK_ABOUT, summary))


def _run_pass(
    chart_id: int,
    pass_no: int,
    *,
    force: bool = False,
) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, pass_no=pass_no, force=force) as ctx:
        skipped_why: dict[str, str] = {}
        names_by_id = {page["id"]: page["page_name"] for page in ctx.pages}

        def mark_skipped(conn: Any, ctx: Any, page_ids: Any, reason: str) -> None:
            """_support.mark_skipped, remembering why for blank_junk.json (2026-11-28, user)."""
            for pid in page_ids:
                skipped_why[names_by_id.get(pid, str(pid))] = reason
            _mark_skipped(conn, ctx, page_ids, reason)

        with connect() as conn:
            todo_before = set(ctx.todo)
            non_printed = non_printed_page_ids(conn, chart_id)
            quality = get_quality_map(conn, chart_id)
            manifest_rows = list_manifest_members(conn, chart_id=chart_id)
            # Final OCR 1 page objects, so the model reads them as b_jnk v3 does.
            docling_pages: dict[int, dict[str, Any]] = {}
            engine_texts: dict[int, dict[str, str]] = {}

            # 2026-12-06 (user; Overview stage 6): one pass, on the final text
            # Prefer final2; if Azure was skipped or failed, use final1.
            final2 = get_ocr_texts(conn, chart_id, "azuredocintel")
            final1 = get_ocr_texts(conn, chart_id, "docling")
            # Read for junk terms only (method.score_text also_junk).
            prelim_texts = get_ocr_texts(conn, chart_id, "tesseract")
            texts = {}
            sources = {}
            for page in ctx.pages:
                pid = page["id"]
                body = best_page_text(
                    final2=final2.get(pid),
                    final1=final1.get(pid),
                    prelim=None,
                    quality_row=quality.get(pid),
                )
                texts[pid] = body
                # 2026-11-20 (user): each engine's own text, so the short page compares a
                # page with its neighbour engine for engine (Doc Intel vs Doc Intel, Docling
                # vs Docling).
                engine_texts[pid] = {
                    engine: text for engine, text in (
                        ("azuredocintel", unwrap_ocr_content(final2.get(pid))),
                        ("docling", unwrap_ocr_content(final1.get(pid))),
                        # 2026-11-28 (user): every page has Tesseract -- the same-engine
                        # fallback when two pages share no final OCR engine.
                        ("tesseract", unwrap_ocr_content(prelim_texts.get(pid))),
                    ) if text.strip()
                }
                if unwrap_ocr_content(final2.get(pid)).strip():
                    sources[pid] = "azuredocintel"
                elif unwrap_ocr_content(final1.get(pid)).strip():
                    sources[pid] = "docling"
                    page_obj = _docling_page(final1.get(pid))
                    if page_obj is not None:
                        docling_pages[pid] = page_obj
                else:
                    sources[pid] = "azuredocintel"
            ocr_source = "azuredocintel"  # default; per-row override below
            # 2026-12-06 (user): no pass 1 any more -- an earlier run's pass-1 verdicts go.
            delete_blank_junk(conn, chart_id, 1, [page["id"] for page in ctx.pages])
            # A page with no text at all is judged (R1c Blank, R2v a Visual page -> Junk /
            # Others); a page Tesseract read but no final OCR did waits for the final OCR.
            no_text = [
                pid for pid in ctx.todo
                if not (texts.get(pid) or "").strip() and page_type(quality.get(pid)) != "blank"
                and unwrap_ocr_content(prelim_texts.get(pid)).strip()
            ]
            mark_skipped(conn, ctx, no_text, "no_final_ocr_text")

            # A page this pass skips must not keep this pass's verdict from an
            # earlier run — as the highest pass it would override the real one.
            delete_blank_junk(
                conn, chart_id, pass_no, sorted(todo_before - ctx.todo)
            )
            # 2026-12-05 (user): the duplicate check after continuity writes pass 3; a blank / junk
            # run starts the verdicts again, so an earlier run's pass-3 rows must not stay final.
            delete_blank_junk(conn, chart_id, 3, [page["id"] for page in ctx.pages])
            prior_mains = _prior_main_ids(conn, chart_id)

        inputs = _page_inputs(ctx, pass_no, quality, final2=final2, final1=final1, prelim=prelim_texts)
        best_matches: dict[str, dict[str, Any]] = {}
        signed_ids: set[int] = set()
        signatures: dict[int, dict[str, str]] = {}
        needs_image = set(non_printed)  # form / handwritten pages: their images must match (block 6)
        image_paths = {page["id"]: page_image_path(ctx.chart_name, page["page_name"]) for page in ctx.pages}
        from modules.continuity.signature import signed_page_names

        signed_names = signed_page_names(ctx.chart_name)
        signed_ids = {page["id"] for page in ctx.pages if page["page_name"] in signed_names}
        # 2026-11-29 (user): a page the patient signed is a signed page too.
        names = member_name_words(manifest_rows)
        for pid, page_inputs in inputs.items():
            # Also on a page kv_extract found signed: the patient's signature keeps it whatever
            # the model says (2026-12-01, user).
            phrase = patient_signed((engine_texts.get(pid) or {}).values(), names)
            if phrase:
                signed_ids.add(pid)
                page_inputs.signed = True
                page_inputs.patient_signed = phrase
            # 2026-12-30 (user): "Legal Authenticator" counts as a signature for every signature keep.
            if not page_inputs.signed and any(method.LEGAL_AUTHENTICATOR.search(t or "")
                                              for t in (engine_texts.get(pid) or {}).values()):
                signed_ids.add(pid)
                page_inputs.signed = True
        details = signature_details(ctx.chart_name)
        signatures = {page["id"]: details[page["page_name"]] for page in ctx.pages if page["page_name"] in details}
        headers_by_id = _headers_by_id(ctx)
        classified = _classify(
            ctx.pages, texts, ctx.todo, prior_main_ids=prior_mains,
            inputs=inputs, docling_pages=docling_pages, best_matches=best_matches,
            signed_ids=signed_ids, signatures=signatures,
            needs_image=needs_image, image_paths=image_paths,
            find_duplicates=True,
            exact_near=False,
            # 2026-12-05 (user): duplicates are found after continuity unless DUPLICATE_CHECK_AT=blank_junk.
            duplicates=duplicate_check_here(),
            headers_by_id=headers_by_id,
            engine_texts=engine_texts,
            chart_id=chart_id,
        )
        pages_by_id = {page["id"]: page for page in ctx.pages}
        # 2026-12-01 (user, card step 3): card shape on the pages with a card word -- numbers only.
        _add_card_shape(classified, pages_by_id, image_paths, final2, final1, ctx.chart_name)

        with connect() as conn:
            for row in classified:
                row_source = sources.get(row["page_id"], ocr_source)
                try:
                    upsert_blank_junk(
                        conn,
                        chart_id=chart_id,
                        page_id=row["page_id"],
                        pass_no=pass_no,
                        blank_junk_flag=row["flag"],
                        ocr_source=row_source,
                        junk_subtype=row["subtype"],
                        duplicate_of_page_id=row["duplicate_of"],
                        confidence=row["confidence"],
                        reason=reason_with_model(row.get("reason"), row.get("votes")),
                        duplicate_confidence=row.get("duplicate_confidence"),
                    )
                except Exception as exc:  # one bad page must not sink the chart (2026-11-04, user)
                    page_name = str(row.get("page_name") or row["page_id"])
                    logger.exception("blank/junk pass %s: page %s not written", pass_no, page_name)
                    if row["page_id"] in ctx.todo:
                        mark_failed(conn, ctx, row["page_id"], f"blank/junk write failed: {exc}"[:500], page_name)
                    continue
                # Demoted prior-main pages are upserted but were not in todo.
                if row["page_id"] in ctx.todo:
                    mark_completed(conn, ctx, row["page_id"])
            mark_blank_junk_final(conn, chart_id)
            path = _rewrite_csv(conn, chart_id, ctx.chart_name)
        votes_file = _write_votes(ctx.chart_name, pass_no, classified, best_matches, skipped_why)
        # 2026-12-12 (user; overhaul doc stage 3): the six doubtful cases go to the LLM here, in the
        # stage, with the page images they compare (modules/blank_junk/llm_cases.py); no budget.
        try:
            from modules.blank_junk import llm_cases

            llm_result = llm_cases.run(chart_id, ctx.chart_name, ctx.pages, classified, headers_by_id)
        except Exception as exc:  # noqa: BLE001 - the LLM never sinks the stage: the rules' verdicts stand
            logger.warning("blank/junk LLM not run: %s", exc)
            llm_result = {"error": str(exc)[:200]}
        # 2026-12-16 (user: "Progress Note Signature Page if Junked should get unjunked"): before member
        # verification, so the page gets its member values too.
        from modules.page_classify.stage import unjunk_pn_signature_pages

        pn_signature_unjunked = unjunk_pn_signature_pages(chart_id, ctx.chart_name)
        # 2026-12-05 (user): no duplicate_similarity_pass<N>.csv any more -- each page's top 3
        # matches are in blank_junk.json; an old file from an earlier run is removed.
        for old in (1, 2):
            similarity_matrix_path(ctx.chart_name, old).unlink(missing_ok=True)

        counts: dict[str, int] = {}
        for row in classified:
            counts[row["group"]] = counts.get(row["group"], 0) + 1

        return {
            "chart_id": chart_id,
            "pass_no": pass_no,
            "junk_csv": str(path),
            "votes_json": str(votes_file) if votes_file else None,
            "classified": len(classified),
            "skipped": ctx.skipped,
            "counts": counts,
            "llm": llm_result,
            "pn_signature_unjunked": pn_signature_unjunked,
        }


def duplicate_check_here() -> bool:
    """Never (2026-12-23, user: "one decider"): the duplicates stage alone marks duplicates
    (modules/continuity/dup_check.py); DUPLICATE_CHECK_AT is no longer read."""
    return False


def run_pass2(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    """Blank / junk, the one pass (2026-12-06, user; Overview stage 6): every page, on the final
    text (Doc Intel, else Docling), pass 1's sure rules inside it. Stored as pass 2."""
    return _run_pass(chart_id, 2, force=force)

