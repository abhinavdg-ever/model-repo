"""LLM design stage 5 (2026-12-19, user): member, signature and DOS reasons as scenarios, per-metric budgets, one
batched call per group (5 / 6 / 7), answers in the old blocks' shape. No database, no LLM call."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import batch, caps, final_stage  # noqa: E402


def final(**kw):
    row = {"blank_junk_flag": "not_blank_junk", "page_type": "Progress Note", "page_subtype": "Office Visit",
           "codability": "Codable", "member_name": "A B", "member_dob": "2000-01-01", "dos_from": "2024-03-01"}
    row.update(kw)
    return row


def test_old_reasons_map_to_scenarios():
    blocks = {"signature": ["last page of the note unsigned"], "dos": ["two strong dates", "low confidence"],
              "member": ["M2", "M1"]}
    got = final_stage.scenario_reasons(1, final(), blocks, encounter_first=False, closes_document=True)
    assert got["signature"] == ["sig.note_end_unsigned"]
    assert got["dos"] == ["dos.two_strong", "dos.low"]
    assert got["member"] == ["mem.two_people", "mem.low_name"]


def test_new_triggers_and_skip():
    first = final_stage.scenario_reasons(1, final(member_name=None), {}, encounter_first=True, closes_document=False)
    assert first == {"member": ["mem.missed_first"]}
    hw = final_stage.scenario_reasons(2, final(handwritten_area_pct=40, member_name=None, member_dob=None), {},
                                      encounter_first=False, closes_document=True)
    assert hw["signature"] == ["sig.handwritten"] and hw["member"] == ["mem.scan_name"]
    lists = final_stage.scenario_reasons(3, final(page_type="Immunization Record"), {}, encounter_first=False,
                                         closes_document=False)
    assert lists == {"dos": ["dos.list_page"]}
    # S7: a signature on a Non-Codable page is Skip -- no reason maps to it, never sent
    assert final_stage.scenario_reasons(4, final(codability="Non-Codable"), {"signature": ["signature on a non-codable page"]},
                                        encounter_first=False, closes_document=False) == {}


def test_budgets_always_first_then_least_sure():
    cands = [caps.Candidate(1, "sig.note_end_unsigned", 0.9), caps.Candidate(2, "sig.low_conf", 0.2),
             caps.Candidate(3, "sig.low_conf", 0.5), caps.Candidate(4, "sig.low_conf", 0.1)]
    sent, held = caps.choose("signature", cands, eligible=5)  # 40% of 5 -> 2
    assert [c.page_id for c in sent] == [1, 4] and {c.page_id for c, _ in held} == {2, 3}


def test_facts_never_carry_the_manifest_and_take_the_template_names():
    base = {"final_type": "Progress Note > Office Visit", "name_candidates": [{"key": "Patient", "value": "X Y"}],
            "dos_candidates": [{"key": "DOS", "value": "03/01/2024"}], "final_sig_conf": 0.4, "final_dos_conf": 0.7}
    got = final_stage.scenario_facts("dos.low", base, final(handwritten_area_pct=12), next_row=None, missing="none")
    assert got["key"] == "DOS" and got["final_conf"] == 0.7 and got["page_type"] == "Progress Note > Office Visit"
    assert "provided_name" not in got and got["hw_share"] == 12.0


def test_answers_come_back_in_the_old_blocks_shape(monkeypatch):
    def ask_items(group, items, **kw):
        assert group == 6 and items[0].asked == ["sig.low_conf"]
        return {1: {"sig.low_conf": {"json": {"signed": "yes", "provider_name": "Dr X", "credentials": "MD",
                                              "confidence": 0.9, "reason": "r"}, "version": "v6", "model": "m"}}}

    monkeypatch.setattr(batch, "ask_items", ask_items)
    item = batch.Item(page_id=1, asked=["sig.low_conf"], images={"this": Path("x.png")}, as_image=True)
    got = final_stage.ask_scenarios(1, "C", {"signature": [caps.Candidate(1, "sig.low_conf")]}, lambda m, c: item)
    assert got[1]["json"]["signature"]["signed"] == "yes"
    assert got[1]["prompt_version"] == {"signature": "v6"} and got[1]["scenarios"] == {"signature": "sig.low_conf"}


def test_the_chart_call_asks_type_consistency(monkeypatch):
    from modules.llm_assist import encounter_stage, stage

    seen = {}

    def call(messages, chart_id, answers=1, schema=None):
        seen["system"] = messages[0]["content"]
        return {"json": {"changes": [{"page": 3, "to": "Progress Note > Medication List", "reason": "x"}]},
                "model": "m", "tokens": {}}

    monkeypatch.setattr(stage, "call", call)
    got = encounter_stage.ask(1, "Encounter 1 (F2F, Progress Note > Office Visit):\n3 | Medication Record | none | none | Main | no")
    assert "QUESTION: Which pages have a type that breaks their encounter" in seen["system"]
    assert got["json"]["changes"][0]["page"] == 3 and got["prompt_version"]


def test_a_changed_type_sets_codability():
    from modules.llm_assist import encounter_stage

    assert encounter_stage.codability_of("Progress Note", "Medication List")["codability"] == "Codable"
