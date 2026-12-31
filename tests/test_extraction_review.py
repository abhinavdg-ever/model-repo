"""Review pane reads the staged extraction and does not rewrite it."""
from __future__ import annotations


from app.services.dates import show_date, show_dates_in
from app.services.extraction_review import field_rows, heron_headers


def test_printed_dates_are_shown_as_iso():
    assert show_date("03/15/2024") == "2024-03-15"
    assert show_date("15 Mar 2024") == "2024-03-15"
    assert show_date("2024-03-15") == "2024-03-15"
    assert show_dates_in("A. Patel · 03/15/2024") == "A. Patel · 2024-03-15"
    assert show_dates_in("03/15/2024 – 03/20/2024") == "2024-03-15 – 2024-03-20"


def test_selected_values_are_shown_and_processed_matches_extracted():
    page = {
        "fields": {
            "name": [
                {"accepted": True, "selected": False, "value": "Other Person"},
                {"accepted": True, "selected": True, "value": "Jane Chen"},
            ],
            "provider_name": [{"accepted": True, "selected": True, "value": "A. Patel, MD"}],
            "electronic_signature": [
                {
                    "accepted": True,
                    "selected": True,
                    "provider_name": "A. Patel",
                    "signature_date": "03/15/2024",
                }
            ],
            "page_no": [{"accepted": True, "selected": True, "page_no": "2", "page_total": "5"}],
            "heading_heron": [
                {"accepted": True, "text": "History of Present Illness", "score": 0.8},
                {"accepted": False, "text": "Patient:"},
            ],
            "dob": [{"accepted": True, "selected": True, "value": "March 15, 1980"}],
            "dos": [{"accepted": True, "selected": True, "value": "03/15/2024", "dos_from": "03/15/2024", "dos_to": "03/20/2024"}],
        }
    }
    by_id = {row.id: row for row in field_rows(page)}
    assert by_id["name"].extracted == "Jane Chen"
    assert by_id["provider_name"].extracted == "A. Patel"
    assert by_id["electronic_signature"].extracted == "A. Patel · 2024-03-15"
    assert by_id["page_no"].extracted == "2 of 5"
    assert by_id["heading_heron"].extracted == "History of Present Illness"
    assert by_id["dos"].extracted == "2024-03-15"
    assert by_id["dob"].extracted == "1980-03-15"
    assert by_id["member_id"].extracted == ""
    for row in by_id.values():
        assert row.processed == row.extracted
        assert row.ground_truth == ""


def test_provider_name_drops_credentials_and_the_separator():
    from app.services.extraction_review import _provider_name

    assert _provider_name("Michael J Battaglia, DO") == "Michael J Battaglia"
    assert _provider_name("Davis, Alfred H III, PA") == "Davis, Alfred H III"
    assert _provider_name("MAHAJAN MD") == "MAHAJAN"
    assert _provider_name("Robert Erickson") == "Robert Erickson"
    assert _provider_name("Alfred H | MD") == "Alfred H"


def test_heron_boxes_become_overlay_fractions():
    page = {
        "width": 1000,
        "height": 2000,
        "fields": {
            "heading_heron": [
                {
                    "accepted": True,
                    "selected": True,
                    "text": "History of Present Illness",
                    "level": "Heading",
                    "box": [100, 200, 400, 260],
                },
                {"accepted": False, "text": "Patient:", "box": [10, 10, 40, 30]},
            ]
        },
    }
    headers = heron_headers(page)
    assert [(h.text, h.candidate) for h in headers] == [("Patient", True), ("History of Present Illness", False)]
    headers = [h for h in headers if not h.candidate]
    assert headers[0].text == "History of Present Illness"
    assert headers[0].level == 1
    assert headers[0].left == 0.1
    assert headers[0].top == 0.1
    assert headers[0].width == 0.3
    assert headers[0].height == 0.03


def headings(page):
    return [header.text for header in heron_headers(page) if not header.candidate]


def test_a_strong_box_that_looks_like_a_heading_is_a_heading_and_read_left_to_right():
    page = {
        "width": 1000,
        "height": 2000,
        "fields": {
            "heading_heron": [
                {
                    "accepted": False,
                    "text": "Invoice Total",
                    "level": "Heading",
                    "score": 0.9,
                    "box": [500, 200, 800, 260],
                },
                {
                    "accepted": True,
                    "selected": True,
                    "text": "History of Present Illness",
                    "level": "Heading",
                    "score": 0.8,
                    "box": [40, 80, 400, 120],
                },
            ]
        },
    }
    # "Invoice Total": Heron 0.9, two words, no digits -> a heading on its own.
    headers = heron_headers(page)
    assert [header.text for header in headers] == ["History of Present Illness", "Invoice Total"]
    assert not any(header.candidate for header in headers)
    assert headers[0].left < 0.1




