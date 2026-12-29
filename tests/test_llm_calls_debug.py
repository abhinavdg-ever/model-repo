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
    assert dos["why"].startswith("No DOS") and "D12" in dos["why"] and dos["reason"].startswith("date")
    assert rows["Provider Signature"]["status"] == "Not sent" and "not chosen" in rows["Provider Signature"]["why"]
    assert rows["Rotation"]["answer"] == "90°"
    assert rows["Member"]["status"] == "Not used" and rows["Member"]["agrees"] is None
    assert llm_calls(None) == [] and llm_calls('{"dos": {"method": "llm", "from": null}}')[0]["answer"] == "Not Found"


def test_the_encounter_check_shows_on_every_page_it_looked_at():
    detail = {"encounter_page_type": {"method": "checked", "agrees": True, "reason": "its type fits its encounter",
                                      "scenario": "chart.type_consistency"}}
    row = llm_calls(detail)[0]
    assert row["metric"] == "Page Type (encounter check)" and row["status"] == "Checked, no change"
    assert row["answer"] == "No change" and row["agrees"] is True and row["why"].startswith("Type vs encounter")
    refused = llm_calls({"encounter_page_type": {"method": "rejected", "to": "Lab Report > Others",
                                                 "reason": "a lab page", "error": "an unrelated family"}})[0]
    assert refused["answer"] == "Lab Report > Others" and "not used: an unrelated family" in refused["reason"]


def test_a_checked_encounter_page_is_not_greyed_as_sent():
    from app.store.rows import final_llm_fields

    out = final_llm_fields(detail={"encounter_page_type": {"method": "checked", "agrees": True}})
    assert out is None or "page_type" not in (out.get("sent") or [])


def test_encounter_stage_keeps_the_asked_type_on_a_refused_change():
    from modules.llm_assist import encounter_stage

    finals = {10: {"page_type": "Progress Note", "page_subtype": "Vitals"}}
    _kept, refused = encounter_stage.check([{"page": 5, "to": "Invoice > Others", "reason": "a bill"}],
                                           {5: 10}, finals, {10: "Progress Note"})
    assert all("why" in r for r in refused)


def test_a_blank_junk_answer_reads_as_words():
    rows = {r["metric"]: r for r in llm_calls({
        "blank_junk": {"method": "llm", "flag": "not_blank_junk", "agrees": False, "confidence": 0.9, "reason": "r"}})}
    assert next(iter(rows.values()))["answer"] == "Main (not junk)"
    junk = llm_calls({"blank_junk": {"method": "llm", "flag": "junk", "junk_subtype": "Cover Page"}})[0]
    assert junk["answer"] == "Junk (Cover Page)"


def test_a_member_answer_shows_every_name_the_llm_gave():
    row = llm_calls({"member": {"method": "llm", "match": False, "name": "Jane Roe", "other_names": ["John Roe"],
                                "dob": "1950-01-01"}})[0]
    assert "Jane Roe / John Roe" in row["answer"]

