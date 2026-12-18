"""2026-12-18 (user: "how are we getting dates in 1979? ... DOS can't be less than 2015", then "put 2020 then", "Lets do 2015 and make it Not Found"):
a date before the DOS floor year (dos_canon old_dates.floor_year) is never a date of service."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.dos.dos_logic import below_floor, profile  # noqa: E402
from modules.imaging_final.final_dos import final_dos  # noqa: E402


def test_the_floor_is_2015():
    # "Lets do 2015 and make it Not Found".
    assert profile().floor_year == 2015
    assert below_floor("1979-01-02") and below_floor("2014-12-31")
    assert not below_floor("2015-01-01") and not below_floor(None) and not below_floor("")


def test_final_drops_a_date_before_the_floor():
    got = final_dos("1979-01-02", None, 0.9, carried_from=None, carried_to=None, position="first", kv=None, not_found=0.5)
    assert got[0] is None and got[2] == 0.5
    got = final_dos("2024-03-15", None, 0.9, carried_from=None, carried_to=None, position="first", kv=None, not_found=0.5)
    assert got[0] == "2024-03-15"


def test_the_llm_cannot_give_a_date_before_the_floor():
    from modules.llm_assist.stage import dos_answer

    page = "Patient DOB 01/02/1979\nDate of Service: 01/02/1979"
    got = dos_answer({"dos_from": "1979-01-02", "candidate": None, "confidence": 0.9}, None, None, None, [], page)
    assert got is not None and "refused" in got
