"""Duplicate pages, found after continuity (2026-12-05, user: "duplicate among page check -- it should
ideally happen at the end post continuity logic check").

``DUPLICATE_CHECK_AT=continuity`` (the default): the blank / junk passes no longer look for
duplicates; continuity groups the documents first, then this check compares the Main pages with
the same rules as before (``modules/blank_junk/dup_rules.py``: body text, hard blocks, exact /
Rule A / Rule B, conflicts, "Copy of"). The date-of-service block reads the documents directly:
two Progress Note pages whose documents' Final DOS differ are never duplicates (it replaces
``duplicates.dos_block``, which had to guess the copy's dates before the documents existed).

Its verdicts are blank_junk_classification rows with ``pass_no`` 3 (``PASS_NO``), one per page
compared, so they are the final verdict and a re-run replaces them cleanly: continuity deletes the
chart's pass-3 rows before it starts, and so do the blank / junk passes. A duplicate then joins its
original's document, as before, and every stage after continuity skips it.

``DUPLICATE_CHECK_AT=blank_junk`` keeps the old behaviour (this module does nothing).
"""
from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

logger = logging.getLogger(__name__)

PASS_NO = 3
FOUND_AFTER = "found after continuity"


def enabled() -> bool:
    from common import config

    return getattr(config, "DUPLICATE_CHECK_AT", "continuity") != "blank_junk"


def clear(conn: Any, chart_id: int, page_ids: Sequence[int]) -> None:
    """Drop the chart's pass-3 (duplicate check) rows and re-stamp the final verdicts."""
    from common.db import delete_blank_junk, mark_blank_junk_final

    delete_blank_junk(conn, chart_id, PASS_NO, list(page_ids))
    mark_blank_junk_final(conn, chart_id)


def _dates(row: dict[str, Any]) -> frozenset[str]:
    return frozenset(str(d) for d in (row.get("final_dos_from"), row.get("final_dos_to")) if d)


def dos_block(inputs: Sequence[Any], rows: Sequence[dict[str, Any]], families: Sequence[str] = ("Progress Note",)):
    """The date-of-service block as a dup_rules hard block: two Progress Note pages whose documents'
    Final DOS differ (2026-11-11, user: Duplicate_Logic.md block 1)."""
    from modules.blank_junk.dup_rules import BLOCK_DOS

    index = {item.page_id: i for i, item in enumerate(inputs)}
    notes = {f.casefold() for f in families}

    def block(original: int, copy: int) -> str:
        a, b = index.get(original), index.get(copy)
        if a is None or b is None:
            return ""
        if not all((inputs[k].page_type or "").casefold() in notes for k in (a, b)):
            return ""
        mine, theirs = _dates(rows[b]), _dates(rows[a])
        return BLOCK_DOS if mine and theirs and mine != theirs else ""

    return block


def _ocr_source(page_id: int, final2: dict[int, Any], final1: dict[int, Any]) -> str:
    from apps.worker.stages._support import unwrap_ocr_content

    if unwrap_ocr_content(final2.get(page_id)).strip():
        return "azuredocintel"
    if unwrap_ocr_content(final1.get(page_id)).strip():
        return "docling"
    return "tesseract"


