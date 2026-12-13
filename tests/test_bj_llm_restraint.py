"""2026-12-14 (user: "LLM is screwing up Lab Pages and consent forms and anything patient related ... Tell the LLM
not to change decision unless very sure"; retrieval sheets and cover pages are junk)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.blank_junk import llm_cases  # noqa: E402
from modules.blank_junk.stage import RETRIEVAL_SHEET  # noqa: E402


def _detect(text, *, short, confidence=0.5, p_junk=0.6):
    row = {"flag": "not_blank_junk", "votes": {"is_short": short, "p_junk": p_junk}, "confidence": confidence}
    return llm_cases.detect(row, text=text, layout=None, previous_row=None, previous_layout=None, next_row=None,
                            headers=())


def test_a_long_kept_page_is_not_sent_for_a_disagreement_or_low_confidence():
    consent = "Patient Communication Authorization\nPatient legal name: Jane Doe\nMay we leave a voice message?"
    assert _detect(consent, short=False) is None
    assert _detect(consent, short=True) is not None  # a short page still goes


def test_a_long_retrieval_or_placeholder_page_still_goes():
    case = _detect("Retrieved by Scanning Sherpas\nPatient name: Doe, Jane\nProvider: SMITH, JOHN", short=False)
    assert case is not None and case.task == "bj_placeholder"


def test_the_retrieval_sheet_rule():
    assert RETRIEVAL_SHEET.search("Retrieved by Scanning Sherpas")
    assert not RETRIEVAL_SHEET.search("Results retrieved from the lab interface were reviewed")


def test_every_blank_junk_prompt_says_patient_pages_are_main_and_keep_unless_sure():
    prompts = json.loads((Path(__file__).resolve().parents[1] / "core-pipeline" / "resources" / "canon"
                          / "llm_prompts.json").read_text(encoding="utf-8"))["tasks"]
    for key, text in prompts.items():
        if key.startswith("bj_") and key != "bj_card":
            assert "very sure" in text and "consent and" in text, key
    assert llm_cases.SURE_TO_CHANGE == 0.9
