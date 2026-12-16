"""What v9 reads of a chart: one :class:`Page` per page, in scan order.

``row`` is the page's ``imaging_final`` row. v9 was trained on that table's export, so its columns
keep their meaning here. The ones read are ``ROW_COLUMNS``; a missing one counts as empty.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Optional

TRUE = {"true", "t", "1", "y", "yes"}
NON_VISIT_YEAR = "2222"  # DOS_NON_VISIT_DATE / DOS_DEFAULT_DATE (dos_canon.json)
EXCLUDE = frozenset({"blank", "junk", "duplicate"})  # set aside: the J series
ROW_COLUMNS = ("page_id", "duplicate_of_page_id", "blank_junk_flag", "document_seq", "model_type", "page_subtype",
               "dos_from", "dos_to", "dos_source", "signature_present")


@dataclass
class Page:
    page_name: str  # unique in the chart, e.g. "12.jpg"
    page_number: int  # scan order, unique in the chart
    text: str = ""  # the pipeline's best_page_text: Final OCR 2, else Final OCR 1, else prelim
    row: dict[str, Any] = field(default_factory=dict)  # the page's imaging_final row
    final2: Optional[dict[str, Any]] = None  # the page's object in <chart>_final2.json (line positions)
    final1: Optional[dict[str, Any]] = None  # ... in <chart>_final1.json
    image: Optional[Path] = None  # the page image (letterhead fingerprint); None = that clue is left out
    group_override: Optional[str] = None  # internal (evidence.v1_jumps)

    def __post_init__(self) -> None:
        self.text = self.text or ""
        self.row = {k: as_text(self.row.get(k)) for k in ROW_COLUMNS}

    @property
    def group(self) -> str:
        """main | blank | junk | duplicate."""
        if self.group_override:
            return self.group_override
        value = self.row["blank_junk_flag"].strip().lower()
        return value if value in EXCLUDE else "main"


@dataclass
class Chart:
    name: str
    pages: list[Page]

    def __post_init__(self) -> None:
        self.pages = sorted(self.pages, key=lambda p: p.page_number)
        for what in ("page_number", "page_name"):
            values = [getattr(p, what) for p in self.pages]
            if len(set(values)) != len(values):
                raise ValueError(f"two pages of the chart share one {what}")

    def by_number(self) -> dict[int, Page]:
        return {p.page_number: p for p in self.pages}


def as_text(value: Any) -> str:
    """A database value as the table's CSV export writes it."""
    if value is None:
        return ""
    return value.isoformat() if isinstance(value, date) else str(value)


def flag(value: Any) -> bool:
    return str(value or "").strip().lower() in TRUE


def int_of(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def iso_date(value: Any) -> str:
    """'1/6/2025' / '2025-01-06' -> '2025-01-06'; '' for no date or the non-visit default."""
    text = str(value or "").strip()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        y, mo, d = m.groups()
    else:
        m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})", text)
        if not m:
            return ""
        mo, d, y = m.groups()
    if y == NON_VISIT_YEAR:
        return ""
    try:
        return date(int(y), int(mo), int(d)).isoformat()
    except ValueError:
        return ""


def type_path(row: dict[str, str]) -> tuple[str, ...]:
    """The page's own classifier path, most general first: model_type split on '>'."""
    return tuple(part.strip() for part in row["model_type"].split(">") if part.strip())


def order_free(chart: Chart) -> Chart:
    """A copy without the values computed from the page order (document_seq; a date carried from
    the document): the evidence model reads the same kind of input whatever order the pages came in."""
    pages = []
    for page in chart.pages:
        clone = copy.copy(page)
        clone.row = {**page.row, "document_seq": ""}
        if page.row["dos_source"].strip().lower() != "page":
            clone.row.update(dos_from="", dos_to="", dos_source="")
        pages.append(clone)
    return Chart(chart.name, pages)
