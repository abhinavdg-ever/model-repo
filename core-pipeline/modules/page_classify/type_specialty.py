"""A page type's fixed specialty (2026-12-13, user: "We can hardcode for some subtypes"): a Corneal
Topography page is Ophthalmology, an Echocardiogram Report Cardiology, whatever the letterhead, the words
or the encounter say. The map is ``type_specialty`` in resources/canon/specialty_canon.json."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

_CANON = Path(__file__).resolve().parents[2] / "resources" / "canon" / "specialty_canon.json"


@lru_cache(maxsize=1)
def _map() -> dict[str, str]:
    try:
        raw = json.loads(_CANON.read_text(encoding="utf-8")).get("type_specialty") or {}
    except (OSError, ValueError):
        return {}
    return {" ".join(k.split()).casefold(): v for k, v in raw.items() if k != "comment" and isinstance(v, str)}


def _names(value: Optional[str]) -> list[str]:
    """"Diagnostic Study (Corneal Topography)" -> the whole value, and each part in or out of brackets."""
    text = " ".join(str(value or "").split())
    if not text:
        return []
    found = re.match(r"^(.*?)\s*\((.*)\)\s*$", text)
    return [text, *(part.strip() for part in found.groups() if part.strip())] if found else [text]


def fixed_specialty(*types: Optional[str]) -> Optional[str]:
    """The specialty of the first of ``types`` (L3 / L2 names or stored sub-types) in the map, else None."""
    table = _map()
    for value in types:
        for name in _names(value):
            hit = table.get(name.casefold())
            if hit:
                return hit
    return None
