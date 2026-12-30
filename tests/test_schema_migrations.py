"""schema/migrate.sql runs every file in schema/migrations/, in date order (2026-11-07)."""
from __future__ import annotations

import re
from pathlib import Path

SCHEMA = Path(__file__).resolve().parents[1] / "schema"


def test_migrate_lists_every_migration_in_date_order():
    listed = re.findall(r"^\\ir migrations/(\S+\.sql)$", (SCHEMA / "migrate.sql").read_text(encoding="utf-8"), re.M)
    on_disk = sorted(p.name for p in (SCHEMA / "migrations").glob("*.sql") if not p.name.startswith("._"))
    assert listed == on_disk


# Retired before anything read them: a stored accuracy table (accuracy is a view) and an
# encounter table that lived a few hours on 2026-10-25.
RETIRED_TABLES = {"accuracy_snapshot", "encounter_results"}


# 2026-12-31 (user: "consolidate by date and add"): the 2026-12-27 cleanup (once schema/pending/) is the one migration
# that drops -- the Part 2 tables, the unused columns, page_usage, confidence_calibration and old pipeline_stage rows.
DESTRUCTIVE_CLEANUPS = {"2026-12-27.sql"}


def test_migrations_never_drop_a_column_or_a_table_in_use():
    for path in (SCHEMA / "migrations").glob("[0-9]*.sql"):
        if path.name in DESTRUCTIVE_CLEANUPS:
            continue
        text = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
        assert not re.search(r"DROP\s+COLUMN\b", text, re.I), path.name
        dropped = set(re.findall(r"DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(\w+)", text, re.I))
        assert dropped <= RETIRED_TABLES, (path.name, dropped)
        assert not re.search(r"\bDELETE\s+FROM\b|\bTRUNCATE\b", text, re.I), path.name


PART_2_REMOVED = ("chunk_results", "rejection_results", "invoice_matching_results", "ground_truth_csv",
                  "model_registry", "field_accuracy_log", "model_accuracy_snapshots", "manual_review", "audit_log")


def test_no_part_2_table_is_created():
    """2026-12-27 (user): the Part 2 proposal tables are gone; schema.sql and the migrations never create them."""
    for path in [SCHEMA / "schema.sql", *sorted(p for p in (SCHEMA / "migrations").glob("*.sql") if not p.name.startswith("._"))]:
        made = set(re.findall(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)", path.read_text(encoding="utf-8"), re.I))
        assert not made & set(PART_2_REMOVED), (path.name, made & set(PART_2_REMOVED))