def run(chart_id: int, chart_name: str, pages: list[dict[str, Any]], inputs: list[Any],
        rows: list[dict[str, Any]], bj: dict[int, dict[str, Any]], *,
        families: Sequence[str] = ("Progress Note",)) -> dict[str, Any]:
    """Compare the Main pages, write their pass-3 verdicts, and mark the duplicates in ``inputs``
    (kind ``duplicate``, no text). Returns {"duplicates": {page_id: original}, "records": ...}."""
    from common.config import page_image_path
    from common.db import (
        connect, get_ocr_texts, list_manifest_members, mark_blank_junk_final, non_printed_page_ids,
        upsert_blank_junk,
    )
    from apps.worker.stages._support import unwrap_ocr_content
    from modules import confidence as conf
    from modules.blank_junk import stage as bj_stage
    from modules.continuity.signature import signed_page_names

    dup_rules = bj_stage.dup_rules
    method = bj_stage.method
    with connect() as conn:
        final1 = get_ocr_texts(conn, chart_id, "docling")
        final2 = get_ocr_texts(conn, chart_id, "azuredocintel")
        prelim = get_ocr_texts(conn, chart_id, "tesseract")
        needs_image = set(non_printed_page_ids(conn, chart_id))
        manifest_rows = list_manifest_members(conn, chart_id=chart_id)

    def text_of(page_id: int) -> str:
        """Every page on one OCR engine where it can be: Docling (it reads every page), else the
        page's best text (as blank / junk pass 2 compared them)."""
        return (unwrap_ocr_content(final1.get(page_id)) or unwrap_ocr_content(final2.get(page_id))
                or unwrap_ocr_content(prelim.get(page_id)))

    signed_names = signed_page_names(chart_name)
    names = bj_stage.member_name_words(manifest_rows)
    signed: set[int] = set()
    for page in pages:
        pid = page["id"]
        if page["page_name"] in signed_names:
            signed.add(pid)
        elif names and bj_stage.patient_signed(
                [unwrap_ocr_content(t.get(pid)) for t in (final2, final1, prelim)], names):
            signed.add(pid)
    details = bj_stage.signature_details(chart_name)
    page_by_id = {page["id"]: page for page in pages}
    kinds = {item.page_id: item.kind for item in inputs}
    candidates = [
        dup_rules.Page(
            page_id=page["id"], position=i, text=text_of(page["id"]),
            signed=page["id"] in signed,
            signature=bj_stage._signature_key(details.get(page["page_name"])),
            needs_image=page["id"] in needs_image,
            image=page_image_path(chart_name, page["page_name"]),
        )
        for i, page in enumerate(pages)
        if kinds.get(page["id"]) == "main"
    ]
    cfg = dup_rules.settings(method.canon().raw.get("duplicate_logic"))
    outcomes = dup_rules.find(candidates, all_texts=[text_of(page["id"]) for page in pages], cfg=cfg,
                              extra_block=dos_block(inputs, rows, families))

    duplicates: dict[int, int] = {}
    records: dict[str, dict[str, Any]] = {}
    with connect() as conn:
        for page_id, out in outcomes.items():
            page = page_by_id[page_id]
            final = bj.get(page_id) or {}
            record = bj_stage.duplicate_record(out, page_by_id)
            record["checked"] = FOUND_AFTER
            similarity = (out.closest or {}).get("similarity")
            flag, original, reason = "not_blank_junk", None, str(final.get("reason") or "")
            confidence = final.get("confidence")
            if out.is_duplicate and out.original is not None:
                flag, original = "duplicate", out.original
                reason = (f"duplicate_of_page_id:{out.original} ({out.rule}, score={out.score:.4f}, "
                          f"{out.distance} pages apart; {FOUND_AFTER})")
                confidence = conf.duplicate_match(out.score)
                duplicates[page_id] = out.original
            elif out.label == "copy" and out.original is not None:
                original = out.original
                note = (f"{bj_stage.SAME_CONTENT_MARK}{out.original} (Copy of: 100% text match, "
                        f"blocked by {out.blocked_by}; {FOUND_AFTER})")
                reason = f"{reason}; {note}" if reason else note
            elif out.review:
                note = (f"{bj_stage.REVIEW_MARK}{out.review} (a partial match to page id {out.original}, "
                        f"as is page id {out.conflict_with}; {FOUND_AFTER})")
                reason = f"{reason}; {note}" if reason else note
            upsert_blank_junk(
                conn, chart_id=chart_id, page_id=page_id, pass_no=PASS_NO, blank_junk_flag=flag,
                ocr_source=_ocr_source(page_id, final2, final1), junk_subtype=None,
                duplicate_of_page_id=original, confidence=confidence, reason=reason or None,
                duplicate_confidence=similarity,
            )
            records[page["page_name"]] = {"record": record, "closest": out.closest and {
                **out.closest, "page_name": (page_by_id.get(out.closest["page_id"]) or {}).get("page_name")},
                "flag": flag, "reason": reason, "confidence": confidence}
        mark_blank_junk_final(conn, chart_id)
        try:
            bj_stage._rewrite_csv(conn, chart_id, chart_name)
        except Exception:  # noqa: BLE001 - the CSV is a convenience; the database is the record
            logger.warning("duplicate check chart=%s: junk CSV not rewritten", chart_name)
    try:
        bj_stage.record_duplicate_check(chart_name, records)
    except Exception as exc:  # noqa: BLE001 - never lose the run over the debug file
        logger.warning("duplicate check chart=%s: blank_junk.json not updated: %s", chart_name, exc)

    for item in inputs:
        if item.page_id in duplicates:
            item.kind, item.duplicate_of, item.text = "duplicate", duplicates[item.page_id], ""
            item.dos_from = item.dos_to = ""
    logger.info("duplicate check chart=%s (after continuity): %d page(s) compared, %d duplicate(s)",
                chart_name, len(outcomes), len(duplicates))
    return {"compared": len(outcomes), "duplicates": {str(k): v for k, v in duplicates.items()},
            "copies": sum(1 for r in records.values() if r["record"].get("label", "").startswith("Copy of")),
            "conflicts": sum(1 for r in records.values() if r["record"].get("review"))}
