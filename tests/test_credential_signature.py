"""2026-12-01 (user): no Electronic Signature, but provider credentials read with a score over 0.8 --
at the bottom of the page they are the provider signature, elsewhere still the signature at most 80%."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.extraction.results import signature_fields  # noqa: E402

TOP = {"key": "Credential", "region": "line", "sentence": "Jane Roe, MD", "value": "MD", "provider_name": "Jane Roe",
       "score": 0.9, "accepted": True, "selected": True, "source": "rules", "box": [1537, 232, 1591, 267]}
BOTTOM = {**TOP, "selected": False, "box": [1569, 2060, 1616, 2091]}


def test_credentials_at_the_bottom_are_the_signature():
    out = signature_fields([], [], [TOP, BOTTOM], page_height=2200)
    assert out["signature_present"] and out["provider_name"] == "Jane Roe" and out["provider_credentials"] == "MD"
    assert out["source"] == "credentials_bottom" and out["confidence"] == 0.9 and out["region"] == "bottom"


def test_credentials_elsewhere_are_the_signature_at_most_80():
    out = signature_fields([], [], [TOP], page_height=2200)
    assert out["signature_present"] and out["source"] == "credentials" and out["confidence"] == 0.8


def test_near_misses():
    assert not signature_fields([], [], [{**BOTTOM, "score": 0.8}], page_height=2200)["signature_present"]  # not over 0.8
    assert not signature_fields([], [], [{**BOTTOM, "value": "RN"}], page_height=2200)["signature_present"]  # RN never
    assert not signature_fields([], [], [{**BOTTOM, "provider_name": ""}], page_height=2200)["signature_present"]
    # No page height: placed nowhere -> elsewhere, 80%.
    assert signature_fields([], [], [BOTTOM])["confidence"] == 0.8


def test_a_credentials_signature_is_a_signed_page(tmp_path, monkeypatch):
    """2026-12-01 (user): continuity and blank / junk read a credentials signature as signed too."""
    import csv

    from modules.continuity import signature

    path = tmp_path / "c_provider_signature.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["page_name", "signature_present", "source"])
        writer.writeheader()
        writer.writerows([{"page_name": "1.png", "signature_present": "y", "source": "rules"},
                          {"page_name": "2.png", "signature_present": "y", "source": "credentials_bottom"},
                          {"page_name": "3.png", "signature_present": "y", "source": "credentials"}])
    monkeypatch.setattr("common.db.paths.imaging_csv", lambda chart, name: path)
    assert signature.signed_page_names("c") == {"1.png", "2.png", "3.png"}
