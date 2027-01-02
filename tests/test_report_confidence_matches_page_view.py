"""2026-12-10 (user): the page confidence shown on top (the page view's data) and the Confidence
Analysis (the accuracy report's data) must match: the report reads each input as the page view does."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "review-ui" / "backend"))


def _flat(sql: str) -> str:
    return re.sub(r"\s+", " ", sql)


def test_page_type_and_dos_confidence_are_the_llms_where_it_answered():
    from app.services import accuracy_cache

    sql = _flat(accuracy_cache._PAGE_CONFIDENCE_INPUTS)
    view = _flat((ROOT / "review-ui/backend/app/store/postgres/repository.py").read_text(encoding="utf-8"))
    page_type = ("(CASE WHEN /*LLM*/TRUE AND to_jsonb(pc) ->> 'llm_method' = 'llm' "
                 "THEN (to_jsonb(pc) ->> 'llm_confidence')::numeric ELSE pc.confidence END)")
    dos = ("(CASE WHEN /*LLM*/TRUE AND to_jsonb(d) ->> 'llm_method' IN ('llm', 'not_found', 'rejected') "
           "THEN (to_jsonb(d) ->> 'llm_confidence')::numeric ELSE d.confidence END)")
    for expr in (page_type, dos):
        assert expr in sql and expr in view


def test_a_blank_or_junk_page_has_no_codability_of_its_own():
    source = (ROOT / "review-ui/backend/app/services/accuracy_cache.py").read_text(encoding="utf-8")
    assert 'in ("blank", "junk"):' in source and "is_codeable = None" in source


def test_history_scores_a_page_as_the_browser_does():
    # 2026-12-10 (user): the History list's chart confidence is the one shown inside the chart.
    from app.services.chart_confidence import view_page_level

    # No Final row: the stage's own confidences, as rawValue falls back to them.
    level = view_page_level({"blankOrJunk": "No", "pageTypeConfidence": 0.9, "blankJunkConfidence": 0.99,
                             "dosConfidence": 0.8, "dosFrom": "2024-01-02"})
    from app.services.chart_confidence import metric_score

    points = 0.5 * metric_score("page_type", 0.9) + metric_score("blank_junk", 0.99) + metric_score("dos", 0.8)
    assert level[1] == round(points / 12.5, 4) and level[2] is False
    # A Final member name not found reads what the pipeline stored for it (2027-01-02).
    final = {"hasFinal": True, "finalConfidences": {"member_name": 0.4, "member_dob": 0.8}, "finalMemberName": "Not Found",
             "finalMemberDob": "1950-01-01", "finalDosFrom": "Not Found"}
    # 2027-01-02 (user: "let the algo/rerun handle that"): a Not Found field reads what the pipeline stored (here 0.4),
    # the member the average, at most 0.79 with one field Not Found.
    assert view_page_level(final)[1] == round((metric_score("member", 0.6) + metric_score("dos", 0.9)) / 10, 4)
    # A Blank / Junk page counts Blank / Junk and Codability only; an Invoice page counts everything.
    junk = {"blankOrJunk": "Yes (Junk)", "pageType": "Junk", "blankJunkConfidence": 0.99, "dosConfidence": 0.1}
    assert view_page_level(junk)[1] == 1.0  # Blank / Junk 0.99 -> 5
    assert view_page_level({**junk, "pageType": "Invoice"})[1] < 0.99


def test_the_report_sends_the_pages_without_ground_truth_for_the_chart_confidence():
    # 2026-12-10 (user: the analysis' chart confidence counts all pages, like the bar).
    from app.core.schemas import ImagingPageResult
    from app.services.accuracy_cache import _other_pages

    scored = [ImagingPageResult(pageNumber=1, fileName="1.jpg")]
    every = [{"fileName": "1.JPG", "pageNumber": 1}, {"fileName": "2.jpg", "pageNumber": 2, "hasFinal": True,
                                                       "finalConfidences": {"blank_junk": 0.99}}]
    other = _other_pages(every, scored)
    assert [p.fileName for p in other] == ["2.jpg"] and other[0].finalConfidences == {"blank_junk": 0.99}
    view = (ROOT / "review-ui/frontend/src/accuracy.ts").read_text(encoding="utf-8")
    assert "chartConfidence([...(doc.pages ?? []), ...confidencePages]" in view
