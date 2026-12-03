"""Provider signatures in a Progress Note document (2026-12-03, user; the 2026-11-24 drop undone):
nothing is dropped; the first page, the last page and the last page that is not short keep theirs;
every other page reads x 0.90. Other documents are unchanged. Made-up values."""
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
    out = progress_note_signatures(sigs, {1: [1, 2, 3, 4, 5, 6]}, verdicts, short={6})
    assert out[1] == sigs[1] and out[6] == sigs[6]                    # first / last page
    assert out[5] == sigs[5]                                          # the last page that is not short
    for pid in (2, 3, 4):                                             # lab / medication kept too
        assert out[pid]["provider_name"] == f"P{pid}" and out[pid]["signature_present"] is True
        assert out[pid]["provider_confidence"] == 0.81                # x 0.90
    assert sigs[3]["provider_confidence"] == 0.9                      # input untouched


def test_other_documents_unchanged():
    sigs = {i: _sig(f"P{i}") for i in range(1, 4)}
    lab = V(page_type="Lab Report (Chemistry)", page_subtype=None)
    out = progress_note_signatures(sigs, {1: [1, 2, 3]}, {1: lab, 2: lab, 3: lab})
    assert out == sigs
