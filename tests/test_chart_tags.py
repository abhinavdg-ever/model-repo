"""2026-11-07 (user): a chart can carry tags, and History / Accuracy filter on them."""
import sys

import pytest

sys.path.insert(0, "review-ui/backend")

from app.core.schemas import FolderSummary  # noqa: E402
from app.services.chart_tags import clean_tags  # noqa: E402
from app.services.folder_list import FolderListParams, filter_sort_page  # noqa: E402


def test_tags_are_trimmed_and_unique_without_case():
    assert clean_tags(["  Pilot  run ", "pilot run", "", "Batch 7"]) == ["Pilot run", "Batch 7"]


def test_too_many_tags_are_refused():
    with pytest.raises(ValueError):
        clean_tags([f"t{i}" for i in range(21)])


def _rows():
    return [
        FolderSummary(id="a", name="a", ocr_status="IMAGING_COMPLETED", tags=["Pilot", "Recheck"]),
        FolderSummary(id="b", name="b", ocr_status="IMAGING_COMPLETED", tags=["Recheck"]),
        FolderSummary(id="c", name="c", ocr_status="IMAGING_COMPLETED"),
    ]


def test_history_filters_on_any_picked_tag():
    result = filter_sort_page(_rows(), FolderListParams(tag=["Pilot"], sort="filename", sort_dir="asc"))
    assert [f.name for f in result.items] == ["a"]
    result = filter_sort_page(_rows(), FolderListParams(tag=["Pilot", "(Blank)"], sort="filename", sort_dir="asc"))
    assert [f.name for f in result.items] == ["a", "c"]
    assert result.tag_options == ["Pilot", "Recheck", "(Blank)"]


def _tool():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "utilities" / "tag_chart.py"
    spec = importlib.util.spec_from_file_location("tag_chart", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_utility_adds_removes_and_keeps_the_spelling_in_use():
    tool = _tool()
    known = {"pilot": "Pilot"}
    assert tool.next_tags([], add=["pilot", " Recheck "], remove=[], clear=False, known=known) == ["Pilot", "Recheck"]
    assert tool.next_tags(["Pilot", "Recheck"], add=[], remove=["recheck"], clear=False, known=known) == ["Pilot"]
    assert tool.next_tags(["Pilot"], add=["New"], remove=[], clear=True, known=known) == ["New"]


def test_the_utility_reads_a_chart_file(tmp_path):
    path = tmp_path / "charts.txt"
    path.write_text("1234\n# note\n52743839_44976074, 1235  # trailing\n1234\n", encoding="utf-8")
    assert _tool().read_chart_file(str(path)) == ["1234", "52743839_44976074", "1235"]


class _FakeConn:
    """Enough of a psycopg connection for tag_chart.main: chart_list in memory, commits counted."""

    def __init__(self, n: int, tags):
        self.rows = {i: [f"chart_{i}", list(tags)] for i in range(1, n + 1)}
        self.commits = 0
        self.batches = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def commit(self):
        self.commits += 1

    def transaction(self):
        conn = self

        class _Tx:
            def __enter__(self):
                return None

            def __exit__(self, *exc):
                conn.batches += 1
                return False
        return _Tx()

    def execute(self, sql, params=None):
        import json

        class _Result:
            def __init__(self, rows):
                self._rows = rows

            def fetchall(self):
                return self._rows
        if sql.startswith("SELECT id, chart_name, tags"):
            ids, names = params
            return _Result([(i, r[0], r[1]) for i, r in sorted(self.rows.items()) if i in ids or r[0] in names])
        if sql.startswith("UPDATE chart_list SET tags"):
            self.rows[params[1]][1] = json.loads(params[0])
        return _Result([])


def _run(tool, conn, argv, monkeypatch):
    import types

    fake = types.ModuleType("psycopg")
    fake.connect = lambda url: conn
    fake.errors = types.SimpleNamespace(InsufficientPrivilege=PermissionError)
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    monkeypatch.setenv("DATABASE_URL", "postgresql://placeholder")
    return tool.main(argv)


def test_the_utility_removes_and_adds_in_batches_of_500(monkeypatch, tmp_path):
    tool = _tool()
    path = tmp_path / "charts.txt"
    path.write_text("\n".join(f"chart_{i}" for i in range(1, 1201)), encoding="utf-8")
    conn = _FakeConn(1200, ["Pilot", "Keep"])
    assert _run(tool, conn, ["--from-file", str(path), "--remove", "pilot"], monkeypatch) == 0
    assert conn.batches == 3  # 500 + 500 + 200, each its own transaction
    assert all(r[1] == ["Keep"] for r in conn.rows.values())
    conn.batches = 0
    assert _run(tool, conn, ["--from-file", str(path), "--tag", "New", "--batch-size", "1000"], monkeypatch) == 0
    assert conn.batches == 2 and all(r[1] == ["Keep", "New"] for r in conn.rows.values())
    conn.batches = 0
    assert _run(tool, conn, ["--from-file", str(path), "--tag", "New"], monkeypatch) == 0
    assert conn.batches == 0  # already as asked: nothing written


def test_remove_without_a_chart_list_takes_every_chart_with_the_tag(monkeypatch):
    tool = _tool()
    conn = _FakeConn(3, ["Pilot"])
    conn.rows[2][1] = ["Other"]
    real = conn.execute

    def execute(sql, params=None):
        if sql.startswith("SELECT id FROM chart_list WHERE EXISTS"):
            class _R:
                def fetchall(self_inner):
                    return [(i,) for i, r in sorted(conn.rows.items()) if any(t.lower() in params[0] for t in r[1])]
            return _R()
        return real(sql, params)
    conn.execute = execute
    assert _run(tool, conn, ["--remove", "PILOT"], monkeypatch) == 0
    assert conn.rows[1][1] == [] and conn.rows[3][1] == [] and conn.rows[2][1] == ["Other"]
    with pytest.raises(SystemExit):  # --tag still needs charts
        _run(tool, conn, ["--tag", "New"], monkeypatch)
