"""Is the pipeline's member name / DOB the manifest member's? (review-ui/frontend/src/memberMatch.ts)

2026-10-27 (user): a name read off the page that is someone else is not the member.
"""
from __future__ import annotations

from typing import Any

from ._js import rx, text
from .ground_truth import _TAXONOMY, edit_distance

# Each first name -> the names that are the same person (Bill = William).
VARIANTS: dict[str, set[str]] = {}
for _group in _TAXONOMY.get("name_variants") or []:
    for _name in _group:
        VARIANTS.setdefault(_name, set()).update(_group)

TITLES = {"mr", "mrs", "ms", "miss", "dr", "jr", "sr", "ii", "iii", "iv", "md", "do", "np", "pa"}
_NON_LETTERS = rx(r"[^a-z]+")


def _words(value: Any) -> list[str]:
    raw = "" if value is None else str(value)
    return [w for w in _NON_LETTERS.split(raw.lower()) if w and w not in TITLES]


def _same_name(a: str, b: str) -> bool:
    """The same name, allowing one letter of OCR error in a name of five letters or more."""
    if a == b:
        return True
    # 2026-12-29 (user): a capital I and a small l look alike on a scan ("AI Pacino" = "Al Pacino").
    if a.replace("l", "i") == b.replace("l", "i"):
        return True
    if b in VARIANTS.get(a, ()):
        return True
    return len(a) >= 5 and len(b) >= 5 and edit_distance(a, b) <= 1


def _merge_compounds(tokens: list[str], against: list[str]) -> list[str]:
    """"Miller-Cook" (miller, cook) beside a manifest "MillerCook" is one name."""
    out = list(tokens)
    i = 0
    while i < len(out):
        for span in (3, 2):
            if i + span > len(out):
                continue
            joined = "".join(out[i:i + span])
            if out[i] not in against and any(_same_name(joined, name) for name in against):
                out[i:i + span] = [joined]
                break
        i += 1
    return out


def name_matches_manifest(found: Any, manifest: Any) -> bool:
    """The manifest member in any order: every name (two of three when the manifest has three), one of
    two may be an initial; a different full name beside a partial match is someone else."""
    seen = _merge_compounds(_words(found), _words(manifest))
    expected = list(dict.fromkeys(_merge_compounds(_words(manifest), seen)))
    if not expected or not seen:
        return False
    full = [n for n in expected if any(len(w) > 1 and _same_name(w, n) for w in seen)]
    initials = [n for n in expected if n not in full and any(len(w) == 1 and w.replace("l", "i") == n[0].replace("l", "i") for w in seen)]
    extra = [w for w in seen if len(w) > 1 and not any(_same_name(w, n) for n in expected)]
    if len(full) == len(expected):
        return True
    if extra:
        return False
    if len(expected) >= 3:
        return len(full) >= 2
    if len(expected) == 2:
        return len(full) == 1 and len(initials) == 1
    return False


_ISO = rx(r"^(\d{4})-(\d{1,2})-(\d{1,2})")
_US = rx(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})$")


def _iso_day(value: Any) -> str | None:
    t = text(value)
    m = _ISO.match(t)
    if m:
        return f"{m[1]}-{m[2].zfill(2)}-{m[3].zfill(2)}"
    m = _US.match(t)
    if m:
        return f"{m[3]}-{m[1].zfill(2)}-{m[2].zfill(2)}"
    return None


_DOB_SPLIT = rx(r"\s*(?:;|\||\n)\s*")


def two_dobs(value: Any) -> bool:
    """memberMatch.ts twoDobs (2026-12-27): two or more different DOBs in one value; one date written two ways is one."""
    parts = [p.strip() for p in _DOB_SPLIT.split(text(value)) if p.strip()]
    return len({_iso_day(p) or p for p in parts}) > 1


def dob_matches_manifest(found: Any, manifest: Any) -> bool:
    if two_dobs(found):
        return False
    a = _iso_day(found)
    return a is not None and a == _iso_day(manifest)
