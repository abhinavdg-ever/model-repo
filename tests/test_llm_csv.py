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


def test_llm_assist_rows_one_per_page_and_question():
    from modules.llm_assist.stage import log_rows

    log = [
        {"page": "p5.png", "page_number": 5, "sent": True, "modules": ["dos", "member"], "image": False, "engine": "docling",
         "flags": {"dos": [{"code": "D2", "confidence": 0.3}], "member": [{"code": "M1", "confidence": 0.2}]},
         "dos": {"cases": ["D2"], "based_on": {"from": "2026-02-11", "to": "2026-02-11"},
                 "answer": {"dos_from": "2026-02-12", "dos_to": "2026-02-12", "confidence": 0.9, "reason": "visit date line"},
                 "agrees": False, "value": {"llm_dos_from": "2026-02-12", "llm_dos_to": "2026-02-12", "llm_method": "llm"}},
         "member": {"cases": ["M1"], "based_on": {"name": "WALKER, BRAD"}, "error": "HTTP 401"},
         "call": {"error": None, "tokens": {"in": 1200, "out": 80}, "model": "gpt-5-mini"}},
        {"page": "p9.png", "page_number": 9, "sent": False, "flags": {"provider": [{"code": "P1", "confidence": 0.1}]},
         "provider": {"review": "over the LLM budget (1 page(s))"}},
    ]
    summary = {"flagged": 2, "sent": 1, "budget": 1, "over_budget": 1, "switched_off": 0, "answered": 1, "changed": 1}
    rows = log_rows(log, {"reason": None, "deployment": "gpt-5-mini"}, summary)
    assert [(r["page"], r["question"]) for r in rows] == [(5, "dos"), (5, "member"), (9, "provider"), ("SUMMARY", "all")]
    dos, member, provider, total = rows
    assert dos["cases"] == "D2" and dos["sent"] == "yes" and dos["extracted"] == "from=2026-02-11; to=2026-02-11"
    assert dos["llm_answer"] == "dos_from=2026-02-12; dos_to=2026-02-12; confidence=0.9"
    assert dos["llm_reason"] == "visit date line" and dos["kept"] == "llm_dos_from=2026-02-12; llm_dos_to=2026-02-12"
    assert dos["method"] == "llm" and dos["agrees"] == "no" and dos["input_tokens"] == 1200
    assert member["error"] == "HTTP 401" and member["input_tokens"] == ""  # tokens on the page's first row only
    assert provider["sent"] == "no" and provider["not_sent_why"] == "over the LLM budget (1 page(s))"
    assert total["sent"] == "1 of limit 1" and total["not_sent_why"] == "1 over the limit" and total["kept"] == "1 value(s) changed"
