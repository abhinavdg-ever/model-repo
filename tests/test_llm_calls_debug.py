"""2026-12-29 (user): the Debug tab lists each LLM call on a page -- metric, why asked, answer, agrees, reason."""
from __future__ import annotations

from app.store.rows import llm_calls


def test_each_metric_shows_answer_agrees_reason_and_why():
    detail = {
        "dos": {"method": "llm", "from": "2024-08-15", "to": "2024-08-15", "agrees": False, "confidence": 0.9,
                "reason": "date beside the note title", "flags": ["D12"], "scenario": "dos.no_date", "model": "m"},
        "signature": {"method": "not_sent", "why": "not chosen", "flags": ["S1"]},
        "rotation": {"method": "llm", "turn": 90, "agrees": True, "confidence": 0.8, "reason": "text sideways"},
        "member": {"method": "rejected", "reason": "no member answer"},
    }
    rows = {r["metric"]: r for r in llm_calls(detail)}
    dos = rows["Date of Service"]
    assert dos["answer"] == "2024-08-15" and dos["agrees"] is False and dos["status"] == "Used"
    assert "dos.no_date" in dos["why"] and "D12" in dos["why"] and dos["reason"].startswith("date")
    assert rows["Provider Signature"]["status"] == "Not sent" and "not chosen" in rows["Provider Signature"]["why"]
    assert rows["Rotation"]["answer"] == "90°"
    assert rows["Member"]["status"] == "Not used" and rows["Member"]["agrees"] is None
    assert llm_calls(None) == [] and llm_calls('{"dos": {"method": "llm", "from": null}}')[0]["answer"] == "Not Found"
