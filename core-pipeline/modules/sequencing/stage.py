"""Stage: page sequencing (suggested order; does not reorder files).

The order is the trained v9 model's (``modules/sequencing_v9``; 2026-12-16, user: "remove the older sequencing
and replace with this" -- the ported rules engine and the pair-model repair are gone). It reads every page's best
text, its Final row, the OCR line positions and the page image. Model under ``SEQUENCING_MODEL_DIR`` (default
``models/sequencing/v9``). Without it, or when it fails, the Main pages keep their scan order (``sequence_method``
``scan``) and the summary says why.

Writes DB + ``imaging/<chart>_sequencing.csv`` (+ ``staging/sequencing.json`` when v9 ran).
``currentSequence`` = file/page order; ``actualSequence`` = suggested ``seq``.

Two series: Main pages are ordered 1, 2, 3 ...; blank / junk pages are left out of the
ordering and numbered J1, J2 ... in page order (``seq`` NULL, ``sequence_method``
``blank_junk``; the CSV says ``J1``). A complete duplicate is in the J series too
(2026-10-25, user). Accuracy compares Main pages with Main pages only.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from common.db import (
    connect,
    get_blank_junk_flags,
    get_imaging_final_llm_map,
    get_imaging_final_map,
    get_ocr_texts,
    get_quality_map,
    set_final_seq,
    upsert_sequencing,
)
from common.db.paths import imaging_csv, write_csv
from apps.worker.stages._support import (
    BJ_EXCLUDE,
    best_page_text,
    mark_completed,
    mark_skipped,
    stage_run,
)
from modules.sequencing_v9.model_repo import run_v9

logger = logging.getLogger(__name__)

STAGE = "page_sequencing"

SEQ_COLS = [
    "chart_name",
    "page_name",
    "page_number",
    "current_sequence",
    "actual_sequence",
    "sequence_method",
    "confidence",
    "review_flag",
    "stream_id",
    "ocr_source",
]


def _ocr_source_label(
    *,
    final2: Optional[str],
    final1: Optional[str],
    prelim: Optional[str],
) -> str:
    if final2 and str(final2).strip():
        return "final2"
    if final1 and str(final1).strip():
        return "final1"
    if prelim and str(prelim).strip():
        return "prelim"
    return ""


def junk_sequences(pages: list[dict[str, Any]], verdicts: dict[int, str]) -> dict[int, int]:
    """Blank / junk / duplicate page id → its J number (1, 2, 3 … in page order). Main
    pages are not in it."""
    out: dict[int, int] = {}
    for page in sorted(pages, key=lambda p: int(p.get("page_number") or 0)):
        if verdicts.get(page["id"], "not_blank_junk") in BJ_EXCLUDE:
            out[page["id"]] = len(out) + 1
    return out


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            # 2026-12-12 (user: page sequence runs on Final (LLM) values): the blank / junk / duplicate
            # verdict of imaging_final_llm (the LLM's where it answered), else the stage's own.
            bj = {pid: str(row.get("blank_junk_flag") or "not_blank_junk")
                  for pid, row in get_imaging_final_llm_map(conn, chart_id).items()}
            if not bj:
                bj = get_blank_junk_flags(conn, chart_id, final_only=True)
            drop = [
                pid
                for pid in ctx.todo
                if bj.get(pid, "not_blank_junk") in BJ_EXCLUDE
            ]
            mark_skipped(conn, ctx, drop, "blank_junk")
            todo = set(ctx.todo)

            prelim = get_ocr_texts(conn, chart_id, "tesseract")
            final1 = get_ocr_texts(conn, chart_id, "docling")
            final2 = get_ocr_texts(conn, chart_id, "azuredocintel")
            quality = get_quality_map(conn, chart_id)
            final_rows = get_imaging_final_map(conn, chart_id)

        sources: dict[int, str] = {}
        texts: dict[int, str] = {}  # every page's, the set-aside ones too (v9 reads where they sit)
        junk_seq = junk_sequences(ctx.pages, bj)
        for page in ctx.pages:
            page_id = page["id"]
            f2 = final2.get(page_id)
            f1 = final1.get(page_id)
            pr = prelim.get(page_id)
            sources[page_id] = _ocr_source_label(final2=f2, final1=f1, prelim=pr)
            texts[page_id] = best_page_text(final2=f2, final1=f1, prelim=pr, quality_row=quality.get(page_id))

        found, v9_summary = run_v9(ctx.chart_name, ctx.pages, texts, bj, final_rows)
        by_str_id = {str(pid): a for pid, a in (found or scan_order(ctx.pages, junk_seq)).items()}

        csv_rows: list[dict[str, Any]] = []
        with connect() as conn:
            for page in ctx.pages:
                page_id = page["id"]
                a = by_str_id.get(str(page_id)) or {}
                current = int(page.get("page_number") or 0) or None
                actual = a.get("sequence_position")
                conf = a.get("sequence_confidence")
                method = a.get("sequence_method") or ""
                review = bool(a.get("sequence_review_flag"))
                shown: Any = actual if actual is not None else ""
                if page_id in junk_seq:
                    # J1..Jn is scan order among the set-aside pages: nothing is decided.
                    method, shown, conf = "blank_junk", f"J{junk_seq[page_id]}", None

                if page_id in todo or force:
                    upsert_sequencing(
                        conn,
                        chart_id=chart_id,
                        page_id=page_id,
                        original_page_number=current,
                        seq=int(actual) if actual is not None else None,
                        confidence=float(conf) if conf is not None else None,
                        sequence_method=method or None,
                        review_flag=review,
                    )
                # One sequence, shared by Final and Final (LLM).
                set_final_seq(conn, chart_id=chart_id, page_id=page_id,
                              seq=int(actual) if actual is not None else None)
                if page_id in todo:
                    mark_completed(conn, ctx, page_id)

                csv_rows.append(
                    {
                        "chart_name": ctx.chart_name,
                        "page_name": page["page_name"],
                        "page_number": page.get("page_number"),
                        "current_sequence": current or "",
                        "actual_sequence": shown,
                        "sequence_method": method,
                        "confidence": conf if conf is not None else "",
                        "review_flag": "y" if review else "n",
                        "stream_id": "",
                        "ocr_source": sources.get(page_id, ""),
                    }
                )

        path = write_csv(
            imaging_csv(ctx.chart_name, "sequencing"), SEQ_COLS, csv_rows
        )
        logger.info(
            "page_sequencing chart=%s pages=%d → %s",
            ctx.chart_name,
            len(csv_rows),
            path,
        )
        return {
            "chart_id": chart_id,
            "sequencing_v9": v9_summary,
            "sequencing_csv": str(path),
            "pages_done": ctx.done,
            "skipped": ctx.skipped,
        }



def scan_order(pages: list[dict[str, Any]], junk_seq: dict[int, int]) -> dict[int, dict[str, Any]]:
    """The Main pages in scan order (v9 did not run): method ``scan``, no confidence, nothing flagged."""
    mains = sorted((p for p in pages if p["id"] not in junk_seq), key=lambda p: int(p.get("page_number") or 0))
    return {p["id"]: {"sequence_position": k, "sequence_method": "scan", "sequence_confidence": None,
                      "sequence_review_flag": False} for k, p in enumerate(mains, start=1)}
