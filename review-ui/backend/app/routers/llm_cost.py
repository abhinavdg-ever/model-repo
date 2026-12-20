"""Admins: LLM cost by chart (2026-12-20, user: "llm cost add to review UI under the profile for admin")."""

import logging
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from app.core.config import Settings, get_settings
from app.routers.deps import _admin_with_db, current_user
from app.services.auth import SignedInUser
from app.services.db import connection

logger = logging.getLogger("review_ui.api")
router = APIRouter()

# core-pipeline apps/worker/usage.py COST_TYPES: the type columns of chart_llm_cost.
COST_TYPES = ("rotation", "readability", "blank_junk", "page_type", "member", "signature", "dos", "encounter",
              "duplicates", "other")


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


@router.get("/llm-cost")
def get_llm_cost(
    settings: Settings = Depends(get_settings),
    user: SignedInUser | None = Depends(current_user),
    limit: int = Query(default=2000, ge=1, le=10000),
) -> dict[str, Any]:
    """chart_llm_cost: one row per chart -- its last run, pages, LLM cost by type, Doc Intel and total."""
    _admin_with_db(user, settings, what="see the LLM cost", kept="LLM cost is kept")
    try:
        with connection(settings.database_url, settings.db_schema) as conn, conn.cursor() as cur:
            cur.execute("SELECT to_regclass('chart_llm_cost') IS NOT NULL")
            found = cur.fetchone()
            present = found[0] if not isinstance(found, dict) else next(iter(found.values()))
            if not present:
                return {"types": list(COST_TYPES), "items": [], "missing_table": True}
            cur.execute("SELECT * FROM chart_llm_cost ORDER BY last_run_completed_at DESC NULLS LAST LIMIT %s",
                        (limit,))
            names = [d[0] for d in cur.description]
            rows = [r if isinstance(r, dict) else dict(zip(names, r)) for r in cur.fetchall()]
    except Exception as exc:
        logger.warning("llm cost read failed: %s", exc)
        raise HTTPException(status_code=502, detail="Could not read the LLM cost") from exc
    return {"types": list(COST_TYPES),
            "items": [{k: _plain(v) for k, v in r.items() if k not in ("id", "created_at", "updated_at")}
                      for r in rows]}
