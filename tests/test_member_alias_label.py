"""2026-12-29 (user): for "Plain Name (Legal name: Other Name)" the LLM gives both forms; the code keeps the one that
matches the manifest, else the plain name. Made-up names."""
from modules.llm_assist.final_stage import check_member

TEXT = "Clinic 08-19-2025\nRoe Mary K (Legal name: Jane Smith | (Id #000, dob: 01/01/1900)\nImaging Result\n"
BOTH = {"names": ["Roe Mary K", "Jane Smith"], "dobs": ["1900-01-01"], "confidence": 0.9, "reason": "header"}


def _check(member):
    return check_member(BOTH, {}, {"provided_name": member, "provided_dob": "1900-01-01"}, TEXT)


def test_the_labelled_form_matching_the_manifest_is_kept():
    res = _check("Jane Smith")
    assert res["match"] is True and res["name"] == "Jane Smith" and not res["two_people"]


def test_the_plain_form_matching_the_manifest_is_kept():
    res = _check("Mary K Roe")
    assert res["match"] is True and not res["two_people"]


def test_neither_matching_keeps_the_plain_name():
    res = _check("Bob Stone")
    assert res["match"] is False and not res["two_people"] and res["name"] == "Roe Mary K"
