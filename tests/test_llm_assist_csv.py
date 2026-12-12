"""staging/llm_assist.csv is rebuilt from every stage's LLM checks (2026-12-12, user)."""
from common import llm_checks
from common.csv_file import read_rows


def test_each_stage_record_rebuilds_llm_assist_csv(tmp_path, monkeypatch):
    import common.config as config

    monkeypatch.setattr(config, "staging_dir", lambda chart: tmp_path)
    page = {"page_number": 3, "page_name": "p3.png"}
    answer = {"json": {"dos_from": "2024-01-02", "reason": "keyed"}, "model": "m", "tokens": {"in": 10, "out": 2}}
    llm_checks.record("c", "llm_final", [llm_checks.row("llm_final", page, "dos", case="D1", sent=True,
                                                        extracted={"dos": "2024-01-03"}, answer=answer,
                                                        kept={"dos": "2024-01-02"}, method="llm", agrees=False)])
    llm_checks.record("c", "rotation", [llm_checks.row("rotation", page, "rotation", case="R1", sent=False,
                                                       not_sent_why="off")])
    rows = read_rows(tmp_path / "llm_assist.csv")
    assert [r["question"] for r in rows] == ["dos", "rotation", "all"]
    assert rows[0]["stage"] == "llm_final" and rows[0]["agrees"] == "no" and rows[0]["input_tokens"] == "10"
    summary = rows[-1]
    assert summary["page"] == "SUMMARY" and summary["sent"] == "1 sent" and summary["kept"] == "1 value(s) changed"
