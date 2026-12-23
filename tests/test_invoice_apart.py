"""2026-12-23 (user: "Invoice should come separate in the encounter"): an Invoice page never shares a document with
a page that is not an Invoice, over the rules and the clue model alike; Invoice pages in a row still join. Made-up
text."""
from __future__ import annotations

import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from modules.continuity.engine import PageInput, assign, is_invoice  # noqa: E402

BODY = "records request faxed for the member named in the request please send the visit notes"


def page(n, page_type, subtype="", names=()):
    return PageInput(page_id=n, page_name=f"{n}.jpg", page_number=n, text=f"{BODY} {n}", page_type=page_type,
                     page_subtype=subtype, names=tuple(names))


def documents(rows):
    seqs = [r["document_seq"] for r in rows]
    return [i + 1 for i, s in enumerate(seqs) if i == 0 or s != seqs[i - 1]]


def joined(n_pages):
    """The clue model joins every meeting point."""
    return {(i, i + 1): {"p_break": 0.01, "break": False, "decided_by": "model", "score": -9.0}
            for i in range(1, n_pages)}


def test_an_invoice_is_its_own_document_even_when_the_model_joins_it():
    pages = [page(1, "Letter/Fax"), page(2, "Administrative", "Invoice Page", ("Invoice Page", "Billing & Invoices",
                                                                              "Administrative")),
             page(3, "Letter/Fax")]
    rows = assign(pages, model=joined(3))
    assert documents(rows) == [1, 2, 3]
    assert "Invoice page stands apart" in str(rows)


def test_invoice_pages_in_a_row_join():
    pages = [page(1, "Invoice", "Invoice Page"), page(2, "Invoice", "Invoice Page")]
    assert documents(assign(pages, model=joined(2))) == [1]


def test_is_invoice():
    assert is_invoice(page(1, "Invoice")) and is_invoice(page(1, "Administrative", "Invoice Page"))
    assert not is_invoice(page(1, "Administrative", "Appointment Note"))


def junk_page(n):
    return PageInput(page_id=n, page_name=f"{n}.jpg", page_number=n, text=f"fax cover {n}", kind="junk",
                     page_type="", page_subtype="")


def test_a_single_junk_page_never_joins_an_invoice_document():
    """2026-12-23 (user: "Invoice still getting grouped with junk"): the chart's first page is junk, the second an
    Invoice -- the junk page used to join the Invoice's document (decided_by chart_start)."""
    pages = [junk_page(1), page(2, "Invoice", "Invoice Page"), page(3, "Letter/Fax")]
    rows = {r["page_id"]: r for r in assign(pages, model=joined(3))}
    assert rows[1]["document_seq"] != rows[2]["document_seq"]
    assert rows[2]["position"] == "single"
    # A junk page after an Invoice does not join it either; after another page it still does.
    pages = [page(1, "Invoice", "Invoice Page"), junk_page(2), page(3, "Letter/Fax")]
    rows = {r["page_id"]: r for r in assign(pages, model=joined(3))}
    assert rows[2]["document_seq"] != rows[1]["document_seq"]
    pages = [page(1, "Letter/Fax"), junk_page(2), page(3, "Letter/Fax")]
    rows = {r["page_id"]: r for r in assign(pages, model=joined(3))}
    assert rows[2]["document_seq"] == rows[1]["document_seq"]
