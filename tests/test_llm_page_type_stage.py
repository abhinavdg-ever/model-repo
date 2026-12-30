"""Stage llm_page_type (2026-12-12, user; overhaul doc stage 5): the low-confidence page types go to the
LLM before continuity, the answer's encounter type becomes the page's Extracted encounter, and the
member cart triggers M4 / M5 (held for llm_final)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import page_type_stage  # noqa: E402

KIND = {"page_type": "Progress Note", "page_subtype": "Vitals", "classification_category": "codeable",
        "confidence": 0.50,
        "axes": {"paths": [{"path": "Progress Note > Vitals", "score": 0.5},
                           {"path": "Lab Report > Lab Result > Hematology Report", "score": 0.3}],
                 "encounter_model": {"class": "Outpatient (F2F)", "p": 0.55}}}


def test_the_stage_takes_llm_assists_place():
    from apps.worker import runner, targets

    names = [s[0] for s in runner.STAGE_CHAIN]
    assert "llm_assist" not in names
    assert names.index("dos_extract") < names.index("llm_page_type") < names.index("continuity")
    assert "llm_page_type:1" in targets.CHAIN and "llm_assist:1" not in targets.CHAIN


def test_answer_is_a_leaf_with_confidence_min_original_plus_020():
    got = page_type_stage.answer({"leaf": "Lab Report > Lab Result > Hematology Report", "confidence": 0.95,
                                  "encounter_type": None}, KIND)
    assert got["page_subtype"] == "Hematology Report" and not got["agrees"]
    assert got["confidence"] == 0.75  # min(0.50 + 0.25, 0.95)
    assert got["encounter"] is None
    assert page_type_stage.answer({"leaf": "Made Up Type", "confidence": 0.9}, KIND) is None


def test_the_answers_encounter_type_is_the_pages_extracted_encounter():
    got = page_type_stage.answer({"leaf": "Progress Note > Vitals", "confidence": 0.8,
                                  "encounter_type": "inpatient", "encounter_confidence": 0.9}, KIND)
    assert got["encounter"]["class"] == "Inpatient" and got["encounter"]["p"] == 0.8  # min(0.55 + 0.25, 0.9)
    assert got["encounter"]["model_class"] == "Outpatient (F2F)"
    # 2026-12-12 (user): continuity reads the model's encounter; the LLM's goes to Final (LLM) only.
    stored = {**KIND, "llm_detail": {"encounter": got["encounter"]}}
    assert page_type_stage.encounter_of(stored)["class"] == "Outpatient (F2F)"
    assert page_type_stage.encounter_of(KIND)["class"] == "Outpatient (F2F)"
    # Not one of the encounter types: no encounter.
    assert page_type_stage.answer({"leaf": "Progress Note > Vitals", "confidence": 0.8,
                                   "encounter_type": "Somewhere"}, KIND)["encounter"] is None


def test_handwritten_forms_and_low_pages_send_the_image():
    assert page_type_stage._image_instead({"printed_or_handwritten": "Handwritten"}, True)
    assert page_type_stage._image_instead({"final_quality": "Low"}, True)
    assert page_type_stage._image_instead({}, False)
    assert not page_type_stage._image_instead({"printed_or_handwritten": "Printed", "final_quality": "High"}, True)


class _Staged:
    def __init__(self, rows):
        self._rows = rows

    def rows(self, field):
        return self._rows.get(field, [])


def test_member_cart_m4_dob_differs_and_m5_manual_name_only():
    from modules.member.stage import llm_flags_for

    page = {"extracted_name": "Jane Smith", "extracted_dob": "1950-01-02", "confidence": 0.9}
    # 2026-12-13 (user): M4 = two DOBs among the direct match (the member's DOB) and key / value DOBs above 0.95.
    staged = _Staged({"dob": [{"value": "03/04/1960", "accepted": True, "selected": True, "model_score": 0.99}]})
    codes = [f["code"] for f in llm_flags_for(page, staged, member_name="Jane Smith", member_dob="1950-01-02")]
    # 2026-12-27 (user, member spec): M4 is on again (always sent). 2026-12-30 (user): M5 on (name by text search only).
    assert "M4" in codes and "M5" in codes
    same = _Staged({"dob": [{"value": "01/02/1950", "accepted": True, "selected": True}],
                    "name": [{"value": "Jane Smith", "accepted": True, "selected": True}]})
    assert not {"M4", "M5"} & {f["code"] for f in llm_flags_for(page, same)}
