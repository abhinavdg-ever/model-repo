"""2026-12-09 (user: "don't cap it at 79% ... keep the raw % of the 7 average, penalised for lower
than x"): no Medium cap for a short page or a DOS below 75% (2026-12-02 to 12-09); a field below 75%
loses 5 points, Blank / Junk from below 95%."""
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


def test_a_low_dos_is_penalised_not_capped():
    _, plain, _ = page_level(HIGH, False)
    level, score, _ = page_level({**HIGH, "dos": 0.70}, False)
    # the average drops by (0.95 - 0.70) / 7 and the DOS below 75% costs 5 points -- no 79% cap
    assert level == "high" and score == round(plain - 0.25 / 7 - 0.05, 4)


def test_blank_junk_penalised_below_95():
    _, at_96, _ = page_level({**HIGH, "blank_junk": 0.96}, False)
    _, at_94, _ = page_level({**HIGH, "blank_junk": 0.94}, False)
    assert round(at_96 - at_94, 4) > 0.05


def test_short_pages_from_staging(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "core-pipeline"))
    from modules.imaging_final import stage as final

    votes = tmp_path / "blank_junk.json"
    votes.write_text(json.dumps({"pages": {"1.png": {"pass_2": {"short_page": True}},
                                           "2.png": {"pass_2": {"short_page": False}}, "3.png": {}}}), encoding="utf-8")
    import modules.blank_junk.stage as bj

    monkeypatch.setattr(bj, "votes_path", lambda chart: votes)
    assert final.short_pages("c") == {"1.png"}
