"""KV extractor rules that need no model: page numbers, member ids, signer credentials."""
from __future__ import annotations

from modules.extraction.electronic_signature.extract import split_name_designation
from modules.extraction.member_id.extract import _id_pieces, accept
from modules.extraction.member_name.extract import _ADDRESS
from modules.extraction.page_no.extract import _INLINE_SLASH, extract_page
from modules.extraction.util.geometry import words_from_page

PAGE_W, PAGE_H = 1000, 1000


def _page(*lines: tuple[float, str]) -> list:
    """Words laid out left to right, one line per (y, text)."""
    words = []
    for y, text in lines:
        x = 50.0
        for part in text.split():
            right = x + 12 * len(part)
            words.append({"content": part, "polygon": [x, y, right, y, right, y + 14, x, y + 14]})
            x = right + 8
    return words_from_page({"words": words, "width": PAGE_W, "height": PAGE_H})


def _page_numbers(*lines: tuple[float, str]) -> list[str]:
    return sorted(hit.value for hit in extract_page(_page(*lines), PAGE_H))


class TestPageNo:
    def test_a_slash_pair_inside_a_date_is_not_a_page(self):
        assert _INLINE_SLASH.search("Order date/time: 07/11/24 1432") is None
        assert _INLINE_SLASH.search("6/6-6/20/2024: mBCG x 3") is None
        assert _INLINE_SLASH.search("Smith, John 2/5").group(0) == "2/5"

    def test_a_page_word_label_beats_an_inline_pair_in_the_other_band(self):
        values = _page_numbers((20, "MRN: 023466 Dose 1/3"), (500, "body text"), (970, "Pg 2 of 10"))
        assert values == ["Pg 2 of 10"]

    def test_n_of_m_beats_a_slash_pair(self):
        values = _page_numbers((20, "MRN: 023466 Dose 3/3"), (500, "body text"), (970, "Smith 6 of 10"))
        assert values == ["6 of 10"]

    def test_an_inline_page_counts_when_nothing_else_does(self):
        assert _page_numbers((20, "Smith, John 01/02/2024 2 of 5"), (500, "body text")) == ["2 of 5"]


class TestMemberId:
    def test_an_id_glued_to_its_key_is_read(self):
        assert [value for value, _, _ in _id_pieces("MRN:88234.0")] == ["88234.0"]
        assert [value for value, _, _ in _id_pieces("(ID #718,")] == ["718"]

    def test_a_decimal_mrn_is_an_id_but_a_short_decimal_is_not(self):
        assert accept("88234.0") == "88234.0"
        assert accept("3.14") == ""


class TestSignature:
    def test_the_credential_is_split_out_wherever_it_sits(self):
        assert split_name_designation("LAUBERT CNP, MATTHEW") == ("LAUBERT MATTHEW", "CNP")
        assert split_name_designation("Reilly, Thomas J MD") == ("Reilly, Thomas J", "MD")


class TestMemberNameEdgeLine:
    def test_a_street_address_is_not_a_demographic_strip(self):
        assert _ADDRESS.search("MF Lab 800 E. DAWSON TYLER 1612 TX 75701 USA")
        assert not _ADDRESS.search("Patient: Smith, John DOB: 01/02/1950 MRN: 023466")


def _dos_row(key: str, tier: str, value: str):
    from modules.extraction.dos.extract import DosHit

    return DosHit(key=key, region="body", sentence="", tier=tier, value=value,
                  dos_from=value, dos_to=value, score=0.9, accepted=True)


def test_lab_dos_collected_then_received_then_printed():
    from modules.extraction.dos.extract import mark_selected
    from modules.extraction.util.keys import load_key_tiers

    tiers = load_key_tiers("dos")
    assert tiers["collection date"] == "collected"
    assert tiers["date received"] == "received"
    assert tiers["printed"] == "printed"

    def chosen(*rows):
        return [row.key for row in mark_selected(list(rows)) if row.selected]

    collected = _dos_row("Collection Date", "collected", "10/01/2024")
    received = _dos_row("Received", "received", "10/02/2024")
    printed = _dos_row("Printed", "printed", "10/05/2024")
    order = _dos_row("Order Date", "service", "09/30/2024")
    assert chosen(printed, received, collected, order) == ["Collection Date"]
    # 2026-12-09 (Extraction drop): a 'Date of Service' key beats the Collection date.
    assert chosen(_dos_row("Collection Date", "collected", "10/01/2024"), _dos_row("Order Date", "service", "09/30/2024"),
                  _dos_row("Date of Service", "service", "09/29/2024")) == ["Date of Service"]
    received, printed = _dos_row("Received", "received", "10/02/2024"), _dos_row("Printed", "printed", "10/05/2024")
    assert chosen(printed, received) == ["Received"]
    weak, printed = _dos_row("Report Date", "weak", "10/04/2024"), _dos_row("Printed", "printed", "10/05/2024")
    assert chosen(printed, weak) == ["Report Date"]
    assert chosen(_dos_row("Printed", "printed", "10/05/2024")) == ["Printed"]


