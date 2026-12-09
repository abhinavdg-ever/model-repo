"""SQL the pipeline writes names only columns the schema has (2026-12-09, user: imaging_final had
``llm_method = NULL`` in its upsert since 2026-12-05 -- Postgres refused every Final write, the in-memory
store never runs SQL, so no test saw it and Accuracy showed no Final provider signature)."""
import inspect
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "core-pipeline"))

from common import db  # noqa: E402


def _table_columns(table: str) -> set[str]:
    schema = (REPO / "schema/schema.sql").read_text(encoding="utf-8")
    block = re.search(rf"^CREATE TABLE {table} \((.*?)^\);", schema, re.S | re.M).group(1)
    columns = {m.group(1) for m in re.finditer(r"^\s{4}([a-z_][a-z0-9_]*)\s", block, re.M)}
    for migration in sorted((REPO / "schema/migrations").glob("*.sql")):
        text = migration.read_text(encoding="utf-8")
        columns |= set(re.findall(rf"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS ([a-z_0-9]+)", text))
    return columns


def test_imaging_final_upsert_sets_only_its_columns():
    source = inspect.getsource(db.upsert_imaging_final)
    named = set(re.findall(r"^\s+([a-z_]+) = ", source, re.M)) - {"columns", "values"}
    assert named <= _table_columns("imaging_final"), named - _table_columns("imaging_final")
    assert set(db.IMAGING_FINAL_COLUMNS) <= _table_columns("imaging_final")
