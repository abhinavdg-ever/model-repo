"""review-ui replaces v_accuracy_page when the accuracy report first runs (accuracy_cache._VIEW). A
replaced Postgres view must keep every column it had, in order, or the replace fails ("cannot drop
columns from view", 2026-11-29). So the runtime view and schema.sql's must list the same columns."""
from __future__ import annotations

import re
from pathlib import Path

from app.services import accuracy_cache

ROOT = Path(__file__).resolve().parents[1]


def _columns(sql: str) -> list[str]:
    body = re.sub(r"--[^\n]*", "", sql)
    body = body[body.index("v_accuracy_page AS") + len("v_accuracy_page AS"): body.index("\nFROM page_ground_truth g")]
    parts, depth, cur = [], 0, ""
    for ch in body:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    names = []
    for part in parts:
        part = part.strip()
        alias = re.search(r"\bAS\s+([a-z_]+)\s*$", part, re.IGNORECASE)
        names.append(alias.group(1) if alias else part.split(".")[-1].split()[-1])
    return names


def test_runtime_view_lists_the_schema_views_columns_in_order():
    schema = (ROOT / "schema" / "schema.sql").read_text(encoding="utf-8")
    start = schema.index("CREATE OR REPLACE VIEW v_accuracy_page AS")
    end = schema.index(";", schema.index("\nFROM page_ground_truth g", start))
    assert _columns(accuracy_cache._VIEW) == _columns(schema[start:end])