class TestSpacedSlashDates:
    """'DATE: 05 / 20 / 2025' on a printed form (chart 67992303_56072120 p7)."""

    def test_the_date_is_found_and_normalised(self):
        from modules.extraction.util.dates import canonical_date, find_date_ranges, find_dates, normalize_date

        found = [m.group(1) for m in find_dates("DATE: 05 / 20 / 2025 FACILITY: GREENVALLEY")]
        assert found == ["05 / 20 / 2025"]
        assert normalize_date(found[0]) == "05/20/2025" and canonical_date(found[0]) == "2025-05-20"
        # Not dates: a spaced '-' (the range separator) and a blood pressure.
        assert find_dates("1 - 2 - 2024") == [] and find_dates("BP 120 / 80") == []
        assert [(m.group(1), m.group(2)) for m in find_date_ranges("01/02/2024 - 01/05/2024")] == [
            ("01/02/2024", "01/05/2024")
        ]

    def test_the_ocr_words_are_merged_into_one_date(self):
        words = _page((100, "DATE: 05 / 20 / 2025 FACILITY"), (200, "BP 120 / 80"))
        assert [word.content for word in words] == ["DATE:", "05/20/2025", "FACILITY", "BP", "120", "/", "80"]

    def test_the_kv_rules_read_it_like_any_other_date(self):
        from modules.extraction.dos.extract import extract_page
        from modules.extraction.util.keys import KeyHit

        def rows(text):
            words = _page((100, text))
            key = words[0]
            hit = KeyHit(field="dos", key="DATE:", word_indexes=[key.index], box=key.box, weak=True,
                         region="header", trusted=True, value_words=words[1:],
                         value_text=" ".join(word.content for word in words[1:]))
            return [row for row in extract_page([hit], words, PAGE_H) if row.accepted]

        (spaced,), (plain,) = rows("DATE: 05 / 20 / 2025"), rows("DATE: 05/20/2025")
        assert (spaced.value, spaced.score) == ("05/20/2025", plain.score)

    def test_the_edge_label_rule_reads_it_like_any_other_date(self):
        import modules.dos.stage  # noqa: F401  — puts dos/ on sys.path
        from dos_logic import detect_dos_per_page

        hit = detect_dos_per_page("===== 7.png =====\nDate of Service: 05 / 20 / 2025\n")[0]
        plain = detect_dos_per_page("===== 7.png =====\nDate of Service: 05/20/2025\n")[0]
        assert hit["dos_from_iso"] == "2025-05-20" and hit["confidence"] == plain["confidence"]


def test_a_spaces_only_date_is_never_read():
    from modules.extraction.util.dates import find_dates

    assert find_dates("Date: 06 12 24") == [] and find_dates("WBC 10 12 20") == []


def test_dos_has_two_states_kv_then_edge():
    import modules.dos.stage as stage
    from dos_logic import detect_dos_per_page

    assert stage.DOS_COLS[-1] == "source"
    edge_page = "===== 1.png =====\nVisit Date: 03/01/2024\n"
    kv = {"1.png": [{"iso": "2024-07-01", "tier": "service", "keyword": "DOS", "confidence": 0.31}]}
    sources = [
        detect_dos_per_page(edge_page, kv_dates=kv)[0],
        detect_dos_per_page(edge_page)[0],
        detect_dos_per_page("===== 1.png =====\nno date\n")[0],
    ]
    assert [(h.get("page_source") or "none", h["confidence"]) for h in sources] == [
        # The model's score; an edge label (rules only) a backup; no date: no confidence (2026-11-14).
        ("kv", 0.31), ("edge", 0.6), ("none", None)]  # label backup 60% (2026-11-20)


