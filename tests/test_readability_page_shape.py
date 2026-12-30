"""2026-12-30 (user: "Non Visual/Printed pages with odd dimensions (very odd) or text running till bottom for semi odd
aspect ratio - readability = No"): rule E2."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.ocr.edge_cut import page_shape  # noqa: E402
from modules.ocr.readability import apply_page_shape  # noqa: E402

YES = {"is_readable": True, "rule": "R6", "band": "sure_yes", "confidence": 0.9, "reason": "R6: clean text"}


def _image(tmp_path, w, h):
    from PIL import Image

    path = tmp_path / f"p{w}x{h}.png"
    Image.new("L", (w, h), 255).save(path)
    return path


def _docling(h, last_bottom):
    return {"width": 1000, "height": h, "markdown": "x",
            "words": [{"text": t, "polygon": [50 + 80 * i, last_bottom - 20, 120 + 80 * i, last_bottom - 20,
                                               120 + 80 * i, last_bottom, 50 + 80 * i, last_bottom]}
                      for i, t in enumerate("text runs here".split())]}


def _profile(shape, kind="printed", hw=0.0):
    return {"page_shape": shape, "page_kind": kind, "handwritten_pct": hw}


def test_shapes(tmp_path):
    assert page_shape(azure_raw=None, docling_raw=None, image_path=_image(tmp_path, 1000, 1300))["shape"] == "normal"
    assert page_shape(azure_raw=None, docling_raw=None, image_path=_image(tmp_path, 1000, 150))["shape"] == "very_odd"
    semi = page_shape(azure_raw=None, docling_raw=_docling(800, 795), image_path=_image(tmp_path, 1000, 800))
    assert semi["shape"] == "semi_odd" and semi["text_to_bottom"] is True
    room = page_shape(azure_raw=None, docling_raw=_docling(800, 600), image_path=_image(tmp_path, 1000, 800))
    assert room["text_to_bottom"] is False


def test_a_strip_is_not_readable():
    got = apply_page_shape(dict(YES), _profile({"measured": True, "aspect": 0.1, "shape": "very_odd"}))
    assert got["is_readable"] is False and got["rule"] == "E2" and got["review"]


def test_a_semi_odd_page_only_when_the_text_runs_to_the_bottom():
    cut = {"measured": True, "aspect": 0.8, "shape": "semi_odd", "text_to_bottom": True}
    assert apply_page_shape(dict(YES), _profile(cut))["rule"] == "E2"
    whole = {**cut, "text_to_bottom": False}
    assert apply_page_shape(dict(YES), _profile(whole))["is_readable"] is True


def test_visual_and_handwritten_pages_and_normal_shapes_are_left_alone():
    strip = {"measured": True, "aspect": 0.1, "shape": "very_odd"}
    assert apply_page_shape(dict(YES), _profile(strip, kind="visual"))["is_readable"] is True
    assert apply_page_shape(dict(YES), _profile(strip, hw=30.0))["is_readable"] is True
    normal = {"measured": True, "aspect": 1.3, "shape": "normal", "text_to_bottom": True}
    assert apply_page_shape(dict(YES), _profile(normal))["is_readable"] is True
    assert apply_page_shape({**YES, "rule": "R0"}, _profile(strip))["rule"] == "R0"
