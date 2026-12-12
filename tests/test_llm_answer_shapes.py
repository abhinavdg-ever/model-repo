"""The one LLM call's answer is read whatever shape the model gives it (2026-12-08, user:
blank / junk pages came back "the answer had no 'blank_junk' part")."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.llm_assist import stage  # noqa: E402

FLAT = {"verdict": "junk", "junk_subtype": "Fax Cover", "confidence": 0.9, "reason": "fax sheet"}


def test_prompt_keeps_cards_junk():
    import json
    canon = Path(__file__).resolve().parents[1] / "core-pipeline/resources/canon/llm_prompts.json"
    block = json.loads(canon.read_text(encoding="utf-8"))["blocks"]["blank_junk"]
    assert 'always junk, subtype "Cards"' in block


def test_prompt_marks_the_back_of_a_card_junk():
    import json
    canon = Path(__file__).resolve().parents[1] / "core-pipeline/resources/canon/llm_prompts.json"
    assert "BACK of a card is junk" in json.loads(canon.read_text(encoding="utf-8"))["blocks"]["blank_junk"]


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


def test_confidence_is_the_higher_of_capped_llm_and_previous():
    assert stage.combined_confidence(0.99, 0.5, False) == 0.7  # +0.20 at most (2026-12-11)
    assert stage.combined_confidence(0.99, 0.8, False) == 0.9  # at most 0.90 unless it was over (2026-12-11)
    assert stage.combined_confidence(0.6, 0.9, False) == 0.9
    assert stage.combined_confidence(0.7, 0.98, True) == 0.98


def test_agreement_lifts_confidence_to_at_most_95():
    assert stage.combined_confidence(0.8, 0.75, True) == 0.9  # 1 - 0.2 x 0.25 = 0.95, at most 0.90 (2026-12-11)
    assert stage.combined_confidence(0.6, 0.5, True) == 0.6  # an unsure pick (<= 0.50) does not compound (2026-12-09)
    assert stage.combined_confidence(0.8, 0.75, False) == 0.8  # a change is not lifted
    assert stage.combined_confidence(0.8, None, True) == 0.8


