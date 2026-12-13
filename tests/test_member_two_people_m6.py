"""M6 (2026-12-13, user; chart 65240069_55025546 page 57: the note's patient and another client's
name in the fax footer, both above 0.95): two different people above 0.95 go to llm_final always;
the LLM gives every name, two people -> member match No; names that sound the same are one person,
kept as the spelling closest to the member's."""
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


def test_m6_two_people_above_095():
    from modules.member.stage import llm_flags_for

    page = {"extracted_name": "Kimberly Anderson", "extracted_dob": "1958-10-18", "confidence": 0.95}
    two = _Staged({"name": [_row("Paulette Kordinak", 0.9887), _row("Kimberly Anderson", 0.9920, True),
                            _row("Anderson Kimberly", 0.97), _row("Jones-Wood Hudson", 0.7790)]})
    assert "M6" in [f["code"] for f in llm_flags_for(page, two)]
    forms = _Staged({"name": [_row("Kimberly S", 0.99, True), _row("Kimberly Susan", 0.98)]})
    assert "M6" not in [f["code"] for f in llm_flags_for(page, forms)]
    one = _Staged({"name": [_row("Kimberly Anderson", 0.9920, True), _row("Anderson Kimberly", 0.97),
                            _row("Paulette Kordinak", 0.90)]})
    assert "M6" not in [f["code"] for f in llm_flags_for(page, one)]


def test_m6_pages_always_go():
    asked = {1: {"member": ["M1"]}, 2: {"member": ["M6"]}, 3: {"member": ["M1"]}}
    finals = {1: {"confidences": {"member": 0.1}}, 2: {"confidences": {"member": 0.99}}, 3: {"confidences": {"member": 0.2}}}
    sent, over = final_stage.choose(asked, finals, total_pages=2, cfg={"max_pct": 50})
    assert sent == [2] and set(over) == {1, 3}


def test_two_people_no_match_sound_alikes_one():
    member = {"provided_name": "Kimberly Anderson", "provided_dob": "1958-10-18"}
    text = "Client Name: Anderson Kimberly\nClient Legal Name: Kimberly Anderson\nCLIENT: Paulette Kordinak"
    two = final_stage.check_member({"names": [{"value": "Kimberly Anderson"}, {"value": "Paulette Kordinak"}],
                                    "dobs": [{"value": "1958-10-18"}], "matches_member": True}, {}, member, text)
    assert two["match"] is False and two["two_people"]
    one = final_stage.check_member({"names": [{"value": "Anderson Kimberly"}, {"value": "Kimberly Anderson"}],
                                    "dobs": [{"value": "1958-10-18"}], "matches_member": True}, {}, member, text)
    assert one["match"] is True and one["name"] == "Kimberly Anderson" and one["names"] == 1


def test_m6_without_an_llm_answer_keeps_both_names_and_no_match():
    rows = [_row("Paulette Kordinak", 0.9887), _row("Kimberly Anderson", 0.9920, True), _row("Jones-Wood Hudson", 0.7790)]
    member = {"provided_name": "Kimberly Anderson", "provided_dob": "1958-10-18"}
    staged = lambda field: rows if field == "name" else []  # noqa: E731
    checks: list = []
    for got in (None, {"error": "timeout"}):
        values, detail = final_stage._apply(1, {"id": 1, "page_number": 57, "page_name": "57.jpg"}, {}, {"member": ["M6"]},
                                            got, "", member, staged, checks, not_sent="over the limit")
        assert values == {"member_match": False, "member_name": "Kimberly Anderson"}
        assert detail["member"]["method"] == "m6_fallback" and detail["member"]["names"] == 2
    # Not M6: no fallback, Final stands.
    values, _ = final_stage._apply(1, {"id": 1, "page_number": 57, "page_name": "57.jpg"}, {}, {"member": ["M1"]},
                                   None, "", member, staged, checks, not_sent="over the limit")
    assert values == {}
