"""Clear chart data from Postgres, Cosmos or both: some charts, or every chart.

    python -m dbutil clear --db both --chart-list charts.txt          # counts only
    python -m dbutil clear --db both --chart-list charts.txt --yes    # delete those charts
    python -m dbutil clear --db cosmos --all --yes                    # every chart in Cosmos
    python -m dbutil clear --db postgres --chart 52743839_44976074 --yes

What goes: the chart, its pages, every result, its jobs and run / page usage.
What stays: the manifest, ground truth and users, unless ``--everything`` is given (then the
manifest and ground truth of those charts go too; users always stay). In Cosmos the id counter
stays, so new ids never repeat old ones.

Without ``--yes`` it only counts. With ``--yes`` it asks for the database name to be typed back
(``--no-prompt`` skips that, for scripts). Cannot be undone.
"""
from __future__ import annotations

import argparse
import os
from typing import Any, Iterable, Optional

from dbutil import db
from dbutil.cosmos import cosmos_credential

# Postgres. Deleting a chart_list row removes everything hanging off it (ON DELETE CASCADE);
# usage rows only lose their chart_id, so they are deleted first.
PG_USAGE = ("page_usage", "run_usage")
PG_REFERENCE = ("manifest_member_list", "page_ground_truth", "chart_ground_truth", "qa_ground_truth",
                "encounter_review", "chart_review", "chart_review_entry")
PG_NAME_COLUMN = {"manifest_member_list": "record_id"}   # the rest use chart_name

# Cosmos: every container is partitioned on chart_name.
COSMOS_DATA = ("charts", "pages", "runs")
COSMOS_REFERENCE = ("manifest", "ground_truth")
COSMOS_KEEP = ("_meta", "_service")                       # the id counter and service documents


def read_names(chart: Optional[str], chart_list: Optional[str]) -> Optional[list[str]]:
    """The chart names asked for, or None for every chart."""
    names: list[str] = []
    if chart:
        names.append(chart.strip())
    if chart_list:
        with open(chart_list, encoding="utf-8-sig") as fh:
            for line in fh:
                line = line.split("#", 1)[0]
                names += [n.strip() for n in line.replace("\t", ",").split(",") if n.strip()]
    return list(dict.fromkeys(names)) or None


# --- Postgres -----------------------------------------------------------------------------------

def _pg_tables(conn: Any, names: Iterable[str]) -> list[str]:
    rows = conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' "
                        "AND table_name = ANY(%s)", (list(names),)).fetchall()
    return [r["table_name"] for r in rows]


def pg_counts(conn: Any, charts: Optional[list[str]], everything: bool) -> dict[str, int]:
    one = lambda sql, *p: conn.execute(sql, p).fetchone()["n"]  # noqa: E731
    if charts is None:
        counts = {"charts": one("SELECT count(*) AS n FROM chart_list"),
                  "pages": one("SELECT count(*) AS n FROM page_list")}
    else:
        counts = {"charts": one("SELECT count(*) AS n FROM chart_list WHERE chart_name = ANY(%s)", charts),
                  "pages": one("SELECT count(*) AS n FROM page_list p JOIN chart_list c ON c.id = p.chart_id "
                               "WHERE c.chart_name = ANY(%s)", charts)}
    if everything:
        for table in _pg_tables(conn, PG_REFERENCE):
            col = PG_NAME_COLUMN.get(table, "chart_name")
            where, params = ("", ()) if charts is None else (f" WHERE {col} = ANY(%s)", (charts,))
            counts[table] = one(f"SELECT count(*) AS n FROM {table}{where}", *params)
    return counts


def pg_clear(conn: Any, charts: Optional[list[str]], everything: bool) -> None:
    usage = _pg_tables(conn, PG_USAGE)
    reference = _pg_tables(conn, PG_REFERENCE) if everything else []
    if charts is None:
        conn.execute(f"TRUNCATE TABLE {', '.join(['chart_list', *usage, *reference])} CASCADE")
        return
    ids = [r["id"] for r in conn.execute("SELECT id FROM chart_list WHERE chart_name = ANY(%s)",
                                         (charts,)).fetchall()]
    for table in usage:
        conn.execute(f"DELETE FROM {table} WHERE chart_id = ANY(%s)", (ids,))
    if "run_usage" in usage:
        conn.execute("DELETE FROM run_usage WHERE chart_name = ANY(%s)", (charts,))
    conn.execute("DELETE FROM chart_list WHERE id = ANY(%s)", (ids,))
    for table in reference:
        conn.execute(f"DELETE FROM {table} WHERE {PG_NAME_COLUMN.get(table, 'chart_name')} = ANY(%s)", (charts,))


