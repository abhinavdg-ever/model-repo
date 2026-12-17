"""2026-12-16 (user: "one more Client in the toggle"; "client ui will see the client ui")."""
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


def test_the_client_takes_dos_blank_junk_and_page_type_from_the_llm(monkeypatch):
    # 2026-12-17 (user): page type and codability from the LLM too.
    sql = final_source._source(Cur(), client=True)
    assert 'l."dos_from"' in sql and 'l."blank_junk_flag"' in sql and 'x."provider_name"' in sql
    assert 'l."provider_name"' not in sql
    assert 'l."page_type"' in sql and "THEN l.\"page_type\"" not in sql
    assert 'l."provider_name"' in final_source._source(Cur())


def test_client_is_a_mode_and_the_client_copy_default(monkeypatch):
    from app.core import config

    token = final_source.use("client")
    try:
        assert final_source.client() and final_source.llm()
    finally:
        final_source.reset(token)
    monkeypatch.setattr(config.get_settings(), "client_view", True, raising=False)
    assert final_source.mode() == "client"
