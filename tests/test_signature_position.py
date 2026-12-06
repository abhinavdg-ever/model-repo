"""2026-12-02 (user): a signature towards the middle of the page's text reads 90% of its value (2026-12-03)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.extraction.results import signature_fields, signature_in_place  # noqa: E402


def _sig(top, bottom):
    return {"key": "Electronically signed by", "value": "Jane Roe MD", "provider_name": "Jane Roe",
            "provider_credentials": "MD", "accepted": True, "selected": True, "score": 1.0,
            "model_score": 0.99, "box": [100, top, 900, bottom]}


def test_position():
    assert signature_in_place(_sig(100, 140), 1000, (50, 950)) is True    # top of the text
    assert signature_in_place(_sig(880, 920), 1000, (50, 950)) is True    # end of the text
    assert signature_in_place(_sig(480, 520), 1000, (50, 950)) is False   # middle of the text
    assert signature_in_place(_sig(480, 520), 1000, (50, 560)) is True    # end of a short page's text
    assert signature_in_place(_sig(250, 290), 1000, (50, 560)) is False   # middle of a short page's text
    assert signature_in_place(_sig(480, 520), 1000) is False              # no extent: the page height
    assert signature_in_place({"value": "x"}, 1000) is None


def test_middle_signature_is_marked_for_final_to_drop():
    """2026-12-05 (user): a signature in the middle of the page is dropped in Final; Extracted keeps it,
    marked mid_page, at its own confidence (no more x 0.90)."""
    mid = signature_fields([_sig(480, 520)], page_height=1000, text_bounds=(50, 950))
    end = signature_fields([_sig(880, 920)], page_height=1000, text_bounds=(50, 950))
    assert end["confidence"] > 0.95 and not end.get("mid_page")
    assert mid["signature_present"] and mid["mid_page"] is True
    assert all(s["mid_page"] for s in mid["signers"])
    assert mid["confidence"] == end["confidence"]


def test_page_never_read_still_has_a_low_confidence():
    """2026-12-03 (user): Key/Value Extract never read the page: Signature No at the backup (0.40)."""
    from modules.extraction.stage import page_signature

    fields = page_signature(None)
    assert fields["signature_present"] is False
    assert fields["confidence"] == 0.4