# --- Cosmos -------------------------------------------------------------------------------------

def cosmos_database() -> Any:
    from azure.cosmos import CosmosClient

    endpoint = (os.environ.get("COSMOS_ENDPOINT") or "").strip()
    if not endpoint:
        raise SystemExit("COSMOS_ENDPOINT is not set (db-utilities/.env)")
    return CosmosClient(endpoint, credential=cosmos_credential("db-utilities/.env")).get_database_client(
        cosmos_database_name())


def cosmos_database_name() -> str:
    return (os.environ.get("COSMOS_DATABASE") or "imaging").strip()


def _cosmos_items(container: Any, charts: Optional[list[str]]) -> list[dict[str, Any]]:
    """(id, chart_name) of the documents to delete: one partition per chart, or all but the kept ones."""
    if charts is None:
        query = "SELECT c.id, c.chart_name FROM c WHERE NOT ARRAY_CONTAINS(@keep, c.chart_name)"
        return list(container.query_items(query, parameters=[{"name": "@keep", "value": list(COSMOS_KEEP)}],
                                          enable_cross_partition_query=True))
    items: list[dict[str, Any]] = []
    for name in charts:
        items += list(container.query_items("SELECT c.id, c.chart_name FROM c", partition_key=name))
    return items


def cosmos_plan(database: Any, charts: Optional[list[str]], everything: bool) -> dict[str, list[dict[str, Any]]]:
    names = COSMOS_DATA + (COSMOS_REFERENCE if everything else ())
    return {n: _cosmos_items(database.get_container_client(n), charts) for n in names}


def cosmos_clear(database: Any, plan: dict[str, list[dict[str, Any]]]) -> dict[str, int]:
    from azure.core.exceptions import ResourceNotFoundError

    deleted: dict[str, int] = {}
    for name, items in plan.items():
        container, n = database.get_container_client(name), 0
        for item in items:
            try:
                container.delete_item(item["id"], partition_key=item["chart_name"])
                n += 1
            except ResourceNotFoundError:
                continue
        deleted[name] = n
    return deleted


# --- the job ------------------------------------------------------------------------------------

def _confirm(name: str, no_prompt: bool) -> bool:
    if no_prompt:
        return True
    return input(f"Cannot be undone. Type the database name ({name}) to delete: ").strip() == name


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m dbutil clear", description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", choices=("postgres", "cosmos", "both"), required=True)
    which = ap.add_mutually_exclusive_group(required=True)
    which.add_argument("--chart", help="one chart name")
    which.add_argument("--chart-list", help="a .txt file, one chart name per line")
    which.add_argument("--all", action="store_true", help="every chart")
    ap.add_argument("--everything", action="store_true", help="also the manifest and ground truth")
    ap.add_argument("--yes", action="store_true", help="delete (without it: count only)")
    ap.add_argument("--no-prompt", action="store_true", help="do not ask for the database name")
    args = ap.parse_args(argv)

    charts = None if args.all else read_names(args.chart, args.chart_list)
    if not args.all and not charts:
        print("No chart names given.")
        return 2
    scope = "every chart" if charts is None else f"{len(charts)} chart(s)"

    if args.db in ("postgres", "both"):
        os.environ["DB_BACKEND"] = "postgres"
        with db.connect() as conn:
            name = conn.execute("SELECT current_database() AS n").fetchone()["n"]
            counts = pg_counts(conn, charts, args.everything)
            print(f"Postgres {name}, {scope}: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
            if args.yes and _confirm(name, args.no_prompt):
                pg_clear(conn, charts, args.everything)
                print("Postgres: deleted.")
            elif args.yes:
                print("Postgres: not deleted.")

    if args.db in ("cosmos", "both"):
        database = cosmos_database()
        plan = cosmos_plan(database, charts, args.everything)
        print(f"Cosmos {cosmos_database_name()}, {scope}: "
              + ", ".join(f"{k} {len(v)} doc(s)" for k, v in plan.items()))
        if args.yes and _confirm(cosmos_database_name(), args.no_prompt):
            deleted = cosmos_clear(database, plan)
            print("Cosmos: deleted " + ", ".join(f"{k} {v}" for k, v in deleted.items()))
        elif args.yes:
            print("Cosmos: not deleted.")

    if not args.yes:
        print("Count only. Add --yes to delete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
