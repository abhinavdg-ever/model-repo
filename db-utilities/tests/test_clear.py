"""dbutil.clear: chart names from a file, and what a per-chart / full Postgres clear runs."""
from dbutil import clear


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0]


class Conn:
    def __init__(self, tables):
        self.tables, self.sql = tables, []

    def execute(self, sql, params=()):
        self.sql.append(sql)
        if "information_schema.tables" in sql:
            return Result([{"table_name": t} for t in params[0] if t in self.tables])
        if sql.startswith("SELECT id FROM chart_list"):
            return Result([{"id": 7}])
        return Result([{"n": 0}])


def test_chart_names_from_a_file(tmp_path):
    f = tmp_path / "charts.txt"
    f.write_text("A_1\n# note\nB_2, C_3\n\nA_1\n", encoding="utf-8")
    assert clear.read_names(None, str(f)) == ["A_1", "B_2", "C_3"]
    assert clear.read_names(None, None) is None


def test_some_charts_keep_reference_data_unless_everything():
    conn = Conn({"run_usage", "page_usage", "page_ground_truth", "manifest_member_list"})
    clear.pg_clear(conn, ["A_1"], everything=False)
    assert any(s.startswith("DELETE FROM chart_list") for s in conn.sql)
    assert any(s.startswith("DELETE FROM run_usage WHERE chart_name") for s in conn.sql)
    assert not any("ground_truth" in s or "manifest" in s for s in conn.sql if s.startswith("DELETE"))
    conn = Conn({"page_ground_truth", "manifest_member_list"})
    clear.pg_clear(conn, ["A_1"], everything=True)
    assert "DELETE FROM manifest_member_list WHERE record_id = ANY(%s)" in conn.sql


def test_every_chart_is_one_truncate():
    conn = Conn({"run_usage", "page_usage"})
    clear.pg_clear(conn, None, everything=False)
    assert conn.sql[-1] == "TRUNCATE TABLE chart_list, page_usage, run_usage CASCADE"
