"""Page facts read once per chart.

* ``dos``    -- each page's own date of service, read from its text with the frozen date rules
               (rules/dos_logic.py), not the document's date.
* ``banner`` -- fax / print banners: "P.004/012", "Page 4 of 12" on a line with a time stamp, "4/12"
               next to a fax number, in the page's top or bottom lines. The counter, the total and
               an identity (the line with its digits masked): same identity = same transmission.
* ``header_hash`` -- a 64-bit difference hash of the top 12% of the page image: the same letterhead
               or form header gives near-identical hashes.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

from .chart import Chart
from .rules.dos_logic import detect_dos_per_page

_FAX_COUNTER = re.compile(r"\bP(?:AGE|G)?\.?\s*0*(\d{1,4})\s*/\s*0*(\d{1,4})\b", re.I)
_PAGE_OF = re.compile(r"\bpage\s+0*(\d{1,4})\s+of\s+0*(\d{1,4})\b", re.I)
_SLASH = re.compile(r"(?<![\d/])0*(\d{1,4})\s*/\s*0*(\d{1,4})(?![\d/])")
_TIME = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?\b", re.I)
_PHONE = re.compile(r"\(?\b\d{3}\)?[-\s.]\d{3}[-.]\d{4}\b")
_FAX_WORD = re.compile(r"\b(?:fax|from|to|sent|received|transmit)", re.I)


@dataclass
class Banner:
    counter: int
    total: Optional[int]
    identity: str


@dataclass
class ChartFacts:
    dos: dict[int, str] = field(default_factory=dict)  # page number -> ISO date read from the page
    banner: dict[int, Banner] = field(default_factory=dict)
    header_hash: dict[int, int] = field(default_factory=dict)


def _band_lines(page) -> list[str]:
    """The page's top three and bottom three text lines (banners sit there)."""
    lines = [l.strip() for l in (page.text or "").splitlines() if l.strip()]
    return lines[:3] + lines[-3:] if len(lines) > 6 else lines


def parse_banner(lines: Sequence[str]) -> Optional[Banner]:
    for line in lines:
        timed = bool(_TIME.search(line))
        faxy = bool(_PHONE.search(line) or _FAX_WORD.search(line))
        match = _FAX_COUNTER.search(line)
        if match is None and timed:
            match = _PAGE_OF.search(line)
        if match is None and (faxy or timed):
            match = _SLASH.search(line)
            # a date (03/14) is not a counter: needs a fax / time context and counter <= total
        if match is None or not (timed or faxy or match.re is _FAX_COUNTER):
            continue
        n, m = int(match.group(1)), int(match.group(2))
        if not (1 <= n <= m <= 999):
            continue
        identity = line[: match.start()] + "#" + line[match.end():]
        identity = re.sub(r"\d", "0", re.sub(r"\s+", " ", identity.lower())).strip()
        return Banner(n, m, hashlib.sha1(identity.encode("utf-8")).hexdigest()[:12])
    return None


def header_dhash(image_path: Path, top: float = 0.12) -> Optional[int]:
    from PIL import Image

    try:
        with Image.open(image_path) as image:
            gray = image.convert("L")
            w, h = gray.size
            crop = gray.crop((0, 0, w, max(1, int(h * top))))
            ink = sum(1 for v in crop.resize((64, 16)).tobytes() if v < 128) / (64 * 16)
            if ink < 0.005:
                return None
            small = crop.resize((9, 8))
            px = list(small.tobytes())
    except (OSError, ValueError):
        return None
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | int(px[row * 9 + col] > px[row * 9 + col + 1])
    return bits


def hash_similarity(a: Optional[int], b: Optional[int]) -> Optional[float]:
    if a is None or b is None:
        return None
    return 1.0 - bin(a ^ b).count("1") / 64.0


def chart_facts(chart: Chart) -> ChartFacts:
    facts = ChartFacts()
    by_name = {p.page_name: p.page_number for p in chart.pages}
    text = "\n".join(f"===== {p.page_name} =====\n{p.text.rstrip()}\n" for p in chart.pages)
    for row in detect_dos_per_page(text) if chart.pages else []:
        name, iso = str(row.get("page_name")), row.get("dos_from_iso") or ""
        if iso and name in by_name:
            facts.dos[by_name[name]] = iso
    for p in chart.pages:
        banner = parse_banner(_band_lines(p))
        if banner is not None:
            facts.banner[p.page_number] = banner
        header = header_dhash(p.image) if p.image else None
        if header is not None:
            facts.header_hash[p.page_number] = header
    return facts