def test_dictation_and_transcription_dates_are_never_an_edge_dos_or_a_range():
    import modules.dos.stage  # noqa: F401
    from dos_logic import detect_dos_per_page

    def dos(text):
        hit = detect_dos_per_page(f"===== 1.png =====\nNote.\n{text}\n")[0]
        return hit["dos_from_iso"], hit["dos_to_iso"]

    assert dos("DOS: 03/01/2024\nD: 03/01/2024 T: 03/04/2024") == ("2024-03-01", "2024-03-01")
    assert dos("Date of Service: 03/01/2024 - T: 03/04/2024") == ("2024-03-01", "2024-03-01")
    # Not an edge date; an "other" page takes it only as its last resort.
    assert dos("Visit Date DT: 03/04/2024") == ("2024-03-04", "2024-03-04")
    assert dos("D: 03/01/2024 T: 03/04/2024") == ("2024-03-01", "2024-03-01")
    # Real ranges are unchanged.
    assert dos("Date of Service: 03/01/2024 - 03/04/2024") == ("2024-03-01", "2024-03-04")
    assert dos("Admission Date: 03/01/2024 Discharge Date: 03/04/2024") == ("2024-03-01", "2024-03-04")


def test_the_model_takes_its_best_dos_at_any_score():
    from modules.extraction.util import config

    assert config.SELECT_THRESHOLDS["dos"] == 0.0


def test_a_print_date_is_never_a_dos():
    from modules.extraction.dos.extract import extract_page
    from modules.extraction.util.keys import find_key_hits

    words = _page((500, "Print Date: 03/01/2024 Visit Date: 02/27/2024"))
    rows = extract_page(find_key_hits(words, PAGE_W, PAGE_H), words, PAGE_H)
    printed = [row for row in rows if row.tier == "printed"]
    assert printed and not any(row.accepted for row in printed)
    assert [row.value for row in rows if row.accepted] == ["02/27/2024"]


DISCHARGE, LAB = "Discharge Summary", "Lab Report"


def _dos_page(text, candidates=None, l1=""):
    import modules.dos.stage  # noqa: F401
    from dos_logic import detect_dos_per_page

    hit = detect_dos_per_page(f"===== 1.png =====\n{text}\n",
                              kv_dates={"1.png": candidates} if candidates else None,
                              page_families={"1.png": l1})[0]
    return hit["dos_from_iso"], hit["dos_to_iso"], hit["page_source"], hit["confidence"]


def _kv(iso, tier, score, keyword=""):
    return {"iso": iso, "tier": tier, "confidence": score, "keyword": keyword or tier, "model_scored": True}


class TestDischargeDocuments:
    """The page kind is its classification L1: Discharge Summary pairs Admit with Discharge."""

    STAY = [_kv("2024-02-01", "admit", 0.7, "Admit Date"), _kv("2024-02-05", "discharge", 0.9, "Discharge Date")]
    VISIT = [_kv("2024-02-03", "service", 0.8, "Visit Date")]

    def test_admit_and_discharge_take_priority_over_the_visit_date(self):
        assert _dos_page("Doing well.", self.VISIT + self.STAY, DISCHARGE) == (
            "2024-02-01", "2024-02-05", "admit_discharge", 0.7)  # both ends must be right: the weaker

    def test_a_discharge_date_pairs_with_an_edge_admit_label(self):
        assert _dos_page("Admission Date: 02/01/2024\nDoing well.", self.STAY[1:], DISCHARGE)[:3] == (
            "2024-02-01", "2024-02-05", "admit_discharge")

    def test_one_side_alone_is_both_ends(self):
        assert _dos_page("Doing well.", self.STAY[:1], DISCHARGE)[:2] == ("2024-02-01", "2024-02-01")

    def test_edge_labels_fill_in_without_kv(self):
        assert _dos_page("Admission Date: 02/01/2024 Discharge Date: 02/05/2024", l1=DISCHARGE) == (
            "2024-02-01", "2024-02-05", "admit_discharge", 0.6)  # edge labels: a label backup, 60%

    def test_discharge_wording_without_the_l1_is_not_a_discharge_page(self):
        assert _dos_page("DISCHARGE SUMMARY\nDoing well.", self.VISIT + self.STAY)[:3] == (
            "2024-02-03", "2024-02-03", "kv")

    def test_a_discharge_page_without_a_stay_takes_its_service_date(self):
        assert _dos_page("Doing well.", self.VISIT, DISCHARGE)[:3] == ("2024-02-03", "2024-02-03", "kv")

    def test_a_discharge_before_the_admit_is_ignored(self):
        stay = [_kv("2024-02-05", "admit", 0.6), _kv("2024-02-01", "discharge", 0.6)]
        assert _dos_page("Doing well.", stay, DISCHARGE)[:2] == ("2024-02-05", "2024-02-05")


