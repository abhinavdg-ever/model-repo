"""The gibberish rate, one definition (2026-12-06, user; Imaging Pipeline Overview stage 3).

The share of an engine's word tokens that are not words: not in the dictionary (English, from
pyspellchecker, plus our own canon vocabulary -- page keywords, section headers, credentials, lab
and medication terms; ``readability._known``), or with a special character inside the word
("pa#ient", "d@te", "Hx|o"). Numbers, dates and codes (any token with a digit) and end punctuation
do not count. Under ``MIN_TOKENS`` word tokens the rate is None (nothing to judge).

Stage 3 measures it on Tesseract and Docling, and the Azure rule (``routing.py``) reads Docling's.
"""
from __future__ import annotations

import re
from typing import Any, Optional

MIN_TOKENS = 20
_EDGE_PUNCT = ".,;:!?()[]{}'\"`*_|<>/\\-"
_SPECIAL_INSIDE = re.compile(r"[^A-Za-z'\-]")


def tokens(text: Optional[str]) -> list[str]:
    """Word tokens: whitespace-split, end punctuation stripped, tokens with a digit (numbers, dates,
    codes) and empty ones left out."""
    out = []
    for raw in (text or "").split():
        token = raw.strip(_EDGE_PUNCT)
        if not token or any(ch.isdigit() for ch in token):
            continue
        out.append(token)
    return out


def is_gibberish(token: str) -> bool:
    if _SPECIAL_INSIDE.search(token):
        return True
    from modules.ocr.readability import _known

    return not _known(token)


def rate(text: Optional[str]) -> dict[str, Any]:
    """{"tokens", "gibberish_tokens", "rate"}; rate None under MIN_TOKENS tokens."""
    found = tokens(text)
    bad = sum(1 for t in found if is_gibberish(t))
    return {"tokens": len(found), "gibberish_tokens": bad,
            "rate": round(bad / len(found), 4) if len(found) >= MIN_TOKENS else None}
