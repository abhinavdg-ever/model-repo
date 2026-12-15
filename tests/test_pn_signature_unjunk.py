"""2026-12-16 (user: "Progress Note Signature Page if Junked should get unjunked"). Made up."""
from modules.page_classify import stage


def test_only_a_progress_note_signature_page_is_unjunked(monkeypatch):
    monkeypatch.setattr(stage, "_page_row", lambda axes, reasons=(): axes)
    assert stage.is_pn_signature({"page_type": "Progress Note", "page_subtype": "Signature"})
    assert not stage.is_pn_signature({"page_type": "Progress Note", "page_subtype": "Visit Diagnosis"})
    assert not stage.is_pn_signature({"page_type": "Others", "page_subtype": "Others"})
    assert not stage.is_pn_signature(None)


def test_cards_placeholders_and_vendor_pages_stay_junk():
    assert stage.may_unjunk({"junk_subtype": "Others", "reason": "S5 98% of its words on the previous page"})
    assert not stage.may_unjunk({"junk_subtype": "Cards", "reason": "card"})
    assert not stage.may_unjunk({"junk_subtype": "Others", "reason": "placeholder for a note not in the chart ('x')"})
    assert not stage.may_unjunk({"junk_subtype": "Record Request/Transmittal", "reason": "the records vendor's page"})


def test_the_blank_junk_stage_runs_it_before_member_verification():
    import inspect

    from modules.blank_junk import stage as bj_stage

    assert "unjunk_pn_signature_pages(" in inspect.getsource(bj_stage)
    assert "may_unjunk(bj)" not in inspect.getsource(stage.run)
