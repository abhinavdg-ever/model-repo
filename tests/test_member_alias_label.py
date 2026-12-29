"""2026-12-29 (user: "Member LLM screwing up"): the LLM gives only the plain name of
"Roe Mary K (Legal name: Jane Smith | ...)" -- the labelled form is the member's, so the page is the member's.
Made-up names."""
from modules.llm_assist import cases
from modules.llm_assist.final_stage import check_member

TEXT = "Clinic 08-19-2025\nRoe Mary K (Legal name: Jane Smith | (Id #000, dob: 01/01/1900)\nImaging Result\n"


def test_the_labelled_form_is_read():
    assert cases.labelled_form("Roe Mary K", TEXT) == "Jane Smith"
    assert cases.labelled_form("Jane Smith", TEXT) is None
    assert cases.labelled_form("Roe Mary K", "Roe Mary K (Legal name: Jane Smith DOB 01/01/1900") == "Jane Smith"
    assert cases.labelled_form("Roe Mary K", "Roe Mary K (Legal name: Jane Smith Id #0") == "Jane Smith"


def test_the_plain_name_of_a_labelled_member_is_the_member():
    found = {"names": ["Roe Mary K"], "dobs": ["1900-01-01"], "confidence": 0.9, "reason": "header"}
    res = check_member(found, {"member_name": "Jane Smith"}, {"provided_name": "Jane Smith", "provided_dob": "1900-01-01"},
                       TEXT)
    assert res["match"] is True and res["name"] == "Jane Smith" and not res["two_people"]
    other = {"names": ["Bob Stone"], "dobs": [], "confidence": 0.9, "reason": "header"}
    text = TEXT + "Bob Stone seen today\n"
    assert check_member(other, {}, {"provided_name": "Jane Smith"}, text)["match"] is False
