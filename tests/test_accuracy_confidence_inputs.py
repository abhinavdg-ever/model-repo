"""The Confidence Analysis scores a page with the page view's inputs (2026-12-04, user)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))

from app.services.accuracy_cache import _confidence_inputs  # noqa: E402


def test_normal_page_takes_classification_codability_dos_and_review_fields():
    rows = [("C1", "1.jpg", "No", None, 0.97, 0.88, "0.91", 0.75, ["short_page"])]
    assert _confidence_inputs(rows)[("C1", "1.jpg")] == {
        "blankJunkConfidence": 0.97, "pageTypeConfidence": 0.88, "codabilityConfidence": 0.91,
        "dosConfidence": 0.75, "reviewFields": ["short_page"],
    }


def test_junk_page_takes_blank_junk_for_page_type_and_no_dos():
    rows = [("C1", "2.jpg", "Junk", "Fax Cover", 0.99, 0.5, "0.6", 0.4, None)]
    assert _confidence_inputs(rows)[("C1", "2.jpg")] == {"blankJunkConfidence": 0.99, "pageTypeConfidence": 0.99}


def test_invoice_junk_page_keeps_its_dos():
    rows = [("C1", "3.jpg", "Junk", "Invoice", 0.9, None, None, 0.8, [])]
    out = _confidence_inputs(rows)[("C1", "3.jpg")]
    assert out["dosConfidence"] == 0.8 and out["pageTypeConfidence"] == 0.9 and out["reviewFields"] == []


def test_the_inputs_query_has_no_stray_percent():
    """2027-01-02: a '%' in a comment of a query run with parameters fails the whole report (psycopg placeholders)."""
    import re

    from app.services import accuracy_cache

    assert not [x for x in re.findall(r"%.", accuracy_cache._PAGE_CONFIDENCE_INPUTS) if x not in ("%s", "%%")]
