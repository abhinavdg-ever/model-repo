"""Stage ``duplicates`` (2026-12-12, user; overhaul doc 6a): the duplicate check moves out of continuity
into its own stage, right after it and before page sequencing. The rules are unchanged
(``dup_check``: body text, images, Progress Note DOS). A page marked Duplicate or Copy skips every later
LLM call.

It groups the chart as continuity did (``continuity.stage.build_documents``), compares the documents, and
when it finds a duplicate, the duplicate joins its original's document: the documents, Progress Note
sections and encounters are written again, and the duplicate's continuity row is dropped. With none
found, continuity's documents stand untouched.
"""
from __future__ import annotations

import logging
from typing import Any

from apps.worker.stages._support import mark_completed, stage_run
from common.db import connect
from modules.continuity import dup_check

logger = logging.getLogger(__name__)

STAGE = "duplicates"


def run(chart_id: int, *, force: bool = False) -> dict[str, Any]:
    from modules.continuity.stage import build_documents

    with stage_run(chart_id, STAGE, force=force) as ctx:
        if not dup_check.enabled():  # DUPLICATE_CHECK_AT=blank_junk: the blank / junk stage decided them
            with connect() as conn:
                for page in ctx.pages:
                    if page["id"] in ctx.todo:
                        mark_completed(conn, ctx, page["id"])
            return {"chart_id": chart_id, "duplicate_check": None, "reason": "DUPLICATE_CHECK_AT=blank_junk"}
        with connect() as conn:  # this stage's own verdicts of an earlier run
            dup_check.clear(conn, chart_id, [page["id"] for page in ctx.pages])
        out = build_documents(chart_id, ctx, check_duplicates=True)
        found = out.get("duplicate_check") or {}
        logger.info("duplicates chart=%s duplicates=%s documents rewritten=%s", ctx.chart_name,
                    found.get("duplicates"), out.get("documents_rewritten", True))
        return out