class TestPrintedNeverDos:
    def test_an_accepted_print_date_from_old_staging_is_dropped(self):
        # Staging from before the extractor rejected print keys: 'Printed On' accepted, alone.
        assert _dos_page("Office visit.", [_kv("2025-10-30", "printed", 0.9, "Printed On")])[2] == ""

    def test_the_visit_date_wins_over_a_higher_scored_print_date(self):
        assert _dos_page("Office visit.", [_kv("2025-10-30", "printed", 0.95, "Printed On"),
                                          _kv("2024-03-28", "service", 0.4, "Office Visit on")])[0] == "2024-03-28"

    def test_a_keyless_date_equal_to_the_print_date_is_dropped(self):
        assert _dos_page("Office visit.", [_kv("2025-10-30", "printed", 0.0, "Printed On"),
                                          _kv("2025-10-30", "keyless", 0.9, "No Key Footer"),
                                          _kv("2024-06-03", "keyless", 0.5, "No Key Header")])[0] == "2024-06-03"

    FOOTER = "Office visit.\nMRN: 023466 Printed: 10/30/20258:10 AMPg 5 of 17"

    def test_a_print_date_glued_to_its_time_is_found_on_the_page(self):
        from dos_logic import print_dates

        assert print_dates(self.FOOTER) == {"2025-10-30"}
        assert print_dates("Print Date - Oct 30, 2025") == {"2025-10-30"}
        assert print_dates("Printed by J Doe on 10/30/2025") == {"2025-10-30"}
        assert print_dates("Date of Service: 03/01/2024") == set()

    def test_the_print_key_read_nothing_but_its_date_comes_back_keyless(self):
        # 53688890: the print key read no value (the date is glued to the time), so the
        # extractor's keyless footer date was the print date. Never a DOS, any tier.
        for tier, key in (("keyless", "No Key Footer"), ("weak", "Date"), ("service", "Encounter")):
            assert _dos_page(self.FOOTER, [_kv("2025-10-30", tier, 0.9, key)])[2] == "", tier

    def test_a_print_date_is_never_an_edge_or_dictated_date(self):
        assert _dos_page("Visit Date: 10/30/2025\nbody\nPrinted: 10/30/2025")[2] == ""
        assert _dos_page("Note.\nD: 10/30/2025\nPrinted: 10/30/2025")[2] == ""

    def test_the_visit_date_survives_next_to_a_print_date(self):
        assert _dos_page(self.FOOTER, [_kv("2025-10-30", "keyless", 0.9, "No Key Footer"),
                                       _kv("2024-03-28", "service", 0.4, "Office Visit on")])[0] == "2024-03-28"


