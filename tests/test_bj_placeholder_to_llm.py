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


def test_an_ordinary_note_does_not():
    # 2026-12-29 (user): every kept short page gets the cover question, not the placeholder one.
    assert _detect("Assessment and Plan\nHypertension, stable. Continue lisinopril.").task == "bj_short_kept"


def test_a_kept_note_not_downloaded_page_asks_the_placeholder_question():
    """2026-12-29 (user): 65318080_55889703 p54 kept by its signature (model p(junk) 12%)."""
    row = {"flag": "not_blank_junk", "votes": {"stats": {"signed": True}}, "confidence": 0.85}
    case = llm_cases.detect(row, text=STUB, layout=None, previous_row=None, previous_layout=None, next_row=None,
                            headers=())
    assert case.task == "bj_placeholder" and case.images == ("this",)
    sid, facts, sends = llm_cases.scenario_facts(case, row, None, None)
    assert sid == "bj.placeholder" and "Not Downloaded" in facts["placeholder"] and sends == ("this",)
    junk = llm_cases.checked("bj_placeholder", {"verdict": "junk", "confidence": 0.95})
    assert junk["flag"] == "junk" and junk["junk_subtype"] == "Others"

