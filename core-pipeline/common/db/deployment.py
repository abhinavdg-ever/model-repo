"""Deployment versions on Cosmos (2026-12-27, user). No imports from core-pipeline or review-ui: the same file is in
review-ui (app/store/cosmos/deployment.py) and tests/test_deployment.py keeps the two copies identical.

``DEPLOYMENT_VERSION`` (default 1.0) is stamped on every chart, page and run document the worker writes. The plain
ids (``chart``, ``page-<id>``) always hold a chart's newest run. The first time a chart is written under a new
version, its documents are first copied to ``chart@<old>`` / ``page-<id>@<old>``, so every deployment's output is
kept. Readers choose per chart: the version asked for, else the highest one not excluded ("latest").
Postgres keeps no versions.
"""
from __future__ import annotations

import os
import re
from typing import Iterable, Optional

DEFAULT = "1.0"
SEP = "@"
LATEST = "latest"
CURRENT_ONLY = "NOT CONTAINS(c.id, '@')"   # a Cosmos query's filter: no archived copies


def current() -> str:
    """This deployment's version (DEPLOYMENT_VERSION)."""
    return (os.environ.get("DEPLOYMENT_VERSION") or "").strip() or DEFAULT


def of(doc: Optional[dict]) -> str:
    """The version a document was written under (a document from before versions: 1.0)."""
    return str((doc or {}).get("deployment") or DEFAULT)


def archived_id(doc_id: str, version: str) -> str:
    return f"{doc_id}{SEP}{version}"


def is_archived(doc_id: str) -> bool:
    return SEP in str(doc_id)


def order(version: str) -> tuple:
    """Sort key: 1.10 after 1.9; a part that is not a number sorts by its text after the numbers."""
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"[.\-_]", str(version)))


def available(chart_doc: Optional[dict]) -> list[str]:
    """Every version a chart has output for, oldest first."""
    found = set((chart_doc or {}).get("deployments") or []) | {of(chart_doc)}
    return sorted(found, key=order)


def choose(versions: Iterable[str], wanted: Optional[str] = None, exclude: Iterable[str] = ()) -> Optional[str]:
    """The version to show: ``wanted`` when the chart has it and it is not excluded, else the highest one not
    excluded; None when every one is excluded."""
    skip = {str(v) for v in exclude}
    kept = sorted((str(v) for v in versions if str(v) not in skip), key=order)
    if not kept:
        return None
    if wanted and wanted != LATEST and wanted in kept:
        return wanted
    return kept[-1]
