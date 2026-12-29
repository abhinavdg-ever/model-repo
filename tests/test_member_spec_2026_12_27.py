"""2026-12-27 (user, "Member name, DOB and ID: extraction, LLM, confidence and scoring"): the second-name cut 0.75,
MANIFEST in every member prompt's FACTS, labelled forms of the member are one patient, two DOBs mean No (pipeline,
Accuracy view, Excel compare, downloads), mem.two_dobs always sent. Placeholder names and dates only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core-pipeline"))
sys.path.insert(0, str(ROOT / "review-ui" / "backend"))

from modules.llm_assist import final_stage  # noqa: E402

MEMBER = {"provided_name": "Jane Smith", "provided_dob": "1950-01-02"}
MEMBER_PROMPTS = ("mem.two_people", "mem.missed_first", "mem.scan_name", "mem.low_name", "mem.two_dobs")


class _Staged:
    def __init__(self, rows):
        self._rows = rows

    def rows(self, field):
        return self._rows.get(field, [])


def _row(value, model):
    return {"value": value, "model_score": model, "accepted": True, "selected": False, "key": "Patient Name"}


def _codes(page, staged):
    from modules.member.stage import llm_flags_for

    return [f["code"] for f in llm_flags_for(page, staged, member_name="Jane Smith", member_dob="1950-01-02")]


def _final():
    return {"member_name": "Jane Smith", "member_dob": "1950-01-02", "confidences": {"member_name": 0.9}}


def test_the_canon_cuts():
    canon = json.loads((ROOT / "core-pipeline/resources/canon/llm_canon.json").read_text(encoding="utf-8"))
    flags = canon.get("flags", canon)
    assert flags["M2"]["model_score_above"] == 0.50 and flags["M4"]["model_score_above"] == 0.75 and flags["M2"]["extracted_score_above"] == 0.98
    assert flags["M4"]["enabled"] is True


def test_a_second_name_above_0_75_fires_m2():
    page = {"extracted_name": "Jane Smith", "extracted_dob": "1950-01-02", "confidence": 0.95}
    assert "M2" in _codes(page, _Staged({"name": [_row("John Doe", 0.51)]}))  # the cut is 0.50 since 2026-12-29
    assert "M2" not in _codes(page, _Staged({"name": [_row("John Doe", 0.49)]}))


def test_a_second_dob_above_0_75_fires_m4():
    page = {"extracted_name": "Jane Smith", "extracted_dob": "1950-01-02", "confidence": 0.95}
    dob = lambda v, m: {**_row(v, m), "key": "DOB"}  # noqa: E731
    assert "M4" in _codes(page, _Staged({"dob": [dob("1960-03-04", 0.76)]}))
    assert "M4" not in _codes(page, _Staged({"dob": [dob("1960-03-04", 0.74)]}))


def test_two_people_show_both_names_member_first_and_match_no():
    text = "Patient: Jane Smith DOB 01/02/1950\nPatient: John Doe"
    got = final_stage.check_member({"names": ["John Doe", "Jane Smith"], "dobs": ["1950-01-02"], "confidence": 0.9},
                                   _final(), MEMBER, text)
    assert got["match"] is False and got["two_people"]
    assert got["name"] == "Jane Smith" and got["other_names"] == ["John Doe"]


def test_two_dobs_show_both_manifest_first_and_match_no():
    text = "Patient: Jane Smith DOB 01/02/1950\nDOB: 1949-07-08"
    got = final_stage.check_member({"names": ["Jane Smith"], "dobs": ["1949-07-08", "1950-01-02"], "confidence": 0.9},
                                   _final(), MEMBER, text)
    assert got["match"] is False and got["two_dobs"]
    assert got["dob"] == "1950-01-02" and got["dob_list"] == ["1950-01-02", "1949-07-08"]
    # One date written two ways is one DOB.
    one = final_stage.check_member({"names": ["Jane Smith"], "dobs": ["1950-01-02", "01/02/1950"], "confidence": 0.9},
                                   _final(), MEMBER, text)
    assert one["match"] is True and not one["two_dobs"] and one["dob_list"] == ["1950-01-02"]


def test_one_dob_is_the_manifests_else_the_earliest():
    text = "Patient: Jane Smith DOB 1949-07-08"
    got = final_stage.check_member({"names": ["Jane Smith"], "dobs": ["1949-07-08"]}, _final(), MEMBER, text)
    assert got["dob"] == "1949-07-08"


def test_a_label_carrying_the_member_is_one_patient():
    text = "Mary Roe (Legal name: Jane Smith) DOB 01/02/1950"
    got = final_stage.check_member({"names": ["Mary Roe", "Jane Smith"], "dobs": ["1950-01-02"]}, _final(), MEMBER, text)
    assert got["match"] is True and got["name"] == "Jane Smith" and not got["other_names"]
    other = "Smith Jane (Legal name: Mary Roe) DOB 01/02/1950"
    got = final_stage.check_member({"names": ["Smith Jane", "Mary Roe"], "dobs": ["1950-01-02"]}, _final(), MEMBER, other)
    assert got["match"] is True and got["name"] == "Jane Smith" and not got["other_names"]


def test_manifest_is_in_the_facts_of_every_member_prompt():
    from modules.llm_assist import scenarios as sc

    for sid in MEMBER_PROMPTS:
        s = sc.scenario(sid)
        assert s["user"].startswith("FACTS: MANIFEST {manifest_name}, DOB {manifest_dob};"), sid
        assert sc.sendable(s), sid
    assert sc.scenario("mem.two_dobs")["cap"] == "always"
    pack = (ROOT / "core-pipeline/resources/canon/llm_packs/PATIENT.txt").read_text(encoding="utf-8")
    assert "Two different DOBs printed for the patient: give both." in pack


def test_the_facts_carry_the_manifest():
    base = final_stage.facts(1, {"page_name": "p1"}, _final(), {"member": []}, previous=None, position="page 1 of 1",
                             encounter_first_dos=None, extracted={"member": MEMBER}, staged_rows=lambda f: [])
    assert base["manifest_name"] == "Jane Smith" and base["manifest_dob"] == "1950-01-02"


def test_accuracy_two_dobs_are_not_the_members():
    from app.services.accuracy_scoring.member_match import dob_matches_manifest, two_dobs

    assert two_dobs("1950-01-02; 1949-07-08") and not two_dobs("1950-01-02; 01/02/1950")
    assert not dob_matches_manifest("1950-01-02; 1949-07-08", "1950-01-02")
    assert dob_matches_manifest("1950-01-02", "1950-01-02")


def test_excel_compare_two_dobs_are_no():
    from app.services.excel_compare.field_comparator import two_dobs

    assert two_dobs("1950-01-02; 1949-07-08") and not two_dobs("1950-01-02")


def test_labelled_forms_give_one_name_manifest_form_else_the_plain_one():
    """2026-12-27 (user: "consider the name which matches manifest first where legal or original. If not found use the
    normal name. Dont give 2")."""
    text = "Patient: Mary Roe (Legal name: Ann Poe) DOB 01/02/1950"
    got = final_stage.check_member({"names": ["Mary Roe", "Ann Poe"], "dobs": ["1950-01-02"]}, _final(), MEMBER, text)
    assert got["name"] == "Mary Roe" and not got["other_names"] and not got["two_people"] and got["match"] is False
    original = "Patient: Mary Roe (Original name: Jane Smith) DOB 01/02/1950"
    got = final_stage.check_member({"names": ["Mary Roe", "Jane Smith"], "dobs": ["1950-01-02"]}, _final(), MEMBER, original)
    assert got["name"] == "Jane Smith" and not got["other_names"] and got["match"] is True
    pack = (ROOT / "core-pipeline/resources/canon/llm_packs/PATIENT.txt").read_text(encoding="utf-8")
    assert "use it with caution" in pack and "give BOTH forms" in pack
