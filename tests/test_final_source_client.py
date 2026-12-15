"""2026-12-16 (user: "In client UI - Can we show only DOS and Blank/Junk for llm and rest from Final")."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))

from app.services import final_source  # noqa: E402


class Cur:
    def __init__(self):
        self.step = 0

    def execute(self, sql, *a):
        self.step += 1

    def fetchone(self):
        return [True]

    def fetchall(self):
        return [("page_type", "varchar(100)", True), ("blank_junk_flag", "varchar(20)", True),
                ("dos_from", "date", True), ("provider_name", "text", True), ("confidences", "jsonb", True)]


def test_the_client_takes_only_dos_and_blank_junk_from_the_llm(monkeypatch):
    from app.core import config

    monkeypatch.setattr(config.get_settings(), "client_view", True, raising=False)
    sql = final_source._source(Cur())
    assert 'l."dos_from"' in sql and 'l."blank_junk_flag"' in sql and 'x."provider_name"' in sql
    assert 'l."provider_name"' not in sql
    assert "IS DISTINCT FROM x.blank_junk_flag THEN l.\"page_type\"" in sql
    monkeypatch.setattr(config.get_settings(), "client_view", False, raising=False)
    assert 'l."provider_name"' in final_source._source(Cur())
