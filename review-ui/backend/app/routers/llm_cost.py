"""Admins: LLM cost by chart (2026-12-20, user: "llm cost add to review UI under the profile for admin")."""

import logging
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from app.core.config import Settings, get_settings
from app.routers.deps import _admin_with_db, current_user
from app.services.auth import SignedInUser
from app.services.chart_tags import chart_tags_map
from app.services.db import connection

logger = logging.getLogger("review_ui.api")
router = APIRouter()

# core-pipeline apps/worker/usage.py COST_TYPES: the type columns of chart_llm_cost.
COST_TYPES = ("rotation", "readability", "blank_junk", "page_type", "member", "signature", "dos", "encounter",
              "duplicates", "other")
# 2026-12-20 (user: "For Doc Intel - even for rerun get the number of pages with finalocr2 - multiply by" ... "make it 0.6 per 1000 only"):
# Doc Intel is the chart's pages Azure read (Final OCR 2 "sent": true) times this, whatever the last run spent.
DOCINTEL_PER_PAGE = 0.0006  # $0.60 per 1000 pages (user, 2026-12-20: "make it 0.6 per 1000 only")
PAGES_PER_CHART = 70  # the top row's cost per chart (user: "assuming 60 pages per chart"; 70 since 2026-12-21)

_ROWS = """
SELECT k.*, c.run_id, c.batch_id, COALESCE(NULLIF(d.pages, 0), u.pages, 0) AS docintel_pages
  FROM chart_llm_cost k
  JOIN chart_list c ON c.id = k.chart_id
  -- 2026-12-20 (user: "Doc intel count is wrong now"; "it shows Skipped or High Quality on the frontend"): the pages
  -- Final OCR 2 actually read -- its row marked "sent", or holding text with no skippedReason (a skipped / high
  -- quality printed / no ink page has one and no text), as the OCR tab shows them.
  LEFT JOIN (SELECT chart_id, COUNT(DISTINCT page_id) AS pages
               FROM ocr_results
              WHERE ocr_type = 'azuredocintel'
                AND (position('"sent": true' in COALESCE(raw_text, '')) > 0
                     OR (position('"skippedReason": "' in COALESCE(raw_text, '')) = 0
                         AND position('"content": ""' in COALESCE(raw_text, '')) = 0
                         AND position('"sent": false' in COALESCE(raw_text, '')) = 0
                         AND COALESCE(char_count, 0) > 0))
              GROUP BY chart_id) d ON d.chart_id = k.chart_id
  -- No such rows: the pages Azure read in the chart's latest run that used it (run_usage).
  LEFT JOIN (SELECT DISTINCT ON (chart_id) chart_id, docintel_pages AS pages
               FROM run_usage
              WHERE chart_id IS NOT NULL AND docintel_pages > 0
              ORDER BY chart_id, started_at DESC) u ON u.chart_id = k.chart_id
 ORDER BY k.last_run_completed_at DESC NULLS LAST
 LIMIT %s
"""


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _row(raw: dict[str, Any], tags: list[str]) -> dict[str, Any]:
    row = {k: _plain(v) for k, v in raw.items() if k not in ("id", "created_at", "updated_at", "docintel_cost",
                                                              "total_cost")}
    row["run_id"] = str(raw["run_id"]) if raw.get("run_id") else None
    row["batch_id"] = str(raw["batch_id"]) if raw.get("batch_id") else None
    row["tags"] = tags
    docintel = round(int(raw.get("docintel_pages") or 0) * DOCINTEL_PER_PAGE, 6)
    row["docintel_cost"] = docintel
    row["total_cost"] = round(float(raw.get("llm_cost") or 0) + docintel, 6)
    return row


@router.get("/llm-cost")
def get_llm_cost(
    settings: Settings = Depends(get_settings),
    user: SignedInUser | None = Depends(current_user),
    limit: int = Query(default=5000, ge=1, le=20000),
) -> dict[str, Any]:
    """chart_llm_cost: one row per chart -- its run, batch, tags, last run, pages, LLM cost by type, Doc Intel
    (pages with Final OCR 2 x DOCINTEL_PER_PAGE) and total."""
    _admin_with_db(user, settings, what="see the LLM cost", kept="LLM cost is kept")
    base = {"types": list(COST_TYPES), "docintel_per_page": DOCINTEL_PER_PAGE, "pages_per_chart": PAGES_PER_CHART}
    from app.services import backend

    if backend.reads_cosmos():
        return {**base, "items": _cosmos_rows(settings, limit)}
    try:
        with connection(settings.database_url, settings.db_schema) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('chart_llm_cost') IS NOT NULL AS present")
            found = cur.fetchone()
            present = found["present"] if isinstance(found, dict) else found[0]
            if not present:
                return {**base, "items": [], "missing_table": True}
            cur.execute(_ROWS, (limit,))
            names = [d[0] for d in cur.description]
            rows = [r if isinstance(r, dict) else dict(zip(names, r)) for r in cur.fetchall()]
        try:
            tags = chart_tags_map(settings.database_url, settings.db_schema)
        except Exception as exc:  # noqa: BLE001 - tags are a filter, not the table
            logger.warning("llm cost: tags not read: %s", exc)
            tags = {}
    except Exception as exc:
        logger.warning("llm cost read failed: %s", exc)
        raise HTTPException(status_code=502, detail="Could not read the LLM cost") from exc
    return {**base, "items": [_row(r, tags.get(str(r.get("chart_name")), [])) for r in rows]}


def _cosmos_rows(settings: Settings, limit: int) -> list[dict[str, Any]]:
    """The charts' cost documents in ``metrics`` (period "cost", written by core-pipeline after each run)."""
    from app.services import backend

    try:
        docs = backend.cosmos().query("metrics", "SELECT * FROM c", "cost")
        try:
            tags = chart_tags_map(settings.database_url, settings.db_schema)
        except Exception as exc:  # noqa: BLE001 - tags are a filter, not the table
            logger.warning("llm cost: tags not read: %s", exc)
            tags = {}
    except Exception as exc:
        logger.warning("llm cost read failed: %s", exc)
        raise HTTPException(status_code=502, detail="Could not read the LLM cost") from exc
    docs = _shown_deployment([d for d in docs if d.get("period") == "cost"])
    docs = sorted(docs, key=lambda d: str(d.get("last_run_completed_at") or ""), reverse=True)[:limit]
    keep = ("period", "_rid", "_self", "_etag", "_attachments", "_ts", "updated_at")
    return [_row({k: v for k, v in d.items() if k not in keep}, tags.get(str(d.get("chart_name")), []))
            for d in docs]


def _shown_deployment(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One cost document per chart: the deployment this request reads (latest unless chosen, some excluded)."""
    from app.services import deployment_choice
    from app.store.cosmos import deployment

    by_chart: dict[str, list[dict[str, Any]]] = {}
    for d in docs:
        by_chart.setdefault(str(d.get("chart_name")), []).append(d)
    version, skip = deployment_choice.choice()
    out = []
    for found in by_chart.values():
        mine = {deployment.of(d): d for d in found}
        shown = deployment.choose(mine, version, skip)
        if shown is not None:
            out.append(mine[shown])
    return out
