"""2026-12-08 (user): the LLM outputs (llm_flags, llm_assist, llm_usage) are CSV files, not JSON."""
from __future__ import annotations

from common import llm_flags
from common.csv_file import read_rows


def test_flags_csv_has_page_numbers_and_the_numbers(tmp_path, monkeypatch):
    from common import config

    monkeypatch.setattr(config, "staging_dir", lambda chart: tmp_path / chart / "staging")
    (tmp_path / "c1" / "staging").mkdir(parents=True)
    (tmp_path / "c1" / "staging" / "llm_flags.json").write_text("{}", encoding="utf-8")
    llm_flags.record("c1", "dos", {501: [llm_flags.flag("D5", 0.42, dates=3, gap_days=40.5)]}, {501: 7})
    rows = read_rows(tmp_path / "c1" / "staging" / "llm_flags.csv")
    assert rows == [{"module": "dos", "page_id": "501", "page": "7", "code": "D5", "confidence": "0.42",
                     "numbers": '{"dates": 3, "gap_days": 40.5}'}]
    assert llm_flags.read("c1") == {501: {"dos": [{"code": "D5", "confidence": 0.42, "dates": 3, "gap_days": 40.5}]}}
    assert not (tmp_path / "c1" / "staging" / "llm_flags.json").exists()


