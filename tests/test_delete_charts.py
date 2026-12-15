"""utilities/delete_charts.py (2026-12-15): the listed charts go, in an order the foreign keys allow."""
from __future__ import annotations

import importlib.util
import re
import sys
from argparse import Namespace
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _script():
    sys.path.insert(0, str(REPO / "utilities"))
    spec = importlib.util.spec_from_file_location("delete_charts", REPO / "utilities" / "delete_charts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _schema_tables() -> dict[str, str]:
    sql = (REPO / "schema" / "schema.sql").read_text(encoding="utf-8")
    return {m.group(1): m.group(2) for m in re.finditer(r"CREATE TABLE (\w+) \((.*?)\n\);", sql, re.S)}


def _args(**flags):
    base = {"with_ground_truth": False, "with_manifest": False, "with_usage": False}
    return Namespace(**{**base, **flags})


def test_default_deletes_only_the_chart_list_rows():
    assert [step[1] for step in _script().plan(_args())] == ["chart_list"]


def test_all_deletes_every_name_keyed_table_and_the_manifest_last():
    tables = [step[1] for step in _script().plan(_args(with_ground_truth=True, with_manifest=True, with_usage=True))]
    assert tables[-2:] == ["chart_list", "manifest_member_list"]
    assert tables.index("chart_review_entry") < tables.index("chart_review")
    schema = _schema_tables()
    for table in tables:
        assert table in schema, table


def test_every_chart_name_keyed_table_is_covered():
    """A Part 1 table keyed by chart name (not chart_id) must be in the ground-truth list, or be a log."""
    script = _script()
    schema = _schema_tables()
    keyed = {name for name, body in schema.items()
             if re.search(r"^\s+chart_name\s", body, re.M) and not re.search(r"^\s+chart_id\s", body, re.M)}
    logs = {"chart_deletion", "chart_list"}
    assert keyed - logs <= set(script.GROUND_TRUTH_TABLES) | {"run_usage"}, keyed - logs


def test_every_chart_id_table_cascades_from_chart_list():
    """chart_list's delete must take every chart_id row with it (or leave it pointing nowhere)."""
    for name, body in _schema_tables().items():
        match = re.search(r"^\s+chart_id\s[^\n]*", body, re.M)
        if match and "REFERENCES chart_list" in match.group(0):
            assert "ON DELETE" in match.group(0), name
