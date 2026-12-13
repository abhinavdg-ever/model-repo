"""2026-12-09 (user): no Medium cap for a short page; 2026-12-13 (user): a page's value is its
features' 1-5 scores over 5 x features (confidenceScores.json)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "review-ui" / "backend"))

from app.services.chart_confidence import page_level  # noqa: E402

HIGH = {"member_name": 0.95, "member_dob": 0.95, "dos": 0.95, "blank_junk": 1.0, "page_type": 0.95,
        "codability": 0.95, "provider": 1.0, "orientation": 0.95}


def test_plain_page_is_high():
    assert page_level(HIGH, False)[0] == "high"


def test_a_short_page_keeps_its_average():
    assert page_level(HIGH, False, review_fields=["short_page"]) == page_level(HIGH, False)


def test_a_low_dos_scores_lower():
    # 2026-12-13 (user): a DOS of 70% scores 2 against 95%'s 5: three points off the page.
    from app.services.chart_confidence import metric_score

    _, plain, _ = page_level(HIGH, False)
    level, score, _ = page_level({**HIGH, "dos": 0.70}, False)
    drop = metric_score("dos", 0.95) - metric_score("dos", 0.70)
    assert drop > 0 and round((plain - score) * 30) == drop  # the most: 5 x 6 (two halves)


def test_blank_junk_scores_by_its_table():
    # 2026-12-13 (user): Blank / Junk 99%+ scores 5, 90-99% 4, below 2.
    _, at_99, _ = page_level({**HIGH, "blank_junk": 0.99}, False)
    _, at_96, _ = page_level({**HIGH, "blank_junk": 0.96}, False)
    _, at_80, _ = page_level({**HIGH, "blank_junk": 0.80}, False)
    assert round((at_99 - at_96) * 35) == 1 and round((at_96 - at_80) * 35) == 2


def test_short_pages_from_staging(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "core-pipeline"))
    from modules.imaging_final import stage as final

    votes = tmp_path / "blank_junk.json"
    votes.write_text(json.dumps({"pages": {"1.png": {"pass_2": {"short_page": True}},
                                           "2.png": {"pass_2": {"short_page": False}}, "3.png": {}}}), encoding="utf-8")
    import modules.blank_junk.stage as bj

    monkeypatch.setattr(bj, "votes_path", lambda chart: votes)
    assert final.short_pages("c") == {"1.png"}
