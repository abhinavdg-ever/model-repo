"""The Final DOS (core-pipeline modules/imaging_final/final_dos.py, 2026-12-03/04, user).
Made-up values."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))
from modules.imaging_final.final_dos import final_dos, selected_kv_dos  # noqa: E402

OWN = ("2026-02-12", "2026-02-12", 0.2)


def run(own=OWN, carried=("2026-01-30", "2026-01-30"), position="continue", kv=None):
    return final_dos(*own, carried_from=carried[0], carried_to=carried[1], position=position, kv=kv, not_found=0.9)


def kv(score, model, iso="2026-02-12"):
    return {"iso": iso, "score": score, "model_score": model}


def test_weak_selected_date_on_a_continuation_page_is_none():
    assert run(kv=kv(0.5, 0.4))[:3] == (None, None, 0.8)          # 1 - 0.20, at most 0.80
    assert run(position="last", kv=kv(0.9, 0.3))[:3] == (None, None, 0.73)


def test_first_page_keeps_it_with_the_model_score_cut_where_the_document_differs():
    assert run(position="first", kv=kv(0.5, 0.4))[:3] == ("2026-02-12", "2026-02-12", 0.36)


def test_selected_date_reads_its_model_score():
    assert run(carried=("2026-02-12", "2026-02-12"), kv=kv(0.95, 0.97))[2] == 0.97
    assert run(kv=kv(0.99, 0.99))[2] == pytest.approx(0.891)       # carried date differs: x 0.90


def test_no_own_date_is_none_not_the_documents_date():
    assert run(own=(None, None, None))[:3] == (None, None, pytest.approx(0.81))
    assert run(own=(None, None, None), carried=(None, None))[:3] == (None, None, 0.9)


def test_other_source_date_keeps_its_confidence():
    assert run(carried=(None, None), kv=kv(0.1, 0.1, iso="2026-03-01"))[:3] == ("2026-02-12", "2026-02-12", 0.2)


def test_selected_kv_row():
    rows = [{"value": "1/2/2026", "accepted": True, "selected": False},
            {"value": "05/01/2026", "accepted": True, "selected": True, "score": 0.8, "model_score": 0.0123}]
    assert selected_kv_dos(rows) == {"iso": "2026-05-01", "score": 0.8, "model_score": 0.0123}
    assert selected_kv_dos([]) is None



def test_imaging_final_raises_the_dos_confidence_to_the_floor():
    from modules import confidence as conf

    assert conf.floor() == 0.3 and conf.at_least_floor(0.017) == 0.3


def test_a_middle_page_far_from_the_first_pages_date_is_not_found():
    """2026-12-07 (user; 10 days since 2026-12-12): a middle page's date more than 10 days from the
    encounter's first page's DOS is Not Found; 10 days or less, first / last pages, and no first-page
    date keep it."""
    def at(position, first):
        return final_dos(*OWN, carried_from=None, carried_to=None, position=position, kv=None, not_found=0.9,
                         first_from=first)

    assert at("continue", "2026-02-01") == (None, None, 0.9, "far_from_first_page")  # 11 days
    assert at("continue", "2026-02-23")[:2] == (None, None)
    assert at("continue", "2026-02-02")[:2] == ("2026-02-12", "2026-02-12")  # 10 days
    for position in ("first", "last", "single", None):  # None: an Additional page
        assert at(position, "2025-01-01")[:2] == ("2026-02-12", "2026-02-12")
    # No first-page DOS (or flagged for LLM, an Additional page): the caller passes none.
    assert at("continue", None)[:2] == ("2026-02-12", "2026-02-12")


def test_a_middle_page_whose_date_is_not_the_first_pages_loses_confidence():
    """2026-12-12 (user): within 10 days but not the encounter's first page's date: x 0.80, at most
    0.80, in place of the carried-date cut; the same date, or a first / last page, keeps its own."""
    def at(position, first, own_conf=0.95):
        return final_dos("2026-02-12", None, own_conf, carried_from=first, carried_to=None, position=position,
                         kv=None, not_found=0.9, first_from=first)

    assert at("continue", "2026-02-10") == ("2026-02-12", "2026-02-12", 0.76, "extracted+differs_from_first_page")
    assert at("continue", "2026-02-10", 0.5)[2] == 0.4
    assert at("continue", "2026-02-12")[2:] == (0.95, "extracted")
    # A last page keeps rule 4's carried-date cut (x 0.90).
    assert at("last", "2026-02-10")[2:] == (0.855, "extracted+carried_differs")
