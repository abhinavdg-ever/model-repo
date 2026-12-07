"""Main / Additional by the main sign: the note-end model and the rules beside it (2026-12-07)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SIGNED = "Electronically signed by Jane Roe, MD on 03/14/2024 10:02"


def page(n, text="", *, signed=False, page_type="Progress Note", page_subtype=""):
    from modules.continuity.engine import PageInput

    return PageInput(page_id=n, page_name=f"{n}.jpg", page_number=n, text=text, page_type=page_type,
                     page_subtype=page_subtype, signed=signed, signed_in_tail=signed)


@pytest.fixture
def no_model(tmp_path, monkeypatch):
    from common import config
    from modules.continuity.ml import note_end

    monkeypatch.setattr(config, "NOTE_END_MODEL_DIR", str(tmp_path / "missing"))
    monkeypatch.setattr(note_end, "_loaded", None)
    monkeypatch.setattr(note_end, "_failed", None)
    return note_end


class FakeBooster:
    def __init__(self, probs):
        self.probs = probs

    def predict(self, matrix):
        return self.probs[: len(matrix)]


def with_model(monkeypatch, probs, policy="rules_tier1_else_model"):
    from modules.continuity.ml import note_end

    monkeypatch.setattr(note_end, "_loaded", {"booster": FakeBooster(probs),
                                              "settings": {"features": list(note_end.FEATURES), "policy": policy}})
    monkeypatch.setattr(note_end, "_failed", None)
    return note_end


class TestFeatures:
    def test_one_row_per_page_with_every_feature(self):
        from modules.continuity.ml import note_end

        pages = [page(1, "Chief Complaint: cough"), page(2, "Assessment and Plan:\n1. Bronchitis\n" + SIGNED, signed=True),
                 page(3, "Lab Results\nCBC normal", page_type="Lab Report")]
        rows = note_end.features(pages)
        assert len(rows) == 3
        assert all(set(r) == set(note_end.FEATURES) for r in rows)
        assert [r["is_last"] for r in rows] == [0, 0, 1]
        assert rows[1]["plan_here"] == 1 and rows[2]["plan_seen"] == 1
        assert rows[1]["rule_pick"] == 1 and rows[1]["next_is_attach"] == 1 and rows[2]["next_exists"] == 0

    def test_the_data_builder_and_the_trainer_share_the_feature_list(self):
        from modules.continuity.ml import note_end, note_end_data

        assert set(note_end_data.META).isdisjoint(note_end.FEATURES)
        path = REPO / "training/continuity/note-end-model/train.py"
        if not path.is_file():
            pytest.skip("training/ is not in this checkout")
        trainer = path.read_text(encoding="utf-8")
        assert "import modules" not in trainer and "core-pipeline" not in trainer.split('"""')[2]


class TestDecide:
    def test_without_a_model_the_rules_decide(self, no_model):
        pages = [page(1, "a"), page(2, "b")]
        assert no_model.decide(pages, 1, "fallback_last_page") == (1, "fallback_last_page", None)
        assert no_model.status()["ready"] is False

    def test_a_tier1_rule_wins_over_the_model(self, monkeypatch):
        ne = with_model(monkeypatch, [0.9, 0.1, 0.0])
        assert ne.decide([page(1), page(2), page(3)], 1, "signature_after_plan")[:2] == (1, "signature_after_plan")

    def test_otherwise_the_model_moves_the_note_end(self, monkeypatch):
        ne = with_model(monkeypatch, [0.1, 0.8, 0.3])
        k, how, prob = ne.decide([page(1), page(2), page(3)], 2, "fallback_last_page")
        assert (k, how) == (1, "model") and prob == pytest.approx(0.8)

    def test_when_both_pick_the_same_page_the_rules_reason_stays(self, monkeypatch):
        ne = with_model(monkeypatch, [0.1, 0.2, 0.7])
        assert ne.decide([page(1), page(2), page(3)], 2, "fallback_last_page")[:2] == (2, "fallback_last_page")


class TestApply:
    def test_the_model_sets_the_sections_and_a_weak_pick_is_reviewed(self, monkeypatch):
        from modules.continuity import pn_sections

        with_model(monkeypatch, [0.2, 0.4, 0.1])
        pages = [page(1, "Chief Complaint: cough"), page(2, "Plan: rest"), page(3, "Rest and fluids")]
        rows = [{"page_id": p.page_id, "segment_kind": "main", "document_seq": 1, "final_page_type": "Progress Note",
                 "evidence": "", "review_required": False} for p in pages]
        summary = pn_sections.apply(rows, pages)
        assert [r["pn_section"] for r in rows] == ["note", "note", "additional"]
        assert rows[1]["note_end_reason"] == "model" and rows[1]["note_end_confidence"] == 0.4
        assert rows[1]["review_required"]
        assert summary["documents"][0]["rule_reason"] in pn_sections.CONFIDENCE

    def test_a_signature_before_a_section_without_a_plan_no_longer_decides(self, no_model):
        from modules.continuity import pn_sections

        assert all("signature_before_section" not in tier for tier in pn_sections.TIERS)


def test_the_trained_settings_name_a_known_policy():
    settings = REPO / "training/continuity/note-end-model/output/note_end_model/settings.json"
    if not settings.is_file():
        pytest.skip("no trained note-end model in this checkout")
    data = json.loads(settings.read_text(encoding="utf-8"))
    from modules.continuity.ml import note_end

    assert data["policy"] in ("rules", "model", "rules_tier1_else_model")
    assert data["features"] == list(note_end.FEATURES)
