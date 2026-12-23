"""Rotation as its own stage, the 5-degree tilt cap, the rotation LLM when a turn is suggested, the 25% handwritten
band and the grade-flip score cap (2026-12-06, user; Overview step 6). No model, no LLM call."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

cv2 = pytest.importorskip("cv2")
import numpy as np  # noqa: E402

from modules.image_preprocess import osd as osd_module  # noqa: E402
from modules.image_preprocess import rotation  # noqa: E402
from modules.image_preprocess import rotation_stage  # noqa: E402
from modules.llm_assist import rotation as rotation_llm  # noqa: E402


def _detect(monkeypatch, tmp_path, osd_turn, cv_turn, english, ask=None):
    path = tmp_path / "p.png"
    cv2.imwrite(str(path), np.full((400, 300, 3), 255, np.uint8))
    weak = SimpleNamespace(share=english / 40, tokens=40, reads=english >= 20, english=english)
    monkeypatch.setattr(osd_module, "detect_rotation", lambda image: {"rotation": osd_turn, "confidence": 4.0})
    monkeypatch.setattr(rotation_stage, "_cv_result", lambda image: (cv_turn, {"rotation": cv_turn, "sideways_score": 0.7}))
    monkeypatch.setattr(rotation_stage, "_classify_hw", lambda p: ("printed", 0.9, "model", {"document_type": "printed"}))
    monkeypatch.setattr(rotation, "orientation_that_reads", lambda small, proposed: (0, False, weak))
    monkeypatch.setattr(rotation, "read_page", lambda small, deg, mirrored=False, **kw: weak)
    monkeypatch.setattr(rotation, "tilt_on_upright", lambda image, deg, mirrored=False: 0.0)
    monkeypatch.setattr(rotation, "tilt_that_reads", lambda *a, **k: 0.0)
    return rotation_stage._detect_rotation(path, ask=ask)


def test_the_llm_is_asked_when_either_algorithm_suggests_a_turn():
    # 2026-12-12 (user; overhaul doc stage 1): either one, not 0 degrees.
    assert rotation_llm.needs_llm(90, 0) and rotation_llm.needs_llm(0, 180) and rotation_llm.needs_llm(90, 90)
    assert rotation_llm.needs_llm(None, 270)
    assert not rotation_llm.needs_llm(0, 0) and not rotation_llm.needs_llm(None, None) and not rotation_llm.needs_llm(0, None)


def test_the_llm_turn_wins_and_its_confidence_is_capped(monkeypatch, tmp_path):
    seen = {}

    def ask(path, candidates):
        seen.update(candidates)
        return {"rotation": 270, "confidence": 0.97, "reason": "text lines run upward"}

    out = _detect(monkeypatch, tmp_path, 90, 0, english=6, ask=ask)
    assert (out["orientation_angle"], out["method"]) == (270.0, "llm")
    # min(the algorithm's + 0.20, the LLM's 0.97, 0.90)
    assert out["orientation_confidence"] <= 0.90
    assert out["r1"]["answer"]["rotation"] == 270 and out["debug"]["r1"]["code"] == "R1"
    assert (seen["tesseract_deg"], seen["opencv_deg"]) == (90, 0)
    assert set(seen) == {"tesseract_deg", "tesseract_conf", "opencv_deg", "opencv_conf", "stage_turn"}


def test_agreed_turns_are_checked_too(monkeypatch, tmp_path):
    asked = []
    out = _detect(monkeypatch, tmp_path, 90, 90, english=30,
                  ask=lambda p, c: asked.append(c) or {"rotation": 90, "confidence": 0.6, "reason": "ok"})
    assert asked and out["orientation_angle"] == 90.0 and out["method"] == "llm_agrees"


def test_an_llm_error_keeps_the_algorithm_turn(monkeypatch, tmp_path):
    out = _detect(monkeypatch, tmp_path, 90, 0, english=6, ask=lambda p, c: {"error": "HTTP 500"})
    assert out["method"] == "readability" and out["orientation_angle"] == 0.0
    assert out["r1"]["answer"] == {"error": "HTTP 500"}


def test_no_llm_when_both_algorithms_say_upright(monkeypatch, tmp_path):
    def never(path, candidates):
        raise AssertionError("asked")

    monkeypatch.setattr(rotation, "orientation_that_reads", lambda small, proposed: (0, False, None))
    assert _detect(monkeypatch, tmp_path, 0, 0, english=6, ask=never)["r1"] is None
    off = _detect(monkeypatch, tmp_path, 90, 0, english=6, ask=None)  # LLM_ROTATION off: recorded only
    assert off["r1"]["asked"] is False and off["method"] == "readability"


def test_the_llm_answer_must_be_a_quarter_turn():
    assert rotation_llm.answer({"degrees": 90, "confidence": 0.7})["rotation"] == 90
    assert rotation_llm.answer({"rotation": 180, "confidence": 0.7})["rotation"] == 180
    assert rotation_llm.answer({"degrees": 45, "confidence": 0.7}) is None
    assert rotation_llm.answer({"degrees": 180})["confidence"] == 0.5  # missing: 0.50
    assert rotation_llm.answer("90") is None


def test_rotation_confidence_after_the_llm():
    from modules import confidence as conf

    assert conf.rotation_after_llm(0.5, None, 0.95) == 0.75
    assert conf.rotation_after_llm(0.8, None, 0.95) == 0.9
    assert conf.rotation_after_llm(0.8, None, 0.6) == 0.6
    assert conf.rotation_after_llm(None, None, 0.95) == 0.9


def test_any_tilt_makes_a_corrected_copy(monkeypatch, tmp_path):
    monkeypatch.setattr(rotation, "tilt_that_reads", lambda *a, **k: 9.0)
    path = tmp_path / "p.png"
    cv2.imwrite(str(path), np.full((400, 300, 3), 255, np.uint8))
    strong = SimpleNamespace(share=0.9, tokens=60, reads=True, english=54)
    monkeypatch.setattr(osd_module, "detect_rotation", lambda image: {"rotation": 0, "confidence": 4.0})
    monkeypatch.setattr(rotation_stage, "_cv_result", lambda image: (0, {"rotation": 0}))
    monkeypatch.setattr(rotation_stage, "_classify_hw", lambda p: ("printed", 0.9, "model", {"document_type": "printed"}))
    monkeypatch.setattr(rotation, "read_page", lambda small, deg, mirrored=False, **kw: strong)
    monkeypatch.setattr(rotation, "tilt_on_upright", lambda image, deg, mirrored=False: 9.0)
    out = rotation_stage._detect_rotation(path)
    assert out["needs_correction"] and out["tilt_angle"] == 9.0
    assert out["debug"]["decision"]["tilt_applied"] == 5.0


def test_set_rotation_keeps_the_quality_columns_and_the_quality_stage_keeps_rotation():
    from common.db.memory_store import MemoryStore
    from modules.image_preprocess import stage as quality_stage

    store = MemoryStore()
    store.upsert_quality(chart_id=1, page_id=5, printed_or_handwritten="printed", quality_tag="high",
                         quality_detail={"confidences": {"visibility": 0.9}})
    store.set_rotation(chart_id=1, page_id=5, orientation_angle=90.0, tilt_angle=2.0, mirrored=False,
                       rotation_applied=True, confidences={"orientation": 0.8, "tilt": 0.7},
                       detail={"method": "llm"})
    row = store.get_quality_map(1)[5]
    assert row["quality_tag"] == "high" and row["orientation_angle"] == 90.0
    assert row["quality_detail"]["confidences"] == {"visibility": 0.9, "orientation": 0.8, "tilt": 0.7}
    assert row["quality_detail"]["rotation"] == {"method": "llm"}
    # A fresh page: the rotation stage makes the row, the quality stage fills it later.
    store.set_rotation(chart_id=1, page_id=6, orientation_angle=0.0, tilt_angle=0.0, mirrored=False,
                       rotation_applied=False, confidences={}, detail={})
    assert store.get_quality_map(1)[6]["printed_or_handwritten"] is None
    assert quality_stage.ROTATION_FIELDS == ("orientation_angle", "tilt_angle", "mirrored", "rotation_applied")


def test_handwritten_share_bands_at_10_and_25():
    from modules.image_preprocess.hw_printed import label_for_document_type
    from modules.ocr.routing import page_kind

    assert [label_for_document_type("PRINTED", pct) for pct in (5, 10, 25, 26)] == [
        "Printed", "Mixed", "Mixed", "Handwritten"]
    assert page_kind({"document_type": "printed", "handwritten_area_pct": 30}) == "handwritten"
    assert page_kind({"document_type": "form", "handwritten_area_pct": 30}) == "form"


def test_a_grade_flip_caps_the_score_into_the_new_band():
    from modules.image_preprocess.quality_label_postprocess import score_in_band
    from modules.image_preprocess.stage import _apply_quality_postprocess

    assert score_in_band(0.85, "medium") == 0.69 and score_in_band(0.55, "low") == 0.39
    assert score_in_band(0.20, "medium") == 0.40 and score_in_band(0.55, "high") == 0.70
    assert score_in_band(0.55, "medium") == 0.55 and score_in_band(None, "low") is None
    out = _apply_quality_postprocess({"quality_tag": "high", "quality_score": 0.88, "quality_detail": {}}, "handwritten")
    assert (out["quality_tag"], out["quality_score"], out["quality_detail"]["raw_quality_score"]) == ("medium", 0.69, 0.88)


def test_unsure_detector_guesses_still_send_the_page_to_the_llm(monkeypatch, tmp_path):
    """2026-12-14 (user: "any page predicted non zero by the algorithm has to go into llm"): Tesseract under its
    confidence floor, or OpenCV with a note, still suggested a turn -- the page goes to the LLM, unturned by them."""
    asked = []
    ask = lambda p, c: asked.append(c) or {"rotation": 90, "confidence": 0.8, "reason": "ok"}  # noqa: E731

    def weak_osd(image, weak=None):
        weak.update(rotation=270, confidence=0.4)
        return None

    _detect(monkeypatch, tmp_path, 0, 0, english=30)
    monkeypatch.setattr(osd_module, "detect_rotation", weak_osd)
    monkeypatch.setattr(rotation_stage, "_cv_result", lambda image: (None, {"rotation": None}))
    out = rotation_stage._detect_rotation(tmp_path / "p.png", ask=ask)
    assert asked and asked[0]["tesseract_deg"] == 270 and out["orientation_angle"] == 90.0

    asked.clear()
    monkeypatch.setattr(osd_module, "detect_rotation", lambda image, weak=None: None)
    monkeypatch.setattr(rotation_stage, "_cv_result",
                        lambda image: (None, {"rotation": None, "raw_rotation": 90, "note": "few letters"}))
    rotation_stage._detect_rotation(tmp_path / "p.png", ask=ask)
    assert asked and asked[0]["opencv_deg"] == "90 (unsure)"


def test_extracted_keeps_the_algorithm_turn_and_the_image_follows_the_llm(monkeypatch, tmp_path):
    """2026-12-19 (user): the LLM's turn turns the image; Extracted / Final keep the algorithm's, Final (LLM) the LLM's."""
    out = _detect(monkeypatch, tmp_path, 90, 0, english=6,
                  ask=lambda path, candidates: {"rotation": 270, "confidence": 0.97, "reason": "x"})
    assert out["orientation_angle"] == 270.0 and out["needs_correction"]  # the image OCR reads
    assert out["algo_orientation_angle"] != 270.0  # Extracted
    assert out["r1"]["llm_turn"] == 270 and out["r1"]["llm_confidence"] == out["orientation_confidence"]


