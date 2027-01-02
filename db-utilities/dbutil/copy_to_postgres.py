#!/usr/bin/env python3
"""Copy charts from Cosmos DB back into Postgres (the reverse of copy_to_cosmos.py), with count checks.

Each chart is read through core-pipeline's CosmosStore (rows come back with the Postgres column names) and written
in one transaction per chart:

* ``chart_list``: upserted by chart_name; ``page_list``: upserted by (chart, page name). Postgres keeps its own ids;
  Cosmos ids are mapped, so the two id spaces never have to agree (columns ending in ``_page_id`` are remapped too).
* every page result table (OCR, quality, blank / junk, stages, DOS, page type, encounter, sequencing, continuity,
  additional details, imaging_final, imaging_final_llm, provider signature, member extraction): the chart's rows
  are deleted and written again from Cosmos, so the chart matches Cosmos exactly.
* ``member_verification_summary``: upserted by chart.
* A foreign key to a table this does not copy (e.g. a manifest member or model id Postgres does not have) is set
  to NULL rather than failing the chart.

Each chart's newest run is copied (Cosmos ``chart`` / ``page-<id>``); kept older deployments (``@<version>``,
2026-12-27) stay in Cosmos only.

Not copied: pages Postgres has and Cosmos does not (kept, and reported), jobs and run usage, ground truth, users.
Postgres ground truth is never touched.

    cd db-utilities          # with core-pipeline's venv (it has the Cosmos store code):
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-postgres --chart-list charts.txt --dry-run   # Cosmos counts only
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-postgres --chart-list charts.txt             # only these charts
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-postgres --chart 52743839_44976074
    ../core-pipeline/.venv/bin/python -m dbutil copy-to-postgres --all                               # every chart in Cosmos

charts.txt: one chart name per line (blank lines and # comments ignored; commas / tabs also separate names).
Reads DATABASE_URL and COSMOS_* from db-utilities/.env (else core-pipeline/.env). Re-running is safe. Exits 1 when a chart's counts differ.
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from dbutil.copy_to_cosmos import PAGE_TABLES, read_chart_list  # same tables, same list format; puts core-pipeline on the path

COPIED = {"chart_list", "page_list", *PAGE_TABLES, "member_verification_summary"}


class Tables:
    """Column names, JSON columns and foreign keys of each Postgres table, read once."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn
        self._cols: dict[str, dict[str, str]] = {}
        self._fks: dict[str, dict[str, str]] = {}

    def columns(self, table: str) -> dict[str, str]:
        if table not in self._cols:
            got = self.conn.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = %s AND is_generated = 'NEVER'",
                (table,)).fetchall()
            self._cols[table] = {r["column_name"]: r["data_type"] for r in got}
        return self._cols[table]

    def foreign_keys(self, table: str) -> dict[str, str]:
        """column -> referenced table."""
        if table not in self._fks:
            got = self.conn.execute(
                "SELECT kcu.column_name, ccu.table_name AS ref FROM information_schema.table_constraints tc "
                "JOIN information_schema.key_column_usage kcu ON kcu.constraint_name = tc.constraint_name "
                " AND kcu.table_schema = tc.table_schema "
                "JOIN information_schema.constraint_column_usage ccu ON ccu.constraint_name = tc.constraint_name "
                " AND ccu.table_schema = tc.table_schema "
                "WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = current_schema() "
                "AND tc.table_name = %s", (table,)).fetchall()
            self._fks[table] = {r["column_name"]: r["ref"] for r in got}
        return self._fks[table]


def _value(value: Any, data_type: str) -> Any:
    if data_type in ("json", "jsonb") and value is not None:
        from psycopg.types.json import Jsonb

        return Jsonb(value)
    return value


def _prepare(tables: Tables, table: str, row: dict[str, Any], *, drop: set[str]) -> dict[str, Any]:
    cols = tables.columns(table)
    return {k: _value(v, cols[k]) for k, v in row.items() if k in cols and k not in drop}


def _null_missing_refs(tables: Tables, table: str, row: dict[str, Any]) -> None:
    """A reference to a table this script does not copy, to an id Postgres lacks, becomes NULL."""
    for col, ref in tables.foreign_keys(table).items():
        if ref in COPIED or row.get(col) is None:
            continue
        hit = tables.conn.execute(f"SELECT 1 FROM {ref} WHERE id = %s", (row[col],)).fetchone()
        if not hit:
            row[col] = None


def _upsert(conn: Any, table: str, row: dict[str, Any], conflict: str) -> int:
    cols = list(row)
    keys = {c.strip() for c in conflict.split(",")}
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c not in keys) or f"{cols[0]} = EXCLUDED.{cols[0]}"
    sql = (f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
           f"ON CONFLICT ({conflict}) DO UPDATE SET {updates} RETURNING id")
    return int(conn.execute(sql, [row[c] for c in cols]).fetchone()["id"])


def cosmos_chart(store: Any, name: str) -> tuple[dict, dict, dict] | None:
    """(chart row, {cosmos page id: page row}, {table: [rows]}) as CosmosStore reads them, or None."""
    store.load_chart(name)
    cid = store.charts_by_name.get(name)
    if cid is None:
        return None
    page_ids = set(store.pages_by_chart.get(cid, []))
    pages = {pid: dict(store.pages[pid]) for pid in page_ids if pid in store.pages}
    results: dict[str, list[dict]] = {}
    for table, (attr, _key) in PAGE_TABLES.items():
        results[table] = [dict(r) for key, r in getattr(store, attr).items()
                          if (key[0] if isinstance(key, tuple) else key) in page_ids]
    summary = store.member_summaries.get(cid)
    if summary:
        results["member_verification_summary"] = [dict(summary)]
    return dict(store.charts[cid]), pages, results


