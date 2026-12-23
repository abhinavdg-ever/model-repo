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