def test_final_llm_takes_the_llm_turn():
    from modules.llm_assist.final_stage import stage_answers

    quality = {1: {"quality_detail": {"rotation": {"r1": {"llm_turn": 270, "llm_confidence": 0.85,
                                                           "answer": {"model": "m", "prompt_version": "v"}}}}}}
    finals = {1: {"orientation_angle": 0.0, "blank_junk_flag": "not_blank_junk", "confidences": {"orientation": 0.6}}}
    values, detail = stage_answers("CHART-X", finals, quality, {}, {})[1]
    assert values["orientation_angle"] == 270.0 and values["confidences"]["orientation"] == 0.85
    assert detail["rotation"]["agrees"] is False and detail["rotation"]["prompt_version"] == "v"


def test_the_rotation_llm_asks_the_rot_turn_scenario(monkeypatch, tmp_path):
    from modules.llm_assist import batch

    seen = {}

    def ask_items(group, items, **kw):
        seen.update(group=group, asked=items[0].asked, facts=items[0].facts)
        return {items[0].page_id: {"rot.turn": {"json": {"text_top": "bottom", "confidence": 0.8,
                                                         "reason": "upside down"}, "version": "abc", "model": "m"}}}

    monkeypatch.setattr(batch, "ask_items", ask_items)
    path = tmp_path / "p.png"
    path.write_bytes(b"x")
    got = rotation_llm.ask(path, {"tesseract_deg": 0, "tesseract_conf": 0.4, "opencv_deg": 180, "opencv_conf": 0.7},
                           chart_id=1, page_id=5, chart_name="C")
    assert seen["group"] == 1 and seen["asked"] == ["rot.turn"] and seen["facts"]["rot.turn"]["o_deg"] == 180
    assert got["rotation"] == 180 and got["prompt_version"] == "abc"


