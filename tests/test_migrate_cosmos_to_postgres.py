"""utilities/migrate_cosmos_to_postgres.py (2026-12-27, user: Cosmos back to Postgres, only the charts in a .txt):
rows matched by natural keys, Cosmos page ids mapped to Postgres ones, result rows replaced, unknown references nulled."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "utilities"))

import migrate_cosmos_to_postgres as m  # noqa: E402

COLS = {
    "chart_list": {"id": "bigint", "chart_name": "text", "status": "text"},
    "page_list": {"id": "bigint", "chart_id": "bigint", "page_name": "text"},
    "imaging_final": {"id": "bigint", "chart_id": "bigint", "page_id": "bigint", "page_type": "text",
                      "duplicate_of_page_id": "bigint", "confidences": "jsonb", "model_id": "bigint"},
}


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class Conn:
    def __init__(self):
        self.sql: list[tuple[str, list]] = []
        self.next_id = {"chart_list": 500, "page_list": 900}

    def execute(self, sql, params=()):
        self.sql.append((sql, list(params)))
        if "information_schema.columns" in sql:
            return Result([{"column_name": c, "data_type": t} for c, t in COLS.get(params[0], {}).items()])
        if "FOREIGN KEY" in sql:
            return Result([{"column_name": "model_id", "ref": "model_registry"}] if params[0] == "imaging_final" else [])
        if sql.startswith("SELECT 1 FROM model_registry"):
            return Result([])  # the model id Cosmos names is not in Postgres
        if sql.startswith("INSERT INTO") and "RETURNING id" in sql:
            table = sql.split()[2]
            self.next_id[table] += 1
            return Result([{"id": self.next_id[table]}])
        if "count(*)" in sql:
            return Result([{"n": 0}])
        return Result([])


def test_a_chart_is_copied_by_natural_keys_with_ids_mapped():
    from common.db.memory_store import MemoryStore

    class Store(MemoryStore):
        def load_chart(self, name):
            pass

    store = Store()
    store.charts[7] = {"id": 7, "chart_name": "C_1", "status": "completed"}
    store.charts_by_name["C_1"] = 7
    store.pages = {70: {"id": 70, "chart_id": 7, "page_name": "p1"}, 71: {"id": 71, "chart_id": 7, "page_name": "p2"}}
    store.pages_by_chart[7] = [70, 71]
    store.imaging_final[71] = {"id": 3, "chart_id": 7, "page_id": 71, "page_type": "Progress Note",
                               "duplicate_of_page_id": 70, "confidences": {"page_type": 0.9}, "model_id": 42}

    chart, pages, results = m.cosmos_chart(store, "C_1")
    conn = Conn()
    m.copy_chart(conn, m.Tables(conn), chart, pages, results)

    inserts = [(s, p) for s, p in conn.sql if s.startswith("INSERT INTO imaging_final ")]
    assert len(inserts) == 1
    sql, params = inserts[0]
    row = dict(zip(sql.split("(", 1)[1].split(")", 1)[0].split(", "), params))
    assert row["chart_id"] == 501 and row["page_id"] == 902 and row["duplicate_of_page_id"] == 901
    assert row["model_id"] is None and "id" not in row
    assert type(row["confidences"]).__name__ == "Jsonb"
    deletes = [s for s, _ in conn.sql if s.startswith("DELETE FROM imaging_final ")]
    assert deletes and conn.sql.index((deletes[0], [501])) < conn.sql.index(inserts[0])
    page_upserts = [s for s, _ in conn.sql if s.startswith("INSERT INTO page_list")]
    assert len(page_upserts) == 2 and all("ON CONFLICT (chart_id, page_name)" in s for s in page_upserts)


def test_old_final_names_are_renamed_and_the_new_value_wins():
    import cosmos_final_names as names

    from common.db.cosmos_store import FINAL_TO_COSMOS

    row = {"quality_tag": "High", "codability": "Codable", "codeable": "Non Codable", "page_type": "Lab"}
    assert names.renamed(row, FINAL_TO_COSMOS) == {"quality": "High", "codeable": "Non Codable", "page_type": "Lab"}