class TestKvPriority:
    def test_a_service_date_beats_a_higher_scored_weak_date_at_any_score(self):
        assert _dos_page("Office visit.", [_kv("2024-03-01", "weak", 0.95, "Date"),
                                          _kv("2024-03-02", "service", 0.20, "Date of Service")])[:4] == (
            "2024-03-02", "2024-03-02", "kv", 0.3)  # 2026-11-20: the winning row's own (0.20 -> floor 0.30), no flip

    def test_a_weak_date_needs_a_score_above_0_3(self):
        assert _dos_page("Office visit.", [_kv("2024-03-01", "weak", 0.3, "Date")])[2] == ""
        assert _dos_page("Office visit.", [_kv("2024-03-01", "weak", 0.3, "Date"),
                                          _kv("2024-03-02", "keyless", 0.1, "No Key Header")])[0] == "2024-03-02"
        assert _dos_page("Office visit.", [_kv("2024-03-01", "weak", 0.31, "dt")])[0] == "2024-03-01"

    def test_within_a_group_the_model_score_decides(self):
        assert _dos_page("Office visit.", [_kv("2024-03-01", "service", 0.3), _kv("2024-03-02", "service", 0.7)])[0] == "2024-03-02"

    def test_lab_collection_then_received_then_report_then_service_then_weak(self):
        lab = [_kv("2024-04-05", "weak", 0.9, "Date"), _kv("2024-04-01", "service", 0.9),
               _kv("2024-04-04", "weak", 0.9, "Report Date"), _kv("2024-04-03", "received", 0.9),
               _kv("2024-04-02", "collected", 0.7)]
        assert _dos_page("Results", lab, LAB)[0] == "2024-04-02"
        assert _dos_page("Results", lab[:4], LAB)[0] == "2024-04-03"
        assert _dos_page("Results", lab[:3], LAB)[0] == "2024-04-04"
        assert _dos_page("Results", lab[:2], LAB)[0] == "2024-04-01"
        assert _dos_page("Results", lab[:1], LAB)[0] == "2024-04-05"

    def test_lab_report_date_after_received_before_service(self):
        lab = [_kv("2024-04-01", "service", 0.9), _kv("2024-04-04", "weak", 0.6, "Report Date"),
               _kv("2024-04-03", "received", 0.9)]
        assert _dos_page("Results", lab, LAB)[0] == "2024-04-03"
        assert _dos_page("Results", lab[:2], LAB)[0] == "2024-04-04"
        # On other pages Report Date is an ordinary weak key: the service date wins.
        assert _dos_page("Note", lab[:2])[0] == "2024-04-01"

    def test_other_pages_end_with_the_admit_discharge_pair(self):
        stay = [_kv("2024-02-01", "admit", 0.7, "Admit Date"), _kv("2024-02-05", "discharge", 0.9, "Discharge Date")]
        assert _dos_page("Doing well.", stay)[:3] == ("2024-02-01", "2024-02-05", "admit_discharge")
        assert _dos_page("Doing well.", stay + [_kv("2024-01-20", "keyless", 0.2, "No Key Header")])[0] == "2024-01-20"
        # Lab pages keep it as their last backup too.
        assert _dos_page("Doing well.", stay, LAB)[:3] == ("2024-02-01", "2024-02-05", "admit_discharge")

    def test_other_pages_service_before_collection(self):
        assert _dos_page("Note", [_kv("2024-04-02", "collected", 0.9), _kv("2024-04-01", "service", 0.6)])[0] == "2024-04-01"

    def test_dt_and_dd_are_the_last_weak_keys_then_keyless(self):
        dates = [_kv("2024-05-01", "keyless", 0.95, "No Key Header"), _kv("2024-05-02", "weak", 0.9, "dt"),
                 _kv("2024-05-03", "weak", 0.9, "DD"), _kv("2024-05-04", "weak", 0.6, "Date")]
        assert _dos_page("Note", dates)[0] == "2024-05-04"
        assert _dos_page("Note", dates[:3])[0] == "2024-05-02"
        assert _dos_page("Note", dates[:1])[0] == "2024-05-01"

    def test_other_pages_end_with_dictation_then_transcription(self):
        assert _dos_page("Note.\nT: 03/04/2024 D: 03/01/2024")[:4] == ("2024-03-01", "2024-03-01", "dictation", 0.6)
        assert _dos_page("Note.\nTranscribed: 03/04/2024")[0] == "2024-03-04"
        # A real date wins; a lab or discharge page never uses them.
        assert _dos_page("Note.\nD: 03/01/2024", [_kv("2024-02-27", "weak", 0.6)])[2] == "kv"
        assert _dos_page("Results\nD: 03/01/2024", l1=LAB)[2] == ""


def test_staged_best_by_tier():
    from modules.extraction.staging import StagedPage

    rows = [
        {"value": "2/1/24", "tier": "admit", "rule_accepted": True, "model_score": 0.2},
        {"value": "2/3/24", "tier": "service", "rule_accepted": True, "model_score": 0.9},
    ]
    page = StagedPage("1.png", {"fields": {"dos": rows}})
    assert page.best("dos")["value"] == "2/3/24"
    assert page.best("dos", tier="admit")["value"] == "2/1/24"
    assert page.best("dos", tier="discharge") is None


