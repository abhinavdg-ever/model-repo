"""History (2026-11-19, user): chart confidence on the server (the confidenceLevel.ts rule) and
the admin Rerun's source / output folders."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))


def test_page_level_is_the_page_score_banded():
    """2026-11-30 (user): a page's value is its Page Score -- the average of the counted features
    (Member = the average of Name and DOB) -- and its level that score banded."""
    from app.services.chart_confidence import page_level

    high = {"member_name": 0.9, "member_dob": 0.95, "dos": 0.9, "page_type": 0.85}
    assert page_level(high, False)[:2] == ("high", round((0.925 + 0.9 + 0.85) / 3, 4))
    # 2026-12-01 (user): 5 points off for each feature below 75%.
    assert page_level({**high, "member_dob": 0.3}, False)[:2] == ("medium", round((0.6 + 0.9 + 0.85) / 3 - 0.05, 4))
    assert page_level({**high, "provider": 0.3}, False)[:2] == ("medium", round((0.925 + 0.9 + 0.85 + 0.3) / 4 - 0.05, 4))
    # Member not found reads 0.90: (0.9 + 0.3 + 0.2 + 0.3) / 4 = 0.425, less 3 x 5 points = 0.275, Low.
    assert page_level({"dos": 0.3, "page_type": 0.2, "provider": 0.3}, False)[:2] == ("low", 0.275)
    # Member ID is not a feature.
    assert page_level({**high, "member_id": 0.1}, False)[0] == "high"
    # Blank / junk page: only Blank / Junk and Codability count.
    assert page_level({"dos": 0.1, "blank_junk": 0.995}, True)[:2] == ("high", 0.995)
    assert page_level({"dos": 0.1, "blank_junk": 0.9, "codability": 0.6}, True)[:2] == ("medium", 0.65)  # 0.75 less 2 x 5 points (Blank / Junk under 95%, 2026-12-02)
    assert page_level({}, False) is None
    assert page_level('{"dos": 0.9}', False)[0] == "high"
    assert page_level({"blank_junk": 0.1, "codability": 0.1}, True)[1] == 0.2  # the floor


def test_chart_level_is_the_average_of_page_scores():
    """2026-11-30 (user): the chart's value is the average of its pages' scores, a critical page
    counting twice; its level that value banded."""
    from app.services.chart_confidence import chart_level

    out = chart_level([("high", 0.9, False)] * 3 + [("medium", 0.6, False)])
    assert (out["level"], out["value"]) == ("high", 0.825)
    assert chart_level([("high", 0.9, True), ("low", 0.3, False)])["value"] == 0.7  # (2 x 0.9 + 0.3) / 3
    assert chart_level([("low", 0.2, False)] * 4)["value"] == 0.2
    out = chart_level([None, ("medium", 0.6, False)])
    assert out["level"] == "medium" and out["counts"] == {"high": 0, "medium": 1, "low": 0}
    assert chart_level([])["level"] is None


def test_critical_page_types():
    from app.services.chart_confidence import is_critical, page_level

    assert is_critical("Discharge Summary") and is_critical("Operative Note (Surgery Report)")
    assert not is_critical("Progress Note") and not is_critical(None)
    assert page_level({"dos": 0.9}, False, None, "Discharge Summary")[2] is True


def test_rerun_source_cuts_the_chart_folder():
    from app.services.playground import rerun_source

    assert rerun_source("c1", ("box", "Raw_Input/Run1/Batch1/DEID_PNGs", "Processed/Run1/Batch1/c1")) == (
        "box", "Raw_Input/Run1/Batch1/DEID_PNGs", "Processed/Run1/Batch1")
    assert rerun_source("c1", ("box", "Raw_Input/R/B/DEID_PNGs/c1/", None)) == ("box", "Raw_Input/R/B/DEID_PNGs", "")
    assert rerun_source("c1", (None, "Raw/x", None), "default") == ("default", "Raw/x", "")
    assert rerun_source("c1", ("box", None, None)) is None
    assert rerun_source("c1", None) is None


def test_orientation_falls_back_to_the_measured_confidence():
    """2026-11-19 (user): Orientation's confidence is stage 1's measured one when the Final
    confidences lack it (as the frontend)."""
    from app.services.chart_confidence import page_level

    # DOS 0.9, member not found 0.90, orientation 0.3: the average, less 5 points (one under 75%).
    assert page_level({"dos": 0.9}, False, {"orientation": 0.3})[:2] == ("medium", round((0.9 + 0.9 + 0.3) / 3 - 0.05, 4))
    assert page_level({"dos": 0.9}, False, '{"orientation": 0.95}')[0] == "high"


def test_strict_features_and_member_not_found():
    """2026-11-23 (user): Blank / Junk, Provider and Orientation: High >= 95%, Low < 75%; a member
    Name / DOB with no confidence (not found) reads 80% in the member average."""
    from app.services.chart_confidence import band_for, page_level

    # 2026-11-24 (user): Blank / Junk and Provider High from 99%; Orientation stays at 95%.
    assert [band_for("blank_junk", v) for v in (0.99, 0.96, 0.7)] == ["high", "medium", "low"]
    assert [band_for("provider", v) for v in (0.995, 0.98, 0.74)] == ["high", "medium", "low"]
    assert band_for("orientation", 0.96) == "high"
    assert [band_for("dos", v) for v in (0.9, 0.6, 0.4)] == ["high", "medium", "low"]
    # name 0.96, DOB not found (0.90): member = 0.93, High.
    assert page_level({"member_name": 0.96, "dos": 0.9}, False)[0] == "high"
    # member (0.3 + 0.9) / 2 = 0.60 (under 75%: 5 points off): (0.6 + 0.9) / 2 - 0.05 = 0.70.
    assert page_level({"member_name": 0.3, "dos": 0.9}, False)[:2] == ("medium", 0.7)


def test_dos_is_high_from_75():
    """2026-11-23 (user): DOS High from 75%."""
    from app.services.chart_confidence import band_for

    assert [band_for("dos", v) for v in (0.76, 0.74, 0.49)] == ["high", "medium", "low"]
