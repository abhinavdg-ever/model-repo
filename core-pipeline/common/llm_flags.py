"""LLM flags (2026-12-06, user; Imaging Pipeline Overview stage 9): every stage flags only its very
bad, unsure pages with a case code and the numbers that tripped it, instead of calling an LLM. The
one LLM stage (modules/llm_assist) reads them and asks each flagged page once.

``staging/llm_flags.json``: {"modules": {<module>: {<page_id>: [flag, ...]}}}. A flag is
``{"code": "D1", "confidence": <the module's value confidence>, ...numbers}``; no page text. Each
stage replaces its own module's section, so a re-run never keeps stale flags.

Modules and codes: readability Q1, blank_junk B1-B2, dos D1-D5, member M1-M3, provider P1-P4.
Thresholds: ``resources/canon/llm_canon.json``. Rotation (R1) is asked in its own stage.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from modules.canon_store import CANON_DIR, CanonFile

logger = logging.getLogger(__name__)

FILE = "llm_flags.json"
MODULES = ("readability", "blank_junk", "dos", "member", "provider")
CODE_MODULE = {"Q": "readability", "B": "blank_junk", "D": "dos", "M": "member", "P": "provider"}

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


def record(chart_name: str, module: str, flags: dict[int, list[dict[str, Any]]]) -> Optional[Path]:
    """Replace ``module``'s flags in the chart's llm_flags.json. Never raises: a stage never stops
    on its flags (the page then goes unflagged and is decided by the rules)."""
    try:
        path = path_for(chart_name)
        body: dict[str, Any] = {}
        if path.is_file():
            body = json.loads(path.read_text(encoding="utf-8"))
        body.setdefault("modules", {})[module] = {str(pid): list(found) for pid, found in flags.items() if found}
        body["chart_name"] = chart_name
        body["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(body, indent=1, default=str), encoding="utf-8")
        tmp.replace(path)
        return path
    except Exception as exc:  # noqa: BLE001
        logger.warning("llm_flags.json not written for %s (%s): %s", chart_name, module, exc)
        return None


def read(chart_name: str) -> dict[int, dict[str, list[dict[str, Any]]]]:
    """page_id -> {module: [flag, ...]}; {} when no stage flagged anything."""
    try:
        path = path_for(chart_name)
        body = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError) as exc:
        logger.warning("llm_flags.json not read for %s: %s", chart_name, exc)
        return {}
    out: dict[int, dict[str, list[dict[str, Any]]]] = {}
    for module, pages in (body.get("modules") or {}).items():
        for pid, found in (pages or {}).items():
            if found:
                out.setdefault(int(pid), {})[module] = list(found)
    return out
