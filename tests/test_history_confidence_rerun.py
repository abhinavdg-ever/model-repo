"""History (2026-11-19, user): chart confidence on the server (the confidenceLevel.ts rule) and
the admin Rerun's source / output folders."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))


def _expected(values, only_bj=False):
    """The page's (level, value) by the rule, from the score tables (member = its Name / DOB
    average; a missing member or DOS reads 0.90)."""
    from app.services.chart_confidence import HIGH_AT, LOW_BELOW, metric_score, metric_weight

    v = dict(values)
    if only_bj:
        v = {k: v[k] for k in ("blank_junk", "codability") if k in v}
    else:
        names = [v.pop(k) for k in ("member_name", "member_dob") if k in v]
        v.pop("member_id", None)
        v["member"] = (sum(names) + 0.9 * (2 - len(names))) / 2 if names else 0.9
        v.setdefault("dos", 0.9)
    scores = {k: metric_score(k, x) for k, x in v.items()}
    score = round(sum(metric_weight(k) * s for k, s in scores.items()) / (5 * sum(metric_weight(k) for k in v)), 4)
    lowest = min(scores.values())  # 2026-12-13 (user): Very High / High (capped 0.89) / Medium (0.79) / Low (0.59)
    if score >= 0.9 and lowest >= 4:
        return "high", score
    if score >= HIGH_AT:
        return "high", min(score, 0.89)
    if score >= LOW_BELOW and lowest >= 2:
        return "medium", min(score, 0.79)
    return "low", min(score, 0.59)


def test_page_level_is_the_scores_over_the_most():
    """2026-12-13 (user): each feature scored 1-5 through its own five ranges (confidenceScores.json),
    the page's value the sum over 5 x features, banded (High 0.90+ with every score 4+, Medium 0.60+ with none at 1)."""
    from app.services.chart_confidence import page_level

    best = {"member_name": 0.96, "member_dob": 0.97, "dos": 0.96, "page_type": 0.85, "codability": 0.9,
            "provider": 0.995, "orientation": 0.99, "blank_junk": 0.995}
    assert page_level(best, False)[:2] == ("high", 1.0) == _expected(best)
    for change in ({"dos": 0.5}, {"page_type": 0.45, "provider": 0.3}, {"member_id": 0.1}):
        assert page_level({**best, **change}, False)[:2] == _expected({**best, **change})
    low = {"dos": 0.3, "page_type": 0.2, "provider": 0.3}
    assert page_level(low, False)[:2] == _expected(low) and page_level(low, False)[0] == "low"
    # Blank / junk page: only Blank / Junk and Codability count.
    assert page_level({"dos": 0.1, "blank_junk": 0.995}, True)[:2] == ("high", 1.0)
    assert page_level({"dos": 0.1, "blank_junk": 0.9, "codability": 0.6}, True)[:2] == _expected(
        {"blank_junk": 0.9, "codability": 0.6}, only_bj=True)
    assert page_level({"blank_junk": 0.1, "codability": 0.1}, True)[:2] == ("low", 0.2)
    assert page_level({}, False) is None
    assert page_level('{"dos": 0.96}', False)[:2] == _expected({"dos": 0.96})


def test_chart_level_is_the_average_of_page_scores():
    """2026-11-30 (user): the chart's value is the average of its pages' scores, a critical page
    counting twice; its level that value banded (the page zones)."""
    from app.services.chart_confidence import chart_level

    out = chart_level([("high", 0.95, False)] * 3 + [("medium", 0.6, False)])
    assert (out["level"], out["value"]) == ("high", 0.8625)  # High from 80% (2026-12-13)
    assert chart_level([("high", 1.0, False)] * 2)["level"] == "high"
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

    assert page_level({"dos": 0.9}, False, {"orientation": 0.3})[:2] == _expected({"dos": 0.9, "orientation": 0.3})
    assert page_level({"dos": 0.9}, False, '{"orientation": 0.95}')[:2] == _expected({"dos": 0.9, "orientation": 0.95})
    assert page_level({"dos": 0.9}, False, {"orientation": 0.3}) != page_level({"dos": 0.9}, False, {"orientation": 0.95})


def test_feature_levels_follow_their_scores():
    """2026-12-13 (user): every metric has its own five ranges; a level is its score's -- High 5,
    Medium 4 / 3, Low 2 / 1."""
    from app.services.chart_confidence import METRIC_SCORES, band_for, metric_score

    for key, rows in METRIC_SCORES.items():
        assert [score for _, score in rows] == [5, 4, 3, 2, 1], key
        assert metric_score(key, 1.0) == 5 and metric_score(key, 0.0) == 1
    assert [band_for("blank_junk", v) for v in (0.995, 0.96, 0.7)] == ["high", "medium", "low"]
    assert [metric_score("dos", v) for v in (0.96, 0.92, 0.85, 0.6, 0.4)] == [5, 4, 3, 2, 1]


def test_the_score_tables_are_one_file_in_both_places():
    """2026-12-13: the frontend and backend read the same confidenceScores.json."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "review-ui"
    assert (root / "frontend/src/confidenceScores.json").read_bytes() == (root / "backend/app/data/confidenceScores.json").read_bytes()


def test_page_type_and_codability_weigh_half():
    # 2026-12-13 (user: "a weight of 0.5 and 0.5 to page type and codability").
    from app.services.chart_confidence import metric_weight, page_level

    assert (metric_weight("page_type"), metric_weight("codability"), metric_weight("dos")) == (0.5, 0.5, 1.0)
    # DOS 5 (weight 1), member not found 4 (1), Page Type 1 (0.5): (5 + 4 + 0.5) / (5 x 2.5) = 0.76.
    # 0.76 with a metric at 1: Low, capped at 59% (2026-12-13, user).
    assert page_level({"dos": 0.96, "page_type": 0.1}, False)[:2] == ("low", 0.59)
    assert page_level({"dos": 0.96, "page_type": 0.55}, False)[:2] == ("high", 0.84)


def test_page_buckets_and_caps():
    """2026-12-13 (user): Very High 27+ / 30 with every metric 4+; High 24+ capped 89%; Medium 18+ with
    no metric at 1 capped 79%; Low the rest capped 59%."""
    from app.services.chart_confidence import page_bucket

    assert page_bucket(0.93, 4) == ("high", True, 0.93)
    assert page_bucket(0.93, 3) == ("high", False, 0.89)
    assert page_bucket(0.82, 1) == ("high", False, 0.82)
    assert page_bucket(0.70, 2) == ("medium", False, 0.70)
    assert page_bucket(0.85 - 0.1, 1) == ("low", False, 0.59)
    assert page_bucket(0.55, 5) == ("low", False, 0.55)
