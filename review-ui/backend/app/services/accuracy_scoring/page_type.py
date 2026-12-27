"""The pure helpers accuracy.ts takes from ImagingPanel.tsx: splitPageType and the DOS placeholders."""
from __future__ import annotations

from typing import Any

from ._js import js_string, rx, trim

# The continuity stage's "no date" Final DOS, and an older run's non-visit placeholder.
DEFAULT_DOS = "2222-02-02"
NON_VISIT_DOS = "2222-02-22"

_FAMILY_SUB = rx(r"^(.+?)\s+\((.+)\)\s*$")
_CLOSE_OPEN = rx(r"\)\s*\(")


def split_page_type(value: Any) -> dict[str, str | None]:
    """``Family (Page Type)`` from the classifier; no parenthesis means the two names match."""
    raw = "" if value is None else trim(js_string(value))
    if not raw:
        return {"family": None, "subtype": None}
    m = _FAMILY_SUB.search(raw)
    if not m:
        return {"family": raw, "subtype": raw}
    family = trim(m[1])
    # "Lab Report (Diagnostic Study) (Others)" reads back as "Diagnostic Study (Others)" (2026-11-15).
    subtype = trim(m[2])
    if ") (" in subtype:
        subtype = f"{_CLOSE_OPEN.sub(' (', subtype)})"
    if not family or not subtype:
        return {"family": raw, "subtype": raw}
    return {"family": family, "subtype": subtype}
