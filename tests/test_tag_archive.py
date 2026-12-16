"""2026-12-16 (user: "within users can the admin get option to archive ... hide certain tags"; "Hide charts, admins
can show"). No database: the archived list is patched in."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))

from app.services import folder_list, tag_archive  # noqa: E402
from app.core.schemas import FolderSummary  # noqa: E402


def _row(name, tags):
    return FolderSummary(id=name, name=name, tags=tags, ocr_status="COMPLETED")


def test_hides_is_case_and_space_blind():
    archived = frozenset({"run1 old"})
    assert tag_archive.hides(["Run1  Old"], archived)
    assert not tag_archive.hides(["Run2"], archived)
    assert not tag_archive.hides(["Run1 Old"], frozenset())


def test_charts_with_an_archived_tag_drop_out_unless_shown(monkeypatch):
    monkeypatch.setattr(tag_archive, "archived", lambda *a, **k: frozenset({"old"}))
    rows = [_row("a", ["Old"]), _row("b", ["New"]), _row("c", [])]
    real = folder_list.filter_sort_page

    def names(result):
        return sorted(f.name for f in result.items)

    assert names(real(rows, folder_list.FolderListParams())) == ["b", "c"]
    token = tag_archive.use(True)
    try:
        assert names(real(rows, folder_list.FolderListParams())) == ["a", "b", "c"]
    finally:
        tag_archive.reset(token)
