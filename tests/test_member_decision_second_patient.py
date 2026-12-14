"""2026-12-14 (user; 65247852_55368231): a page naming the member and another patient is a wrong-member page
in the chart decision; 5 allowed at 50+ pages, 6 reject."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.member import chart_decision  # noqa: E402
from modules.member.decision_stage import member_rows  # noqa: E402

MANIFEST = {"member_name": "Jane Doe", "member_dob": "1950-01-01"}


def _decide(n_second, total=126):
    pages = [{"id": i, "page_number": i} for i in range(1, total + 1)]
    members = {i: {"page_status": "verified", "extracted_name": "Jane Doe", "extracted_dob": "1950-01-01",
                   "other_names": ["John Roe"] if 20 <= i < 20 + n_second else []} for i in range(1, total + 1)}
    rows, changed = member_rows(members, {})
    return chart_decision.decide(pages=pages, members=rows, blank_junk={}, manifest=MANIFEST, llm_changed=changed)


def test_six_two_patient_pages_reject_a_126_page_chart():
    d = _decide(6)
    assert d.pages_wrong_member == 6 and d.document_decision == "reject"


def test_five_are_allowed():
    assert _decide(5).document_decision == "accept"


def test_final_member_match_false_is_wrong():
    row = {"page_status": "verified", "final_member_match": False}
    assert chart_decision.page_check(row, None, {}, "")[0] == chart_decision.WRONG
    row = {"page_status": "verified", "final_member_match": True, "second_patients": []}
    assert chart_decision.page_check(row, None, {}, "")[0] == "verified"


def test_a_document_title_is_not_a_second_patient():
    """2026-12-14 (user; 67991985_56071247 page 16): "Patient Consent Form" read "Consent Form" as a name."""
    from modules.member.stage import is_person_name

    assert not is_person_name("Consent Form") and not is_person_name("Medication List")
    assert is_person_name("Timothy A Doubler")
    pages = [{"id": 1, "page_number": 1}]
    members = {1: {"page_status": "verified", "other_names": ["Consent Form"]}}
    rows, changed = member_rows(members, {})
    assert chart_decision.page_check(rows[1], None, {}, "")[0] == "verified"


def test_another_patient_without_a_name_is_not_a_second_patient():
    """2026-12-14 (user; 52745170_48221115 page 9): the LLM's "Another Patient" names nobody."""
    from modules.member.stage import is_person_name

    for value in ("Another Patient", "Other patient", "Unknown", "Unnamed person", "N/A", "Name not provided"):
        assert not is_person_name(value), value
    assert is_person_name("Elizabeth McCall")
    members = {1: {"page_status": "verified", "other_names": ["Another Patient"]}}
    rows, _changed = member_rows(members, {})
    assert chart_decision.page_check(rows[1], None, {}, "")[0] == "verified"