class TestDosOtherTime:
    """2026-11-02 (Extraction drop): a key or date that says another time than this visit is
    never the DOS, and an admit + discharge pair beats every other date."""

    @staticmethod
    def _rows(text: str, key_words: int):
        from modules.extraction.dos.extract import extract_page
        from modules.extraction.util.keys import KeyHit

        words = _page((100, text))
        start = next(i for i, w in enumerate(words) if w.content.rstrip(":").casefold() in {"visit", "date"})
        key = words[start: start + key_words]
        hit = KeyHit(field="dos", key=" ".join(w.content.rstrip(":") for w in key), word_indexes=[w.index for w in key],
                     box=key[0].box, weak=False, region="header", trusted=True,
                     value_words=words[start + key_words:],
                     value_text=" ".join(w.content for w in words[start + key_words:]))
        return [row for row in extract_page([hit], words, PAGE_H) if row.accepted]

    def test_a_last_or_next_visit_date_is_not_the_dos(self):
        assert [r.value for r in self._rows("Visit Date: 06/12/2024", 2)] == ["06/12/2024"]
        assert self._rows("Last Visit Date: 06/12/2024", 2) == []
        assert self._rows("Next Visit Date: 07/01/2025", 2) == []

    def test_an_admit_discharge_pair_beats_a_service_date(self):
        from modules.extraction.dos.extract import mark_selected

        rows = [_dos_row("Date of Service", "service", "09/20/2024"), _dos_row("Admit Date", "admit", "09/21/2024"),
                _dos_row("Discharge Date", "discharge", "09/25/2024")]
        assert [r.key for r in mark_selected(rows) if r.selected] == ["Admit Date", "Discharge Date"]

    def test_the_pair_is_kept_after_the_model_pick(self):
        import pandas as pd

        from modules.extraction.dos.extract import pair_admit_discharge

        log = pd.DataFrame([
            {"field": "dos", "record_id": "r", "file_name": "1.png", "page_number": 1, "is_placeholder": 0,
             "rule_accepted": 1, "value": v, "detail": t, "model_score": s, "model_selected": m, "model_accepted": m}
            for v, t, s, m in (("09/20/2024", "service", 0.9, "1"), ("09/21/2024", "admit", 0.4, "0"),
                               ("09/25/2024", "discharge", 0.3, "0"))])
        out = pair_admit_discharge(log)
        assert list(out["model_selected"]) == ["0", "1", "1"]


def test_two_keys_reading_the_same_member_id_keep_one():
    """2026-11-03 (user): 'Acct #' and 'Account No' reading the same ID are one ID."""
    from modules.extraction.member_id.extract import IdHit, one_per_value

    a = IdHit(key="Acct #", region="header", sentence="", value="23-4567", score=0.8, accepted=True, selected=True)
    b = IdHit(key="Account No", region="body", sentence="", value="234567", score=0.9, accepted=True, selected=True)
    c = IdHit(key="MRN", region="body", sentence="", value="998877", score=0.7, accepted=True, selected=True)
    one_per_value([a, b, c])
    assert (a.selected, b.selected, c.selected) == (True, False, True)  # header wins; MRN differs


def test_review_ui_lists_each_member_id_value_once():
    import sys
    sys.path.insert(0, "review-ui/backend")
    from app.services.extraction_review import member_id_rows, member_id_text

    rows = [{"key": "Acct #", "value": "23-4567", "score": 0.95, "selected": True, "accepted": True},
            {"key": "Account No", "value": "234567", "score": 0.97, "selected": True, "accepted": True},
            {"key": "MRN", "value": "998877", "score": 0.96, "selected": True, "accepted": True}]
    assert member_id_text(member_id_rows(rows)) == "Account No: 234567\nMRN: 998877"


def test_member_id_keys_read_in_capitals_and_manual_review_sees_every_id():
    import sys
    sys.path.insert(0, "review-ui/backend")
    from app.services.excel_compare.database_algo import all_member_ids
    from app.services.excel_compare.field_comparator import _values_match
    from app.services.extraction_review import display_key

    assert display_key("id #") == "ID #" and display_key("mrn") == "MRN"
    rows = [{"key": "MRN", "value": "998877", "accepted": True, "selected": True},
            {"key": "Acct #", "value": "23-4567", "accepted": True, "selected": True},
            {"key": "Account No", "value": "23 4567", "accepted": True, "selected": True}]
    shown = all_member_ids("998877", rows)
    assert shown.split(" | ")[0] == "998877" and len(shown.split(" | ")) == 2
    assert _values_match("Member ID", "234567", shown, "234567", shown)



def test_a_member_id_with_a_00_suffix_is_the_same_id():
    """2026-11-10 (user): 968645600-00 = 968645600 = 96864560000."""
    import sys
    sys.path.insert(0, "review-ui/backend")
    from app.services.excel_compare.database_algo import all_member_ids
    from app.services.excel_compare.normalizer import identifiers_match

    rows = [{"key": "Member ID", "value": "968645600-00", "accepted": True, "selected": True},
            {"key": "ID", "value": "96864560000", "accepted": True, "selected": True},
            {"key": "Acct", "value": "96864560001", "accepted": True, "selected": True}]
    assert all_member_ids("968645600", rows) == "968645600 | 96864560001"
    assert identifiers_match("968645600", "968645600-00")
    assert identifiers_match("96864560000", "968645600")
    assert not identifiers_match("968645600", "96864560001")
    assert not identifiers_match("1200", "12")

