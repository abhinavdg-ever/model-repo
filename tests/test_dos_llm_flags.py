"""2026-12-13 (user, chart 65247852_55368231 page 21): two different dates each scored above 0.80 --
the date near the note's main section wins over the patient banner's; the confidence is cut by the
score gap; the page is flagged D7 and always sent to the LLM."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.dos import dos_logic  # noqa: E402
from modules.dos.dos_logic import kv_page_date, llm_flags, profile, strong_penalty  # noqa: E402


def _row(iso, key, sentence, model, selected=False):
    return {"iso": iso, "iso_to": "", "raw": iso, "sentence": sentence, "tier": "service", "keyword": key,
            "confidence": model, "model_scored": True, "rule_score": 0.8, "kv_confidence": model,
            "selected": selected}


ROWS = [_row("2025-03-17", "Date of Service", "Summary A Date of Service: 3/17/2025 1:12 PM", 0.9284, selected=True),
        _row("2025-03-12", "Encounter Date", "DOB: 12/15/1964 Encounter Date: 03/12/2025 MRN: 71929341", 0.9755)]


def test_the_main_section_date_beats_the_banner():
    found = kv_page_date(ROWS, "other")
    assert found.dos_from == "2025-03-17"
    assert found.strong_rivals == 1 and abs(found.strong_gap - 0.0471) < 1e-3


def test_confidence_is_cut_by_the_gap_and_flagged():
    found = kv_page_date(ROWS, "other")
    assert found.reported < 0.9284 * 0.75
    codes = [f["code"] for f in llm_flags("", found, ROWS, "other", profile())]
    assert "D7" in codes


def test_penalty_rises_with_the_gap():
    assert strong_penalty(0.0) == 0.60
    assert strong_penalty(0.05) < strong_penalty(0.15) < 1.0
    assert strong_penalty(0.5) == 1.0


def test_one_strong_date_no_flag():
    rows = [ROWS[0], {**ROWS[1], "confidence": 0.5, "kv_confidence": 0.5}]
    found = kv_page_date(rows, "other")
    assert found.dos_from == "2025-03-17" and not found.strong_rivals
    assert "D7" not in [f["code"] for f in llm_flags("", found, rows, "other", profile())]


def test_banner_line():
    assert dos_logic.banner_line(ROWS[1]) and not dos_logic.banner_line(ROWS[0])


def test_sticky_header_dates_last():
    """2026-12-13 (user): a sticky header date is taken only when the page has no other date."""
    kv = {"1.png": [dict(ROWS[1], region="header"), _row("2025-03-10", "Visit Date", "Visit Date: 03/10/2025", 0.7)],
          "2.png": [dict(ROWS[1], region="header")]}
    dos_logic.mark_sticky(kv)
    assert kv["1.png"][0].get("sticky") and not kv["1.png"][1].get("sticky")
    assert kv_page_date(kv["1.png"], "other").dos_from == "2025-03-10"   # the page's own date first
    assert kv_page_date(kv["2.png"], "other").dos_from == "2025-03-12"   # only the sticky one: taken


def test_a_header_line_repeated_on_three_pages_is_sticky():
    line = "Johnson Timothy Visit 03/01/2025"
    kv = {f"{i}.png": [_row("2025-03-01", "Visit", line, 0.9) | {"region": "header"}] for i in range(3)}
    kv["0.png"].append(_row("2025-03-05", "Date of Service", "Date of Service: 03/05/2025", 0.6) | {"region": "body"})
    dos_logic.mark_sticky(kv)
    assert kv_page_date(kv["0.png"], "other").dos_from == "2025-03-05"
