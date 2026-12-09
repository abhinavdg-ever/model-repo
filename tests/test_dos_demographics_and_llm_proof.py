"""2026-12-09 (user): a Demographics page keeps a DOS only above 0.80; the LLM changes a DOS only with
specific proof (a DOS key in the page body, never the running header's print stamp)."""
import sys

from conftest import LIB

DOS = str(LIB / "dos")
if DOS not in sys.path:
    sys.path.insert(0, DOS)

from dos_logic import detect_dos_per_page  # noqa: E402

from modules.llm_assist import stage  # noqa: E402


def _kv(iso, score):
    return {"iso": iso, "iso_to": "", "raw": iso, "sentence": f"Date of Service: {iso}", "tier": "service",
            "keyword": "Date of Service", "confidence": score, "model_scored": True, "rule_score": 0.8}


def _page(score, family):
    text = "===== 1.jpg =====\nPatient information\n"
    return detect_dos_per_page(text, kv_dates={"1.jpg": [_kv("2024-10-07", score)]}, page_families={"1.jpg": family})[0]


def test_demographics_drops_a_low_probability_date():
    assert not _page(0.6, "Demographics")["dos_from_iso"]
    assert _page(0.95, "Demographics")["dos_from_iso"] == "2024-10-07"
    assert _page(0.6, "Progress Note")["dos_from_iso"] == "2024-10-07"


PAGE = ("7/10/25, 2:30 PM Patient chart - Patient: Rodriguez\nASSESSMENT\nClinical signs\nPLAN\n"
        "Visit and evaluation\nQuality of care\nhttps://static.example.com 4/6")


def test_llm_dos_change_needs_proof_not_the_header_stamp():
    got = stage.dos_answer({"dos_from": "2025-07-10", "confidence": 0.9}, "2024-10-07", None, 0.6, [], PAGE)
    assert got == {"no_proof": "no proof given (a date of service key and its line)"}
    stamp = {"dos_from": "2025-07-10", "confidence": 0.9,
             "proof": {"key": "Patient chart", "line": "7/10/25, 2:30 PM Patient chart - Patient: Rodriguez"}}
    # Refused: "Patient chart" is no date-of-service key (2026-12-09), and its line is the header.
    why = stage.dos_answer(stamp, "2024-10-07", None, 0.6, [], PAGE)["no_proof"]
    assert "header" in why or "not a date-of-service key" in why
    body = PAGE.replace("Visit and evaluation", "Visit and evaluation\nDate of Service: 10/08/2024")
    proved = {"dos_from": "2024-10-08", "confidence": 0.9, "proof": {"key": "Date of Service", "line": "Date of Service: 10/08/2024"}}
    got = stage.dos_answer(proved, "2024-10-07", None, 0.6, [], body)
    assert got["from"] == "2024-10-08" and not got["agrees"]
    kept = stage.dos_answer({"dos_from": "2024-10-07", "confidence": 0.9}, "2024-10-07", None, 0.6, [], PAGE)
    assert kept["agrees"]  # keeping the Extracted DOS needs no proof


def test_provider_signed_only_from_the_current_page():
    answer = {"signed": True, "provider_name": "Hai Pham", "credentials": "DPM", "position": "end", "confidence": 0.88}
    continuation = "ASSESSMENT\nSEEN BY Hai Pham DPM\nPLAN\nVisit and evaluation"
    assert stage.provider_answer(answer, continuation, False, None, 0.6) is None
    signed_page = continuation + "\nElectronically signed by Hai Pham DPM at 07/04/2024"
    assert stage.provider_answer(answer, signed_page, False, None, 0.6)["signed"] is True
