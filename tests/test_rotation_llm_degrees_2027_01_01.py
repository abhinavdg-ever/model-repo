"""2027-01-01 (user: "send the image simple and ask for the amount of degree of turn"): the rotation LLM gets the scan
as it arrived and answers the clockwise degrees; the stage keeps the algorithm's turn when the page reads worse at the
LLM's (the reading check)."""
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from modules.llm_assist import rotation


def _ask(tmp_path: Path, candidates: dict, degrees) -> tuple[dict, list]:
    page = tmp_path / "p.png"
    Image.new("RGB", (40, 20), "white").save(page)
    seen = []

    def fake(group, items, **_):
        with Image.open(items[0].images["this"]) as im:
            seen.append(im.size)
        return {items[0].page_id: {rotation.SCENARIO: {"json": {"degrees": degrees, "confidence": 0.9}}}}

    with mock.patch("modules.llm_assist.batch.ask_items", side_effect=fake):
        return rotation.ask(page, candidates, page_id=1), seen


def test_the_scan_goes_as_it_arrived_and_the_degrees_are_the_turn(tmp_path):
    got, seen = _ask(tmp_path, {"stage_turn": 90, "tesseract_deg": 90, "opencv_deg": 90}, "180")
    assert got["rotation"] == 180 and seen == [(40, 20)] and got["pre_turn"] == 0


def test_a_numeric_or_degree_sign_answer_reads(tmp_path):
    assert _ask(tmp_path, {"stage_turn": 0}, 270)[0]["rotation"] == 270
    assert rotation.answer({"degrees": "90°", "confidence": 0.9})["rotation"] == 90


def test_the_reading_check_keeps_the_algorithms_turn(monkeypatch, tmp_path):
    import numpy as np

    from modules.image_preprocess import rotation as rot_mod
    from modules.image_preprocess import rotation_stage

    reads = {180: SimpleNamespace(english=120, tokens=200, share=0.6, reads=True),
             0: SimpleNamespace(english=4, tokens=60, share=0.07, reads=False)}
    monkeypatch.setattr(rot_mod, "read_page", lambda small, deg, **k: reads.get(int(deg) % 360, reads[0]))
    monkeypatch.setattr(rot_mod, "page_for_reading", lambda img: img)
    monkeypatch.setattr(rot_mod, "orientation_that_reads", lambda small, proposed: (180, False, reads[180]))
    monkeypatch.setattr(rotation_stage, "_classify_hw", lambda p: ("Printed", 0.9, "m", {"document_type": "printed"}))
    monkeypatch.setattr(rotation_stage, "_cv_result", lambda img: (180, {}))
    monkeypatch.setattr(rotation_stage, "_rotation_confidences", lambda *a, **k: (0.55, 0.9))
    monkeypatch.setattr("modules.image_preprocess.osd.detect_rotation",
                        lambda img, weak=None: {"rotation": 180, "confidence": 2.0})
    path = tmp_path / "p.png"
    Image.new("RGB", (60, 80), "white").save(path)
    got = rotation_stage._detect_rotation(path, ask=lambda p, c: {"rotation": 0, "confidence": 0.9, "reason": "x"})
    r1 = got.get("r1") or {}
    assert int(got["orientation_angle"]) % 360 == 180, got.get("debug")
    assert r1.get("kept") == "algorithm" and "reading check" in r1.get("rejected", "")