def test_two_of_three_heading_checks_is_enough():
    page = {
        "width": 1000,
        "height": 2000,
        "fields": {
            "heading_heron": [
                {
                    "accepted": True,
                    "text": "OFFICE VISIT REPORT 03/28/2024",
                    "score": 0.77,
                    "level": "Heading",
                    "box": [100, 100, 400, 140],
                },
                {
                    "accepted": False,
                    "text": "PLAN:",
                    "score": 0.69,
                    "level": "Heading",
                    "box": [40, 200, 140, 240],
                },
                {
                    "accepted": True,
                    "text": "Mr.",
                    "score": 0.37,
                    "note": "low score",
                    "level": "Subheading",
                    "box": [100, 300, 180, 340],
                },
            ]
        },
    }
    assert headings(page) == ["Office Visit Report", "Plan"]  # the trailing date is dropped
    # Every candidate is still given, the rejected one marked.
    assert [(h.text, h.candidate) for h in heron_headers(page)] == [
        ("Office Visit Report", False),
        ("Plan", False),
        ("Mr", True),
    ]


def test_headers_drop_a_numeric_opening_and_strip_punctuation():
    page = {
        "width": 1000,
        "height": 2000,
        "fields": {
            "heading_heron": [
                {
                    "accepted": True,
                    "text": "8/14/2019: RUS:",
                    "score": 0.8,
                    "box": [40, 80, 300, 120],
                },
                {
                    "accepted": True,
                    "text": "023466",
                    "score": 0.8,
                    "box": [40, 140, 200, 180],
                },
                {
                    "accepted": True,
                    "text": "** * Signed by | on 03/29/24 at 9:15 AM (CDT) ** * *",
                    "score": 0.8,
                    "box": [40, 200, 700, 240],
                },
                {
                    "accepted": True,
                    "text": "CC/HPI:",
                    "score": 0.8,
                    "box": [40, 260, 200, 300],
                },
            ]
        },
    }
    # One date at the start or end is dropped ("8/14/2019: RUS:" -> "RUS"); a header that
    # is only a number, or holds several, is not shown.
    assert [h.text for h in heron_headers(page)] == ["RUS", "CC/HPI"]






def test_the_ct_scheduling_form_gets_its_strong_headings():
    """Chart 67992303_56072120 page 4: the ranker accepted only EXAM."""
    def row(text, score, accepted=False, note="", det_class="section_header", top=100):
        return {"text": text, "score": score, "accepted": accepted, "note": note,
                "det_class": det_class, "box": [100, top, 400, top + 30]}

    page = {
        "width": 1850,
        "height": 2374,
        "fields": {
            "heading_heron": [
                row("CT & MRI SCHEDULING", 0.7603, top=51),
                row("To schedule an appointment, please call (520) 733-7226 or fax to (520) 290-8377.",
                    0.8385, top=323),
                row("Toll Free Tel:", 0.0, note="text label", det_class="text_label", top=208),
                row("EXAM", 0.6886, accepted=True, top=901),
                row("SYMPTOMS", 0.7703, top=900),
                row("SPECIALTY EXAM", 0.715, top=1010),
                row("Referring Physician's Signature:", 0.4857, note="low score", top=2171),
            ]
        },
    }
    assert headings(page) == ["CT MRI Scheduling", "Symptoms", "Exam", "Specialty Exam"]
    candidates = {h.text: h.heading_like for h in heron_headers(page) if h.candidate}
    # Rejected, but reads like a heading: drawn heavier than a form label.
    assert candidates == {"Referring Physician s Signature": True}
    # Not shown at all: a sentence of more than six words, and a phone / fax label.
    shown = [h.text for h in heron_headers(page)]
    assert "Toll Free Tel" not in shown and not any(text.startswith("To schedule") for text in shown)
    assert not any(h.heading_like for h in heron_headers(page) if not h.candidate)