def test_the_text_top_edge_maps_to_the_clockwise_turn():
    """2026-12-20 (user: "page looks 180 degrees and not 90"): the LLM names the edge, code turns it into degrees."""
    for edge, turn in (("top", 0), ("left", 90), ("bottom", 180), ("right", 270)):
        assert rotation_llm.answer({"text_top": edge, "confidence": 0.9})["rotation"] == turn


def test_the_llm_does_not_overturn_a_sure_algorithm_turn(monkeypatch, tmp_path):
    """2026-12-23 (user; 56201346_48816027 p8): an upside-down page the algorithm turned 180 at 99.5% stays 180."""
    monkeypatch.setattr(rotation_stage, "_rotation_confidences", lambda *a, **k: (0.995, 0.9))
    out = _detect(monkeypatch, tmp_path, 180, 180, english=30,
                  ask=lambda p, c: {"rotation": 0, "confidence": 0.95, "reason": "x"})
    assert out["orientation_angle"] == 180.0 and out["r1"]["kept"] == "algorithm" and "llm_turn" not in out["r1"]
    monkeypatch.setattr(rotation_stage, "_rotation_confidences", lambda *a, **k: (0.60, 0.9))
    out = _detect(monkeypatch, tmp_path, 180, 180, english=30,
                  ask=lambda p, c: {"rotation": 0, "confidence": 0.95, "reason": "x"})
    assert out["orientation_angle"] == 0.0 and out["r1"]["llm_turn"] == 0


