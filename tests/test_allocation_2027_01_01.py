"""Allocation (2027-01-01, user): the .xlsx upload (preview / apply), the reviewer's queue and the Lead role."""
from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pytest

from app.core.schemas import ChartReview, FolderSummary
from app.services import allocation, chart_review, ground_truth, user_admin
from app.services.allocation import Allocation, Person
from app.services.folder_list import FolderListParams, filter_sort_page


def _book(rows):
    from openpyxl import Workbook

    book = Workbook()
    for row in rows:
        book.active.append(row)
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


@pytest.fixture()
def world(monkeypatch):
    state = {
        "known": {"CHART_A", "CHART_B", "CHART_C", "CHART_D"},
        "reviewed": {"CHART_D": ChartReview(reviewed=True)},
        "alloc": {"CHART_B": Allocation("CHART_B", 2, 1, None)},
        "people": {1: Person(1, "rev1", "Reviewer One", "rev1@example.com", True),
                   2: Person(2, "rev2", "", None, True),
                   3: Person(3, "gone", "Gone User", None, False)},
        "writes": [],
    }
    monkeypatch.setattr(allocation, "_known_charts", lambda *a: state["known"])
    monkeypatch.setattr(allocation, "allocations", lambda *a: dict(state["alloc"]))
    monkeypatch.setattr(allocation, "people", lambda *a: state["people"])
    monkeypatch.setattr(chart_review, "reviewed_charts", lambda *a: state["reviewed"])

    def fake_set(url, schema, chart, user_id, seq):
        state["writes"].append((chart, user_id))
        if user_id is None:
            state["alloc"].pop(chart, None)
        else:
            state["alloc"][chart] = Allocation(chart, user_id, seq, None)

    monkeypatch.setattr(allocation, "_set", fake_set)
    return state


def _run(rows, apply):
    return allocation.process(rows, apply=apply, database_url="postgresql://x/y")


def test_read_rows_takes_the_template_headers_and_skips_blank_lines():
    data = _book([list(allocation.TEMPLATE_HEADERS), ["CHART_A", "rev1", "Allocate"], [None, None, None],
                  ["CHART_B", None, "deallocate"]])
    assert allocation.read_rows(data) == [
        {"row": 2, "record": "CHART_A", "user": "rev1", "action": "Allocate"},
        {"row": 4, "record": "CHART_B", "user": "", "action": "deallocate"},
    ]


def test_read_rows_says_what_is_wrong():
    with pytest.raises(allocation.AllocationError, match="could not be read"):
        allocation.read_rows(b"not a workbook")
    with pytest.raises(allocation.AllocationError, match="Action"):
        allocation.read_rows(_book([["Record ID", "User"], ["CHART_A", "rev1"]]))


def test_preview_changes_nothing_and_says_what_would_happen(world):
    out = _run([{"row": 2, "record": "CHART_A", "user": "REV1@example.com", "action": "Allocate"},
                {"row": 3, "record": "CHART_B", "user": "rev1", "action": "Allocate"},
                {"row": 4, "record": "CHART_B", "user": "", "action": "Deallocate"}], apply=False)
    assert [r["result"] for r in out] == ["Will allocate", "Will allocate", "Error"]
    assert out[1]["message"] == "To Reviewer One (from rev2)"
    assert "Row 3" in out[2]["message"]
    assert world["writes"] == []


def test_apply_row_by_row_one_bad_row_never_stops_the_others(world):
    out = _run([{"row": 2, "record": "CHART_X", "user": "rev1", "action": "Allocate"},
                {"row": 3, "record": "CHART_D", "user": "rev1", "action": "Allocate"},
                {"row": 4, "record": "CHART_A", "user": "gone", "action": "Allocate"},
                {"row": 5, "record": "CHART_A", "user": "nobody", "action": "Allocate"},
                {"row": 6, "record": "CHART_C", "user": "rev1", "action": "Move"},
                {"row": 7, "record": "CHART_C", "user": "", "action": "Allocate"},
                {"row": 8, "record": "CHART_B", "user": "rev2", "action": "Allocate"}], apply=True)
    assert [r["result"] for r in out] == ["Error", "Error", "Error", "Error", "Error", "Error", "No change"]
    assert "No such record" in out[0]["message"]
    assert "Review Completed" in out[1]["message"]
    assert "not an active user" in out[2]["message"]
    assert world["writes"] == []
    out = _run([{"row": 2, "record": "CHART_A", "user": "rev1", "action": "Allocate"}], apply=True)
    assert out[0]["result"] == "Allocated" and world["alloc"]["CHART_A"].user_id == 1


def test_deallocate_with_a_user_only_when_it_is_theirs(world):
    out = _run([{"row": 2, "record": "CHART_B", "user": "rev1", "action": "Deallocate"}], apply=True)
    assert out[0]["result"] == "No change" and "left alone" in out[0]["message"]
    out = _run([{"row": 2, "record": "CHART_B", "user": "rev2", "action": "Deallocate"},
                {"row": 3, "record": "CHART_C", "user": "", "action": "Deallocate"}], apply=True)
    assert [r["result"] for r in out] == ["Deallocated", "No change"]
    assert "CHART_B" not in world["alloc"]


def test_queue_started_first_then_longest_allocated_then_file_order(monkeypatch):
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    given = {
        "OLD": Allocation("OLD", 7, 3, now - timedelta(days=2)),
        "NEW_1": Allocation("NEW_1", 7, 1, now),
        "NEW_2": Allocation("NEW_2", 7, 2, now),
        "STARTED": Allocation("STARTED", 7, 9, now),
        "DONE": Allocation("DONE", 7, 0, now - timedelta(days=9)),
        "OTHER": Allocation("OTHER", 8, 0, now - timedelta(days=9)),
    }
    monkeypatch.setattr(allocation, "allocations", lambda *a: given)
    monkeypatch.setattr(chart_review, "reviewed_charts", lambda *a: {"DONE": ChartReview(reviewed=True)})
    monkeypatch.setattr(ground_truth, "charts_with_ground_truth", lambda *a, **k: {"STARTED"})
    assert allocation.queue(7, "postgresql://x/y") == ["STARTED", "OLD", "NEW_1", "NEW_2"]


def test_a_reviewer_lists_only_their_charts():
    rows = [FolderSummary(id=n, name=n, ocr_status="IMAGING_COMPLETED", assigned_to_id=uid)
            for n, uid in (("A", 1), ("B", 2), ("C", None))]
    mine = filter_sort_page(rows, FolderListParams(assigned_user_id=1))
    assert [f.name for f in mine.items] == ["A"]
    assert len(filter_sort_page(rows, FolderListParams()).items) == 3


def test_lead_is_a_role():
    assert "lead" in user_admin.ROLES
