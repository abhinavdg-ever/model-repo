"""The plain-English part of every ``staging/*.json`` (2026-11-29, user: "simplify the staging json
so it is understandable -- the features, common English and status; which rule / probability").

Every staging file now starts the same way::

    {"version": ..., "chart_name": ..., "updated_at": ...,
     "about":   {"what": "...", "fields": {"status": "...", ...}},
     "summary": [ {one row per page (or per pair of pages): status, rule, probability, features}, ... ],
     ...the detailed sections the pipeline reads, unchanged...}

``summary`` is for people: plain words, percentages as "93%", Yes / No. The sections after it keep
their keys and numbers because stages and review-ui read them.

With ``STAGING_DEBUG=true`` the chart's ``staging/`` folder is also written out with the chart
(blob or local, apps/worker/jobs/export_chart.py).
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

HEADER_KEYS = ("version", "chart_name", "updated_at", "written_at")


def staging_debug() -> bool:
    """STAGING_DEBUG (default false): send ``staging/`` out with the chart's outputs."""
    return (os.environ.get("STAGING_DEBUG") or "").strip().casefold() in {"1", "true", "yes", "on"}


def pct(value: Any, digits: int = 0) -> Optional[str]:
    """0.934 -> "93%"; a number already over 1 is taken as a percentage; None stays None."""
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if abs(number) <= 1.0:
        number *= 100
    return f"{number:.{digits}f}%"


def pct_of_100(value: Any, digits: int = 0) -> Optional[str]:
    """A value already in percent (12.5 -> "13%", 0.5 -> "1%" at 0 digits): never scaled."""
    if value is None or value == "":
        return None
    try:
        return f"{float(value):.{digits}f}%"
    except (TypeError, ValueError):
        return None


def yes_no(value: Any) -> Optional[str]:
    if value is None:
        return None
    return "Yes" if bool(value) else "No"


def drop_empty(record: dict[str, Any]) -> dict[str, Any]:
    """Leave out what was not measured, so a row shows only what the page had."""
    return {k: v for k, v in record.items() if v not in (None, "", [], {})}


def with_summary(body: dict[str, Any], about: dict[str, Any], summary: list[dict[str, Any]]) -> dict[str, Any]:
    """``body`` with ``about`` and ``summary`` placed after the header keys, the rest after them."""
    head = {k: body[k] for k in HEADER_KEYS if k in body}
    rest = {k: v for k, v in body.items() if k not in head and k not in ("about", "summary")}
    return {**head, "about": about, "summary": summary, **rest}


def write_json(path: Path, body: dict[str, Any], indent: int = 1) -> Optional[Path]:
    """Atomic write (a temp file, then replace); None when the disk refuses."""
    import os
    import threading
    import time

    # 2026-12-20 (VM log: WinError 32): a temp name of its own per writer, and a short retry while Windows holds the
    # target open (a reader, an antivirus scan).
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(body, indent=indent, default=str), encoding="utf-8")
        for attempt in range(5):
            try:
                tmp.replace(path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.2 * (attempt + 1))
    except OSError as exc:
        logger.warning("could not write %s: %s", path, exc)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return path
