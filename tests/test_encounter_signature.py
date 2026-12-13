"""One signature per encounter in Final (2026-12-09, user: "final has to choose only 1 signature to
survive - either the last page or note end one whichever is later or if not found the first one top
one")."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.imaging_final import encounter_signature  # noqa: E402


def _rows(signed_pages, pages=(1, 2, 3, 4)):
    return {pid: {"blank_junk_flag": "not_blank_junk", "page_type": "Progress Note", "page_subtype": "Others",
                  "signature_present": pid in signed_pages, "provider_name": "A B" if pid in signed_pages else None}
            for pid in pages}


def _kept(signed_pages, note_end=None):
    rows = _rows(signed_pages)
    continuity = {note_end: {"is_note_end": True}} if note_end else {}
    encounter_signature.apply(rows, {1: [1, 2, 3, 4]}, continuity)
    return [pid for pid, row in rows.items() if row["signature_present"]]


def test_the_last_page_wins_when_it_is_later_than_the_note_end():
    assert _kept({1, 2, 3, 4}, note_end=3) == [4]


def test_the_note_end_when_the_last_page_is_unsigned():
    assert _kept({1, 2, 3}, note_end=3) == [3]


def test_the_first_page_when_neither_end_is_signed():
    assert _kept({1}, note_end=3) == [1]
    # Page 2 is far from the end of a 6-page encounter: the first page.
    rows = _rows({1, 2}, pages=(1, 2, 3, 4, 5, 6))
    encounter_signature.apply(rows, {1: [1, 2, 3, 4, 5, 6]}, {6: {"is_note_end": True}})
    assert [pid for pid, row in rows.items() if row["signature_present"]] == [1]


def test_an_unsigned_end_takes_the_first_signature_from_the_back_within_one_page():
    # 2026-12-13 (user; 52759284_47616517 page 7, signed mid-page, a superbill after it): from the back,
    # the first signed page within one page of the note-end page or of the last page (rule 2b), after
    # the end and the first page ("1) Note, End 2) First 3) then backwards middle").
    assert _kept({2}, note_end=3) == [2]
    assert _kept({2, 3}) == [3]  # no note end: page 3 is next to the last page (4)
    assert _kept({1, 2}, note_end=3) == [1]  # a signed first page comes before a middle page
    assert _kept({2}) == []  # two pages from the last page, no note end


def test_a_mid_page_signature_that_is_the_only_one_comes_back():
    rows = _rows({3})
    rows[3]["signers"] = [{"name": "A B", "mid_page": True}]
    rows[3]["confidences"] = {"provider": 0.97}
    counts = encounter_signature.apply(rows, {1: [1, 2, 3, 4]}, {})
    assert rows[3]["signature_present"] and rows[3]["provider_name"] == "A B"
    assert rows[3]["confidences"]["provider"] == 0.97 and rows[3]["page_subtype"] == "Signature"
    assert counts["kept_near_end"] == 1 and counts["unsigned_short_note"] == 0


def _apply(signed_pages, pages=(1, 2, 3, 4), note_end=None):
    rows = _rows(signed_pages, pages)
    continuity = {note_end: {"is_note_end": True}} if note_end else {}
    counts = encounter_signature.apply(rows, {1: list(pages)}, continuity)
    return rows, counts


def test_the_sign_page_is_the_page_whose_signature_survived():
    # 2026-12-11 (user: "every encounter should have exactly one sign. End first, first next")
    rows, _ = _apply({1}, note_end=3)
    assert [pid for pid, row in rows.items() if row["page_subtype"] == "Signature"] == [1]
    rows, _ = _apply({1, 4}, note_end=3)
    assert [pid for pid, row in rows.items() if row["page_subtype"] == "Signature"] == [4]


def test_a_short_unsigned_progress_note_encounter_keeps_its_codability_while_rule_7_is_on_hold():
    # 2026-12-13 (user: "Progress Note not being codable basis signature - put that condition on hold").
    rows, counts = _apply(set(), pages=(1, 2, 3, 4, 5), note_end=5)
    assert counts["unsigned_short_note"] == 0
    assert all(r.get("codability_rule") != "unsigned_short_note" for r in rows.values())


def test_a_short_unsigned_progress_note_encounter_is_non_codable_and_stays_a_progress_note(monkeypatch):
    # 2026-12-11 (user: "upto 5"); 2026-12-13 (user: "Progress Note becoming Summary on no sign - Undo -
    # Keep it Progress Note. Make that encounter Non Codable"). Rule 7 switched back on.
    from modules.imaging_final import encounter_signature

    monkeypatch.setattr(encounter_signature, "_unsigned_short_settings", lambda: {"enabled": True, "max_pages": 5})
    rows, counts = _apply(set(), pages=(1, 2, 3, 4, 5), note_end=5)
    assert counts["unsigned_short_note"] == 1
    assert all(r["page_type"] == "Progress Note" and r["codability"] == "Non-Codable"
               and r["codability_rule"] == "unsigned_short_note" for r in rows.values())
    assert all(r["page_subtype"] != "Summary" for r in rows.values())


def test_a_long_or_signed_note_stays_a_progress_note():
    rows, counts = _apply(set(), pages=(1, 2, 3, 4, 5, 6), note_end=6)
    assert counts["unsigned_short_note"] == 0 and rows[6]["page_subtype"] == "Signature"
    # A signature anywhere (here mid-encounter, dropped by the one-per-encounter rule) keeps it a note.
    rows, counts = _apply({2}, note_end=4)
    assert counts["unsigned_short_note"] == 0 and rows[1]["page_type"] == "Progress Note"


def test_final_turning_codability_round_reads_the_flipped_confidence():
    # 2026-12-13 (user: "if Codable is being made non codable by final or changed - confidence of 99.5%
    # doesn't make sense").
    from modules.imaging_final import chart_codability

    rows = {1: {"codability": "Non-Codable", "confidences": {"codability": 0.995}},
            2: {"codability": "Codable", "confidences": {"codability": 0.995}},
            3: {"codability": "Codable", "blank_junk_flag": "junk", "confidences": {"codability": 0.99}}}
    classification = {1: {"classification_category": "codeable"}, 2: {"classification_category": "codeable"},
                      3: {"classification_category": "non_codeable"}}
    assert chart_codability.flipped_confidence(rows, classification) == 1
    low = {1: {"codability": "Non-Codable", "confidences": {"codability": 0.45}}}
    chart_codability.flipped_confidence(low, {1: {"classification_category": "codeable"}})
    assert low[1]["confidences"]["codability"] == 0.30  # never under the floor
    assert rows[1]["confidences"]["codability"] == 0.695  # 30 points off
    assert rows[2]["confidences"]["codability"] == 0.995 and rows[3]["confidences"]["codability"] == 0.99



def test_progress_note_is_codable_for_now():
    # 2026-12-13 (user: "Progress Note codable irrespective of encounter and sign for now").
    from modules.imaging_final.stage import _progress_note_always_codable

    assert _progress_note_always_codable() is True
