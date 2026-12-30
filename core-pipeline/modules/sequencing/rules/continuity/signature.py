"""A signature block on a page, not the word appearing inside a sentence."""
from __future__ import annotations

import re

_SIGNATURE = re.compile(
    r"(?i)(?:"
    r"electronically\s+signed|"
    r"digitally\s+signed|"
    r"electronic(?:ally)?\s+signature|"
    r"provider\s+signature|"
    r"physician\s+signature|"
    r"signature\s+of\s+(?:the\s+)?(?:provider|physician|attending)|"
    r"signed\s+by\b|"
    r"authenticated\s+by\b|"
    r"(?:^|\n)\s*signature\s*[:\-]"
    r")"
)


def has_signature_section(text: str) -> bool:
    return bool(_SIGNATURE.search(text or ""))