def test_the_word_provider_is_not_part_of_a_provider_name():
    from modules.names import trim_provider_name

    assert trim_provider_name("Provider Dianne Kreptowski") == "Dianne Kreptowski"
    assert trim_provider_name("Providence Smith") == "Providence Smith"


def test_local_mode_manual_review_reads_every_staged_member_id(tmp_path):
    import json
    import sys
    sys.path.insert(0, "review-ui/backend")
    from app.core.schemas import ImagingDocumentResponse, ImagingPageResult
    from app.services.excel_compare.database_algo import with_every_member_id

    staging = tmp_path / "chart1" / "staging"
    staging.mkdir(parents=True)
    rows = [{"key": "MRN", "value": "998877", "accepted": True, "selected": True},
            {"key": "Acct #", "value": "23-4567", "accepted": True, "selected": True}]
    (staging / "extraction.json").write_text(json.dumps({"pages": {"1.jpg": {"fields": {"member_id": rows}}}}), encoding="utf-8")
    doc = ImagingDocumentResponse.model_construct(pages=[ImagingPageResult(pageNumber=1, fileName="1.jpg", memberId="998877")])
    out = with_every_member_id(doc, tmp_path, "chart1")
    assert out.pages[0].memberId == "998877 | 23-4567"
    assert with_every_member_id(doc, tmp_path, "missing").pages[0].memberId == "998877"


def test_member_id_key_colon_is_not_doubled():
    import sys
    sys.path.insert(0, "review-ui/backend")
    from app.services.extraction_review import display_key, member_id_text

    assert display_key("Account Number:") == "Account Number"
    assert member_id_text([{"key": "Account Number:", "value": "36403"}]) == "Account Number: 36403"


def test_a_registration_heading_alone_is_not_patient_registration():
    """2026-11-03 (user): the MMSE's REGISTRATION section made a page Patient Registration."""
    import json

    from modules.page_classify import leaf_canon

    data = json.loads(leaf_canon.PATH.read_text(encoding="utf-8"))
    deciding = [t.casefold() for t in data["nodes"]["Administrative > Patient Registration"]["deciding"]]
    assert "registration" not in deciding and "patient registration" in deciding


class TestExtractionDrop20261103:
    """Rules from the 2026-11-03 Extraction drop."""

    def test_a_system_code_on_an_id_is_dropped(self):
        from modules.extraction.member_id.extract import _id_token

        assert _id_token("3502776450(EV)") == "3502776450"

    def test_a_bare_ten_digit_number_is_an_id_but_a_printed_phone_is_not(self):
        from modules.extraction.member_id.extract import _PHONE

        assert not _PHONE.match("3502262043")
        assert _PHONE.match("(330) 376-7416") and _PHONE.match("330-376-7416")

    def test_a_number_after_a_phone_label_is_not_an_id(self):
        from modules.extraction.member_id.extract import nearest

        assert nearest("MRN Phone: 5055493103", (0, 3))[0] == ""

    def test_role_words_are_never_part_of_a_name(self):
        from modules.extraction.util.names import is_not_name

        assert is_not_name("Provider") and is_not_name("ATTENDING") and is_not_name("Physician:")
        assert not is_not_name("Smith")

    def test_provider_initial_contact_time_is_a_service_key(self):
        from modules.extraction.util.keys import load_key_tiers

        assert load_key_tiers("dos")["provider initial contact time"] == "service"


def test_encounter_id_is_not_a_member_id_key():
    """2026-11-04 (user): 'Encounter ID' is not read as the member ID."""
    from modules.extraction.util.keys import load_key_blocklist

    before, _after = load_key_blocklist("member_id")["id"]
    assert "encounter" in before


def test_a_long_letters_prefix_is_not_part_of_the_member_id():
    """2026-11-05 (user): a letters-only prefix of 5 or more is removed."""
    from modules.extraction.member_id.extract import accept

    assert accept("MEMBERID123456") == "123456"
    assert accept("PATIENT-00123") == "00123"
    assert accept("EMA20577880") == "EMA20577880"  # 3 letters: kept
    assert accept("ABCD1234") == "ABCD1234"  # 4 letters: kept
    assert accept("MEDICARE") == ""  # letters only: no ID


