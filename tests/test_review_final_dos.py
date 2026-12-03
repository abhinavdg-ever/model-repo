"""review-ui's Final DOS (services/final_dos.py, 2026-12-03/04, user)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))

from app.services.final_dos import derive_final_dos, iso_date, selected_kv_dos  # noqa: E402

BASE = {
    "dosFrom": "2026-02-12", "dosTo": "2026-02-12", "dosConfidence": 0.2,
    "finalDosFrom": "2026-01-30", "finalDosTo": "2026-01-30",
    "finalConfidences": {"dos": 0.95}, "documentPosition": "continue",
}


def derive(**changes):
    return derive_final_dos({**BASE, **changes})


def test_weak_selected_date_on_continuation_page_is_not_found():
    out = derive(dosKvSelected={"date": "02/12/2026", "score": 0.5, "modelScore": 0.4})
    assert (out["finalDosFrom"], out["finalDosTo"]) == ("Not Found", "Not Found")
    assert out["finalConfidences"]["dos"] == 0.8  # 1 - 0.20, at most 0.80
    assert out["finalDosDerived"] is True


def test_weak_selected_date_on_first_page_kept_with_model_score_cut():
    out = derive(documentPosition="first", dosKvSelected={"date": "2026-02-12", "score": 0.5, "modelScore": 0.4})
    assert out["finalDosFrom"] == "2026-02-12"
    assert out["finalConfidences"]["dos"] == 0.36  # model 0.40 x 0.90: the pipeline's Final differs


def test_selected_date_same_as_pipeline_final_reads_model_score():
    out = derive(finalDosFrom="2026-02-12", finalDosTo="2026-02-12",
                 dosKvSelected={"date": "2026-02-12", "score": 0.95, "modelScore": 0.97})
    assert out["finalDosFrom"] == "2026-02-12"
    assert out["finalConfidences"]["dos"] == 0.97


def test_pipeline_final_differs_caps_at_90():
    out = derive(dosKvSelected={"date": "2026-02-12", "score": 0.99, "modelScore": 0.99})
    assert out["finalConfidences"]["dos"] == 0.891


def test_no_extracted_date_final_is_not_found_not_the_document_date():
    out = derive(dosFrom=None, dosTo=None)
    assert out["finalDosFrom"] is None and out["finalDosTo"] is None
    assert out["finalConfidences"]["dos"] == pytest.approx(0.81)  # Not Found 0.90 x 0.90


def test_other_source_date_keeps_its_own_confidence():
    out = derive(finalDosFrom="2026-02-12", finalDosTo="2026-02-12",
                 dosKvSelected={"date": "2026-03-01", "score": 0.1, "modelScore": 0.1})
    assert out["finalDosFrom"] == "2026-02-12"
    assert out["finalConfidences"]["dos"] == 0.2


def test_selected_kv_row_and_dates():
    rows = [{"value": "1/2/2026", "accepted": True, "selected": False, "score": 0.9},
            {"value": "05/01/2026", "accepted": True, "selected": True, "score": 0.8, "model_score": 0.0123}]
    assert selected_kv_dos(rows) == {"date": "05/01/2026", "score": 0.8, "modelScore": 0.0123}
    assert iso_date("05/01/26") == "2026-05-01"
    assert iso_date("Feb 12, 2026") == "2026-02-12"
    assert iso_date("Not Found") is None and iso_date("2222-02-02") is None