def copy_chart(conn: Any, tables: Tables, chart: dict, pages: dict, results: dict) -> dict[str, int]:
    chart_row = _prepare(tables, "chart_list", chart, drop={"id"})
    _null_missing_refs(tables, "chart_list", chart_row)
    pg_cid = _upsert(conn, "chart_list", chart_row, "chart_name")

    page_map: dict[int, int] = {}
    for cosmos_pid, page in sorted(pages.items()):
        row = _prepare(tables, "page_list", page, drop={"id"})
        row["chart_id"] = pg_cid
        _null_missing_refs(tables, "page_list", row)
        page_map[int(cosmos_pid)] = _upsert(conn, "page_list", row, "chart_id, page_name")

    for table in PAGE_TABLES:
        conn.execute(f"DELETE FROM {table} WHERE chart_id = %s", (pg_cid,))
        for r in results.get(table, []):
            row = _prepare(tables, table, r, drop={"id"})
            row["chart_id"] = pg_cid
            for col in list(row):
                if col == "page_id" or col.endswith("_page_id"):
                    row[col] = page_map.get(int(row[col])) if row[col] is not None else None
            if row.get("page_id") is None:
                continue
            _null_missing_refs(tables, table, row)
            cols = list(row)
            conn.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                         [row[c] for c in cols])

    for r in results.get("member_verification_summary", []):
        row = _prepare(tables, "member_verification_summary", r, drop={"id"})
        row["chart_id"] = pg_cid
        _null_missing_refs(tables, "member_verification_summary", row)
        _upsert(conn, "member_verification_summary", row, "chart_id")

    counts = {"pages": len(page_map)}
    for table in PAGE_TABLES:
        counts[table] = conn.execute(f"SELECT count(*) AS n FROM {table} WHERE chart_id = %s", (pg_cid,)).fetchone()["n"]
    extra = conn.execute("SELECT count(*) AS n FROM page_list WHERE chart_id = %s AND NOT (id = ANY(%s))",
                         (pg_cid, list(page_map.values()))).fetchone()["n"]
    counts["_pages_only_in_postgres"] = extra
    return counts


def cosmos_chart_names(store: Any) -> list[str]:
    query = "SELECT VALUE c.chart_name FROM c WHERE c.id = 'chart'"
    return sorted({n for n in store._c["charts"].query_items(query, enable_cross_partition_query=True) if n})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--chart", action="append", help="chart name (repeatable)")
    ap.add_argument("--chart-list", metavar="FILE", help="a .txt of chart names: copy only these")
    ap.add_argument("--all", action="store_true", help="every chart in Cosmos")
    ap.add_argument("--dry-run", action="store_true", help="read Cosmos and print its counts; write nothing")
    args = ap.parse_args(argv)
    os.environ["DB_BACKEND"] = "postgres"  # before any common.* import: connect() must open Postgres
    names = list(args.chart or [])
    if args.chart_list:
        names += read_chart_list(args.chart_list)
    names = list(dict.fromkeys(names))
    if not names and not args.all:
        ap.error("give --chart, --chart-list or --all")

    from common.db.cosmos_store import CosmosStore, _containers

    from dbutil.copy_to_cosmos import throttle_retries

    store = CosmosStore(_containers(**throttle_retries()))  # longer throttle retries (2027-01-02)
    if args.all:
        names = list(dict.fromkeys(names + cosmos_chart_names(store)))

    conn_cm = None
    if not args.dry_run:
        from common.db import connect

        conn_cm = connect()
    conn = conn_cm.__enter__() if conn_cm else None
    tables = Tables(conn) if conn else None
    bad = missing = 0
    # 2027-01-01 (user: "Any code migration should stream progress"): "[i/N] chart: ..." lines, flushed as printed.
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    print(f"copying {len(names)} chart(s) from Cosmos to Postgres{' (dry run)' if args.dry_run else ''}")
    try:
        for i, chart_name in enumerate(names, start=1):
            name = f"[{i}/{len(names)}] {chart_name}"
            got = cosmos_chart(store, chart_name)
            store.evict_chart(chart_name)
            if got is None:
                print(f"{name}: not in Cosmos")
                missing += 1
                continue
            chart, pages, results = got
            expected = {"pages": len(pages), **{t: len(results.get(t, [])) for t in PAGE_TABLES}}
            if args.dry_run:
                print(f"{name}: {expected['pages']} page(s), "
                      + ", ".join(f"{t} {n}" for t, n in expected.items() if t != "pages" and n))
                continue
            with conn.transaction():
                counts = copy_chart(conn, tables, chart, pages, results)
            only_pg = counts.pop("_pages_only_in_postgres")
            ok = counts == expected
            bad += not ok
            note = f"; {only_pg} page(s) only in Postgres kept" if only_pg else ""
            print(f"{name}: {'ok' if ok else 'COUNT MISMATCH'} ({counts['pages']} page(s){note})")
            if not ok:
                for t in expected:
                    if expected[t] != counts.get(t):
                        print(f"    {t}: Cosmos {expected[t]}, Postgres {counts.get(t)}")
    finally:
        if conn_cm:
            conn_cm.__exit__(*sys.exc_info())
    print(f"{len(names)} chart(s): {len(names) - bad - missing} copied, {bad} mismatch, {missing} not in Cosmos"
          + (" (dry run)" if args.dry_run else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
