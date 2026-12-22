"""Stage: page sequencing (suggested order; does not reorder files).

2026-12-19 (user: "sequencing before continuity as it may be impacted"): it runs before continuity, on the
Extracted values (page classification, the page's own DOS, Key/Value signature, the blank / junk stage's
verdict -- v9 already ignores order-dependent values), and continuity reads the pages in its order
(``continuity.stage.sequenced_order``). Was: last, on Final (LLM) (2026-12-12).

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
    get_dos_map,
    get_page_classification_map,
    get_provider_signature_map,
    get_ocr_texts,
    get_quality_map,
    upsert_chart_sequencing,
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


def _iso(value: Any) -> Optional[str]:
    return value.isoformat() if hasattr(value, "isoformat") else (str(value) if value else None)


def extracted_rows(conn: Any, chart_id: int) -> dict[int, dict[str, Any]]:
    """Each page's Extracted values in the shape v9 reads (chart.ROW_COLUMNS): model_type / page_subtype from page
    classification, the page's own DOS (dos_source page), signature_present from Key/Value. No document_seq or
    duplicate: they come after continuity, and v9 does not read order-dependent values."""
    kinds = get_page_classification_map(conn, chart_id)
    dos = get_dos_map(conn, chart_id)
    sigs = get_provider_signature_map(conn, chart_id)
    out: dict[int, dict[str, Any]] = {}
    for pid in set(kinds) | set(dos) | set(sigs):
        kind, d, sig = kinds.get(pid) or {}, dos.get(pid) or {}, sigs.get(pid) or {}
        dos_from = _iso(d.get("date_of_service_from"))
        out[pid] = {"model_type": kind.get("model_type"), "page_subtype": kind.get("page_subtype"),
                    "dos_from": dos_from, "dos_to": _iso(d.get("date_of_service_to")) or dos_from,
                    "dos_source": "page" if dos_from else None,
                    "signature_present": sig.get("signature_present")}
    return out


def junk_sequences(pages: list[dict[str, Any]], verdicts: dict[int, str]) -> dict[int, int]:
    """Blank / junk / duplicate page id → its J number (1, 2, 3 … in page order). Main
    pages are not in it."""
    out: dict[int, int] = {}
    for page in sorted(pages, key=lambda p: int(p.get("page_number") or 0)):
        if verdicts.get(page["id"], "not_blank_junk") in BJ_EXCLUDE:
            out[page["id"]] = len(out) + 1
    return out


# The blank / junk LLM's junk answers that Final (LLM) always keeps (llm_assist/final_stage.py: no signed-page guard).
_JUNK_ALWAYS = ("bj_placeholder", "bj_card", "bj_contents")


def llm_blank_junk(chart_name: str, flags: dict[int, str]) -> dict[int, str]:
    """2026-12-22 (user: "if LLM makes junk into non junk -> page sequencing doesn't pick it"): the blank / junk
    stage's own LLM answer (staging/llm_answers.json), as Final (LLM) takes it -- a page the LLM made Main is
    sequenced as Main; a page it junked is left out only where Final (LLM) always keeps the junk (a placeholder,
    card, contents or empty-body page; the signed-page guard runs after continuity). Duplicates are untouched."""
    from common import llm_answers

    out = dict(flags)
    try:
        answers = llm_answers.read(chart_name, "blank_junk")
    except Exception:  # noqa: BLE001 - no answers: the stage's own verdict
        return out
    for pid, a in (answers or {}).items():
        if not isinstance(a, dict) or a.get("method") == "rejected" or not a.get("flag"):
            continue
        pid = int(pid)
        own, new = out.get(pid, "not_blank_junk"), str(a["flag"])
        if own == "duplicate" or new == own:
            continue
        if new not in ("blank", "junk"):
            out[pid] = new
        elif a.get("task") in _JUNK_ALWAYS or a.get("empty_body"):
            out[pid] = new
    return out


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            # 2026-12-19 (user): before continuity -- the blank / junk stage's verdict (Final = Extracted there).
            bj = llm_blank_junk(ctx.chart_name, get_blank_junk_flags(conn, chart_id, final_only=True))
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
            final_rows = extracted_rows(conn, chart_id)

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
        summary = chart_summary(found, v9_summary)
        with connect() as conn:
            upsert_chart_sequencing(conn, chart_id, chart_name=ctx.chart_name, **summary)
        logger.info(
            "page_sequencing chart=%s pages=%d → %s",
            ctx.chart_name,
            len(csv_rows),
            path,
        )
        return {
            "chart_id": chart_id,
            "sequencing_v9": v9_summary,
            "chart_sequence": summary,
            "sequencing_csv": str(path),
            "pages_done": ctx.done,
            "skipped": ctx.skipped,
        }



def drop_duplicates(conn: Any, chart_id: int, duplicate_ids: set[int]) -> int:
    """2026-12-19 (user: "Duplicate Pages - Skipped out of Page Sequence"): sequencing runs before the duplicate
    check, so a page found a duplicate afterwards leaves the Main series: no seq, method ``duplicate``; the Main
    pages left are numbered 1, 2, 3 ... again in their order. Returns the rows changed."""
    from common.db import get_sequencing_map

    rows = get_sequencing_map(conn, chart_id)
    changed = 0
    mains = sorted(((int(r["seq"]), pid) for pid, r in rows.items()
                    if r.get("seq") is not None and pid not in duplicate_ids), key=lambda t: (t[0], t[1]))
    wanted = {pid: k for k, (_, pid) in enumerate(mains, start=1)}
    for pid, row in rows.items():
        if pid in duplicate_ids:
            seq, method = None, "duplicate"
        elif pid in wanted:
            seq, method = wanted[pid], row.get("sequence_method")
        else:
            continue
        if row.get("seq") == seq and row.get("sequence_method") == method:
            continue
        upsert_sequencing(conn, chart_id=chart_id, page_id=pid,
                          original_page_number=row.get("original_page_number"), seq=seq,
                          confidence=None if seq is None else row.get("confidence"),
                          sequence_method=method, review_flag=bool(row.get("review_flag")))
        changed += 1
    return changed


def chart_summary(found: Optional[dict[Any, dict[str, Any]]], v9_summary: dict[str, Any]) -> dict[str, Any]:
    """The chart's sequencing in five numbers (2026-12-19, user: "Chart level sequencing - add or averaged"; chart_sequencing_results):
    method v9 / scan; the average and the lowest of the Main pages' confidence (v9's page_confidence, a ranking,
    not calibrated); v9's out-of-order estimate; how many Main pages it moved. Scan order: method only."""
    if not found or not v9_summary.get("ran"):
        return {"method": "scan", "confidence": None, "min_confidence": None, "p_out_of_order": None,
                "pages_moved": None, "main_pages": len(found or {}) or None}
    confs = [float(a["sequence_confidence"]) for a in found.values() if a.get("sequence_confidence") is not None]
    p_out = v9_summary.get("p_out_of_order")
    return {
        "method": "v9",
        "confidence": round(sum(confs) / len(confs), 4) if confs else None,
        "min_confidence": round(min(confs), 4) if confs else None,
        "p_out_of_order": round(float(p_out), 4) if p_out is not None else None,
        "pages_moved": int(v9_summary.get("moved_from_scan") or 0),
        "main_pages": len(found),
    }


def scan_order(pages: list[dict[str, Any]], junk_seq: dict[int, int]) -> dict[int, dict[str, Any]]:
    """The Main pages in scan order (v9 did not run): method ``scan``, no confidence, nothing flagged."""
    mains = sorted((p for p in pages if p["id"] not in junk_seq), key=lambda p: int(p.get("page_number") or 0))
    return {p["id"]: {"sequence_position": k, "sequence_method": "scan", "sequence_confidence": None,
                      "sequence_review_flag": False} for k, p in enumerate(mains, start=1)}
