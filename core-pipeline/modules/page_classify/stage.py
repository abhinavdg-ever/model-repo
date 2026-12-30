"""Stage: page classification → ``page_classification`` (the Extracted answer).

Every page that is not blank, junk or duplicate is classified on its own,
from the page's text (Final2 → Final1 → Tesseract, plain text), by the page classifier
(``leaf.predict``): the page-leaf model and the keyword canon (``page_keywords.json``)
choose one leaf L1 > L2 > L3, Others when neither names one. They are
written as ``page_type`` / ``page_subtype`` — L1 / Others with one level, L1 /
L2 with two, "L1 (L2)" / L3 with three — with the axes' codeability as the
category, ``decided_by`` model / canon / rule / others, and the whole answer
(the model's best paths and specialty included) in ``axes``. That per-page result
is the **Extracted** answer and is what this stage writes, to Postgres and to
``<chart>/staging/page_classification.json`` (one entry per page name).

``bert_*`` / ``keyword_*`` columns are no longer filled (the old ladder is
gone; the columns stay). The rules that re-place a page for its document (a
lab page inside a Progress Note; an Others page) need the continuity stage's
documents and are applied by ``imaging_final`` as the **Final** answer.

Blank / junk / duplicate pages are ``non_codeable`` and keep their junk label
as the sub-type; a label that is a taxonomy sub-type (Invoice) also gives its
page type. A Junk / Invoice page that blank / junk kept (Main, INVOICE rule, 2026-11-05)
is Invoice / Invoice Page, non_codeable. A duplicate takes its original's page type and sub-type instead
(2026-10-22, user): it is the same page. It stays ``non_codeable`` -- one copy is
coded -- and ``imaging_final`` copies the original's Final values as before.

Runs before ``continuity``, which reads its page type and confidence to see
where a document ends; it reads no DOS itself.

Also writes ``imaging/<chart>_codeable.csv`` for review-ui Local Mode.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Optional

from common.db import (
    connect,
    get_blank_junk_final,
    get_ocr_texts,
    get_quality_map,
    list_pages,
    upsert_page_classification,
)
from common.config import staging_dir
from common.db.paths import imaging_csv, write_csv
from apps.worker.stages._support import (
    BJ_EXCLUDE,
    INVOICE_DECIDED_BY,
    SIGNATURE_LOG_DECIDED_BY,
    SIGNATURE_LOG_PAGE_SUBTYPE,
    SIGNATURE_LOG_PAGE_TYPE,
    INVOICE_PAGE_SUBTYPE,
    INVOICE_PAGE_TYPE,
    best_page_text,
    is_invoice_page,
    is_signature_log_page,
    mark_completed,
    stage_run,
)
from modules import confidence as conf
from modules.canon_store import CANON_DIR, CanonFile
from modules.page_classify import result as page_result, leaf

logger = logging.getLogger(__name__)

STAGE = "page_subtype"

_DISPLAY = {"codeable": "Codable", "non_codeable": "Non-Codable", "discharge_summary": "Discharge"}

# Axes codeability → classification_category. needs_review has no category
# value: the page is written non_codeable with needs_review set.
_AXES_CATEGORY = {"codeable": "codeable", "non_codeable": "non_codeable", "discharge": "discharge_summary"}
UNKNOWN = "Unknown"

CODEABLE_COLS = [
    "chart_name",
    "page_name",
    "page_number",
    "page_type",
    "page_subtype",
    "model_type",
    "confidence",
    "codability",
    "tag",
    "is_codeable",
    "decided_by",
    "needs_review",
    "bert_model_type",
    "bert_confidence",
    "keyword_page_subtype",
    "keyword_score",
    "keyword_margin",
    "keyword_title_hit",
    "ocr_source",
    # Page axes, appended so the columns above keep their places.
    "axes_l1",
    "axes_l1_confidence",
    "axes_l2",
    "axes_l2_confidence",
    "axes_l3",
    "axes_l3_confidence",
    "specialty",
    "specialty_confidence",
    "axes_codeability",
    "axes_codeability_confidence",
    "axes_sources",
    "axes_canon_page_type",
    "axes_codeability_rule",
    "axes_title_l1",
    "axes_route",
    # 2026-11-22: the family priority rule that restricted the page type (Brief 4), at the end.
    "priority_rule",
]

_DOS_PROFILE: CanonFile[dict[str, Any]] = CanonFile(CANON_DIR / "dos_canon.json")

STAGING_FILE = "page_classification.json"
STAGING_VERSION = 1


def staging_path(chart_name: str) -> Path:
    return staging_dir(chart_name) / STAGING_FILE


def _staged_entry(row: dict[str, Any], page_axes: Optional[page_result.PageResult], source: str) -> dict[str, Any]:
    """One page of ``page_classification.json``: the Extracted value, who decided
    it, the model's best paths (5, at most 3 per L1), and the whole axes answer."""
    whole = page_axes.as_json() if page_axes else (row.get("axes") or None)
    return {
        "page_type": row.get("page_type"),
        "page_subtype": row.get("page_subtype"),
        "model_type": row.get("model_type"),
        "classification_category": row.get("classification_category"),
        "confidence": row.get("confidence"),
        "decided_by": row.get("decided_by"),
        "needs_review": row.get("needs_review"),
        "model_paths": (whole or {}).get("model_paths"),
        "ocr_source": source or None,
        "axes": whole,
    }


