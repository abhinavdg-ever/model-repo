"""Every column the code writes exists in the schema (2026-12-09, user).

imaging_final's upsert set ``llm_method = NULL`` from 2026-12-05: imaging_final has no such column, so
Postgres refused every Final write and the Final stage failed on every chart. The in-memory store the
tests use never runs SQL, so nothing saw it. This reads the SQL text of every module that writes and
checks each column an INSERT, an UPDATE ... SET or an ON CONFLICT ... DO UPDATE SET names against
schema/schema.sql plus the ADD COLUMN lines of migrations/ and pending/ (changes kept apart, written only when present). Columns built in f-strings are not read.
"""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_STATEMENT = r'(?:(?!""").)*?'


def _schema_columns() -> dict[str, set[str]]:
    schema = (REPO / "schema/schema.sql").read_text(encoding="utf-8")
    tables: dict[str, set[str]] = {}
    for m in re.finditer(r"^CREATE TABLE (?:IF NOT EXISTS )?(\w+) \((.*?)^\);", schema, re.S | re.M):
        tables[m.group(1)] = set(re.findall(r"^\s+([a-z_][a-z0-9_]*)\s+[A-Z]", m.group(2), re.M))
    texts = [schema] + [p.read_text(encoding="utf-8") for folder in ("migrations", "pending")
                        for p in sorted((REPO / "schema" / folder).glob("*.sql")) if not p.name.startswith("._")]
    for text in texts:
        for table, body in re.findall(r"ALTER TABLE (\w+)(.*?);", text, re.S):
            tables.setdefault(table, set()).update(re.findall(r"ADD COLUMN IF NOT EXISTS (\w+)", body))
    return tables


def _sources() -> list[Path]:
    roots = [REPO / "core-pipeline/common", REPO / "core-pipeline/modules", REPO / "core-pipeline/apps",
             REPO / "review-ui/backend/app", REPO / "utilities", REPO / "db-utilities"]
    return [p for root in roots if root.exists() for p in root.rglob("*.py")
            if not p.name.startswith("._") and re.search(r"UPDATE |INSERT INTO", p.read_text(encoding="utf-8", errors="ignore"))]


def _assigned(text: str) -> list[str]:
    return re.findall(r"(?:^|,)\s*([a-z_][a-z0-9_]*)\s*=", text)


def unknown_columns(source: str, tables: dict[str, set[str]]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for table, sets in re.findall(rf'UPDATE (\w+)\s+SET ({_STATEMENT})(?:\bWHERE\b|\bFROM\b|""")', source, re.S):
        out += [(table, c) for c in _assigned(sets)]
    for table, cols in re.findall(r"INSERT INTO (\w+)\s*\(([^){}]*)\)", source):
        out += [(table, c.strip()) for c in cols.split(",") if re.fullmatch(r"[a-z_][a-z0-9_]*", c.strip())]
    for table, sets in re.findall(rf'INSERT INTO (\w+){_STATEMENT}DO UPDATE SET({_STATEMENT})(?:"""|RETURNING|WHERE)',
                                  source, re.S):
        out += [(table, c) for c in _assigned(sets)]
    return [(t, c) for t, c in out if t in tables and c not in tables[t] | {"updated_at"}]


def test_every_written_column_is_in_the_schema():
    tables = _schema_columns()
    assert "imaging_final" in tables and "signature_present" in tables["imaging_final"]
    found = {(p.relative_to(REPO).as_posix(), t, c) for p in _sources()
             for t, c in unknown_columns(p.read_text(encoding="utf-8"), tables)}
    assert not found, sorted(found)


def test_the_check_catches_the_imaging_final_llm_method_bug():
    bad = '''
        INSERT INTO imaging_final (chart_id, page_id, page_type) VALUES (%s, %s, %s)
        ON CONFLICT (page_id) DO UPDATE SET
            page_type = EXCLUDED.page_type,
            llm_method = NULL,
            updated_at = now()
        """'''
    assert unknown_columns(bad, _schema_columns()) == [("imaging_final", "llm_method")]
