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


PAGE_1 = """y=0.05 [header] Radiology Ltd. - Green Valley Casa Verde
y=0.08 [header] Patient: Watson, Joyce MRN: RL200 ACC: RA135
y=0.10 [header] Requesting Provider: Klein, John R, MD CC Provider: Jacqueline M Gomez, NP
y=0.20 [text] FINDINGS: A small knee joint effusion is present. Moderate Baker cyst.
y=0.60 [text] IMPRESSION: Complex tear of the posterior horn of the medial meniscus.
y=0.95 [footer] The information contained in this report is CONFIDENTIAL Page 1 of 2"""
PAGE_2 = """y=0.05 [header] Radiology Ltd. - Green Valley Casa Verde
y=0.08 [header] Patient: Watson, Joyce MRN: RL200 ACC: RA135
y=0.10 [header] Requesting Provider: Klein, John R, MD CC Provider: Jacqueline M Gomez, NP
y=0.95 [footer] The information contained in this report is CONFIDENTIAL Page 2 of 2"""


def test_a_repeated_header_page_has_no_words_of_its_own():
    assert stage.own_words(PAGE_2, [PAGE_1, None]) == 0
    assert stage.own_words(PAGE_1, [PAGE_2]) >= 8


def test_run_keeps_a_page_with_nothing_of_its_own_junk():
    import inspect
    assert "the LLM's main not used" in inspect.getsource(stage.run)
    assert "words_not_on_previous_or_next_page" in inspect.getsource(stage.run)


def test_same_request_same_answer_from_the_cache(monkeypatch):
    asked = []
    monkeypatch.setattr(stage, "settings", lambda: {"deployment": "gpt-test"})
    monkeypatch.setattr(stage, "_ask", lambda *a, **k: asked.append(1) or {"json": {"dos": {"dos_from": "2025-01-02"}},
                                                                            "tokens": {"in": 5}, "model": "gpt-test"})
    msgs = [{"role": "user", "content": "page 7"}]
    first, second = stage.call(msgs, 1), stage.call(msgs, 1)
    assert len(asked) == 1 and first["json"] == second["json"] and second["cached"] and not second["tokens"]
    stage.call([{"role": "user", "content": "page 8"}], 1)
    assert len(asked) == 2  # a different page is asked


def test_page_score_and_high_first():
    assert stage.page_score({"member": 0.95, "dos": 0.9, "page_type": 0.9}) > 0.80
    assert stage.page_score({"member": 0.95, "dos": 0.5, "page_type": 0.9}) == 0.7833  # plain average
    assert stage.page_score({"dos": 0.2, "page_type": 0.99, "blank_junk": 0.99}, blank_junk_page=True) == 0.99
    flagged = {1: {"dos": [{"code": "D1", "confidence": 0.2}]}, 2: {"dos": [{"code": "D1", "confidence": 0.6}]}}
    on = {m: True for m in stage.MODULES}
    assert set(stage.plan(flagged, on, 4, 25, high={2})["send"]) == {2}


def test_confidence_is_the_higher_of_capped_llm_and_previous():
    assert stage.combined_confidence(0.99, 0.5, False) == 0.95
    assert stage.combined_confidence(0.6, 0.9, False) == 0.9
    assert stage.combined_confidence(0.7, 0.98, True) == 0.98


def test_agreement_lifts_confidence_to_at_most_95():
    assert stage.combined_confidence(0.8, 0.75, True) == 0.95  # 1 - 0.2 x 0.25 = 0.95
    assert stage.combined_confidence(0.6, 0.5, True) == 0.8
    assert stage.combined_confidence(0.8, 0.75, False) == 0.8  # a change is not lifted
    assert stage.combined_confidence(0.8, None, True) == 0.8


def test_high_pages_most_sure_first_and_h1_blank_junk_stays_in_limit():
    on = {m: True for m in stage.MODULES}
    h1 = [{"code": "H1", "confidence": 0.9}]
    flagged = {1: {"dos": h1, "member": h1}, 2: {"dos": h1}, 3: {"dos": [{"code": "D1", "confidence": 0.2}]},
               4: {"blank_junk": h1}}
    got = stage.plan(flagged, on, 8, 25, high={1, 2, 4}, averages={1: 0.85, 2: 0.97, 4: 0.88})  # limit 2
    # 2 averages 90%+: over the limit; then most sure first; an H1 blank / junk check takes a place
    assert list(got["send"]) == [2, 4, 1]
    assert set(got["over_budget"]) == {3}
    every = {pid: {"dos": h1} for pid in range(1, 9)}
    sure = stage.plan(every, on, 8, 25, high=set(every), averages={pid: 0.95 for pid in every})
    assert len(sure["send"]) == 8 and not sure["over_budget"]  # 90%+ pages all go, whatever the limit
    flagged[4] = {"blank_junk": [{"code": "B2", "confidence": 0.7}]}
    assert 4 in stage.plan(flagged, on, 8, 25, high={1, 2}, averages={1: 0.85, 2: 0.97})["send"]


def test_rotation_calls_are_listed():
    quality = {1: {"quality_detail": {"rotation": {"r1": {"code": "R1", "asked": True, "stage_turn": 0, "kept": "stage",
                                                           "rejected": "reads worse",
                                                           "candidates": {"tesseract_deg": 90, "opencv_deg": 0},
                                                           "answer": {"rotation": 90, "confidence": 0.8, "reason": "r"}}}}},
               2: {"quality_detail": {}}}
    entries = stage.rotation_entries([{"id": 1, "page_name": "1.jpg", "page_number": 1},
                                      {"id": 2, "page_name": "2.jpg", "page_number": 2}], quality)
    rows = stage.log_rows(entries, {}, {})
    assert rows[0]["question"] == "rotation" and rows[0]["agrees"] == "rejected" and "turn=0" in rows[0]["kept"]
    assert len(rows) == 2  # one page + SUMMARY


def test_a_duplicate_follows_its_original_made_junk(monkeypatch):
    written = []
    monkeypatch.setattr(stage, "set_blank_junk_llm", lambda conn, **k: written.append(k))
    final_bj = {1: {"raw_blank_junk_flag": "not_blank_junk"},
                2: {"raw_blank_junk_flag": "duplicate", "duplicate_of_page_id": 1},
                3: {"raw_blank_junk_flag": "duplicate", "duplicate_of_page_id": 4},
                5: {"raw_blank_junk_flag": "not_blank_junk", "duplicate_of_page_id": 1}}  # a Copy of: stays
    verdicts = {1: {"flag": "junk", "junk_subtype": "Others", "confidence": 0.9},
                4: {"flag": "not_blank_junk", "junk_subtype": None, "confidence": 0.9}}
    assert stage.follow_original(None, 7, final_bj, verdicts) == [2]
    assert written == [{"chart_id": 7, "page_id": 2, "blank_junk_flag": "junk", "junk_subtype": "Others", "confidence": 0.9}]
