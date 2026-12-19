"""2026-11-04 (user): blank / junk pages get their member name, ID and DOB read and shown,
never verified (page_status not_verified, no other names, no matched member)."""
import contextlib
from types import SimpleNamespace

from modules.member import stage


def test_blank_and_junk_pages_are_read_but_not_verified(monkeypatch):
    written, completed = [], []
    monkeypatch.setattr(stage, "connect", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(stage, "upsert_member_extraction", lambda conn, **kw: written.append(kw))
    monkeypatch.setattr(stage, "mark_completed", lambda conn, ctx, pid: completed.append(pid))
    page = SimpleNamespace(
        page_no=3, page_name="3.jpg", detected_name="Test Person", detected_dob="01/01/1950",
        detected_member_id="ABC123", detection_source_name="kv", detection_source_dob="kv",
        detection_source_member_id="kv", ner_key_source_name="", ner_key_source_dob="",
        ner_key_source_member_id="", other_names=["Someone Else"], page_verified=True,
        db_page_status="verified",
    )
    monkeypatch.setattr(stage, "verify_record", lambda **kw: SimpleNamespace(pages=[page], ner_enabled=True))
    monkeypatch.setattr(stage, "_page_confidence", lambda *a, **k: 0.8)
    staged = SimpleNamespace(page=lambda name: None)
    ctx = SimpleNamespace(pages=[{"id": 30, "page_name": "3.jpg", "page_number": 3}])
    rows = stage._extract_only_pages(
        1, "chart", ctx, ctx.pages, {30: "text"}, staged, None, "full", None,
        {"member_name": "Test Person", "external_member_id": "ABC123"}, "1950-01-01", {30: ctx.pages[0]},
    )
    assert completed == [30] and len(rows) == 1
    kw = written[0]
    assert kw["extracted_name"] == "Test Person" and kw["extracted_member_id"] == "ABC123"
    assert kw["page_status"] == "not_verified" and kw["page_verified"] is None
    assert kw["other_names"] is None and kw["matched_member_list_id"] is None


def test_only_blank_pages_are_read_only():
    """2026-12-19 (user: "Dont skip anything except for Blank"): a junk page is verified as any page."""
    assert stage.EXTRACT_ONLY_FLAGS == {"blank"}


def test_a_chart_with_no_manifest_skips_its_pages_so_it_can_complete():
    """2026-11-10 (user): with no manifest rows the member stage used to leave the main pages
    pending, so the chart never completed (Imaging in Progress). They are skipped as
    manifest_missing now; loading the manifest and re-running member_verify fills them in."""
    import inspect

    src = inspect.getsource(stage.run)
    branch = src[src.index("if manifest is None:"):src.index("expected = expected_from_manifest(manifest)")]
    assert 'mark_skipped(conn, ctx, excluded, "blank_junk")' in branch
    assert 'mark_skipped(conn, ctx, no_roster, "manifest_missing")' in branch
    assert "no_roster = [pid for pid in ctx.todo if pid not in set(excluded)]" in branch
