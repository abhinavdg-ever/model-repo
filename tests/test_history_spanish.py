"""History's Spanish S badge and the Chart column's Remove Spanish toggle (2026-12-20, user)."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "review-ui" / "backend"))

from app.core.schemas import FolderSummary  # noqa: E402
from app.services.folder_list import FolderListParams, filter_sort_page  # noqa: E402


def _rows():
    return [
        FolderSummary(id="a", name="a", ocr_status="IMAGING_COMPLETED", language="spanish"),
        FolderSummary(id="b", name="b", ocr_status="IMAGING_COMPLETED", language="english"),
        FolderSummary(id="c", name="c", ocr_status="IMAGING_COMPLETED"),
    ]


def test_remove_spanish_leaves_out_only_spanish_charts():
    off = filter_sort_page(_rows(), FolderListParams(sort="filename", sort_dir="asc"))
    assert [r.name for r in off.items] == ["a", "b", "c"] and off.items[0].language == "spanish"
    on = filter_sort_page(_rows(), FolderListParams(remove_spanish=True, sort="filename", sort_dir="asc"))
    assert [r.name for r in on.items] == ["b", "c"]


def test_the_language_filter_matches_accuracy_view():
    """2026-12-21 (user: "same as that of Accuracy View"): a Language list; no language reads English."""
    all_ = filter_sort_page(_rows(), FolderListParams(sort="filename", sort_dir="asc"))
    assert all_.language_options == ["English", "Spanish"]
    english = filter_sort_page(_rows(), FolderListParams(language=["English"], sort="filename", sort_dir="asc"))
    assert [r.name for r in english.items] == ["b", "c"]
    spanish = filter_sort_page(_rows(), FolderListParams(language=["Spanish"], sort="filename", sort_dir="asc"))
    assert [r.name for r in spanish.items] == ["a"]
