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


def test_a_page_without_a_signature_is_not_unjunked():
    # 2026-12-17 (user; 56203266_49089246 p15): 4 words, no signature -> stays junk.
    assert not stage.signed_page("Re: Member 123", {"signed": False})
    assert stage.signed_page("Electronically signed by Jane Roe MD 01/02/2025", {})
    assert stage.signed_page("Provider Signature: Jane Roe", None)
    assert stage.signed_page("short text", {"signed": True})


def test_the_staged_record_says_main(tmp_path, monkeypatch):
    import json

    from modules.blank_junk import stage as bj_stage

    path = tmp_path / "blank_junk.json"
    path.write_text(json.dumps({"version": bj_stage.VOTES_VERSION, "pages": {
        "15.jpg": {"page_number": 15, "final": {"decision": "Others", "rule": "S14", "why": "short_page:S14", "pass": 2,
                                                  "confidence": 0.9}}}}), encoding="utf-8")
    monkeypatch.setattr(bj_stage, "votes_path", lambda chart: path)
    bj_stage.record_unjunked("c", {"15.jpg": "unjunked_pn_signature:Others"})
    saved = json.loads(path.read_text(encoding="utf-8"))
    final = saved["pages"]["15.jpg"]["final"]
    assert final["decision"] == "Main" and final["rule"] == "PN-SIG" and "S14" in final["why"]
    assert saved["summary"][0]["status"] == "Kept (content page)"
