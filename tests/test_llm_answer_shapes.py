"""The one LLM call's answer is read whatever shape the model gives it (2026-12-08, user:
blank / junk pages came back "the answer had no 'blank_junk' part")."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import stage  # noqa: E402

FLAT = {"verdict": "junk", "junk_subtype": "Fax Cover", "confidence": 0.9, "reason": "fax sheet"}


def test_wrapped_answer():
    got = stage.split_answer({"json": {"blank_junk": FLAT, "dos": None}}, ["blank_junk"])
    assert got["blank_junk"]["json"]["verdict"] == "junk"


def test_flat_answer_to_one_question():
    got = stage.split_answer({"json": FLAT}, ["blank_junk"])
    assert got["blank_junk"]["json"] == FLAT
    assert stage.blank_junk_answer(got["blank_junk"]["json"], "not_blank_junk", 0.6)["flag"] == "junk"


def test_key_written_differently():
    for key in ("Blank/Junk", "blankJunk", "BLANK_JUNK", "blank-junk"):
        got = stage.split_answer({"json": {key: FLAT}}, ["blank_junk"])
        assert got["blank_junk"]["json"]["verdict"] == "junk", key


def test_bare_value_under_the_module():
    got = stage.split_answer({"json": {"blank_junk": "blank", "confidence": 0.8, "reason": "empty"}}, ["blank_junk"])
    assert got["blank_junk"]["json"]["verdict"] == "blank"
    assert got["blank_junk"]["json"]["confidence"] == 0.8


def test_two_questions_flat_is_not_guessed():
    got = stage.split_answer({"json": {"blank_junk": FLAT, "verdict": "junk"}}, ["blank_junk", "dos"])
    assert got["blank_junk"]["json"]["verdict"] == "junk"
    assert "no 'dos' part" in got["dos"]["error"]


def test_error_names_keys_not_values():
    got = stage.split_answer({"json": {"answer": "John Smith"}}, ["member"])
    assert "keys: answer" in got["member"]["error"] and "John" not in got["member"]["error"]


def test_unreadable_answer_is_still_shown():
    got = stage.split_answer({"json": {"date": "2025-03-03"}}, ["dos"])["dos"]
    assert "error" in got and stage.shown(got, "dos_from") == {"date": "2025-03-03"}
    ok = stage.split_answer({"json": {"dos": {"dos_from": "2025-03-03", "reason": "r"}}}, ["dos"])["dos"]
    assert stage.shown(ok, "dos_from", "dos_to") == {"dos_from": "2025-03-03", "dos_to": None}


def test_prompt_keeps_cards_junk():
    import json
    canon = Path(__file__).resolve().parents[1] / "core-pipeline/resources/canon/llm_prompts.json"
    block = json.loads(canon.read_text(encoding="utf-8"))["blocks"]["blank_junk"]
    assert 'always junk, subtype "Cards"' in block


def test_run_keeps_a_card_junk():
    import inspect
    assert "a card stays Junk / Cards" in inspect.getsource(stage.run)


def test_dos_answer_shapes():
    flat = {"dos_from": "2025-03-03", "dos_to": "2025-03-03", "candidate": 1, "confidence": 0.9, "reason": "r"}
    for whole in (flat, {"dos": flat}, {"DOS": flat}, {"answer": {"dos": flat}}, {"result": flat},
                  {"readability": None, "blank_junk": None, "dos": flat, "member": None, "provider": None}):
        got = stage.split_answer({"json": whole}, ["dos"])["dos"]
        assert got.get("json", {}).get("dos_from") == "2025-03-03", whole


def test_one_retry_when_the_format_is_wrong(monkeypatch):
    calls = []

    def fake(messages, chart_id=None, answers=1):
        calls.append(messages)
        if len(calls) == 1:
            return {"json": {"something": 1}, "tokens": {"in": 10, "out": 5}, "model": "m"}
        return {"json": {"dos": {"dos_from": "2025-03-03"}}, "tokens": {"in": 12, "out": 6}, "model": "m"}

    monkeypatch.setattr(stage, "call", fake)
    got = stage.call_checked([{"role": "user", "content": "x"}], 1, ["dos"])
    assert len(calls) == 2 and "missing: dos" in calls[1][-1]["content"]
    assert got["json"]["dos"]["dos_from"] == "2025-03-03" and got["format_retry"]
    assert got["tokens"] == {"in": 22, "out": 11}


def test_no_retry_when_the_format_is_right_or_the_call_failed(monkeypatch):
    calls = []
    monkeypatch.setattr(stage, "call", lambda *a, **k: calls.append(1) or {"json": {"dos": {"dos_from": "x"}}})
    stage.call_checked([], 1, ["dos"])
    monkeypatch.setattr(stage, "call", lambda *a, **k: calls.append(1) or {"error": "HTTP 500", "failed": True})
    stage.call_checked([], 1, ["dos"])
    assert len(calls) == 2


def test_agrees_yes_no_rejected_failed():
    flags = {"dos": [{"code": "D1"}], "member": [{"code": "M1"}], "provider": [{"code": "P1"}], "blank_junk": [{"code": "B2"}]}
    log = [{"page_number": 1, "page": "1.jpg", "sent": True, "flags": flags,
            "dos": {"value": {"llm_method": "rejected"}, "error": "x"},
            "member": {"agrees": True, "value": {"llm_method": "llm"}},
            "provider": {"agrees": False, "value": {"llm_method": "llm"}},
            "blank_junk": {"error": "the answer had no 'blank_junk' part"}},
           {"page_number": 2, "page": "2.jpg", "sent": True, "flags": {"dos": [{"code": "D1"}]},
            "call": {"failed": True}, "dos": {"review": "the LLM call failed: Extracted kept"}},
           {"page_number": 3, "page": "3.jpg", "sent": False, "flags": {"dos": [{"code": "D1"}]}, "dos": {}}]
    got = {(r["page"], r["question"]): r["agrees"] for r in stage.log_rows(log, {}, {}) if r["page"] != "SUMMARY"}
    assert got == {(1, "blank_junk"): "rejected", (1, "dos"): "rejected", (1, "member"): "yes", (1, "provider"): "no",
                   (2, "dos"): "failed", (3, "dos"): ""}


def test_blank_junk_without_a_verdict_is_retried(monkeypatch):
    answers = iter([{"json": {"blank_junk": {"verdict": "maybe"}}}, {"json": {"blank_junk": {"verdict": "junk"}}}])
    monkeypatch.setattr(stage, "call", lambda *a, **k: next(answers))
    got = stage.call_checked([], 1, ["blank_junk"])
    assert got["json"]["blank_junk"]["verdict"] == "junk" and got["format_retry"]


def test_prompt_marks_the_back_of_a_card_junk():
    import json
    canon = Path(__file__).resolve().parents[1] / "core-pipeline/resources/canon/llm_prompts.json"
    assert "BACK of a card is junk" in json.loads(canon.read_text(encoding="utf-8"))["blocks"]["blank_junk"]
