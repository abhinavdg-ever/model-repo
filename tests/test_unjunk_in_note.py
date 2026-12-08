"""2026-11-03 / 2026-11-06 (user): a junk page inside a Progress Note that is not a short page is Main
again (undone 2026-11-04, restored 2026-11-06)."""
from types import SimpleNamespace

import pytest

import modules.blank_junk.stage  # noqa: F401  (puts the blank/junk helpers on sys.path)
from modules.continuity import stage


def _inputs():
    def page(pid, kind="main", family="Progress Note", subtype=""):
        return SimpleNamespace(page_id=pid, kind=kind, page_type=family, junk_subtype=subtype, text="t", lines=[1])
    return [page(1), page(2, "junk", "", "Letter/Fax"), page(3), page(4, "junk", "", "Invoice"), page(5, family="Lab Report")]


@pytest.fixture
def calls(monkeypatch):
    seen = []
    monkeypatch.setattr(stage, "connect", lambda: __import__("contextlib").nullcontext(None))
    monkeypatch.setattr(stage, "revise_blank_junk_final", lambda conn, pid, **kw: seen.append((pid, kw)))
    monkeypatch.setattr(stage, "_rewrite_junk_csv", lambda *a: None)
    monkeypatch.setattr(stage, "assign", lambda inputs, rules: "reassigned")
    return seen


def test_unjunking_inside_a_note_is_off(calls, monkeypatch):
    """2026-11-08 (user): off for now; nothing is unjunked."""
    from modules.continuity import stage as cont
    assert cont.UNJUNK_IN_NOTES is False


def test_junk_between_two_pages_of_a_progress_note_is_main(calls, monkeypatch):
    from modules.continuity import stage as cont
    monkeypatch.setattr(cont, "UNJUNK_IN_NOTES", True)
    rows = [{"segment_kind": "main", "document_seq": 1}, {"segment_kind": "junk", "document_seq": 9},
            {"segment_kind": "main", "document_seq": 1}, {"segment_kind": "junk", "document_seq": 9},
            {"segment_kind": "main", "document_seq": 2}]
    bj = {2: {"reason": "R5 DistilBERT p(junk) 0.900 >= 0.7 -> Junk / Letter/Fax"}, 4: {"reason": "R5 ..."}}
    inputs = _inputs()
    assert stage._unjunk_inside_notes(1, "c", inputs, rows, bj, None) == "reassigned"
    assert [pid for pid, _ in calls] == [2]  # page 4 sits between two documents
    assert calls[0][1]["blank_junk_flag"] == "not_blank_junk"
    assert calls[0][1]["reason"].startswith(stage.UNJUNK_MARK + "Letter/Fax")
    assert inputs[1].kind == "main"


def test_a_short_page_or_card_stays_junk(calls):
    rows = [{"segment_kind": "main", "document_seq": 1}, {"segment_kind": "junk", "document_seq": 9},
            {"segment_kind": "main", "document_seq": 1}]
    for reason in ("R1 tiny page: < 15 characters -> Junk / Others", "short_page_contained_in_page_id:1 (...)"):
        inputs = _inputs()[:3]
        assert stage._unjunk_inside_notes(1, "c", inputs, rows, {2: {"reason": reason}}, None) is rows
    inputs = _inputs()[:3]
    inputs[1].junk_subtype = "Cards"
    assert stage._unjunk_inside_notes(1, "c", inputs, rows, {2: {"reason": "R3 card"}}, None) is rows
    assert not calls


def test_a_page_no_longer_inside_a_note_is_junk_again(calls):
    rows = [{"segment_kind": "main", "document_seq": 1}, {"segment_kind": "main", "document_seq": 2},
            {"segment_kind": "main", "document_seq": 3}]
    inputs = _inputs()[:3]
    inputs[1].kind, inputs[1].junk_subtype = "main", ""
    bj = {2: {"reason": stage.UNJUNK_MARK + "Letter/Fax (junk inside a Progress Note, not a short page -> Main)"}}
    assert stage._unjunk_inside_notes(1, "c", inputs, rows, bj, None) == "reassigned"
    assert calls[0][1]["blank_junk_flag"] == "junk" and calls[0][1]["junk_subtype"] == "Letter/Fax"


def test_a_fax_cover_sheet_is_never_carried_on(calls, monkeypatch):
    """2026-12-08 (user): a lab's fax cover sheet repeating the visit's header and date was carried
    on into the Progress Note before it (Final: Progress Note, Codable). R4e stays junk."""
    from modules.continuity import stage as cont

    monkeypatch.setattr(cont, "carries_on", lambda *a, **k: "page 4: same DOS 2026-02-11, same header line")
    monkeypatch.setattr("modules.blank_junk.stage.extracted_dos", lambda chart: {})
    rows = [{"segment_kind": "main", "document_seq": 1}, {"segment_kind": "junk", "document_seq": 9}]
    for reason in ("R4e: cover sheet ('Fax Transmission Cover Sheet' title + From / To) -> Junk / Letter/Fax",
                   "FAX: cover sheet (Fax + urgent, please reply) -> Junk / Letter/Fax"):
        inputs = _inputs()[:2]
        assert stage._unjunk_inside_notes(1, "c", inputs, rows, {2: {"reason": reason}}, None) is rows
        assert inputs[1].kind == "junk"
    # Any other junk carrying the page before it on is still Main.
    inputs = _inputs()[:2]
    for item in inputs:
        item.page_subtype, item.names, item.page_name = "", (), f"{item.page_id}.png"
    bj = {2: {"reason": "R5 DistilBERT p(junk) 0.900 >= 0.7 -> Junk / Letter/Fax"}}
    assert stage._unjunk_inside_notes(1, "c", inputs, rows, bj, None) == "reassigned"
    assert calls[-1][1]["reason"].startswith(cont.CARRIED_ON_MARK)


def test_the_short_page_rejoin_is_off_and_puts_rejoined_pages_back(calls, monkeypatch):
    """2026-12-08 (user): continuity's short-page rejoin is off; a page an earlier run rejoined is
    junk again, and no short page is judged."""
    from modules.continuity import stage as cont

    assert cont._short_rejoin_settings().get("enabled") is False
    monkeypatch.setattr(cont, "_short_rejoin_settings", lambda: {"enabled": False})
    inputs = _inputs()[:3]
    for item in inputs:
        item.page_name, item.page_number, item.joins_previous = f"{item.page_id}.png", item.page_id, False
    inputs[1].kind, inputs[1].junk_subtype = "main", ""
    inputs[2].kind, inputs[2].junk_subtype = "junk", "Others"
    bj = {2: {"reason": f"{cont.SHORT_JOINED_MARK}Letter/Fax (continuity: P(same document as page 1) 95% -> Main)"},
          3: {"reason": f"{cont.SHORT_MARK}S9 note header + words -> Junk / Others"}}
    never = lambda *a, **k: (_ for _ in ()).throw(AssertionError("no page is judged while it is off"))
    rows, checks = cont._judge_short_pages(1, "c", inputs, [], bj, None, {}, {}, odds=never)
    assert [(pid, kw["blank_junk_flag"], kw.get("junk_subtype")) for pid, kw in calls] == [(2, "junk", "Letter/Fax")]
    assert inputs[1].kind == "junk" and inputs[2].kind == "junk"
    assert set(checks) == {"2.png"}