class TestExtractionDrop20261105:
    """DOS rules from the 2026-11-05 Extraction drop."""

    def test_date_time_of_service_is_a_service_key(self):
        from modules.extraction.util.keys import load_key_tiers

        assert load_key_tiers("dos")["date/time of service"] == "service"

    def test_encounter_info_is_weak_and_reads_along_its_line(self):
        from modules.extraction.dos import extract as dos
        from modules.extraction.util.keys import load_key_tiers

        tiers = load_key_tiers("dos")
        assert tiers["encounter info"] == tiers["encounter information"] == "weak"
        assert {"encounter info", "encounter information"} == set(dos._WEAK_LINE_KEYS)


def test_dos_confidence_is_the_selected_row_of_the_shown_date():
    """2026-11-20 (user): the shown DOS's confidence is the row it came from; when two rows hold
    that date, KV Extract's selected one (Encounter Date 10/07/2024 and 10/7/2024)."""
    rows = [
        {**_kv("2024-10-07", "service", 0.9990, "Encounter Date"), "kv_confidence": 0.7992},
        {**_kv("2024-10-07", "service", 0.9975, "Encounter Date"), "kv_confidence": 0.798, "selected": True},
    ]
    assert _dos_page("Progress Notes", rows)[:4] == ("2024-10-07", "2024-10-07", "kv", 0.798)
    rows[1]["selected"] = False
    assert _dos_page("Progress Notes", rows)[3] == 0.7992  # no selected row: the source row


def test_the_2026_11_21_drop_glued_words_and_dates():
    """The 2026-11-21 Extraction drop: OCR-glued capitalized words split back ('JohnsonRobert'),
    surname prefixes and vendor names kept whole; a date glued to the next label still found."""
    from modules.extraction.util.dates import find_dates
    from modules.extraction.util.tokens import spaced

    assert spaced("JohnsonRobert") == "Johnson Robert"
    assert spaced("Webb, PaulDate") == "Webb, Paul Date"
    assert spaced("McDonald") == "McDonald" and spaced("MacArthur") == "MacArthur"
    assert spaced("NextGen") == "NextGen"
    assert [m.group(1) for m in find_dates("DOB: 06/28/1995Encounter Date: 11/14/2024")] == ["06/28/1995", "11/14/2024"]
    assert not [m for m in find_dates("06/28/19951")]


def test_the_2026_11_21_drop_organisations_are_not_names():
    from modules.extraction.util.names import is_not_name

    assert is_not_name("Clinic") and is_not_name("Hospital") and is_not_name("NextGen")


class TestServiceLabelWins:
    """Extraction drop 2026-12-09: a key naming the date of service itself ('DOS', 'Date of
    Service', 'Service Date') beats order / collection / encounter dates."""

    def test_is_service_label(self):
        from modules.extraction.dos.extract import is_service_label

        assert all(is_service_label(k) for k in ("DOS", "Date of Service", "Service Date", "Date/Time of Service"))
        assert not any(is_service_label(k) for k in ("Order Date", "Collection Date", "Service", "Encounter Date"))

    def test_rules_pick_the_dos_label_over_collection_and_order(self):
        from modules.extraction.dos.extract import mark_selected

        rows = [_dos_row("Collection Date", "collected", "10/01/2024"), _dos_row("Order Date", "service", "09/30/2024"),
                _dos_row("Order Date", "service", "09/30/2024"), _dos_row("DOS", "service", "11/19/2025")]
        assert [r.key for r in mark_selected(rows) if r.selected] == ["DOS"]

    def test_after_the_model_the_accepted_dos_label_wins(self):
        import pandas as pd

        from modules.extraction.dos.extract import prefer_service_label

        def log(dos_accepted):
            return pd.DataFrame([
                {"field": "dos", "record_id": "r", "file_name": "1.png", "page_number": 1, "is_placeholder": 0,
                 "rule_accepted": 1, "value": v, "key": k, "detail": "service", "model_score": s,
                 "model_selected": m, "model_accepted": a}
                for k, v, s, m, a in (("Order Date", "09/30/2024", 0.9, "1", "1"),
                                      ("DOS", "11/19/2025", 0.7, "0", dos_accepted))])

        assert list(prefer_service_label(log("1"))["model_selected"]) == ["0", "1"]
        assert list(prefer_service_label(log("0"))["model_selected"]) == ["1", "0"]  # not accepted: model's pick kept
