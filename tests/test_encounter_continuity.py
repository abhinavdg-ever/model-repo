"""Encounter type, one per document, decided in continuity (2026-12-06, user; Overview stage 10).
Made-up pages only; no model, no database."""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

from modules.continuity import encounter  # noqa: E402

PN, DS = "Progress Note", "Discharge Summary"


def page(pid, cls=None, p=0.0, names=(PN,), votes=True):
    return {"page_id": pid, "page_number": pid, "names": list(names), "votes": votes,
            "model": {"class": cls, "p": p} if cls else None}


def test_only_progress_notes_and_discharge_summaries_get_a_setting():
    got = encounter.decide([page(1, "Inpatient", 0.99, names=("Lab Report",))], "Lab Report")
    assert (got["encounter_type"], got["decided_by"], got["confidence"]) == ("not_applicable", "not_applicable", 0.9)


def test_a_discharge_page_makes_the_document_inpatient():
    got = encounter.decide([page(1, "Outpatient (F2F)", 0.95), page(2, names=(DS, "Discharge Instructions"))], PN)
    assert (got["encounter_type"], got["decided_by"], got["confidence"]) == ("inpatient", "discharge_page", 0.4)
    assert encounter.decide([page(1, names=("Depart Note",))], PN)["encounter_type"] == "inpatient"


def test_the_first_page_decides_at_060():
    got = encounter.decide([page(1, "Outpatient (Evisit)", 0.62), page(2, "Inpatient", 0.99)], PN)
    assert (got["encounter_type"], got["decided_by"], got["confidence"]) == ("outpatient_tele", "first_page", 0.62)


def test_otherwise_the_pages_vote_first_page_double():
    # First page Home Visit at 0.55 (under 0.60) counts double: 1.10 vs F2F 0.90.
    got = encounter.decide([page(1, "Outpatient (Home Visit)", 0.55), page(2, "Outpatient (F2F)", 0.90)], PN)
    assert got["encounter_type"] == "home" and got["decided_by"] == "vote"
    assert got["confidence"] == round((1.10 / 2.0) * 0.55, 4)
    assert got["contenders"] == ["home", "outpatient_f2f"]


def test_additional_pages_do_not_vote_and_weak_or_no_evidence_answers_do_not_count():
    got = encounter.decide([page(1, "No evidence on page", 0.97), page(2, "Inpatient", 0.45),
                            page(3, "Outpatient (Home Visit)", 0.99, votes=False)], PN)
    assert (got["encounter_type"], got["decided_by"], got["confidence"]) == ("outpatient_f2f", "default", 0.4)


def test_no_model_answers_take_the_family_default():
    assert encounter.decide([page(1), page(2)], PN)["encounter_type"] == "outpatient_f2f"


def test_model_answer_reads_the_stored_axes():
    assert encounter.model_answer({"encounter_model": {"class": "Inpatient", "p": 0.8}}) == {"class": "Inpatient", "p": 0.8}
    assert encounter.model_answer({}) is None


def test_continuity_decides_every_page_of_a_document():
    from modules.continuity.engine import PageInput
    from modules.continuity.stage import decide_encounters

    inputs = [PageInput(page_id=i, page_name=f"{i}.jpg", page_number=i, text="made up") for i in (1, 2, 3)]
    rows = [{"document_seq": 1, "segment_kind": "main", "pn_section": "note"},
            {"document_seq": 1, "segment_kind": "main", "pn_section": "note"},
            {"document_seq": 2, "segment_kind": "main"}]
    pn = {"page_type": PN, "page_subtype": PN, "axes": {"l1": PN}}
    classification = {1: {**pn, "axes": {"l1": PN, "encounter_model": {"class": "Outpatient (Evisit)", "p": 0.9}}},
                      2: pn, 3: {"page_type": "Lab Report", "axes": {"l1": "Lab Report"}}}
    decisions, staged = decide_encounters(inputs, rows, classification, {})
    assert decisions[1]["encounter_type"] == decisions[2]["encounter_type"] == "outpatient_tele"
    assert decisions[1]["encounter_seq"] == 1 and decisions[3]["encounter_type"] == "not_applicable"
    assert [s["pages"] for s in staged] == [["1.jpg", "2.jpg"], ["3.jpg"]]


def test_without_the_model_folder_no_page_gets_an_answer(tmp_path, monkeypatch):
    from common import config
    from modules.encounter import model_vote

    monkeypatch.setattr(config, "ENCOUNTER_MODEL_DIR", str(tmp_path / "missing"))
    monkeypatch.setattr(model_vote, "_loaded", None)
    monkeypatch.setattr(model_vote, "_failed", None)
    assert model_vote.predict(["telehealth visit", ""]) == [None, None]
    assert model_vote.describe()["ready"] is False


def test_the_inference_copy_matches_the_trainer():
    import ast

    def definitions(path):
        source = path.read_text(encoding="utf-8")
        out = {}
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef):
                out[node.name] = ast.get_source_segment(source, node)
            elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                out[node.targets[0].id] = ast.get_source_segment(source, node)
        return out

    trainer = definitions(REPO / "training" / "bert-training-encounter" / "train_encounter.py")
    copied = definitions(CORE / "modules" / "encounter" / "encounter_model.py")
    drifted = [name for name, body in copied.items() if trainer.get(name) != body]
    assert not drifted, f"copy these from train_encounter.py into encounter_model.py again: {drifted}"
