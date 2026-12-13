"""2026-12-13 (user: "LLM should handle ideally!"): a kept page that only stands in for a record not in the
chart ("Note Not Downloaded / This document has not been retrieved yet") goes to the Blank / Junk LLM."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.blank_junk import llm_cases  # noqa: E402

STUB = ("Gustavo Example, MD   Encounter Date: 1/1/2025\nNote Not Downloaded\nThis document has not been retrieved yet.\n"
        "Electronically signed by Gustavo Example, MD")


def _detect(text):
    row = {"flag": "not_blank_junk", "votes": {"is_short": True}, "confidence": 0.99}
    return llm_cases.detect(row, text=text, layout=None, previous_row=None, previous_layout=None, next_row=None,
                            headers=())


def test_a_not_retrieved_page_goes_to_the_llm():
    case = _detect(STUB)
    assert case is not None and case.task == "bj_placeholder" and case.send_text
    assert "not been retrieved" in case.values["placeholder_line"] or "Not Downloaded" in case.values["placeholder_line"]


def test_an_ordinary_note_does_not():
    assert _detect("Assessment and Plan\nHypertension, stable. Continue lisinopril.") is None


def test_the_prompt_exists():
    prompts = json.loads((Path(__file__).resolve().parents[1] / "core-pipeline" / "resources" / "canon"
                          / "llm_prompts.json").read_text(encoding="utf-8"))
    assert any("bj_placeholder" == k for k in prompts) or "bj_placeholder" in json.dumps(prompts)
