"""Small pure helpers for the one LLM stage (2026-12-06, user): numbers, dates and names compared the
way the answer checks need. Which pages go to the LLM is no longer decided here: each stage writes its
own flags (``common/llm_flags.py``; thresholds in ``resources/canon/llm_canon.json``).
"""
from __future__ import annotations

import re
from typing import Any, Optional


def number(value: Any) -> Optional[float]:
    try:
        return float(value) if value not in (None, "") and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def iso(value: Any) -> Optional[str]:
    """A DATE column / ISO text / any written date as YYYY-MM-DD, else None."""
    if value in (None, ""):
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()[:10]
    from modules.extraction.util.dates import canonical_date, is_iso_date

    text = str(value).strip()
    found = text[:10] if is_iso_date(text[:10]) else canonical_date(text)
    return found if is_iso_date(found) else None


def _person_key(name: Any) -> str:
    """A name compared without case, punctuation or word order ("DOE, JANE" == "Jane Doe")."""
    words = re.findall(r"[a-z]+", str(name or "").casefold())
    return " ".join(sorted(w for w in words if len(w) > 1))


def name_on_page(name: str, text: str) -> bool:
    """Every word of the LLM's name is on the page (it may not invent one)."""
    words = re.findall(r"[a-z]+", (name or "").casefold())
    page = set(re.findall(r"[a-z]+", (text or "").casefold()))
    return bool(words) and all(w in page for w in words if len(w) > 1)
