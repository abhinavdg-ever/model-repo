"""2026-12-30 (user): a member name found only by the text search (M5, mem.regex_only) that the LLM says is not the
patient (guarantor, random mention) is removed. Placeholder names only."""
from modules.llm_assist.final_stage import ALWAYS_MEMBER, check_member

PAGE = "Guarantor: Jane Placeholder 01/02/1960\nAccount summary"
MEMBER = {"provided_name": "Jane Placeholder", "provided_dob": "1960-01-02"}


def test_m5_always_goes():
    assert "M5" in ALWAYS_MEMBER


def test_a_guarantor_name_is_removed():
    found = {"found_role": "guarantor", "names": ["Jane Placeholder"], "dobs": [], "confidence": 0.9, "reason": "r"}
    res = check_member(found, {}, MEMBER, PAGE, regex_only=True)
    assert res["method"] == "llm" and res["names"] == 0 and res["name"] is None and res["removed_role"] == "guarantor"


def test_a_patient_role_keeps_the_name():
    found = {"found_role": "patient", "names": ["Jane Placeholder"], "dobs": [], "confidence": 0.9, "reason": "r"}
    res = check_member(found, {}, MEMBER, "Patient: Jane Placeholder 01/02/1960", regex_only=True)
    assert res["name"] == "Jane Placeholder" and res["match"] is True and res["removed_role"] is None


def test_other_scenarios_ignore_the_role():
    found = {"found_role": "guarantor", "names": ["Jane Placeholder"], "dobs": [], "confidence": 0.9, "reason": "r"}
    assert check_member(found, {}, MEMBER, PAGE)["name"] == "Jane Placeholder"


def test_m5_needs_an_other_person_label():
    from modules.member.stage import OTHER_PERSON_LABEL

    assert OTHER_PERSON_LABEL.search("Guarantor: Jane Placeholder")
    assert OTHER_PERSON_LABEL.search("Emergency Contact  Jane Placeholder")
    assert not OTHER_PERSON_LABEL.search("Jane Placeholder 01/02/1960 Progress note")


def test_a_search_hit_mid_page_scores_lower_than_in_the_header():
    from modules import confidence as conf

    body = [f"line {i} of the note" for i in range(20)]
    header = "\n".join(["Jane Placeholder 01/02/1960", *body])
    middle = "\n".join([*body[:10], "seen with Jane Placeholder today", *body[10:]])
    assert conf.member_search(header, "Jane Placeholder") == 0.5
    assert conf.member_search(middle, "Jane Placeholder") == 0.35
    assert conf.member_search(None, "Jane Placeholder") == conf.whole_page()