def test_contact_lines_and_long_lines_are_not_shown_as_headers():
    def row(text, top):
        return {"text": text, "score": 0.8, "accepted": True, "box": [40, top, 400, top + 30]}

    page = {"width": 1000, "height": 2000, "fields": {"heading_heron": [
        row("FAX #:", 100),
        row("Cell Phone", 140),
        row("Please include address for these results to be sent", 180),
        row("History of Present Illness", 220),
    ]}}
    assert [h.text for h in heron_headers(page)] == ["History of Present Illness"]


def test_a_date_in_the_middle_hides_the_header():
    page = {"width": 1000, "height": 2000, "fields": {"heading_heron": [
        {"text": "Visit 03/28/2024 Summary", "score": 0.8, "accepted": True, "box": [40, 100, 400, 130]},
        {"text": "03/28/2024 Discharge Summary", "score": 0.8, "accepted": True, "box": [40, 200, 400, 230]},
    ]}}
    assert [h.text for h in heron_headers(page)] == ["Discharge Summary"]


def test_every_provider_and_their_credentials_are_shown():
    """The pasted rows: two providers on one page, names read in front of the credential."""
    page = {"width": 1000, "height": 2000, "fields": {"provider_credentials": [
        {"key": "Credential", "sentence": "CC Provider: Jacqueline M Gomez, NP", "value": "NP",
         "score": 0.9, "accepted": True, "selected": True},
        {"key": "Credential", "sentence": "Chad Kohl, M.D.", "value": "MD",
         "score": 0.9, "accepted": True, "selected": True},
        # Older staging: another NP left unselected, and the same person again.
        {"key": "Credential", "sentence": "Signed: Ann Lee, NP", "value": "NP",
         "score": 0.9, "accepted": True, "selected": False},
        {"key": "Credential", "sentence": "Chad Kohl, MD", "value": "MD",
         "score": 0.9, "accepted": True, "selected": False},
    ]}}
    rows = {row.id: row.extracted for row in field_rows(page)}
    assert rows["provider_name"] == "Jacqueline M Gomez | Chad Kohl | Ann Lee"
    assert rows["provider_credentials"] == "NP | MD | NP"


def test_a_stored_provider_name_is_used_as_is():
    page = {"fields": {"provider_credentials": [
        {"sentence": "Jane Doe, MD, PhD", "value": "MD", "provider_name": "Jane Doe", "accepted": True},
        {"sentence": "Jane Doe, MD, PhD", "value": "PhD", "provider_name": "Jane Doe", "accepted": True},
    ]}}
    rows = {row.id: row.extracted for row in field_rows(page)}
    assert (rows["provider_name"], rows["provider_credentials"]) == ("Jane Doe", "MD, PhD")


def test_a_print_date_is_never_shown_as_the_date_of_service():
    # Older staging selected 'Printed On'; a keyless footer date off the same print line too.
    page = {"fields": {"dos": [
        {"accepted": True, "selected": True, "tier": "printed", "key": "Printed On",
         "value": "10/30/2025", "sentence": "MRN: 023466 Printed: 10/30/2025"},
        {"accepted": True, "selected": True, "tier": "keyless", "key": "No Key Footer",
         "value": "10/30/2025", "sentence": "MRN: 023466 Printed: 10/30/20258:10 AM"},
        {"accepted": True, "selected": True, "tier": "service", "key": "Office Visit on",
         "value": "03/28/2024", "sentence": "Office Visit on 03/28/2024 Printed: 10/30/2025"},
    ]}}
    dos = next(row for row in field_rows(page) if row.id == "dos")
    assert "2025-10-30" not in (dos.extracted or "")
    assert "2024-03-28" in (dos.extracted or "")




def test_production_reads_page_number_and_headers_from_additional_page_details():
    from app.services.extraction_review import review_from_additional

    row = {
        "printed_page_no": "2",
        "printed_page_total": "5",
        "confidence": 0.9,
        "section_headers": [
            {"text": "Assessment and Plan", "level": 1,
             "norm": {"left": 0.1, "top": 0.6, "width": 0.3, "height": 0.02}},
            {"text": "Chief Complaint", "level": 2,
             "norm": {"left": 0.1, "top": 0.2, "width": 0.2, "height": 0.02}},
            {"text": "no box", "norm": None},
        ],
    }
    review = review_from_additional("chart", "2.jpg", row)
    assert review.available
    assert [h.text for h in review.section_headers] == ["Chief Complaint", "Assessment and Plan"]
    fields = {f.id: f for f in review.fields}
    assert fields["page_no"].extracted == "2 of 5"
    assert fields["heading_heron"].extracted == "Chief Complaint | Assessment and Plan"
    assert fields["name"].extracted == ""