PAGE_TYPE_ABOUT = {
    "what": "Which page type is each page (Extracted value), what the model predicted and which keywords were "
            "found. 'summary' is one plain-English row per page; 'pages' below is the full answer.",
    "fields": {
        "page_type": "the Extracted page type / sub-type",
        "probability": "how sure (the page type's confidence)",
        "decided_by": "who chose it: model and keywords agree | model | keywords | a deciding (title) word | "
                      "a priority rule | nothing matched (Others) | copied from the page it duplicates",
        "needs_review": "Yes when a person should check it",
        "model_top_3": "the model's three best page types, each with its probability",
        "keyword_top_3": "the three page types with the most keyword points",
        "keywords_found": "each keyword found for the chosen type: what kind of word it is and where it was seen",
        "specialty / codability": "each with its probability",
    },
}

_HOW = {"agree": "model and keywords agree", "model": "model", "keywords": "keywords",
        "deciding": "a deciding (title) word", "priority": "a priority rule", "nothing": "nothing matched (Others)"}
_ROLE = {"deciding": "deciding word (decides on its own)", "must_have": "must-have word",
         "good_to_have": "supporting word", "negative": "rules this type out", "shared": "shared word"}


def _summary_row(name: str, entry: dict[str, Any]) -> dict[str, Any]:
    from common.staging_files import drop_empty, pct, yes_no

    axes = entry.get("axes") or {}
    leaf = axes.get("leaf") or {}
    decided = str(entry.get("decided_by") or "")
    how = _HOW.get(leaf.get("how") or "", leaf.get("how"))
    if decided.startswith("duplicate_of:"):
        how = f"copied from the page it duplicates (page id {decided.split(':', 1)[1]})"
    keywords = []
    for node, lists in (leaf.get("hits") or {}).items():
        for role, terms in (lists or {}).items():
            for term, where in (terms or {}).items():
                keywords.append(drop_empty({"keyword": term, "kind": _ROLE.get(role, role), "found_in": where,
                                            "for_type": node}))
    page_type = " / ".join(x for x in (entry.get("page_type"), entry.get("page_subtype")) if x) or None
    rule = (leaf.get("priority_rule") or {}).get("rule") if isinstance(leaf.get("priority_rule"), dict) else None
    return drop_empty({
        "page": name,
        "page_number": entry.get("page_number"),
        "page_type": page_type,
        "probability": pct(entry.get("confidence")),
        "decided_by": how or decided or None,
        "priority_rule": rule,
        "needs_review": yes_no(entry.get("needs_review")),
        "model_top_3": [{"type": m.get("path"), "probability": pct(m.get("score"))}
                        for m in (leaf.get("model_top") or [])[:3]],
        "keyword_top_3": [{"type": k.get("path"), "points": k.get("score")}
                          for k in (leaf.get("keyword_top") or [])[:3]],
        "keywords_found": keywords[:25],
        "specialty": drop_empty({"value": axes.get("specialty"), "probability": pct(axes.get("specialty_confidence"))}),
        "codability": drop_empty({"value": axes.get("codeability"),
                                  "probability": pct(axes.get("codeability_confidence"))}),
        "ocr_used": entry.get("ocr_source"),
    })


