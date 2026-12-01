"""Card step 3 (2026-12-01, user): card shape from the image and from the OCR word boxes."""
from __future__ import annotations

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")

import modules.blank_junk.stage  # noqa: E402,F401  (puts the blank / junk lib on sys.path)
from modules.blank_junk import card_shape  # noqa: E402


def _page(width=1700, height=2200):
    return np.full((height, width), 250, np.uint8)


def _card(page, x, y, w=860, h=540, fill=200):
    page[y:y + h, x:x + w] = fill
    for k in range(6):  # a few text lines inside
        page[y + 60 + k * 70:y + 75 + k * 70, x + 60:x + 60 + (500 if k % 2 else 380)] = 40
    return page


def test_a_generated_card_is_found_and_front_and_back_are_two():
    one = card_shape.shapes_in_gray(_card(_page(), 400, 300))
    assert one["shapes"] == 1 and 1.45 <= one["items"][0]["aspect"] <= 1.75
    two = card_shape.shapes_in_gray(_card(_card(_page(), 400, 200), 400, 1100))
    assert two["shapes"] == 2


def test_a_table_page_is_not_a_card():
    page = _page()
    x0, y0, w, h = 300, 400, 1000, 640
    page[y0:y0 + 3, x0:x0 + w] = 30
    page[y0 + h:y0 + h + 3, x0:x0 + w] = 30
    page[y0:y0 + h, x0:x0 + 3] = 30
    page[y0:y0 + h + 3, x0 + w:x0 + w + 3] = 30
    for k in range(1, 8):  # grid rows
        page[y0 + k * 80:y0 + k * 80 + 2, x0:x0 + w] = 30
    for k in range(1, 5):  # grid columns
        page[y0:y0 + h, x0 + k * 200:x0 + k * 200 + 2] = 30
    assert card_shape.shapes_in_gray(page)["shapes"] == 0
    assert card_shape.shapes_in_gray(_page())["shapes"] == 0  # a plain page


def _word(text, x0, y0, x1, y1):
    return {"content": text, "polygon": [x0, y0, x1, y0, x1, y1, x0, y1]}


def test_text_blocks():
    # One compact block of card proportions (a card's words), 8.5 x 11 page in points.
    card = [_word("w", 100 + c * 45, 100 + r * 25, 135 + c * 45, 118 + r * 25) for r in range(9) for c in range(8)]
    found = card_shape.text_blocks(card, 612, 792)
    assert found["blocks"] == 1 and found["card_blocks"] == 1 and found["card_like"]
    # A full page of text: one tall block, not card-shaped.
    page = [_word("w", 50 + c * 60, 40 + r * 22, 100 + c * 60, 58 + r * 22) for r in range(32) for c in range(9)]
    assert not card_shape.text_blocks(page, 612, 792)["card_like"]
    assert card_shape.text_blocks([], 612, 792) is None
