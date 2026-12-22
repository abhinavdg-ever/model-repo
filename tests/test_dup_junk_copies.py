"""A 100% copy of a Junk page is Junk too, unless either is a short page (2026-12-08, user). Blank pages are
never the original; a short visual page is (2026-12-22, user)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.blank_junk import dup_rules  # noqa: E402
from modules.continuity import dup_check  # noqa: E402

FAX = "\n".join(["Clinic Name", "Patient: Doe"] + [f"request line {i} " + " ".join(f"w{i}x{j}" for j in range(6))
                                                    for i in range(8)] + ["Footer line", "Printed by clinic"])
OTHER = "\n".join(["Clinic Name", "Patient: Doe"] + [f"note line {i} " + " ".join(f"n{i}x{j}" for j in range(6))
                                                      for i in range(8)] + ["Footer line", "Printed by clinic"])
CFG = dup_rules.settings(None)


def _t(text):
    return {"azuredocintel": text, "docling": "", "tesseract": ""}


def test_exact_copy_of_a_junk_page_follows_it():
    bj = {1: {"blank_junk_flag": "junk", "junk_subtype": "Letter/Fax"}, 2: {"blank_junk_flag": "not_blank_junk"},
          3: {"blank_junk_flag": "not_blank_junk"}}
    texts = {1: _t(FAX), 2: _t(OTHER), 3: _t(FAX)}
    assert dup_check.junk_copies([1, 2, 3], {2, 3}, bj, texts, CFG) == {3: 1}


def test_short_pages_do_not_take_part():
    texts = {1: _t(FAX), 2: _t(FAX)}
    short_original = {1: {"blank_junk_flag": "junk", "votes": {"is_short": True}}, 2: {"blank_junk_flag": "not_blank_junk"}}
    assert dup_check.junk_copies([1, 2], {2}, short_original, texts, CFG) == {}
    short_copy = {1: {"blank_junk_flag": "junk"}, 2: {"blank_junk_flag": "not_blank_junk", "votes": {"is_short": True}}}
    assert dup_check.junk_copies([1, 2], {2}, short_copy, texts, CFG) == {}


def test_later_junk_counts_and_not_exact_does_not():
    # 2026-12-19 (user: "Duplicates: logic and LLM calls"): a blank or junk page earlier OR later in the chart.
    bj = {1: {"blank_junk_flag": "not_blank_junk"}, 2: {"blank_junk_flag": "junk"}}
    assert dup_check.junk_copies([1, 2], {1}, bj, {1: _t(FAX), 2: _t(FAX)}, CFG) == {1: 2}
    bj = {1: {"blank_junk_flag": "junk"}, 2: {"blank_junk_flag": "not_blank_junk"}}
    assert dup_check.junk_copies([1, 2], {2}, bj, {1: _t(FAX), 2: _t(FAX + " extra")}, CFG) == {}


def test_a_short_body_needs_the_image_to_match():
    bj = {1: {"blank_junk_flag": "junk"}, 2: {"blank_junk_flag": "not_blank_junk"}}
    texts = {1: _t("fax cover sheet"), 2: _t("fax cover sheet")}
    assert dup_check.junk_copies([1, 2], {2}, bj, texts, CFG, image_match=lambda a, b: False) == {}
    assert dup_check.junk_copies([1, 2], {2}, bj, texts, CFG, image_match=lambda a, b: True) == {2: 1}


def test_blank_pages_are_never_the_original():
    # 2026-12-22 (user: "Junk pages not blank and not short or short but visual - duplicates keep on").
    bj = {1: {"blank_junk_flag": "blank"}, 2: {"blank_junk_flag": "not_blank_junk"}}
    assert dup_check.junk_copies([1, 2], {2}, bj, {1: _t(FAX), 2: _t(FAX)}, CFG) == {}


def test_a_short_visual_junk_page_takes_part():
    # The short-page rule skips visual pages, so a short visual Junk page has no is_short vote.
    bj = {1: {"blank_junk_flag": "junk", "junk_subtype": "Visual"}, 2: {"blank_junk_flag": "not_blank_junk"}}
    texts = {1: _t("chart image label"), 2: _t("chart image label")}
    assert dup_check.junk_copies([1, 2], {2}, bj, texts, CFG, image_match=lambda a, b: True) == {2: 1}
