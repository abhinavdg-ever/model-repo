"""2026-12-13: _ensure_columns reads the catalog on dict_row connections (r[0] raised KeyError there
and the blank / junk write never started) and on tuple-row ones."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from common import db  # noqa: E402


class _Conn:
    def __init__(self, rows):
        self.rows, self.statements = rows, []

    def execute(self, sql, params=None):
        self.statements.append(sql)
        rows = self.rows if "information_schema" in sql else []
        return type("Cur", (), {"fetchall": lambda _self: rows})()


def test_dict_rows_with_the_column_present_add_nothing():
    conn = _Conn([{"column_name": "duplicate_confidence"}])
    db._ensure_columns(conn, "blank_junk_classification", ("duplicate_confidence",), ("ALTER ...",))
    assert conn.statements == [conn.statements[0]]


def test_tuple_rows_with_the_column_missing_add_it():
    conn = _Conn([("other",)])
    db._ensure_columns(conn, "blank_junk_classification", ("duplicate_confidence",), ("ALTER ...",))
    assert "ALTER ..." in conn.statements
