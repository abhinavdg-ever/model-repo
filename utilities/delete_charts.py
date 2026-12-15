#!/usr/bin/env python3
"""Delete the charts named in a list from one database: ours, the client's, or any other
(2026-12-15, user: "delete data of charts in db chosen like the copy ... I give list - it deletes all from db").

    python utilities/delete_charts.py --charts-file charts.txt                    # dry run: counts only
    python utilities/delete_charts.py --charts-file charts.txt --yes              # delete the chart data
    python utilities/delete_charts.py --charts-file charts.txt --all --yes        # and everything else of them
    python utilities/delete_charts.py --charts-file charts.txt --db target --yes  # the client's database
    python utilities/delete_charts.py --charts-file ids.txt --by-id --yes         # the list holds chart_ids

Which database (``--db``): ``default`` reads DATABASE_URL, ``source`` SOURCE_DATABASE_URL and
``target`` TARGET_DATABASE_URL -- the same variables utilities/clone_client_db.py uses; one not set in the
environment is read from core-pipeline/.env.

The list: a text file, one chart name per line (commas and spaces also separate, ``#`` starts
a comment), or chart_list ids with ``--by-id``. Names not in the database are printed.

What goes, always: the chart_list row and everything hanging off it (pages, OCR, blank / junk,
member, DOS, page type, continuity, final values, jobs: ON DELETE CASCADE), as review-ui's
admin Delete does; each chart is recorded in chart_deletion.
With ``--with-ground-truth``: the charts' page ground truth (and its history), chart ground
truth, chart reviews, encounter reviews and QA ground truth, which are keyed by chart name.
With ``--with-manifest``: their manifest_member_list rows (record_id = chart name); a re-run
then needs the manifest loaded again.
With ``--with-usage``: their run_usage and page_usage monitoring rows.
``--all``: all three.

Nothing is deleted without ``--yes``: without it the counts are printed and nothing is written.
All of it is one transaction: an error leaves the database as it was. Postgres only.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from clone_client_db import _connect, _tables, read_chart_ids, read_chart_list  # noqa: E402

DB_ENV = {"default": "DATABASE_URL", "source": "SOURCE_DATABASE_URL", "target": "TARGET_DATABASE_URL"}

# Keyed by chart name, not chart_id, so the chart_list delete does not reach them.
GROUND_TRUTH_TABLES = ("page_ground_truth", "chart_ground_truth", "chart_review_entry", "chart_review",
                       "encounter_review", "qa_ground_truth")


def _from_env_file(name: str) -> str:
    """The variable from core-pipeline/.env when the environment has none (as gt_replace_value.py)."""
    env = Path(__file__).resolve().parents[1] / "core-pipeline" / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(f"{name}="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def plan(args) -> list[tuple[str, str, str]]:
    """(label, table, WHERE on the chart ids %(ids)s / names %(names)s), in delete order."""
    steps: list[tuple[str, str, str]] = []
    if args.with_usage:
        steps.append(("usage", "page_usage", "chart_id = ANY(%(ids)s)"))
        steps.append(("usage", "run_usage", "chart_name = ANY(%(names)s)"))
    if args.with_ground_truth:
        # page_ground_truth_entry goes with page_ground_truth (ON DELETE CASCADE).
        steps.extend(("ground truth", table, "chart_name = ANY(%(names)s)") for table in GROUND_TRUTH_TABLES)
    steps.append(("chart data", "chart_list", "id = ANY(%(ids)s)"))
    if args.with_manifest:
        steps.append(("manifest", "manifest_member_list", "record_id = ANY(%(names)s)"))
    return steps


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--charts-file", required=True, help="a text file of chart names (or ids with --by-id)")
    parser.add_argument("--by-id", action="store_true", help="the list holds chart_list ids instead of names")
    parser.add_argument("--db", choices=sorted(DB_ENV), default="default",
                        help="default: DATABASE_URL, source: SOURCE_DATABASE_URL, target: TARGET_DATABASE_URL")
    parser.add_argument("--with-ground-truth", action="store_true",
                        help="also delete their ground truth, reviews and QA ground truth")
    parser.add_argument("--with-manifest", action="store_true", help="also delete their manifest_member_list rows")
    parser.add_argument("--with-usage", action="store_true", help="also delete their run_usage / page_usage rows")
    parser.add_argument("--all", action="store_true", help="--with-ground-truth --with-manifest --with-usage")
    parser.add_argument("--yes", action="store_true", help="really delete (without it: a dry run)")
    args = parser.parse_args(argv)
    if args.all:
        args.with_ground_truth = args.with_manifest = args.with_usage = True

    url = os.environ.get(DB_ENV[args.db]) or _from_env_file(DB_ENV[args.db])
    if not url:
        print(f"set {DB_ENV[args.db]}", file=sys.stderr)
        return 2
    wanted = read_chart_ids(args.charts_file) if args.by_id else read_chart_list(args.charts_file)
    if not wanted:
        print(f"{args.charts_file} names no charts", file=sys.stderr)
        return 2

    with _connect(url) as conn:
        column = "id" if args.by_id else "chart_name"
        charts = conn.execute(
            f"SELECT id, chart_name, page_count, run_id, batch_id FROM chart_list WHERE {column} = ANY(%s) ORDER BY id",
            (wanted,),
        ).fetchall()
        found = {row[column] for row in charts}
        missing = [str(entry) for entry in wanted if entry not in found]
        if missing:
            print(f"not in the database ({len(missing)}): {', '.join(missing)}")
        ids = [row["id"] for row in charts]
        # By name, the name-keyed rows of a listed chart go even when its chart_list row is already gone.
        names = [row["chart_name"] for row in charts] + ([] if args.by_id else [str(m) for m in missing])
        params = {"ids": ids, "names": names}
        present = _tables(conn)
        print(f"{DB_ENV[args.db]}: {len(charts)} of {len(wanted)} listed charts found, "
              f"{sum(row['page_count'] or 0 for row in charts)} pages")

        counts: list[tuple[str, str, int]] = []
        for label, table, where in plan(args):
            if table not in present:
                continue
            verb = "DELETE FROM" if args.yes else "SELECT count(*) AS n FROM"
            result = conn.execute(f"{verb} {table} WHERE {where}", params)
            counts.append((label, table, result.rowcount if args.yes else result.fetchone()["n"]))
        if args.yes and charts and "chart_deletion" in present:
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO chart_deletion (chart_name, page_count, run_id, batch_id) VALUES (%s, %s, %s, %s)",
                    [(row["chart_name"], row["page_count"], row["run_id"], row["batch_id"]) for row in charts],
                )
        if not args.yes:
            conn.rollback()

    for label, table, count in counts:
        print(f"  {label:13} {table:28} {count}")
    if args.yes:
        print("deleted (chart_list rows take their pages and results with them)")
    else:
        print("dry run, nothing deleted: add --yes to delete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
