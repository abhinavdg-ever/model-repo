"""2026-12-13 (user; 66946036_55330939 page 27): a Progress Note / Signature page, or any page Final keeps
signed, is never junked by the Blank / Junk LLM in Final (LLM) -- unless it is a placeholder (bj_placeholder)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import final_stage  # noqa: E402


def _answers(monkeypatch, task):
    from common import llm_answers

    monkeypatch.setattr(llm_answers, "read", lambda chart, stage: (
        {1: {"method": "llm", "flag": "junk", "junk_subtype": "Others", "task": task, "confidence": 0.9}}
        if stage == "blank_junk" else {}))
    monkeypatch.setattr("modules.imaging_final.stage.readability_llm", lambda q: None)
    finals = {1: {"blank_junk_flag": "not_blank_junk", "page_type": "Progress Note", "page_subtype": "Signature",
                  "signature_present": True, "codability": "Codable"}}
    return final_stage.stage_answers("chart", finals, {}, {}, {}, {}, [1])[1]


def test_a_signed_signature_page_keeps_main(monkeypatch):
    values, detail = _answers(monkeypatch, "bj_low_confidence")
    assert "blank_junk_flag" not in values and detail["blank_junk"]["method"] == "rejected"


def test_a_placeholder_is_still_junked(monkeypatch):
    values, _detail = _answers(monkeypatch, "bj_placeholder")
    assert values["blank_junk_flag"] == "junk"


def test_an_invoice_page_keeps_main(monkeypatch):
    from common import llm_answers

    monkeypatch.setattr(llm_answers, "read", lambda chart, stage: (
        {1: {"method": "llm", "flag": "junk", "junk_subtype": "Others", "task": "bj_low_confidence", "confidence": 0.95}}
        if stage == "blank_junk" else {}))
    monkeypatch.setattr("modules.imaging_final.stage.readability_llm", lambda q: None)
    finals = {1: {"blank_junk_flag": "not_blank_junk", "page_type": "Invoice", "page_subtype": "Invoice Page"}}
    values, detail = final_stage.stage_answers("chart", finals, {}, {}, {}, {}, [1])[1]
    assert "blank_junk_flag" not in values and detail["blank_junk"]["method"] == "rejected"


def test_an_invoice_page_is_sent_to_the_invoice_check():
    """2026-12-21 (user: "Junked or unjunked ... or marked invoice"); was 2026-12-14: never sent."""
    from modules.blank_junk import llm_cases

    row = {"flag": "not_blank_junk", "confidence": 0.5, "votes": {"rule": "O2", "is_short": True, "p_junk": 0.6}}
    assert llm_cases.detect(row, text="Invoice\nAmount due $40", layout=None, previous_row=None,
                            previous_layout=None, next_row=None, headers=()).task == "bj_invoice"


def test_a_signature_line_is_never_a_fax_cover_case():
    """2026-12-14 (user; 52744658_48213586 page 6): the signer's page under a fax header."""
    from modules.blank_junk.llm_cases import SIGNATURE_LINE, fax_word

    text = "Fax (330)-477- Page 7 of 7\nElectronically signed by agent of provider: Jane Doe on 04/09/2024"
    assert fax_word(text, short=True) and SIGNATURE_LINE.search(text)


def test_classified_signature_page_is_never_junked():
    from modules.llm_assist.final_stage import _signed_or_sign_page

    row = {"page_type": "Progress Note", "page_subtype": "Physical Exam", "signature_present": False}
    assert not _signed_or_sign_page(row)
    assert _signed_or_sign_page(row, {"page_subtype": "Signature"})
    assert _signed_or_sign_page(row, {"page_type": "Progress Note", "page_subtype": "Progress Note (Signature)"})


def test_a_demographics_page_is_never_junked():
    """2026-12-14 (user; 52784559_46399797 page 1): a face sheet."""
    from modules.llm_assist.final_stage import _signed_or_sign_page

    final = {"page_type": "Clinical Summary", "page_subtype": "Summary", "signature_present": False}
    assert _signed_or_sign_page(final, {"page_type": "Demographics", "page_subtype": "Face Sheet"})
    assert _signed_or_sign_page({"page_type": "Demographics", "page_subtype": "Face Sheet"})
