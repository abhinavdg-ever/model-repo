"""Compare the structure of two Postgres databases (2026-12-08, user): tables, columns (type,
nullable, default), primary / unique / foreign / check constraints, indexes, views (their columns),
triggers, functions; optionally row counts. Prints only what differs. Nothing is changed.

Typical use: is the laptop / VM database at the same schema as a fresh schema/schema.sql, i.e. has
migrate.sql been run?

    cd core-pipeline && source .venv/bin/activate                        (Ubuntu VM)
    cd core-pipeline & .venv\\Scripts\\activate.bat                       (Windows cmd)

    # the two connection strings come from environment variables, so no password is on the command line
    export DB_A="postgresql://user:pass@host:5432/db1"     (Windows cmd: set DB_A=postgresql://...)
    export DB_B="postgresql://user:pass@host:5432/db2"
    python ../utilities/db_schema_diff.py                         # DB_A vs DB_B, schema public
    python ../utilities/db_schema_diff.py --a-env DATABASE_URL    # A from core-pipeline/.env's DATABASE_URL
    python ../utilities/db_schema_diff.py --schema public --counts # also compare row counts per table
    python ../utilities/db_schema_diff.py --definitions            # also compare view / function bodies

Exit code: 0 the same, 1 differences found, 2 could not connect.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

CORE = Path(__file__).resolve().parents[1] / "core-pipeline"
try:  # DATABASE_URL etc. from core-pipeline/.env, as the pipeline reads it
    from dotenv import load_dotenv

    load_dotenv(CORE / ".env", override=False)
except ImportError:
    pass

import psycopg  # noqa: E402


def snapshot(url: str, schema: str, counts: bool, definitions: bool) -> dict[str, Any]:
    """Everything compared, as plain dicts keyed by name."""
    out: dict[str, Any] = {}
    with psycopg.connect(url, connect_timeout=15) as conn:
        q = lambda sql, *a: conn.execute(sql, a).fetchall()  # noqa: E731

        out["server"] = q("SHOW server_version")[0][0]
        out["tables"] = {r[0] for r in q(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = %s AND table_type = 'BASE TABLE'",
            schema)}
        out["views"] = {r[0] for r in q(
            "SELECT table_name FROM information_schema.views WHERE table_schema = %s", schema)}

        cols: dict[str, dict[str, dict[str, Any]]] = {}
        for table, col, pos, dtype, udt, length, prec, scale, nullable, default in q(
                """SELECT table_name, column_name, ordinal_position, data_type, udt_name,
                          character_maximum_length, numeric_precision, numeric_scale, is_nullable, column_default
                     FROM information_schema.columns WHERE table_schema = %s""", schema):
            if dtype in ("character varying", "character"):
                kind = f"{dtype}({length})" if length else dtype
            elif dtype == "numeric" and prec is not None:
                kind = f"numeric({prec},{scale})"
            elif dtype in ("USER-DEFINED", "ARRAY"):
                kind = udt
            else:
                kind = dtype
            cols.setdefault(table, {})[col] = {"pos": pos, "type": kind, "null": nullable == "YES",
                                               "default": default}
        out["columns"] = cols

        out["constraints"] = {(t, n): d for t, n, d in q(
            """SELECT c.conrelid::regclass::text, c.conname, pg_get_constraintdef(c.oid)
                 FROM pg_constraint c JOIN pg_namespace ns ON ns.oid = c.connamespace
                WHERE ns.nspname = %s AND c.contype IN ('p','u','f','c')""", schema)}
        out["indexes"] = {(t, n): d for t, n, d in q(
            "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = %s", schema)}
        out["triggers"] = {(t, n): d for t, n, d in q(
            """SELECT c.relname, t.tgname, pg_get_triggerdef(t.oid)
                 FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace ns ON ns.oid = c.relnamespace
                WHERE ns.nspname = %s AND NOT t.tgisinternal""", schema)}
        out["functions"] = {f"{n}({a})": (d if definitions else "") for n, a, d in q(
            """SELECT p.proname, pg_get_function_identity_arguments(p.oid), pg_get_functiondef(p.oid)
                 FROM pg_proc p JOIN pg_namespace ns ON ns.oid = p.pronamespace
                WHERE ns.nspname = %s AND p.prokind = 'f'""", schema)}
        if definitions:
            out["view_sql"] = {n: " ".join((d or "").split()) for n, d in q(
                "SELECT viewname, definition FROM pg_views WHERE schemaname = %s", schema)}
        if counts:
            out["counts"] = {}
            for table in sorted(out["tables"]):
                ident = psycopg.sql.Identifier(schema, table)
                out["counts"][table] = conn.execute(psycopg.sql.SQL("SELECT count(*) FROM {}").format(ident)).fetchone()[0]
    return out


def compare(a: dict[str, Any], b: dict[str, Any], names: tuple[str, str]) -> list[str]:
    A, B = names
    lines: list[str] = []

    def section(title: str, rows: list[str]) -> None:
        if rows:
            lines.append(f"\n== {title} ({len(rows)}) ==")
            lines.extend(f"  {r}" for r in rows)

    def only(kind: str, sa: set, sb: set) -> list[str]:
        return [f"{kind} only in {A}: {x}" for x in sorted(sa - sb, key=str)] + \
               [f"{kind} only in {B}: {x}" for x in sorted(sb - sa, key=str)]

    section("Tables", only("table", a["tables"], b["tables"]))
    section("Views", only("view", a["views"], b["views"]))

    rows: list[str] = []
    for rel in sorted((a["tables"] | a["views"]) & (b["tables"] | b["views"])):
        ca, cb = a["columns"].get(rel, {}), b["columns"].get(rel, {})
        for col in sorted(set(ca) - set(cb)):
            rows.append(f"{rel}.{col}: only in {A} ({ca[col]['type']})")
        for col in sorted(set(cb) - set(ca)):
            rows.append(f"{rel}.{col}: only in {B} ({cb[col]['type']})")
        for col in sorted(set(ca) & set(cb)):
            x, y = ca[col], cb[col]
            for key, label in (("type", "type"), ("null", "nullable"), ("default", "default")):
                if x[key] != y[key]:
                    rows.append(f"{rel}.{col}: {label} {A}={x[key]!r}  {B}={y[key]!r}")
        order_a = [c for c, _ in sorted(ca.items(), key=lambda kv: kv[1]["pos"]) if c in cb]
        order_b = [c for c, _ in sorted(cb.items(), key=lambda kv: kv[1]["pos"]) if c in ca]
        if order_a != order_b and rel in a["views"]:
            rows.append(f"{rel}: the shared columns are in a different order (a view replace can fail)")
    section("Columns", rows)

    for key, title in (("constraints", "Constraints"), ("indexes", "Indexes"), ("triggers", "Triggers")):
        da, db_ = a[key], b[key]
        rows = [f"only in {A}: {t}.{n}" for t, n in sorted(set(da) - set(db_))]
        rows += [f"only in {B}: {t}.{n}" for t, n in sorted(set(db_) - set(da))]
        rows += [f"{t}.{n} differs:\n      {A}: {da[(t, n)]}\n      {B}: {db_[(t, n)]}"
                 for t, n in sorted(set(da) & set(db_)) if da[(t, n)] != db_[(t, n)]]
        section(title, rows)

    fa, fb = a["functions"], b["functions"]
    rows = only("function", set(fa), set(fb))
    rows += [f"function {n}: body differs" for n in sorted(set(fa) & set(fb)) if fa[n] != fb[n]]
    section("Functions", rows)

    if "view_sql" in a and "view_sql" in b:
        section("View definitions", [f"view {n}: definition differs" for n in sorted(set(a["view_sql"]) & set(b["view_sql"]))
                                     if a["view_sql"][n] != b["view_sql"][n]])
    if "counts" in a and "counts" in b:
        section("Row counts", [f"{t}: {A}={a['counts'][t]}  {B}={b['counts'][t]}"
                               for t in sorted(set(a["counts"]) & set(b["counts"])) if a["counts"][t] != b["counts"][t]])
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--a-env", default="DB_A", help="environment variable holding database A's URL (default DB_A)")
    ap.add_argument("--b-env", default="DB_B", help="environment variable holding database B's URL (default DB_B)")
    ap.add_argument("--a-name", default="A", help="label for database A in the report")
    ap.add_argument("--b-name", default="B", help="label for database B in the report")
    ap.add_argument("--schema", default="public", help="the Postgres schema to compare (default public)")
    ap.add_argument("--counts", action="store_true", help="also compare each table's row count")
    ap.add_argument("--definitions", action="store_true", help="also compare view and function bodies")
    args = ap.parse_args()

    urls = {}
    for side, env in (("A", args.a_env), ("B", args.b_env)):
        urls[side] = os.environ.get(env, "")
        if not urls[side]:
            print(f"environment variable {env} is empty (database {side})")
            return 2
    snaps = {}
    for side, label in (("A", args.a_name), ("B", args.b_name)):
        try:
            snaps[side] = snapshot(urls[side], args.schema, args.counts, args.definitions)
        except psycopg.Error as exc:
            print(f"could not read database {label}: {type(exc).__name__}: {str(exc).splitlines()[0][:200]}")
            return 2
        s = snaps[side]
        print(f"{label}: Postgres {s['server']}, schema {args.schema}: {len(s['tables'])} tables, {len(s['views'])} views, "
              f"{len(s['indexes'])} indexes, {len(s['constraints'])} constraints")

    lines = compare(snaps["A"], snaps["B"], (args.a_name, args.b_name))
    if not lines:
        print("\nNo differences.")
        return 0
    print("\n".join(lines))
    return 1


if __name__ == "__main__":
    sys.exit(main())
