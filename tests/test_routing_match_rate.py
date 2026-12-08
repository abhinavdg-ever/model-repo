"""The Azure rule's match is the Text Match Rate the OCR screen shows (2026-12-08, user: a page shown
at 89% skipped Doc Intel because the rule measured Dice on word counts)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.ocr import routing  # noqa: E402


def test_overlap_is_the_screen_rate():
    a = " ".join(f"word{i}" for i in range(100))
    b = " ".join(f"word{i}" for i in range(11, 100)) + " " + " ".join(f"other{i}" for i in range(0))
    assert routing.overlap(a, b) == round(routing.text_match(a, b), 4) == 0.89


def test_repeated_words_do_not_lift_the_rate():
    common = "patient patient patient date date date "
    a = common * 20 + "alpha beta gamma delta"
    b = common * 20 + "alpha beta omega sigma"
    # distinct words: {patient, date, alpha, beta, gamma, delta} vs {..., omega, sigma}: 4 shared of 8
    assert routing.overlap(a, b) == 0.5


def test_markup_left_out():
    assert routing.overlap("<table><tr><td>Name John</td></tr></table>", "Name John") == 1.0
    assert routing.overlap("", "") is None