def write_staged(chart_name: str, pages: dict[str, dict[str, Any]]) -> Optional[Path]:
    """``staging/page_classification.json``: a plain-English 'summary' (2026-11-29, user), then
    ``pages`` keyed by page name, written atomically like blank_junk.json."""
    from datetime import datetime, timezone

    from common.staging_files import with_summary, write_json

    body = {
        "version": STAGING_VERSION,
        "chart_name": chart_name,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pages": pages,
    }
    try:
        summary = [_summary_row(name, entry) for name, entry in pages.items()]
        summary.sort(key=lambda r: (r.get("page_number") is None, r.get("page_number") or 0, r["page"]))
    except Exception as exc:  # noqa: BLE001 - never lose the file over the summary
        logger.warning("page_classification.json summary skipped: %s", exc)
        summary = []
    return write_json(staging_path(chart_name), with_summary(body, PAGE_TYPE_ABOUT, summary))


def read_staged(chart_name: str) -> dict[str, dict[str, Any]]:
    """The staged pages by page name; {} when the file is missing, unreadable or
    of another version (readers then fall back to page_classification)."""
    path = staging_path(chart_name)
    try:
        body = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return {}
    if body.get("version") != STAGING_VERSION:
        return {}
    pages = body.get("pages")
    return pages if isinstance(pages, dict) else {}


def _ocr_source_label(*, final2: Optional[str], final1: Optional[str], prelim: Optional[str]) -> str:
    if final2 and str(final2).strip():
        return "final2"
    if final1 and str(final1).strip():
        return "final1"
    if prelim and str(prelim).strip():
        return "prelim"
    return ""


def _headings(*raws: Optional[str]) -> list[str]:
    """Heading lines the OCR layout detected on the page (section-header
    candidates and matched headers), from the stored Final2 / Final1 JSON."""
    import json

    out: list[str] = []
    for raw in raws:
        try:
            page = json.loads(raw) if raw and str(raw).lstrip().startswith("{") else None
        except ValueError:
            page = None
        if not isinstance(page, dict):
            continue
        for header in (page.get("section_header_candidates") or []) + (page.get("section_headers") or []):
            if isinstance(header, dict) and header.get("text"):
                out.append(str(header["text"]))
        if out:
            break
    return out


def _bj_label(flag: str, junk_subtype: Optional[str]) -> str:
    if flag == "blank":
        return "Blank"
    if flag == "duplicate":
        return "Duplicate"
    return (junk_subtype or "Others").strip() or "Others"


# What a duplicate takes from its original's row: its page type. Codability stays
# non_codeable (only the original is coded).
DUPLICATE_COPIES = ("page_type", "page_subtype", "model_type", "axes", "confidence")


def _original_of(bj_rows: dict[int, dict[str, Any]], page_id: int) -> Optional[int]:
    """The page a duplicate copies, followed through a chain of duplicates."""
    seen = {page_id}
    current = page_id
    while True:
        row = bj_rows.get(current) or {}
        nxt = row.get("duplicate_of_page_id") if row.get("blank_junk_flag") == "duplicate" else None
        if nxt is None or nxt in seen:
            return current if current != page_id else None
        seen.add(nxt)
        current = nxt


def _blank_junk_row(flag: str, junk_subtype: Optional[str], confidence: Any) -> dict[str, Any]:
    """Blank / junk / duplicate: not classified. The junk label is the
    sub-type; there is no page type."""
    label = _bj_label(flag, junk_subtype)
    return {
        "page_type": None,
        "page_subtype": label,
        "model_type": None,
        "classification_category": "non_codeable",
        "confidence": float(confidence) if confidence is not None else None,
        "duplicate_flag": flag == "duplicate",
        "decided_by": "blank_junk",
        "needs_review": False,
    }


def _invoice_row(confidence: Any) -> dict[str, Any]:
    """A page blank / junk's INVOICE rule kept (Junk / Invoice -> Main): Invoice / Invoice Page,
    non_codeable."""
    return {
        "page_type": INVOICE_PAGE_TYPE,
        "page_subtype": INVOICE_PAGE_SUBTYPE,
        "model_type": None,
        "classification_category": "non_codeable",
        "confidence": float(confidence) if confidence is not None else None,
        "duplicate_flag": False,
        "decided_by": INVOICE_DECIDED_BY,
        "needs_review": False,
    }


