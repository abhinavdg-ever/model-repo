"""The frozen rules on a :class:`~..chart.Chart`: continuity documents and the rules' page order."""
from __future__ import annotations

from typing import Optional

from ..chart import EXCLUDE, Chart, Page, flag, int_of, iso_date, type_path
from .continuity.engine import PageInput, assign, load_rules, text_lines, trust_points
from .continuity.layout import page_layout
from .continuity.signature import has_signature_section
from .sequencing.detect import compute_sequence_assignments


def page_dos(page: Page) -> tuple[str, str]:
    """(from, to) ISO dates of the page itself: a date carried from the document, or from a
    duplicate's original, is not the page's own."""
    if page.row["dos_source"].strip().lower() in ("document", "duplicate"):
        return "", ""
    start = iso_date(page.row["dos_from"])
    return start, (iso_date(page.row["dos_to"]) or start) if start else ""


def continuity_inputs(chart: Chart) -> list[PageInput]:
    rules = load_rules()
    numbers = {p.row["page_id"].strip().split(".")[0]: p.page_number for p in chart.pages if p.row["page_id"].strip()}
    inputs: list[PageInput] = []
    for page in chart.pages:
        kind = page.group
        text = "" if kind in ("blank", "duplicate") else page.text
        lines, headers, _source = page_layout(page.final2, page.final1)
        lines = lines or text_lines(text)
        path = type_path(page.row)
        subtype = page.row["page_subtype"]
        dos_from, dos_to = page_dos(page)
        tail = "\n".join(l.text for l in lines[-max(1, round(len(lines) * 0.33)):]) if lines else ""
        inputs.append(
            PageInput(
                page_id=page.page_number,
                page_name=page.page_name,
                page_number=page.page_number,
                text=text,
                lines=lines,
                section_headers=headers,
                page_type=path[0] if path else "",
                page_subtype=subtype,
                names=tuple(reversed(path)) or ((subtype,) if subtype else ()),
                dos_from=dos_from if kind == "main" else "",
                dos_to=dos_to if kind == "main" else "",
                dos_trust=trust_points(None, rules) if dos_from else None,
                signed=flag(page.row["signature_present"]) or has_signature_section(text),
                signed_in_tail=has_signature_section(tail),
                kind=kind,
                duplicate_of=(numbers.get(page.row["duplicate_of_page_id"].split(".")[0])
                              if kind == "duplicate" else None),
            )
        )
    return inputs


def documents(chart: Chart, source: str = "row") -> dict[int, Optional[int]]:
    """page_number -> continuity document: the pipeline's ``document_seq`` (source "row", when any
    page has one), else the frozen continuity engine run here."""
    if source == "row":
        out = {p.page_number: int_of(p.row["document_seq"]) or None for p in chart.pages}
        if any(out.values()):
            return out
    return {r["page_number"]: r.get("document_seq") for r in assign(continuity_inputs(chart))}


def rules_order(chart: Chart) -> list[int]:
    """The Main pages in the order the frozen sequencing rules give."""
    docs = documents(chart)
    inputs = [{"page_id": p.page_number, "page_number": p.page_number, "text": p.text, "is_classified": False,
               "page_marker": None, "document": docs.get(p.page_number)}
              for p in chart.pages if p.group not in EXCLUDE]
    placed = [a for a in compute_sequence_assignments(inputs) if a.get("sequence_position") is not None]
    return [int(a["page_id"]) for a in sorted(placed, key=lambda a: a["sequence_position"])]
