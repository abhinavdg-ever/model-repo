"""2026-12-23 (user): a records invoice with no $ sign (57031907_49151817 p2) is found by its wording."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.blank_junk import method  # noqa: E402

INVOICE = """Invoice
Example Records Co
PO Box 100
Date 1/1/2026
Invoice # 1234-5678
Due Date 2/1/2026
Paper/EMR copies 1 30.00
You Owe 30.00
To pay by credit card, call 800-000-0000
"""

NOTE = """Progress Note
Chief complaint: follow up
Total cholesterol 180
Plan: return in 3 months
"""


def test_invoice_wording_without_dollar_sign_is_found():
    assert method.invoice_signs(INVOICE) is not None
    assert method.INVOICE_WORD_TITLE.search(INVOICE)


def test_a_note_with_one_invoice_word_is_not():
    assert method.invoice_signs(NOTE) is None


def test_llm_not_found_keeps_an_invoice_pages_date(monkeypatch):
    """2026-12-23 (user): Final (LLM) keeps an Invoice page's invoice date when the LLM says Not Found."""
    from modules.llm_assist import final_stage, stage

    monkeypatch.setattr(stage, "dos_answer", lambda *a, **k: {"not_found": True})
    row = {"page_type": "Invoice", "dos_from": "2025-01-01", "dos_to": "2025-01-01"}
    assert final_stage.check_dos({"not_found": True}, row, "", [])["method"] == "rejected"
    other = {**row, "page_type": "Progress Note"}
    assert final_stage.check_dos({"not_found": True}, other, "", [])["method"] == "not_found"


def _junk_row():
    return {"flag": "junk", "subtype": "Record Request/Transmittal", "confidence": 0.9, "reason": "rule",
            "votes": {"stats": {}}}


def test_a_junked_page_with_an_invoice_keyword_asks_the_invoice_question():
    from modules.blank_junk import llm_cases

    case = llm_cases.detect(_junk_row(), text=INVOICE, layout=None, previous_row=None, previous_layout=None,
                            next_row=None, headers=())
    assert case is not None and case.task == "bj_invoice"


def test_the_invoice_date_is_kept_only_when_written_on_the_page():
    from modules.blank_junk import llm_cases

    got = llm_cases.checked("bj_invoice", {"verdict": "invoice", "invoice_date": "2026-01-01", "confidence": 0.95},
                            page_text=INVOICE)
    assert got["flag"] == "not_blank_junk" and got["invoice"] and got["invoice_date"] == "2026-01-01"
    got = llm_cases.checked("bj_invoice", {"verdict": "invoice", "invoice_date": "2026-03-09", "confidence": 0.95},
                            page_text=INVOICE)
    assert "invoice_date" not in got


def test_a_confirmed_invoice_takes_its_date_and_keeps_its_type(monkeypatch):
    from common import llm_answers
    from modules.llm_assist import final_stage

    answers = {"blank_junk": {7: {"flag": "not_blank_junk", "task": "bj_invoice", "invoice": True,
                                  "invoice_date": "2026-01-01", "confidence": 0.9, "method": "llm"}},
               "llm_page_type": {7: {"page_type": "Progress Note", "page_subtype": "Summary", "method": "llm"}}}
    monkeypatch.setattr(llm_answers, "read", lambda chart, stage: answers.get(stage, {}))
    finals = {7: {"blank_junk_flag": "junk", "page_type": "Others", "page_subtype": "Others"}}
    values, detail = final_stage.stage_answers("chart", finals, {}, {}, {}, {}, [7])[7]
    assert values["page_type"] == "Invoice" and values["dos_from"] == "2026-01-01"
    assert detail["invoice_locked"] and detail["page_type"]["method"] == "rejected"