def _signature_log_row(confidence: Any) -> dict[str, Any]:
    """A filled Signature Log blank / junk kept (SIGLOG, 2026-11-28, user): Signature Page /
    Signature Log, non_codeable."""
    return {
        "page_type": SIGNATURE_LOG_PAGE_TYPE,
        "page_subtype": SIGNATURE_LOG_PAGE_SUBTYPE,
        "model_type": f"{SIGNATURE_LOG_PAGE_TYPE} > {SIGNATURE_LOG_PAGE_SUBTYPE}",
        "classification_category": "non_codeable",
        "confidence": float(confidence) if confidence is not None else None,
        "duplicate_flag": False,
        "decided_by": SIGNATURE_LOG_DECIDED_BY,
        "needs_review": False,
    }


def _page_row(page_axes: Optional[page_result.PageResult], reasons: tuple[str, ...] = ()) -> dict[str, Any]:
    """The page's row: names, category and decided_by from its axes. The confidence
    (2026-11-14, user; CONFIDENCE_LOGIC.md section 12) is the page type's own (the leaf
    model's probability, backup or flipped: leaf.chosen_confidence), with no handwritten /
    thin-text multipliers; below the review band the page needs review. The older value
    (the leaf's strength x the page's doubts, ``reasons``) is kept as
    ``page_result.decision_confidence``, the weight continuity and the Final vote read."""
    page_type, page_subtype = page_result.page_names(page_axes)
    codeability = page_axes.codeability if page_axes else page_result.NEEDS_REVIEW
    path = [x for x in (page_axes.l1, page_axes.l2, page_axes.l3) if x] if page_axes else []
    confidence = conf.chosen(page_axes.page_type_confidence) if page_axes else None
    stored_axes = page_axes.as_json() if page_axes else None
    if stored_axes is not None:
        strength = (page_axes.leaf or {}).get("strength", page_axes.page_type_confidence)
        stored_axes["decision_confidence"] = conf.score(strength, *reasons, module="page_type")
    return {
        "page_type": page_type or UNKNOWN,
        "page_subtype": page_subtype or UNKNOWN,
        "model_type": " > ".join(path) or None,
        "classification_category": _AXES_CATEGORY.get(codeability, "non_codeable"),
        "confidence": confidence,
        "duplicate_flag": False,
        "decided_by": page_axes.decided_by if page_axes else "no_text",
        "needs_review": page_type is None or codeability == page_result.NEEDS_REVIEW or conf.needs_review(confidence) or (
            page_axes is not None and page_axes.decided_by == page_result.BY_OTHERS),
        "axes": stored_axes,
    }


def _encounter_answers(built: dict[int, tuple[dict[str, Any], Any, str]], texts: dict[int, str]) -> int:
    """The encounter model's answer for every classified page, as ``axes.encounter_model`` ({class,
    p, probs}; the class and numbers only). Without the model no page gets one (continuity then
    falls back to the family default). Returns the pages answered."""
    from modules.encounter import model_vote

    ids = [pid for pid in texts if (built[pid][0].get("axes") is not None)]
    try:
        answers = model_vote.predict([texts[pid] for pid in ids])
    except Exception as exc:  # noqa: BLE001 - one model failure must not sink the chart
        logger.warning("encounter model: no answers (%s)", str(exc)[:200])
        return 0
    done = 0
    for pid, answer in zip(ids, answers):
        if answer is None:
            continue
        top, p, probs = answer
        built[pid][0]["axes"]["encounter_model"] = {"class": top, "p": p, "probs": probs}
        done += 1
    return done


def llm_flags_of(row: dict[str, Any], page_axes: Optional[page_result.PageResult]) -> list[dict[str, Any]]:
    """A classified page's page-type flags for the LLM stage (blank / junk / duplicate / invoice /
    signature-log pages are never flagged: they have no page axes)."""
    from common.llm_flags import flag, threshold

    if page_axes is None:
        return []
    confidence = row.get("confidence")
    confidence = None if confidence is None else float(confidence)
    out = []
    if confidence is not None and confidence < float(threshold("T1", "confidence_below", 0.60)):
        out.append(flag("T1", confidence, decided_by=page_axes.decided_by))
    if page_axes.decided_by == page_result.BY_OTHERS:
        out.append(flag("T2", confidence))
    return out