def test_an_empty_page_is_not_turned_or_sent(monkeypatch, tmp_path):
    """2026-12-23 (user: "Blank image as 90 degrees"; "blank images shouldn't go to llm")."""
    asked = []
    monkeypatch.setattr(osd_module, "detect_rotation", lambda image, **k: None)
    path = tmp_path / "p.png"
    cv2.imwrite(str(path), np.full((400, 300, 3), 255, np.uint8))
    empty = SimpleNamespace(share=0.0, tokens=1, reads=False, english=0)
    monkeypatch.setattr(rotation_stage, "_cv_result", lambda image: (90, {"rotation": 90, "sideways_score": 0.4}))
    monkeypatch.setattr(rotation_stage, "_classify_hw", lambda p: ("printed", 0.9, "model", {"document_type": "printed"}))
    monkeypatch.setattr(rotation, "orientation_that_reads", lambda small, proposed: (90, False, empty))
    monkeypatch.setattr(rotation, "read_page", lambda small, deg, mirrored=False, **kw: empty)
    monkeypatch.setattr(rotation, "tilt_on_upright", lambda image, deg, mirrored=False: 0.0)
    monkeypatch.setattr(rotation, "tilt_that_reads", lambda *a, **k: 0.0)
    out = rotation_stage._detect_rotation(path, ask=lambda p, c: asked.append(c) or {"rotation": 90, "confidence": 0.9})
    assert out["orientation_angle"] == 0.0 and not asked and out["method"] == "empty_page"


def test_the_llm_copy_applies_the_exif_orientation(tmp_path):
    """2026-12-23 (user: "180 upturning lot of cases"): the LLM sees the page as OpenCV does (EXIF applied)."""
    from PIL import Image

    src = tmp_path / "p.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways: shown turned 90 clockwise
    Image.new("RGB", (40, 20), "white").save(src, exif=exif)
    out = rotation_llm.turned_copy(src, 180, tmp_path)
    with Image.open(out) as img:
        assert img.size == (20, 40)
