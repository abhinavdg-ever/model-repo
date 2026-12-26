"""Give memory back when a chart ends (2026-12-26, user: "Remove the memory redundancies and implement whatever
we can without impacting the flow").

``after_chart(chart_name)``, called once a chart's run is over (finished, failed or stopped):

1. **Cosmos cache:** with ``DB_BACKEND`` cosmos or both, the process's CosmosStore drops the chart's documents
   (pages, OCR text, results). Every write was already upserted, so nothing is lost; the next touch reloads it.
2. **Python garbage:** ``gc.collect()`` frees the chart's page images, OCR JSON and cycles now rather than later.
3. **glibc:** ``malloc_trim(0)`` hands freed heap pages back to the OS (Linux only), so the container's memory
   goes down after a chart instead of staying at its peak.

Never raises: releasing memory must not change a run's outcome. ``MEMORY_RELEASE=false`` turns it off.
"""
from __future__ import annotations

import gc
import logging
import os
import sys

logger = logging.getLogger(__name__)


def _enabled() -> bool:
    return (os.environ.get("MEMORY_RELEASE") or "true").strip().casefold() not in {"0", "false", "no", "off"}


def _evict_cosmos(chart_name: str) -> int:
    from common.config import DB_BACKEND

    if DB_BACKEND not in ("cosmos", "both"):
        return 0
    from common.db import cosmos_store

    dropped = 0
    for store in (cosmos_store._STORE, cosmos_store._MIRROR):
        if store is not None:
            dropped += store.evict_chart(chart_name)
    return dropped


def _malloc_trim() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    import ctypes

    try:
        return bool(ctypes.CDLL("libc.so.6").malloc_trim(0))
    except (OSError, AttributeError):
        return False


def after_chart(chart_name: str, pages: object = None) -> dict[str, object]:
    """Release what the chart held; what was done, for the log. With MEMORY_PROFILE on, the RSS at each step
    goes to memory_charts.<date>.csv (the one-worker memory test, utilities/memory_report.py)."""
    if not chart_name:
        return {}
    from common import memory_profile

    profiling = memory_profile.enabled()
    rss = memory_profile.process_rss if profiling else (lambda: None)
    if not _enabled():
        if profiling:  # nothing released: the chart's own end is the only reading
            end = rss()
            memory_profile.chart_released(chart_name, pages, end, end, end)
        return {}
    out: dict[str, object] = {}
    rss_end = rss()
    try:
        out["cosmos_pages_dropped"] = _evict_cosmos(chart_name)
    except Exception:  # noqa: BLE001 - housekeeping
        logger.warning("could not drop chart %s from the Cosmos cache", chart_name, exc_info=True)
    rss_gc = rss_end
    try:
        out["gc_objects"] = gc.collect()
        rss_gc = rss()
        out["malloc_trim"] = _malloc_trim()
    except Exception:  # noqa: BLE001 - housekeeping
        logger.warning("memory release after chart %s failed", chart_name, exc_info=True)
    if profiling:
        memory_profile.chart_released(chart_name, pages, rss_end, rss_gc, rss())
    logger.info("memory released after chart %s: %s", chart_name, out)
    return out