def invoice_flag(row: dict[str, Any], worded: bool) -> list[dict[str, Any]]:
    """T3 (2026-12-21, user): a page typed Invoice (blank / junk's invoice step) or with invoice wording goes to the
    page type LLM, which keeps Invoice only for a bill."""
    from common.llm_flags import flag

    if row.get("page_type") == INVOICE_PAGE_TYPE or worded:
        confidence = row.get("confidence")
        return [flag("T3", None if confidence is None else float(confidence), invoice_typed=row.get("page_type") == INVOICE_PAGE_TYPE)]
    return []


def _record_llm_flags(chart_name: str, pages: list[dict[str, Any]], built: dict[int, tuple[dict[str, Any], Any, str]],
                      invoice_worded: frozenset[int] | set[int] = frozenset()) -> None:
    from common import llm_flags

    try:
        flagged = {pid: found for pid, (row, axes, _) in built.items()
                   if (found := llm_flags_of(row, axes) + invoice_flag(row, pid in invoice_worded))}
        llm_flags.record(chart_name, "page_type", flagged, {p["id"]: p.get("page_number") for p in pages})
    except Exception as exc:  # noqa: BLE001 - the flags never sink the stage
        logger.warning("page_subtype chart=%s: LLM flags not written (%s)", chart_name, type(exc).__name__)


PN_SIGNATURE_MARK = "unjunked_pn_signature:"
# Junk that stays junk: a card, a placeholder for a note not in the chart, the records vendor's page, a retrieval
# sheet, a fax cover (by their reasons).
_KEEP_JUNK_WORDS = ("placeholder for a note", "records vendor", "records-retrieval", "retrieval cover", "fax cover", "FAX:")


PLACEHOLDER_TEXT = re.compile(r"(?i)\bnot\s+been\s+retrieved\b|\bnote\s+not\s+downloaded\b|\bclick\s+here\s+to\s+view\b")


def may_unjunk(bj: dict[str, Any]) -> bool:
    """A junk page the Progress Note signature check may make Main again."""
    reason = str(bj.get("reason") or "")
    return str(bj.get("junk_subtype") or "") != "Cards" and not any(w.casefold() in reason.casefold() for w in _KEEP_JUNK_WORDS)


def staged_stats(chart_name: str, names: dict[int, str]) -> dict[int, dict[str, Any]]:
    """Each page's blank / junk measurements (staging/blank_junk.json pages[name].stats), by page id; {} unread."""
    import json

    from modules.blank_junk.stage import votes_path

    try:
        pages = json.loads(votes_path(chart_name).read_text(encoding="utf-8")).get("pages") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    return {pid: (pages.get(name) or {}).get("stats") or {} for pid, name in names.items()}


def signed_page(text: str, stats: Optional[dict[str, Any]]) -> bool:
    """The page carries a provider's signature (blank / junk's own test: kv_extract's Electronic Signature, an
    e-signature line or 'Signature: <name>'), and is not a placeholder for a note not in the chart."""
    from modules.blank_junk.llm_cases import provider_signed

    return provider_signed(text, stats)


def is_pn_signature(page_axes: Any) -> bool:
    """The page model reads the page as Progress Note / Signature."""
    from modules.page_classify.arbitration import path_of

    if page_axes is None:
        return False
    row = _page_row(page_axes, ())
    l1, l2, _ = path_of(row.get("page_type"), row.get("page_subtype"))
    return l1 == "Progress Note" and str(l2 or row.get("page_subtype") or "").strip().casefold() == "signature"


