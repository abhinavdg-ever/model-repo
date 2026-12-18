"""The LLM prompts from ``resources/canon/llm_prompts.json`` (2026-12-06, user), with their key lists
filled from the extractors' own vocabularies at load, so prompt and extractor never drift:

* DOS: ``modules/extraction/dos/keys.json`` (service, weak, collected, received, printed),
  ``resources/canon/dos_canon.json`` (weak_last_keys, exam_keys, amended_words) and
  ``modules/extraction/dos/key_blocklist.json`` (a "Date" after print, a "Visit" after next ...);
* member: ``member_name/keys.json``, ``member_dob/keys.json``, ``member_name/key_blocklist.json``;
* provider: ``electronic_signature/keys.json`` and its ``key_blocklist.json``;
* page type: every path of ``resources/canon/page_taxonomy.json``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from modules.canon_store import CANON_DIR, CanonFile

_CANON: CanonFile[dict[str, Any]] = CanonFile(CANON_DIR / "llm_prompts.json")
EXTRACTION = Path(__file__).resolve().parents[1] / "extraction"
MAX_KEYS = 30


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _keys(values: Any, limit: int = MAX_KEYS) -> str:
    """Distinct (case-insensitive) keys, in file order, joined for a prompt."""
    seen: dict[str, str] = {}
    for value in values or []:
        text = " ".join(str(value).split())
        if text and text.casefold() not in seen:
            seen[text.casefold()] = text
    found = list(seen.values())
    return ", ".join(found[:limit]) + (" ..." if len(found) > limit else "")


def _or(values: Any) -> str:
    found = [str(v) for v in values or [] if str(v).strip()]
    return " / ".join(found)


def vocabulary() -> dict[str, str]:
    dos = _json(EXTRACTION / "dos" / "keys.json") or {}
    dos_block = _json(EXTRACTION / "dos" / "key_blocklist.json") or {}
    dos_canon = _json(CANON_DIR / "dos_canon.json") or {}
    name_block = _json(EXTRACTION / "member_name" / "key_blocklist.json") or {}
    sig_block = _json(EXTRACTION / "electronic_signature" / "key_blocklist.json") or {}
    return {
        "dos_service_keys": _keys(dos.get("service")),
        "dos_weak_keys": _keys(dos.get("weak")),
        "dos_weak_last_keys": _or(dos_canon.get("weak_last_keys")) or "dt / dd",
        "dos_exam_keys": _keys(dos_canon.get("exam_keys")),
        "dos_collected_keys": _keys(dos.get("collected")),
        "dos_received_keys": _keys(dos.get("received")),
        "dos_printed_keys": _keys(dos.get("printed")),
        "dos_date_not_before": _or((dos_block.get("Date") or {}).get("before")) or "print / printed",
        "dos_visit_not_before": _or((dos_block.get("Visit") or {}).get("before")),
        "dos_amended_words": _or(dos_canon.get("amended_words")) or "amended / amendment / addendum",
        "dos_floor_year": str((dos_canon.get("old_dates") or {}).get("floor_year") or 2015),
        "member_name_keys": _keys(_json(EXTRACTION / "member_name" / "keys.json")),
        "member_dob_keys": _keys(_json(EXTRACTION / "member_dob" / "keys.json")),
        "member_name_not_before": _keys((name_block.get("Name") or {}).get("before"), 40),
        "signature_keys": _keys(_json(EXTRACTION / "electronic_signature" / "keys.json")),
        "signature_not_before": _keys((sig_block.get("signature") or {}).get("before")),
        "page_type_paths": "\n".join(page_type_paths()),
    }


def dos_keys() -> list[str]:
    """Every date-of-service key of the extractor (service, weak, admit, discharge, collected,
    received; dos_canon exam keys): a line holding a date beside one of these is a DOS line."""
    dos = _json(EXTRACTION / "dos" / "keys.json") or {}
    dos_canon = _json(CANON_DIR / "dos_canon.json") or {}
    out: list[str] = []
    for group in ("service", "weak", "admit", "discharge", "collected", "received"):
        out += [str(k) for k in dos.get(group) or []]
    return out + [str(k) for k in dos_canon.get("exam_keys") or []]


def page_type_paths() -> list[str]:
    """Every taxonomy path a page can take (2026-12-08, user: page type in the LLM stage): each L1
    alone, each L1 > L2 and each L1 > L2 > L3, from page_taxonomy.json."""
    try:
        space = json.loads((CANON_DIR / "page_taxonomy.json").read_text(encoding="utf-8"))["label_space"]
    except (OSError, ValueError, KeyError):
        return []
    out: list[str] = []
    for l1 in space.get("L1") or []:
        out.append(l1)
        for l2 in (space.get("L2") or {}).get(l1) or []:
            out.append(f"{l1} > {l2}")
            out.extend(f"{l1} > {l2} > {l3}" for l3 in (space.get("L3") or {}).get(f"{l1} > {l2}") or [])
    return out


def fill(template: str, values: dict[str, Any]) -> str:
    return re.sub(r"<<([a-z_]+)>>", lambda m: str(values.get(m.group(1), m.group(0))), template)


def canon() -> dict[str, Any]:
    return _CANON.get() or {}


def system_prompt() -> str:
    """The shared opening and every block, in the canon's order, always the same text (cached)."""
    data = canon()
    words = vocabulary()
    blocks = data.get("blocks") or {}
    return "\n\n".join([data.get("opening") or ""] + [fill(blocks[k], words) for k in data.get("order") or [] if k in blocks])


def user_line(name: str, **values: Any) -> str:
    return fill((canon().get("user") or {}).get(name) or "", values)


def give(modules: list[str]) -> str:
    lines = canon().get("give") or {}
    return "; ".join(lines.get(m, m) for m in modules)


def rotation() -> dict[str, str]:
    return dict(canon().get("rotation") or {})
