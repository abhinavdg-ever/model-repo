"""Provider signatures in a Progress Note encounter (2026-11-24, user): first / last page keep
theirs; a middle page's is kept at x 0.80; a middle lab / medication page's (2026-12-03, user: never
dropped) at x 0.80 x 0.90 (at most 0.90) unless in the last third of its text. Other encounters are unchanged. Made-up values."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace as V

import pytest

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "core-pipeline"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))

pytest.importorskip("psycopg", reason="imaging_final imports the db layer")
from modules.imaging_final.stage import progress_note_signatures  # noqa: E402


def _sig(name, confidence=0.9):
    return {"signature_present": True, "provider_name": name, "provider_credentials": "MD", "signers": None,
            "provider_version": 1, "provider_confidence": confidence}


def test_progress_note_middle_pages():
    sigs = {i: _sig(f"P{i}") for i in range(1, 7)}
    pn = lambda l2: V(page_type=f"Progress Note ({l2})", page_subtype=None)  # noqa: E731
    verdicts = {1: pn("CC/HPI"), 2: pn("Lab and Imaging Results"), 3: pn("Assessment and Plan"),
                4: pn("Medication List"), 5: pn("Physical Exam"), 6: pn("Signature")}
    classification = {5: {"page_type": "Lab Report", "page_subtype": None}}
    out = progress_note_signatures(sigs, {1: [1, 2, 3, 4, 5, 6]}, verdicts, classification)
    assert out[1] == sigs[1] and out[6] == sigs[6]                           # first / last page
    assert out[2]["provider_name"] == "P2" and out[2]["provider_confidence"] == 0.648  # lab results, x 0.90
    assert out[4]["provider_confidence"] == 0.648                             # medication list
    assert out[5]["provider_confidence"] == 0.648                             # its own type: Lab Report
    assert out[3]["provider_name"] == "P3" and out[3]["provider_confidence"] == 0.72  # kept, x 0.80
    assert sigs[3]["provider_confidence"] == 0.9                             # input untouched


def test_other_encounters_unchanged():
    sigs = {i: _sig(f"P{i}") for i in range(1, 4)}
    lab = V(page_type="Lab Report (Chemistry)", page_subtype=None)
    out = progress_note_signatures(sigs, {1: [1, 2, 3]}, {1: lab, 2: lab, 3: lab}, {})
    assert out == sigs


def test_sign_off_in_last_third_kept_and_last_full_page():
    """2026-12-03 (user): a lab / medication page's signature in the last third of its text reads
    x 0.80, elsewhere x 0.80 x 0.90; the last page that is not short keeps its signature as is."""
    sigs = {i: _sig(f"P{i}") for i in range(1, 7)}
    pn = lambda l2: V(page_type=f"Progress Note ({l2})", page_subtype=None)  # noqa: E731
    verdicts = {1: pn("CC/HPI"), 2: pn("Medication List"), 3: pn("Medication List"),
                4: pn("Lab and Imaging Results"), 5: pn("Lab and Imaging Results"), 6: pn("Signature")}
    positions = {2: 0.9, 3: 0.5, 4: None, 5: 0.3}
    out = progress_note_signatures(sigs, {1: [1, 2, 3, 4, 5, 6]}, verdicts, {}, positions=positions, short={6})
    assert out[2]["provider_name"] == "P2" and out[2]["provider_confidence"] == 0.72  # last third: kept
    assert out[3]["provider_name"] == "P3" and out[3]["provider_confidence"] == 0.648  # middle: x 0.90
    assert out[4]["provider_confidence"] == 0.648                                      # unknown: x 0.90
    assert out[5] == sigs[5]                       # the last page that is not short (page 6 is short)
    assert out[6] == sigs[6]


def test_signature_text_position():
    from modules.extraction.results import signature_row, text_position

    row = {"value": "Jane Roe MD", "provider_name": "Jane Roe", "accepted": True, "selected": True,
           "score": 1.0, "model_score": 0.99, "box": [100, 800, 900, 840]}
    assert signature_row([row]) is row
    assert abs(text_position(row, 1000, (20, 920)) - 0.8889) < 1e-3
    assert signature_row([], []) is None


def test_lab_signature_capped_at_90():
    sigs = {i: _sig(f"P{i}", 1.0) for i in range(1, 4)}
    pn = lambda l2: V(page_type=f"Progress Note ({l2})", page_subtype=None)  # noqa: E731
    out = progress_note_signatures(sigs, {1: [1, 2, 3]}, {1: pn("CC/HPI"), 2: pn("Medication List"), 3: pn("Signature")}, {},
                                   positions={2: 0.4})
    assert out[2]["provider_confidence"] == 0.72
