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


def test_a_one_letter_ocr_misread_still_counts_as_on_the_page():
    """2026-12-29 (user): the LLM read "Kastenia", the OCR has "Kastania" -- the name is kept (No), not Not Found."""
    from modules.llm_assist import cases

    text = "Patient: Roe Kastania E (Id 0)"
    assert cases.name_on_page("Roe Kastenia E", text)
    assert not cases.name_on_page("Roe Katherine E", text)
    assert not cases.name_on_page("Ray Kastania E", "Patient: Roe Kastania E")  # short words stay exact
    found = {"names": ["Roe Kastenia E"], "dobs": [], "confidence": 0.9, "reason": "header"}
    res = check_member(found, {}, {"provided_name": "Jane Smith"}, text)
    assert res["match"] is False and res["name"]


def test_a_name_the_ocr_cut_short_is_kept_when_its_dob_is_printed():
    """2026-12-29 (user): the OCR has "Roe, D 08/24/1968", the LLM read "Jane D. Roe" -- kept (No), not Not Found."""
    found = {"names": ["Jane D. Roe"], "dobs": ["1968-08-24"], "confidence": 0.9, "reason": "header"}
    res = check_member(found, {}, {"provided_name": "Ann Smith"}, "Roe, D 08/24/1968")
    assert res["match"] is False and res["name"] == "Jane D Roe"
    no_dob = {"names": ["Jane D. Roe"], "dobs": [], "confidence": 0.9, "reason": "header"}
    assert check_member(no_dob, {}, {"provided_name": "Ann Smith"}, "Roe, D 08/24/1968")["name"] is None
