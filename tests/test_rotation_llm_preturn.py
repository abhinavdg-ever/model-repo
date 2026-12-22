"""2026-12-22 (user: "llm screwing up"): the rotation LLM gets the page already turned by the algorithm's suggestion
and says where the text's top is in what it sees; the turn is the suggestion plus that."""
from pathlib import Path
from unittest import mock

from PIL import Image

from modules.llm_assist import rotation


def _ask(tmp_path: Path, candidates: dict, text_top: str) -> tuple[dict, list]:
    page = tmp_path / "p.png"
    Image.new("RGB", (40, 20), "white").save(page)
    seen = []

    def fake(group, items, **_):
        with Image.open(items[0].images["this"]) as im:
            seen.append(im.size)
        return {items[0].page_id: {rotation.SCENARIO: {"json": {"text_top": text_top, "confidence": 0.9}}}}

    with mock.patch("modules.llm_assist.batch.ask_items", side_effect=fake):
        return rotation.ask(page, candidates, page_id=1), seen


def test_top_confirms_the_algorithms_turn(tmp_path):
    got, seen = _ask(tmp_path, {"stage_turn": 90, "tesseract_deg": 90, "opencv_deg": 90}, "top")
    assert got["rotation"] == 90 and seen == [(20, 40)]


def test_bottom_means_the_opposite_turn(tmp_path):
    got, _ = _ask(tmp_path, {"stage_turn": 90}, "bottom")
    assert got["rotation"] == 270


def test_no_suggested_turn_sends_the_page_as_scanned(tmp_path):
    got, seen = _ask(tmp_path, {"stage_turn": 0, "tesseract_deg": "no answer", "opencv_deg": "no answer"}, "left")
    assert got["rotation"] == 90 and seen == [(40, 20)]


def test_pre_turn_falls_back_to_a_detector_guess():
    assert rotation.pre_turn({"stage_turn": 0, "tesseract_deg": "no answer", "opencv_deg": "270 (unsure)"}) == 270
