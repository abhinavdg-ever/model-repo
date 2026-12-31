"""2026-12-31 (user): a page took 'Disch' while 'SERVICE DATE/TIME: <date>' was read cleanly, and
'Date of Service 1.10.2025' gave no date. A key naming the date of service stays accepted over the
model's rejection; dates with dots for slashes are read (four-digit year only)."""
from __future__ import annotations

import pandas as pd

from modules.extraction.dos.extract import DosHit
from modules.extraction.pipeline import DocumentResult, PageResult, apply_model_selection
from modules.extraction.util.dates import canonical_date, find_dates


def _row(key, tier, value, accepted=True):
    return DosHit(key=key, region="body", sentence="", tier=tier, value=value, dos_from=value, dos_to=value,
                  score=0.9, accepted=accepted)


def _apply(rows, model):
    page = PageResult(page={"pageNumber": 1, "fileName": "1.png"}, page_w=1000, page_h=1000, hits=[],
                      rows={"dos": rows})
    log = pd.DataFrame([{"page_number": "1", "file_name": "1.png", "field": "dos", "is_placeholder": "0",
                         "model_accepted": a, "model_selected": s, "model_level": "", "model_score": "0.5"}
                        for a, s in model])
    apply_model_selection(DocumentResult(record_id="R", pages=[page], time_seconds=0.0), log)
    return {r.key: r.accepted for r in rows}


def test_a_service_key_the_model_rejected_stays_accepted():
    rows = [_row("Service Date/Time", "service", "1/10/2025"), _row("Disch", "discharge", "1/10/2025"),
            _row("Reg Dt/Tm", "service", "1/10/2025")]
    got = _apply(rows, [("0", "0"), ("1", "1"), ("0", "0")])
    assert got == {"Service Date/Time": True, "Disch": True, "Reg Dt/Tm": False}
    assert "service key kept" in rows[0].note


def test_a_service_key_the_rules_rejected_is_not_revived():
    rows = [_row("Date of Service", "service", "1/10/2025", accepted=False), _row("Disch", "discharge", "1/10/2025")]
    assert _apply(rows, [("0", "0"), ("1", "1")]) == {"Date of Service": False, "Disch": True}


def test_dotted_dates_need_a_four_digit_year():
    def read(text):
        return [canonical_date(m.group(1)) for m in find_dates(text)]

    assert read("Date of Service 1.10.2025") == ["2025-01-10"]
    assert read("on 01.10.2025.") == ["2025-01-10"]
    for text in ("version 10.2.3", "1.10.25", "1.1.10.2025", "2.5.2025.1"):
        assert read(text) == [], text


def _final(rows_in):
    return {pid: {"dos_from": d, "dos_to": d, "dos_source": "page", "encounter_type": et, "confidences": {"dos": 0.9}}
            for pid, (d, et) in rows_in.items()}


def test_key_tier_reads_the_key_that_gave_the_date():
    from modules.imaging_final.final_dos import key_tier

    row = {"dates": [{"date_of_service_from": "2025-01-10", "source_keyword": "Disch"},
                     {"date_of_service_from": "2025-01-11", "source_keyword": "Service Date/Time"}]}
    assert key_tier(row, "2025-01-10") == "discharge"
    assert key_tier(row, "2025-01-11") == "service"
    assert key_tier({"dates": [{"date_of_service_from": "2025-01-10", "source_keyword": ""}]}, "2025-01-10") is None


def test_admit_discharge_only_in_an_inpatient_encounter():
    from modules.imaging_final.final_dos import encounter_key_rules

    rows = _final({1: ("2025-01-10", "outpatient_f2f"), 2: ("2025-01-10", "inpatient"), 3: ("2025-01-10", None)})
    counts = encounter_key_rules(rows, [[1], [2], [3]], {1: "discharge", 2: "discharge", 3: "admit"},
                                 {p: "2025-01-10" for p in rows}, llm_kept=set(), no_document_rules=set(), not_found=0.6)
    assert [rows[p]["dos_from"] for p in (1, 2, 3)] == [None, "2025-01-10", None]
    assert rows[1]["confidences"]["dos"] == 0.6 and counts["stay_key_not_inpatient"] == 2


def test_only_the_first_keyed_page_of_an_encounter_keeps_its_date():
    from modules.imaging_final.final_dos import encounter_key_rules

    rows = _final({p: ("2025-01-10", "outpatient_f2f") for p in (1, 2, 3, 4, 5)})
    tiers = {1: None, 2: "service", 3: "weak", 4: None, 5: "service"}  # 1, 4: signature dates
    counts = encounter_key_rules(rows, [[1, 2, 3, 4, 5]], tiers, {p: "2025-01-10" for p in rows},
                                 llm_kept={5}, no_document_rules=set(), not_found=0.6)
    assert [bool(rows[p]["dos_from"]) for p in (1, 2, 3, 4, 5)] == [True, True, False, True, True]
    assert counts["later_keyed_page"] == 1
