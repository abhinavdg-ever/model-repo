"""2026-12-02 (user): a short page, or a DOS below 75%, is never High (at most 79%); Blank / Junk is
penalised from below 95%."""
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


def test_short_page_is_at_most_medium():
    level, score, _ = page_level(HIGH, False, review_fields=["short_page"])
    assert level == "medium" and score == 0.79


def test_low_dos_caps_at_medium():
    level, score, _ = page_level({**HIGH, "dos": 0.70}, False)
    assert level == "medium" and score <= 0.79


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
