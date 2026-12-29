"""M2 / M4 (2026-12-13, user; chart 65240069_55025546 page 57: the note's patient and another client's
name in the fax footer, both above 0.95): the contenders -- the direct match with the manifest member
and every key / value row above 0.95 -- holding two people (M2) or two DOBs (M4) go to llm_final
always; two -> member match No, also when the LLM gives no answer; names that sound the same or are
forms of each other are one person, kept as the spelling closest to the member's."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import final_stage  # noqa: E402
from modules.member.engine import distinct_people, sounds_same  # noqa: E402


class _Staged:
    def __init__(self, rows):
        self._rows = rows

    def rows(self, field):
        return self._rows.get(field, [])


def _row(value, model, selected=False):
    return {"value": value, "model_score": model, "accepted": True, "selected": selected}


def test_sounds_same():
    assert sounds_same("Anderson Kimberly", "Kimberly Anderson")
    assert sounds_same("Kathy Andersen", "Cathy Anderson")
    assert sounds_same("J Smith", "Jane Smith")
    assert sounds_same("Kimberly S", "Kimberly Susan")
    assert sounds_same("Kimberly S Anderson", "Kimberly Susan Anderson")
    assert not sounds_same("John Doe", "Jane Day")
    assert not sounds_same("Paulette Kordinak", "Kimberly Anderson")


def test_distinct_people_keep_the_spelling_closest_to_the_member():
    assert distinct_people(["Cathy Andersen", "Kathy Anderson"], "Kathy Anderson") == ["Kathy Anderson"]
    assert distinct_people(["Kimberly S", "Kimberly Susan"], "Kimberly Susan") == ["Kimberly Susan"]
    assert distinct_people(["Kimberly Anderson", "Paulette Kordinak"]) == ["Kimberly Anderson", "Paulette Kordinak"]


def _codes(page, staged, **kw):
    from modules.member.stage import llm_flags_for

    return [f["code"] for f in llm_flags_for(page, staged, **kw)]


MEMBER = {"member_name": "Kimberly Anderson", "member_dob": "1958-10-18"}


def test_m2_two_people_among_the_contenders():
    page = {"extracted_name": "Kimberly Anderson", "extracted_dob": "1958-10-18", "confidence": 0.95}
    two = _Staged({"name": [_row("Paulette Kordinak", 0.9887), _row("Kimberly Anderson", 0.9920, True),
                            _row("Anderson Kimberly", 0.97), _row("Jones-Wood Hudson", 0.7790)]})
    assert "M2" in _codes(page, two, **MEMBER)
    one = _Staged({"name": [_row("Kimberly Anderson", 0.9920, True), _row("Anderson Kimberly", 0.97),
                            _row("Paulette Kordinak", 0.49)]})
    assert "M2" not in _codes(page, one, **MEMBER)  # the cut is 0.50 since 2026-12-29
    forms = _Staged({"name": [_row("Kimberly S", 0.99, True), _row("Kimberly Susan", 0.98)]})
    susan = {"extracted_name": "Kimberly Susan", "confidence": 0.95}
    assert "M2" not in _codes(susan, forms, member_name="Kimberly Susan", member_dob=None)
    # The direct match counts as a contender: the member found by the search plus one other name
    # above 0.98 (not selected; 0.95 before 2026-12-15) is two people.
    direct = _Staged({"name": [_row("Paulette Kordinak", 0.99)]})
    assert "M2" in _codes(page, direct, **MEMBER)
    # 2026-12-25 (user): the cut is 0.80 (0.98 from 2026-12-15): a second name at 85% is two people, at 79% not.
    assert "M2" in _codes(page, _Staged({"name": [_row("Paulette Kordinak", 0.85)]}), **MEMBER)
    assert "M2" in _codes(page, _Staged({"name": [_row("Paulette Kordinak", 0.79)]}), **MEMBER)  # over 0.75 (2026-12-27)
    assert "M2" in _codes(page, _Staged({"name": [_row("Paulette Kordinak", 0.74)]}), **MEMBER)  # over 0.50 (2026-12-29)
    assert "M2" not in _codes(page, _Staged({"name": [_row("Paulette Kordinak", 0.49)]}), **MEMBER)
    # Extracted (2026-12-25, user): only a second name above 0.98 is shown; 0.80-0.98 goes to the LLM only.
    from modules.member.stage import with_contenders
    shown = lambda score: with_contenders([], "Kimberly Anderson", "1958-10-18", MEMBER["member_name"],
                                          MEMBER["member_dob"], _Staged({"name": [_row("Paulette Kordinak", score)]}))
    assert shown(0.99) == ["Paulette Kordinak"]
    assert not shown(0.85)
    # ...but an 85% second name lowers the name's confidence all the same (the highest less 10 points).
    from modules.member.stage import member_field_raw
    raw = lambda score: member_field_raw({"extracted_name": "Kimberly Anderson", "name_confidence": 0.95},
                                         _Staged({"name": [_row("Paulette Kordinak", score)]}))["name"][0]
    assert raw(0.85) == 0.75     # the whole-page name's 0.60 and the 85% name: the highest less 10
    assert raw(0.5) == 0.55      # 2026-12-29 (user: "<50 - take 5% off"): not over the 0.50 cut, 0.60 less 5
    # A value that is no person's name never counts, however sure the model is.
    assert "M2" not in _codes(page, _Staged({"name": [_row("Consent Form", 0.95)]}), **MEMBER)
    # A page name that is not the member's is no direct match.
    other = {"extracted_name": "Mary Jones", "confidence": 0.95}
    assert "M2" not in _codes(other, direct, **MEMBER)


def test_m4_two_dobs_among_the_contenders():
    page = {"extracted_name": "Kimberly Anderson", "extracted_dob": "1958-10-18", "confidence": 0.95}
    two = _Staged({"dob": [_row("03/03/1945", 0.9974), _row("10/18/1958", 0.9996, True)]})
    # 2026-12-27 (user, member spec): M4 is on again.
    assert "M4" in _codes(page, two, **MEMBER)
    direct = _Staged({"dob": [_row("03/03/1945", 0.97)]})
    assert "M4" in _codes(page, direct, **MEMBER)  # the member's own DOB + another above 0.75
    same = _Staged({"dob": [_row("10/18/1958", 0.99, True), _row("1958-10-18", 0.98)]})
    assert "M4" not in _codes(page, same, **MEMBER)
    weak = _Staged({"dob": [_row("03/03/1945", 0.74)]})
    assert "M4" not in _codes(page, weak, **MEMBER)


def test_two_people_no_match_sound_alikes_one():
    member = {"provided_name": "Kimberly Anderson", "provided_dob": "1958-10-18"}
    text = "Client Name: Anderson Kimberly\nClient Legal Name: Kimberly Anderson\nCLIENT: Paulette Kordinak"
    two = final_stage.check_member({"names": [{"value": "Kimberly Anderson"}, {"value": "Paulette Kordinak"}],
                                    "dobs": [{"value": "1958-10-18"}], "matches_member": True}, {}, member, text)
    assert two["match"] is False and two["two_people"]
    one = final_stage.check_member({"names": [{"value": "Anderson Kimberly"}, {"value": "Kimberly Anderson"}],
                                    "dobs": [{"value": "1958-10-18"}], "matches_member": True}, {}, member, text)
    assert one["match"] is True and one["name"] == "Kimberly Anderson" and one["names"] == 1


def test_m2_without_an_llm_answer_keeps_finals_values():
    """2026-12-15 (user: "For failure it should be Final's"): not sent, failed or rejected -> Final stands."""
    rows = [_row("Paulette Kordinak", 0.9887), _row("Kimberly Anderson", 0.9920, True)]
    member = {"provided_name": "Kimberly Anderson", "provided_dob": "1958-10-18",
              "extracted_name": "Kimberly Anderson", "extracted_dob": "1958-10-18"}
    staged = lambda field: rows if field == "name" else []  # noqa: E731
    checks: list = []
    for got in (None, {"error": "timeout"}):
        values, detail = final_stage._apply(1, {"id": 1, "page_number": 57, "page_name": "57.jpg"}, {}, {"member": ["M2"]},
                                            got, "", member, staged, checks, not_sent="over the limit")
        assert values == {} and detail["member"]["method"] != "llm"


def test_an_llm_answer_with_no_name_is_not_found():
    """2026-12-15 (user: "If list is empty it is Not Found no?")."""
    member = {"provided_name": "Kimberly Anderson", "provided_dob": "1958-10-18"}
    got = {"json": {"member": {"names": [], "dobs": [], "matches_member": None, "confidence": 0.9, "reason": "none"}}}
    values, detail = final_stage._apply(1, {"id": 1, "page_number": 5, "page_name": "5.jpg"}, {}, {"member": ["M2"]},
                                        got, "Some page text", member, lambda f: [], [], not_sent="")
    assert values == {"member_match": None, "member_name": None, "member_dob": None}
    assert detail["member"]["other_names"] == []


def test_the_llm_name_has_no_numbers_and_is_the_whole_printed_name():
    # 2026-12-13 (user; 52758099_47675132 pages 2 and 3: the LLM gave "Robert B - 1076160" and "King",
    # both No, for "King Robert B - 1076160" with no DOB on the page).
    from modules.llm_assist import cases

    assert cases.clean_name("Robert B - 1076160") == "Robert B"
    text = "Orthopedic Progress Note\nKing Robert B - 1076160\nReview of Systems"
    assert cases.full_name_on_page("King", text) == "King Robert B"
    assert cases.full_name_on_page("Robert B", text) == "King Robert B"
    assert cases.full_name_on_page("Jane Smith", "Patient: Jane Smith DOB 01/02/1950") == "Jane Smith"
    member = {"provided_name": "Robert King", "provided_dob": "1942-09-03"}
    for given in ("Robert B - 1076160", "King"):
        got = final_stage.check_member({"names": [{"value": given}], "dobs": [], "matches_member": True},
                                       {}, member, text)
        # 2026-12-13 (user: "If name near manifest make it manifest or one in Final"): no Final name -> the manifest's.
        assert got["match"] is True and got["name"] == "Robert King", (given, got)


def test_an_m4_page_drops_m1(monkeypatch):
    # 2026-12-13 (user): a page with two DOBs is sent as M4, not also as M1.
    from modules.member import stage

    monkeypatch.setattr(stage, "_page_confidence", lambda *a: 0.2)
    page = {"extracted_name": "Kimberly Anderson", "extracted_dob": "1958-10-18"}
    one = _Staged({"dob": [_row("10/18/1958", 0.9996, True)]})
    assert "M1" in _codes(page, one, **MEMBER)
    two = _Staged({"dob": [_row("03/03/1945", 0.9974), _row("10/18/1958", 0.9996, True)]})
    codes = _codes(page, two, **MEMBER)
    assert "M4" in codes and "M1" not in codes  # M4 on again since 2026-12-27; two DOBs drop M1


def test_a_dob_not_printed_on_the_page_is_dropped():
    """2026-12-15 (user; 65247466_55368226 page 7: "Picking up DOB not in text"): the LLM's DOB counts only
    when the page prints it, in any form."""
    from modules.llm_assist import cases, final_stage

    assert cases.date_on_page("1950-01-02", "Patient: Jane Smith DOB: 01/02/1950")
    assert not cases.date_on_page("1950-01-02", "Patient: Jane Smith\nVisit 03/03/2025")
    member = {"provided_name": "Jane Smith", "provided_dob": "1950-01-02"}
    found = {"names": ["Jane Smith"], "dobs": ["1950-01-02"], "confidence": 0.95, "reason": "r"}
    got = final_stage.check_member(found, {}, member, "Patient: Jane Smith\nVisit 03/03/2025")
    assert got["dob"] is None and got["dobs"] == 0
    got = final_stage.check_member(found, {}, member, "Patient: Jane Smith DOB 01/02/1950")
    assert got["dob"] == "1950-01-02"


def test_the_member_prompt_carries_no_manifest():
    """2026-12-15 (user: "let's not pass manifest to member. it is biasing"); the member scenarios' prompt since 12-19."""
    from modules.llm_assist import scenarios as sc

    prompt = sc.group_system_prompt(5)
    assert "{member_name}" not in prompt and "{member_dob}" not in prompt and "member's" not in prompt


def test_second_name_confidence_is_the_highest_less_10_and_the_llm_does_not_raise_it():
    """2026-12-25 (user: "highest's minus 10 even if it is selected after LLM")."""
    from modules import confidence as conf

    assert conf.highest_less([0.6, 0.9]) == 0.8
    row = {"confidences": {"member_name": 0.5}}
    assert final_stage._member_confidence(row, 0.95, second_name=True) == 0.5
    assert final_stage._member_confidence(row, 0.95, second_name=False) == 0.75


def test_an_archive_label_is_not_a_person():
    """2026-12-25 (user): "Cw Historical" (a source label in the header) is no second patient."""
    from modules.member.stage import is_person_name

    assert not is_person_name("Cw Historical")
    assert is_person_name("Jane Doe")
