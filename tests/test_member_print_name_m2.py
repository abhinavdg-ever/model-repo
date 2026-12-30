"""2026-12-28 (user): a name beside a print stamp ('... Printed at', source print_line, unscored) and another person's
name the model accepted above 0.75 send the page to the LLM as M2 (two names). Placeholder names and dates only."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core-pipeline"))


class _Staged:
    def __init__(self, rows):
        self._rows = rows

    def rows(self, field):
        return self._rows.get(field, [])


PRINTED = {"value": "Smith, Jane", "model_score": None, "accepted": True, "selected": False,
           "key": "near:Printed", "source": "print_line"}


def _picked(value, score):
    # Under a form's 'Print Name' label: not a patient key, so the contenders alone never see it.
    return {"value": value, "model_score": score, "accepted": True, "selected": True, "key": "Print Name",
            "source": "same_line"}


def _codes(rows):
    from modules.member.stage import llm_flags_for

    page = {"extracted_name": "John Doe", "extracted_dob": "", "confidence": 0.95}
    return [f["code"] for f in llm_flags_for(page, _Staged({"name": rows}), member_name="Jane Smith",
                                             member_dob="1950-01-02")]


def test_a_printed_name_and_another_picked_name_fire_m2():
    assert "M2" in _codes([PRINTED, _picked("John Doe", 0.9)])


def test_no_m2_without_the_printed_name_or_below_the_cut():
    assert "M2" not in _codes([_picked("John Doe", 0.9)])
    assert "M2" not in _codes([PRINTED, _picked("John Doe", 0.45)])  # under the 0.50 cut (2026-12-29)


def test_no_m2_when_the_printed_name_is_the_same_person():
    assert "M2" not in _codes([PRINTED, _picked("Jane Smith", 0.9)])


def test_a_printed_name_of_another_person_shows_in_extracted_other_names():
    # 2026-12-30 (user: footer "<Name> Printed at ...", "other member not coming"): the unscored print-stamp name is a
    # sure contender, so Extracted lists it beside the member.
    from modules.member.stage import with_contenders

    printed = dict(PRINTED, value="Brown, Alex E")
    member = {"value": "Smith Jane", "model_score": 0.99, "accepted": True, "selected": True, "key": "Patient",
              "source": "same_line"}
    out = with_contenders([], "Smith Jane", None, "Jane Smith", "1950-01-02", _Staged({"name": [member, printed]}))
    assert out == ["Brown, Alex E"]


def test_the_members_own_printed_name_is_not_another():
    from modules.member.stage import with_contenders

    assert with_contenders([], "Smith Jane", None, "Jane Smith", "1950-01-02", _Staged({"name": [PRINTED]})) == []
