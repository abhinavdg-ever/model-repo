"""Stage: encounter type -- retired 2026-12-06 (user; Imaging Pipeline Overview stages 8 and 10).

The encounter model now runs per page in the page-type stage (``axes.encounter_model``) and continuity
decides each document's encounter type (``modules/continuity/encounter.py``), writing
``encounter_type_results`` and ``imaging/<chart>_encounter.csv``. This stage stays in the chain only
until the 14-stage chain (Overview step 10) removes it: it marks its pages done and writes nothing.
"""
from __future__ import annotations

from typing import Any

from apps.worker.stages._support import mark_completed, stage_run
from common.db import connect

STAGE = "encounter_type"


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    with stage_run(chart_id, STAGE, force=force) as ctx:
        with connect() as conn:
            for page_id in list(ctx.todo):
                mark_completed(conn, ctx, page_id)
        return {"chart_id": chart_id, "decided_in": "continuity", "pages_done": ctx.done, "skipped": ctx.skipped}
