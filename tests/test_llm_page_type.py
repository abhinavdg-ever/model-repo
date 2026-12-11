"""Page classification in the LLM stage (2026-12-08, user): T1 / T2 flags, the page and the previous
page sent, the answer one taxonomy path, Final reading it; high-confidence pages asked every metric."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import prompts, stage, values  # noqa: E402
from modules.page_classify import result as page_result  # noqa: E402
from modules.page_classify import stage as pc_stage  # noqa: E402


def test_paths_come_from_the_taxonomy_and_fill_the_prompt():
    paths = prompts.page_type_paths()
    assert "Progress Note" in paths and "Progress Note > Assessment and Plan" in paths
    assert any(p.count(" > ") == 2 for p in paths)
    assert "<<page_type_paths>>" not in prompts.system_prompt() and "### page_type" in prompts.system_prompt()


def test_names_as_the_classifier_writes_them():
    assert stage.page_type_names("Progress Note") == ("Progress Note", "Others")
    assert stage.page_type_names("Progress Note > Vitals") == ("Progress Note", "Vitals")
    assert stage.page_type_names("Lab Report > Lab Result > Hematology Report") == ("Lab Report (Lab Result)", "Hematology Report")


def test_answer_must_be_a_taxonomy_path():
    numbered = [{"n": 1, "path": "Progress Note > Vitals"}, {"n": 2, "path": "Lab Report > Lab Result > Hematology Report"}]
    got = stage.page_type_answer({"candidate": 2, "confidence": 0.9}, numbered, "Progress Note > Vitals", "codeable", 0.5)
    assert got["page_type"] == "Lab Report (Lab Result)" and got["page_subtype"] == "Hematology Report" and not got["agrees"]
    assert got["confidence"] == 0.7  # at most the previous 0.50 + 0.20 (2026-12-11, user)
    same = stage.page_type_answer({"path": "progress note >  vitals", "confidence": 0.7}, numbered,
                                  "Progress Note > Vitals", "codeable", 0.8)
    assert same["agrees"] and same["confidence"] == 0.9  # 0.94 at most 0.90 (2026-12-11); agreeing: 1 - (1 - LLM) x (1 - previous)
    assert stage.page_type_answer({"path": "Made Up Type"}, numbered, None, "codeable", 0.5) is None
    assert stage.page_type_answer({"candidate": 9}, numbered, None, "codeable", 0.5) is None


def test_flags_t1_and_t2():
    axes = page_result.PageResult(l1="Progress Note", sources=("model", "-", "-", "-", "-"))
    assert [f["code"] for f in pc_stage.llm_flags_of({"confidence": 0.55}, axes)] == ["T1"]
    assert pc_stage.llm_flags_of({"confidence": 0.75}, axes) == []
    others = page_result.PageResult()
    assert [f["code"] for f in pc_stage.llm_flags_of({"confidence": 0.4}, others)] == ["T1", "T2"]
    assert pc_stage.llm_flags_of({"confidence": 0.1}, None) == []  # blank / junk / duplicate: not classified


def test_final_reads_the_llm_page_type():
    row = {"page_type": "Progress Note", "page_subtype": "Vitals", "classification_category": "codeable",
           "confidence": 0.5, "axes": {"l1": "Progress Note", "l2": "Vitals", "decision_confidence": 0.5},
           "llm_method": "llm", "llm_page_type": "Lab Report (Lab Result)", "llm_page_subtype": "Hematology Report",
           "llm_classification_category": "codeable", "llm_confidence": 0.9,
           "llm_detail": {"based_on": {"page_type": "Progress Note", "page_subtype": "Vitals"},
                          "answer": {"path": "Lab Report > Lab Result > Hematology Report"}}}
    stale = {**row, "page_subtype": "Physical Exam"}  # classified again since the LLM checked it
    rows = {1: row, 2: stale}
    assert values.apply_to_classification(rows) == {1}
    assert rows[1]["page_type"] == "Lab Report (Lab Result)" and rows[1]["confidence"] == 0.9
    assert page_result.family_of(rows[1]) == "Lab Report" and page_result.l2_of(rows[1]) == "Lab Result"
    assert rows[2]["page_type"] == "Progress Note"


def test_high_pages_are_asked_every_metric():
    ready = {m: True for m in stage.MODULES}
    holds = {"blank_junk": {1: {}}, "page_type": {1: {}}, "dos": {1: {}}, "member": {1: {}}, "provider": {1: {}}}
    assert stage.all_metrics(["dos"], ready, holds, 1, junk=False) == ["page_type", "member", "provider"]
    # never blank / junk (2026-12-09: B1 / B2 cover it, outside the limit)
    assert stage.all_metrics([], ready, holds, 1, junk=True) == []
    assert stage.all_metrics(["blank_junk"], ready, holds, 1, junk=True) == []
    assert stage.all_metrics([], {**ready, "member": False}, holds, 1, junk=False) == ["page_type", "dos", "provider"]
