"""common/llm_review.py: each page's and the chart's LLM review from llm_checks.csv rows. Made-up values."""
from __future__ import annotations

from common import llm_review

ROWS = [
    {"stage": "ocr_final2", "page": "1", "check": "readability", "case": "Q2", "sent": "yes", "agrees": "no",
     "llm_confidence": "0.9", "confidence": "0.85", "input_tokens": "800", "output_tokens": "40", "model": "m"},
    {"stage": "ocr_final2", "page": "2", "check": "readability", "case": "Q1", "sent": "yes", "agrees": "yes",
     "input_tokens": "700", "output_tokens": "30", "model": "m"},
    {"stage": "llm_final", "page": "2", "check": "dos", "case": "dos.low", "sent": "no",
     "not_sent_why": "budget", "model": ""},
]


def test_every_page_has_every_check_the_chart_ran():
    pages = llm_review.page_reviews(ROWS)
    assert pages["1"]["readability"]["llm_required"] == "yes" and pages["1"]["readability"]["agrees"] == "no"
    assert pages["1"]["readability"]["input_tokens"] == 800 and pages["1"]["readability"]["confidence"] == 0.85
    assert pages["1"]["dos"] == {"llm_required": "no"}
    assert pages["2"]["dos"]["sent"] == "no" and pages["2"]["dos"]["not_sent_why"] == "budget"
    assert pages["2"]["dos"]["cost"] is None and "3" not in pages


def test_the_chart_is_scored_per_check_and_in_total():
    chart = llm_review.chart_review(ROWS)
    assert chart["readability"]["sent"] == 2 and chart["readability"]["agrees"] == 1
    assert chart["readability"]["changed"] == 1 and chart["readability"]["agree_rate"] == 0.5
    assert chart["dos"]["not_sent"] == 1 and chart["dos"]["agree_rate"] is None
    assert chart["total"]["pages_flagged"] == 2 and chart["total"]["input_tokens"] == 1500
    assert llm_review.chart_review([]) == {}