def unjunk_pn_signature_pages(chart_id: int, chart_name: str) -> int:
    """2026-12-16 (user: "Progress Note Signature Page if Junked should get unjunked"; "yes matters"): run at the end
    of the blank / junk stage, before member verification -- a junk page the page model reads as Progress Note /
    Signature is Main again (not a card, placeholder, vendor, retrieval or fax cover page). Returns the pages made
    Main. Never raises."""
    from common.db import revise_blank_junk_final

    try:
        with connect() as conn:
            bj_rows = get_blank_junk_final(conn, chart_id)
            junk = {pid: row for pid, row in bj_rows.items()
                    if str(row.get("blank_junk_flag") or "") == "junk" and may_unjunk(row)}
            if not junk:
                return 0
            prelim = get_ocr_texts(conn, chart_id, "tesseract")
            final1 = get_ocr_texts(conn, chart_id, "docling")
            final2 = get_ocr_texts(conn, chart_id, "azuredocintel")
            quality = get_quality_map(conn, chart_id)
            names = {int(p["id"]): str(p["page_name"]) for p in list_pages(conn, chart_id)}
        stats = staged_stats(chart_name, names)
        made: dict[int, str] = {}
        for pid, row in junk.items():
            f2, f1, pr = final2.get(pid), final1.get(pid), prelim.get(pid)
            text = best_page_text(final2=f2, final1=f1, prelim=pr, quality_row=quality.get(pid))
            # 2026-12-17 (user: "some contradiction here"; 56203266_49089246 p15, 4 words, no signature): the page
            # must carry a provider's signature (kv_extract's, an e-signature line or "Signature: <name>") as well.
            # 2026-12-30 (user): never a placeholder ("not been retrieved", "Note Not Downloaded", "click here to view").
            if PLACEHOLDER_TEXT.search(text or ""):
                continue
            if (text.strip() and signed_page(text, stats.get(pid))
                    and is_pn_signature(leaf.predict(text, tuple(_headings(f2, f1))))):
                made[pid] = str(row.get("junk_subtype") or "Others")
        if not made:
            return 0
        with connect() as conn:
            for pid, subtype in made.items():
                revise_blank_junk_final(conn, pid, blank_junk_flag="not_blank_junk", duplicate_of_page_id=None,
                                        reason=f"{PN_SIGNATURE_MARK}{subtype} (Progress Note signature page -> Main)")
            from modules.blank_junk.stage import _rewrite_csv

            _rewrite_csv(conn, chart_id, chart_name)
        from modules.blank_junk.stage import record_unjunked

        record_unjunked(chart_name, {names[pid]: f"{PN_SIGNATURE_MARK}{subtype} (Progress Note signature page -> Main)"
                                     for pid, subtype in made.items() if pid in names})
        logger.info("blank_junk chart=%s: %d junk Progress Note signature page(s) -> Main", chart_name, len(made))
        return len(made)
    except Exception as exc:  # noqa: BLE001 - the check never sinks the stage: the verdicts stand
        logger.warning("Progress Note signature unjunk not run for %s: %s", chart_name, exc)
        return 0


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            bj_rows = get_blank_junk_final(conn, chart_id)
            prelim = get_ocr_texts(conn, chart_id, "tesseract")
            final1 = get_ocr_texts(conn, chart_id, "docling")
            final2 = get_ocr_texts(conn, chart_id, "azuredocintel")
            quality = get_quality_map(conn, chart_id)

        counts = {"main": 0, "blank_junk": 0, "invoice": 0, "signature_log": 0, "review": 0, "model": 0, "canon": 0, "others": 0, "specialty": 0}
        # Every page's row first: a duplicate takes its original's page type, and the
        # original can come later in the chart.
        built: dict[int, tuple[dict[str, Any], Any, str]] = {}
        encounter_texts: dict[int, str] = {}
        # 2026-12-21 (user: "it is marking No. But page type is still invoice. Can it not rule out from future?"): the
        # blank / junk stage's invoice LLM check (bj_invoice) ran before this stage; a page it says is not an invoice
        # is classified as any page, so Extracted, Final and Final (LLM) all drop the Invoice type.
        invoice_worded: set[int] = set()  # 2026-12-21 (user: "No double check"): only a page typed Invoice is T3
        for page in ctx.pages:
            page_id = page["id"]
            bj = bj_rows.get(page_id) or {}
            flag = bj.get("blank_junk_flag") or "not_blank_junk"
            f2, f1, pr = final2.get(page_id), final1.get(page_id), prelim.get(page_id)
            page_axes = None
            if flag in BJ_EXCLUDE:
                row = _blank_junk_row(flag, bj.get("junk_subtype"), bj.get("confidence"))
                counts["blank_junk"] += 1
                source = ""
            elif is_invoice_page(bj.get("reason")):
                # 2026-11-05 (user): a page blank / junk kept as an invoice is Invoice /
                # Invoice Page, not classified again.
                row = _invoice_row(bj.get("confidence"))
                counts["invoice"] += 1
                source = _ocr_source_label(final2=f2, final1=f1, prelim=pr)
            elif is_signature_log_page(bj.get("reason")):
                row = _signature_log_row(bj.get("confidence"))
                counts["signature_log"] += 1
                source = _ocr_source_label(final2=f2, final1=f1, prelim=pr)
            else:
                text = best_page_text(final2=f2, final1=f1, prelim=pr, quality_row=quality.get(page_id))
                headings = tuple(_headings(f2, f1))
                # One leaf from the page-leaf model and the keyword canon (leaf.py; the
                # page-axes cascade was removed 2026-11-22, user).
                page_axes = leaf.predict(text, headings)
                encounter_texts[page_id] = text
                row = _page_row(page_axes, conf.page_reasons(
                    text, (quality.get(page_id) or {}).get("printed_or_handwritten")))
                if page_axes is not None:
                    counts["model"] += int(page_axes.decided_by == page_result.MODEL)
                    counts["canon"] += int(page_axes.decided_by == page_result.CANON)
                    counts["others"] += int(page_axes.decided_by == page_result.BY_OTHERS)
                    counts["specialty"] += int(page_axes.specialty is not None)
                counts["main"] += 1
                counts["review"] += int(row["needs_review"])
                source = _ocr_source_label(final2=f2, final1=f1, prelim=pr)
            built[page_id] = (row, page_axes, source)

        # 2026-12-06 (user; Overview stage 8): the encounter model per page, stored with the page's
        # axes; continuity decides each document's encounter type from these answers.
        counts["encounter_model"] = _encounter_answers(built, encounter_texts)

        for page_id, (row, _, _) in built.items():
            if not row["duplicate_flag"]:
                continue
            original = _original_of(bj_rows, page_id)
            reference = built.get(original, (None,))[0] if original is not None else None
            if reference is not None and reference.get("page_type"):
                row.update({key: reference.get(key) for key in DUPLICATE_COPIES})
                row["decided_by"] = f"duplicate_of:{original}"

        csv_rows: list[dict[str, Any]] = []
        staged: dict[str, dict[str, Any]] = {}
        with connect() as conn:
            for page in ctx.pages:
                page_id = page["id"]
                row, page_axes, source = built[page_id]
                upsert_page_classification(conn, chart_id=chart_id, page_id=page_id, **row)
                staged[page["page_name"]] = {"page_number": page.get("page_number"),
                                             **_staged_entry(row, page_axes, source)}
                if page_id in ctx.todo:
                    mark_completed(conn, ctx, page_id)

                category = row["classification_category"]
                csv_rows.append(
                    {
                        "chart_name": ctx.chart_name,
                        "page_name": page["page_name"],
                        "page_number": page.get("page_number"),
                        **{k: ("" if v is None else v) for k, v in row.items()
                           if k in CODEABLE_COLS},
                        "codability": _DISPLAY.get(category, ""),
                        "tag": category,
                        "is_codeable": _DISPLAY.get(category, ""),
                        "needs_review": "y" if row["needs_review"] else "n",
                        "ocr_source": source,
                        **{k: ("" if v is None else v)
                           for k, v in (page_axes.csv_columns() if page_axes else {}).items()},
                        "priority_rule": ((page_axes.leaf or {}).get("priority_rule") or {}).get("rule") or ""
                        if page_axes else "",
                    }
                )

        # 2026-12-08 (user): the LLM stage's page-type flags (modules/llm_assist): T1 a page type under
        # T1.confidence_below (0.60); T2 nothing named a type (Others).
        _record_llm_flags(ctx.chart_name, ctx.pages, built, invoice_worded)
        path = write_csv(imaging_csv(ctx.chart_name, "codeable"), CODEABLE_COLS, csv_rows)
        staged_path = write_staged(ctx.chart_name, staged)
        logger.info(
            "page_subtype chart=%s main=%d blank_junk=%d invoice=%d review=%d model=%d canon=%d others=%d "
            "specialty=%d → %s",
            ctx.chart_name, counts["main"], counts["blank_junk"], counts["invoice"], counts["review"],
            counts["model"], counts["canon"], counts["others"], counts["specialty"], path,
        )
        return {
            "chart_id": chart_id,
            "codeable_csv": str(path),
            "page_classification_json": str(staged_path) if staged_path else None,
            "pages_done": ctx.done,
            "skipped": ctx.skipped,
            **counts,
            "page_classifier": "leaf",
            "page_leaf": leaf.status(),
        }
