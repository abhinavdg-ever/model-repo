"""2026-12-10 (user): a Clinical Summary / Summary of Care page that is part of a Progress Note
encounter is a Progress Note, and a document holding both prefers Progress Note."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.page_classify import arbitration as a  # noqa: E402


def page(pid, family, subtype):
    return a.FinalPage(page_id=pid, page_type=family, page_subtype=subtype, family=family, confidence=0.9)


SOC = ("Clinical Summary", "Summary of Care (C-CDA)")
PN = ("Progress Note", "Assessment and Plan")


def test_a_document_opening_on_summary_of_care_with_a_progress_note_is_a_progress_note():
    doc = [page(1, *SOC), page(2, *PN), page(3, *PN)]
    assert a.agree_document_type(doc) == ("Progress Note", "progress_note_over_summary_of_care")
    first = a.decide_final(doc[0], doc)
    assert (first.page_type, first.page_subtype) == ("Progress Note", "Summary")
    assert a.decide_final(doc[1], doc).page_type == "Progress Note"


def test_a_summary_of_care_page_inside_a_progress_note_is_progress_note_summary():
    doc = [page(1, *PN), page(2, *SOC)]
    got = a.decide_final(doc[1], doc)
    assert (got.page_type, got.page_subtype) == ("Progress Note", "Summary")


def test_a_clinical_summary_without_a_progress_note_page_stays():
    doc = [page(1, *SOC), page(2, "Clinical Summary", "Summary")]
    assert a.agree_document_type(doc)[0] == "Clinical Summary"