def test_production_without_a_row_is_not_available():
    from app.services.extraction_review import review_from_additional

    review = review_from_additional("chart", "9.jpg", None)
    assert not review.available and review.section_headers == []


def test_production_shows_the_same_candidates_as_local_from_heading_candidates():
    from app.services.extraction_review import review_from_additional

    page = {
        "width": 1000,
        "height": 2000,
        "fields": {
            "heading_heron": [
                {"accepted": True, "selected": True, "text": "History of Present Illness",
                 "level": "Heading", "box": [100, 200, 400, 260]},
                {"accepted": False, "text": "Patient:", "box": [10, 10, 40, 30]},
            ]
        },
    }
    # section_headers holds only the accepted heading; heading_candidates holds both rows.
    row = {"section_headers": [], "heading_candidates": page}
    review = review_from_additional("chart", "1.jpg", row)
    local = heron_headers(page)
    assert [(h.text, h.candidate) for h in review.section_headers] == [(h.text, h.candidate) for h in local]
    heading_field = next(f for f in review.fields if f.id == "heading_heron")
    local_field = next(f for f in field_rows(page) if f.id == "heading_heron")
    assert heading_field.extracted == local_field.extracted == "History of Present Illness"



def test_production_reads_every_staged_field_from_extraction_fields():
    from app.services.extraction_review import review_from_additional

    page = {
        "width": 1000,
        "height": 2000,
        "model_version": "v002",
        "fields": {
            "name": [{"accepted": True, "selected": True, "value": "Jane Chen"}],
            "heading_heron": [
                {"accepted": True, "selected": True, "text": "Assessment", "level": "Heading",
                 "box": [100, 200, 400, 260]},
            ],
        },
    }
    row = {"printed_page_no": "9", "heading_candidates": {}, "extraction_fields": page}
    review = review_from_additional("chart", "1.jpg", row)
    assert review.model_version == "v002"
    # The same rows Local Mode shows from the staging file.
    assert [(f.id, f.extracted) for f in review.fields] == [(f.id, f.extracted) for f in field_rows(page)]
    assert {f.id: f.extracted for f in review.fields}["name"] == "Jane Chen"




def test_admin_candidates_top_five_by_score_one_per_value_and_key():
    """2026-12-29 (user): admins see each key/value field's top 5 candidates with scores."""
    from app.services.extraction_review import field_candidates, review_from_additional

    names = [{"key": "Patient", "value": f"Name {i}", "score": i / 10, "accepted": i == 9, "selected": i == 9}
             for i in range(1, 10)]
    names.append({"key": "Patient", "value": "Name 9", "score": 0.2})  # repeat value and key: counted once
    page = {"fields": {"name": names,
                       "dob": [{"key": "DOB", "value": "1950-01-02", "score": 0.4, "model_score": 0.95}]}}
    by_id = {f.id: f for f in field_candidates(page)}
    assert "heading_heron" not in by_id
    top = by_id["name"].candidates
    assert [c.text for c in top] == ["Name 9", "Name 8", "Name 7", "Name 6", "Name 5"]
    assert top[0].selected and not top[1].accepted and by_id["name"].total == 9
    assert by_id["dob"].candidates[0].model_score == 0.95
    assert by_id["dos"].candidates == []
    row = {"extraction_fields": page}
    assert review_from_additional("c", "p.png", row).candidates == []
    assert review_from_additional("c", "p.png", row, with_candidates=True).candidates


def test_admin_candidates_keep_each_key_of_one_date():
    """2026-12-31 (user: "In debug I see only 1"): three keys reading the same date are three candidates."""
    from app.services.extraction_review import field_candidates

    dos = [{"key": k, "value": "2025-01-10", "dos_from": "2025-01-10", "score": sc, "accepted": a}
           for k, sc, a in (("Service Date/Time", 0.9, True), ("Reg Dt/Tm", 0.7, False), ("Disch", 0.8, True))]
    field = {f.id: f for f in field_candidates({"fields": {"dos": dos}})}["dos"]
    assert [c.key for c in field.candidates] == ["Service Date/Time", "Disch", "Reg Dt/Tm"] and field.total == 3
