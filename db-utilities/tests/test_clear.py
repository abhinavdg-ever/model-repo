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


class _Container:
    """A Cosmos container: items keyed by (partition, id); a partition query returns that partition."""

    def __init__(self, docs, pk="chart_name"):
        self.items = {(d[pk], d["id"]): dict(d) for d in docs}
        self.pk = pk

    def query_items(self, query, partition_key=None, parameters=None, enable_cross_partition_query=None):
        keep = (parameters or [{}])[0].get("value") or []
        return [dict(d) for (p, _), d in self.items.items()
                if (partition_key is None and p not in keep) or p == partition_key]

    def read_item(self, item, partition_key):
        return dict(self.items[(partition_key, item)])

    def replace_item(self, item, doc):
        self.items[(doc[self.pk], item)] = dict(doc)

    def delete_item(self, item, partition_key):
        del self.items[(partition_key, item)]


class _Database:
    def __init__(self, containers):
        self.containers = containers

    def get_container_client(self, name):
        return self.containers[name]


def _cosmos():
    return _Database({
        "charts": _Container([
            {"id": "chart", "chart_name": "A_1", "deployment": "1.1", "deployments": ["1.0", "1.1"]},
            {"id": "chart@1.0", "chart_name": "A_1", "deployment": "1.0"},
            {"id": "chart", "chart_name": "B_2", "deployment": "1.0", "deployments": ["1.0"]}]),
        "pages": _Container([
            {"id": "page-1", "chart_name": "A_1"}, {"id": "page-1@1.0", "chart_name": "A_1"},
            {"id": "page-9", "chart_name": "B_2"}]),
        "runs": _Container([{"id": "job-1", "chart_name": "A_1"}]),
        "metrics": _Container([
            {"id": "cost-A_1@1.0", "period": "cost", "chart_name": "A_1"},
            {"id": "cost-A_1@1.1", "period": "cost", "chart_name": "A_1"},
            {"id": "summary-A_1", "period": "summary", "chart_name": "A_1"},
            {"id": "cost-B_2@1.0", "period": "cost", "chart_name": "B_2"}], pk="period"),
    })


def test_a_chart_clear_takes_its_cost_and_summary_docs():
    db = _cosmos()
    plan = clear.cosmos_plan(db, ["A_1"], everything=False)
    assert sorted(d["id"] for d in plan["metrics"]) == ["cost-A_1@1.0", "cost-A_1@1.1", "summary-A_1"]
    clear.cosmos_clear(db, plan)
    assert [k for k in db.containers["metrics"].items] == [("cost", "cost-B_2@1.0")]


def test_one_kept_deployment_goes_and_the_newest_run_stays():
    """2026-12-27 (user): --deployment 1.0 drops chart@1.0 / page-<id>@1.0 / cost @1.0 of charts whose newest
    run is another version; a chart whose newest run is 1.0 is left alone."""
    db = _cosmos()
    plan = clear.cosmos_plan(db, None, everything=False, deployment="1.0")
    assert [d["id"] for d in plan["charts"]] == ["chart@1.0"]
    assert [d["id"] for d in plan["pages"]] == ["page-1@1.0"]
    assert [d["id"] for d in plan["metrics"]] == ["cost-A_1@1.0"]
    clear.cosmos_clear(db, plan)
    assert clear.forget_deployment(db, ["A_1"], "1.0") == 1
    chart = db.containers["charts"].items[("A_1", "chart")]
    assert chart["deployments"] == ["1.1"]
    assert ("A_1", "page-1") in db.containers["pages"].items and ("B_2", "page-9") in db.containers["pages"].items


def test_the_copy_never_prunes_kept_deployments():
    from dbutil import copy_to_cosmos

    pages = _Container([{"id": "page-1", "chart_name": "A_1"}, {"id": "page-2", "chart_name": "A_1"},
                        {"id": "page-2@1.0", "chart_name": "A_1"}])
    assert copy_to_cosmos.prune(pages, "A_1", {"page-1"}) == 1
    assert sorted(i for _, i in pages.items) == ["page-1", "page-2@1.0"]
