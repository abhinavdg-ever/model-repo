"""LLM flags (2026-12-06, user; Imaging Pipeline Overview stage 9): every stage flags only its very
bad, unsure pages with a case code and the numbers that tripped it, instead of calling an LLM. The
one LLM stage (modules/llm_assist) reads them and asks each flagged page once.

``staging/llm_flags.csv`` (2026-12-08, user: CSV, not JSON): one row per flag -- module, page_id,
page (its number, when the stage gave it), code, confidence, and the numbers that tripped it
(``numbers``, as JSON); no page text. Each stage replaces its own module's rows, so a re-run never
keeps stale flags.

Modules and codes: readability Q1, blank_junk B1-B2, page_type T1-T2, dos D1-D7 + D12, member M1-M5, provider P1-P4.
Thresholds: ``resources/canon/llm_canon.json``. Rotation (R1) is asked in its own stage.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

from modules.canon_store import CANON_DIR, CanonFile

logger = logging.getLogger(__name__)

FILE = "llm_flags.csv"
COLUMNS = ("module", "page_id", "page", "code", "confidence", "numbers")
MODULES = ("readability", "blank_junk", "page_type", "dos", "member", "provider")
CODE_MODULE = {"Q": "readability", "B": "blank_junk", "T": "page_type", "D": "dos", "M": "member", "P": "provider"}

_CANON: CanonFile[dict[str, Any]] = CanonFile(CANON_DIR / "llm_canon.json")


def canon() -> dict[str, Any]:
    try:
        return _CANON.get() or {}
    except FileNotFoundError:
        return {}


def threshold(code: str, name: str, default: Any) -> Any:
    """``flags.<code>.<name>`` from llm_canon.json, else ``default``."""
    found = ((canon().get("flags") or {}).get(code) or {}).get(name)
    return default if found is None else found


def flag(code: str, confidence: Optional[float] = None, **numbers: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"code": code, "confidence": None if confidence is None else round(float(confidence), 4)}
    for key, value in numbers.items():
        out[key] = round(value, 4) if isinstance(value, float) else value
    return out


def path_for(chart_name: str) -> Path:
    from common.config import staging_dir

    return staging_dir(chart_name) / FILE


def record(chart_name: str, module: str, flags: dict[int, list[dict[str, Any]]],
           page_numbers: Optional[dict[int, Any]] = None) -> Optional[Path]:
    """Replace ``module``'s flags in the chart's llm_flags.csv. Never raises: a stage never stops
    on its flags (the page then goes unflagged and is decided by the rules). ``page_numbers``:
    page_id -> page number, for the ``page`` column."""
    from common.csv_file import drop_old_json, read_rows, write_rows

    try:
        path = path_for(chart_name)
        kept = [r for r in read_rows(path) if r.get("module") != module]
        numbers_of = {int(k): v for k, v in (page_numbers or {}).items()}
        new = []
        for pid, found in flags.items():
            for one in found or []:
                extra = {k: v for k, v in one.items() if k not in ("code", "confidence")}
                new.append({"module": module, "page_id": pid, "page": numbers_of.get(int(pid), ""),
                            "code": one.get("code"), "confidence": one.get("confidence"),
                            "numbers": json.dumps(extra, default=str) if extra else ""})
        rows = sorted(kept + new, key=lambda r: (MODULES.index(r["module"]) if r["module"] in MODULES else 99,
                                                 int(r.get("page") or 0) or int(r.get("page_id") or 0)))
        write_rows(path, COLUMNS, rows)
        drop_old_json(path)
        return path
    except Exception as exc:  # noqa: BLE001
        logger.warning("llm_flags.csv not written for %s (%s): %s", chart_name, module, exc)
        return None


def read(chart_name: str) -> dict[int, dict[str, list[dict[str, Any]]]]:
    """page_id -> {module: [flag, ...]}; {} when no stage flagged anything."""
    from common.csv_file import read_rows

    try:
        rows = read_rows(path_for(chart_name))
    except (OSError, ValueError) as exc:
        logger.warning("llm_flags.csv not read for %s: %s", chart_name, exc)
        return {}
    out: dict[int, dict[str, list[dict[str, Any]]]] = {}
    for row in rows:
        try:
            pid = int(row["page_id"])
        except (KeyError, TypeError, ValueError):
            continue
        one: dict[str, Any] = {"code": row.get("code") or None,
                               "confidence": None if not row.get("confidence") else float(row["confidence"])}
        if row.get("numbers"):
            try:
                one.update(json.loads(row["numbers"]))
            except ValueError:
                pass
        out.setdefault(pid, {}).setdefault(row.get("module") or "", []).append(one)
    return out
