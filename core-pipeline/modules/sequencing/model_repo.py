"""The link to model-repo's page_sequencing stage (core-pipeline/modules/sequencing/stage.py).

v9 is the page order (2026-12-16, user: it replaced the older rules + pair model). Its order also goes to
``staging/sequencing.json`` (page names, positions and confidence; no page text). A missing model file or any
error leaves the scan order, named in the stage's summary. Only this file knows about model-repo; the rest of
the package has no link to it.
"""
from __future__ import annotations

import logging
from typing import Any

from .chart import Page
from .engine import Order, load, missing_files

logger = logging.getLogger(__name__)

STAGING_FILE = "sequencing.json"
METHOD = "v9"


def run_v9(chart_name: str, pages: list[dict[str, Any]], texts: dict[Any, str], verdicts: dict[Any, str],
           final_rows: dict[Any, dict[str, Any]]) -> tuple[dict[Any, dict[str, Any]], dict[str, Any]]:
    """Order one chart's Main pages with v9 (2026-12-16, user: "remove the older sequencing and replace with this").

    ``pages``: the page_list rows, every page. ``texts``: best_page_text by page id. ``verdicts``: the blank / junk
    flag by page id the stage uses. ``final_rows``: imaging_final rows by page id.

    Returns (page id -> {sequence_position, sequence_method, sequence_confidence, sequence_review_flag}, summary).
    The first is empty when v9 did not run (model files missing, an error): the summary says why, and the stage
    keeps the scan order."""
    from common.config import SEQUENCING_MODEL_DIR

    try:
        missing = missing_files(SEQUENCING_MODEL_DIR)
        if missing:
            return {}, {"ran": False, "reason": f"model files missing: {', '.join(missing)}"}
        found = load(SEQUENCING_MODEL_DIR).order_pages(
            _pages(chart_name, pages, texts, verdicts, final_rows), chart_name)
    except Exception as exc:  # noqa: BLE001 - v9 never stops the stage
        logger.exception("sequencing v9 failed for chart=%s; scan order kept", chart_name)
        return {}, {"ran": False, "reason": f"{type(exc).__name__}: {exc}"[:200]}

    by_number = {int(p["page_number"]): p for p in pages}
    moved = set(found.moved)
    out: dict[Any, dict[str, Any]] = {}
    rows = []
    for number, place in found.position.items():
        page = by_number[number]
        confidence = _confidence(found, number)
        # A page v9 moved is flagged for review. Its confidence is not calibrated.
        out[page["id"]] = {"sequence_position": place, "sequence_method": METHOD,
                           "sequence_confidence": confidence, "sequence_review_flag": number in moved}
        rows.append({"page": page["page_name"], "scan_page": number, "v9": place, "confidence": confidence})
    summary = {
        "ran": True, "pages": len(rows), "moved_from_scan": len(found.moved),
        "p_out_of_order": None if found.p_out_of_order is None else round(found.p_out_of_order, 4),
        "margin": found.margin,
    }
    _write(chart_name, {**summary, "order": rows})
    return out, summary


def _confidence(found: Order, number: int) -> float | None:
    """None for a chart's only Main page: nothing was ordered."""
    value = found.confidence.get(number)
    return None if value is None else round(value, 4)


def _pages(chart_name: str, pages, texts, verdicts, final_rows) -> list[Page]:
    from common.config import page_image_path
    from modules.continuity.layout import load_pages

    final2, final1 = load_pages(chart_name, "final2"), load_pages(chart_name, "final1")
    out = []
    for p in pages:
        name = p["page_name"]
        image = page_image_path(chart_name, name)
        row = {**(final_rows.get(p["id"]) or {}), "page_id": p["id"],
               "blank_junk_flag": verdicts.get(p["id"], "not_blank_junk")}
        out.append(Page(page_name=name, page_number=int(p["page_number"]), text=texts.get(p["id"]) or "", row=row,
                        final2=final2.get(name), final1=final1.get(name), image=image if image.is_file() else None))
    return out


def _write(chart_name: str, body: dict[str, Any]) -> None:
    from common.config import staging_dir
    from common.staging_files import write_json

    if write_json(staging_dir(chart_name) / STAGING_FILE, {"version": 1, "chart_name": chart_name, **body}) is None:
        logger.warning("sequencing v9 chart=%s: %s not written", chart_name, STAGING_FILE)
