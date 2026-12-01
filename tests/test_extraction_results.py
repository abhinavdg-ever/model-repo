"""Provider signature and additional page details follow the extractor output."""
from __future__ import annotations

import json

import pytest

from modules.extraction.results import (
    ADDITIONAL_CSV_COLS,
    SIGNATURE_CSV_COLS,
    additional_csv_row,
    additional_fields,
    signature_csv_row,
    signature_fields,
)


def test_signature_row_keeps_the_extractor_fields():
    fields = signature_fields(
        {
            "key": "Electronically signed by",
            "region": "footer",
            "scale": "line",
            "sentence": "Electronically signed by A. Patel on 03/15/2024",
            "ner_text": "A. Patel",
            "provider_name": "A. Patel",
            "signature_date": "03/15/2024",
            "score": 0.91,
            "source": "ner",
            "accepted": True,
            "selected": True,
        }
    )
    assert fields["signature_present"] is True
    assert fields["signature_key"] == "Electronically signed by"
    assert fields["provider_name"] == "A. Patel"
    assert fields["signature_date"] == "2024-03-15"
    assert fields["confidence"] == 0.6  # rules only, no model score: a rules find (2026-11-19)
    assert fields["source"] == "ner"
    row = signature_csv_row("chart8841", "1.jpg", 1, fields)
    assert set(row) == set(SIGNATURE_CSV_COLS)
    assert row["signature_present"] == "y"
    assert row["signature_date"] == "2024-03-15"


def test_a_written_month_converts_and_an_unreadable_date_is_empty():
    march = signature_fields({"signature_date": "March 15, 2024", "provider_name": "A. Patel"})
    assert march["signature_date"] == "2024-03-15"
    junk = signature_fields({"signature_date": "signed", "provider_name": "A. Patel"})
    assert junk["signature_date"] is None
    assert junk["signature_present"] is True


SIGNED_BY = "Electronically signed by"


def test_signature_present_only_with_an_accepted_signature():
    # A provider name or credentials alone do not make a signature, and without one no
    # provider is looked for (2026-11-05, user).
    fields = signature_fields(
        [{"key": SIGNED_BY, "provider_name": "A. Patel, MD", "accepted": False}],
        [{"value": "Liane Kirchberger, PA", "score": 0.95}],
        [{"value": "PA", "accepted": True}],
    )
    assert (fields["signature_present"], fields["provider_name"], fields["signers"]) == (False, None, [])
    # Accepted but not selected still counts.
    fields = signature_fields([{"key": SIGNED_BY, "provider_name": "A. Patel, MD", "accepted": True, "selected": False}])
    assert (fields["signature_present"], fields["provider_name"], fields["provider_credentials"]) == (True, "A. Patel", "MD")


def test_every_accepted_signer_is_listed_the_selected_one_first():
    fields = signature_fields([
        {"key": "Cosigned by", "provider_name": "Jane Roe, DNP", "score": 0.95, "accepted": True, "selected": False},
        {"key": SIGNED_BY, "provider_name": "WILLIAM J WALL III, MD", "designation": "MD", "score": 0.9,
         "accepted": True, "selected": True, "signature_date": "01/12/2026"},
        {"key": "Signed", "sentence": "Signed", "score": 0.5, "accepted": True, "selected": False},  # no name: left out
        {"key": "Cosigned by", "provider_name": "Jane Roe", "score": 0.4, "accepted": True},  # the same person
    ])
    assert [(s["name"], s["credentials"], s["signature_date"]) for s in fields["signers"]] == [
        ("WILLIAM J WALL III", "MD", "2026-01-12"),
        ("Jane Roe", "DNP", None),
    ]
    assert (fields["provider_name"], fields["provider_credentials"]) == ("WILLIAM J WALL III", "MD")
    row = signature_csv_row("c", "1.jpg", 1, fields)
    assert json.loads(row["signers"])[1]["name"] == "Jane Roe"


def test_the_signature_names_the_provider_and_its_designation_the_credentials():
    # 66949125 p?: 'AND ELECTRONICALLY SIGNED BY: WILLIAM J WALL III, MD on ...'
    fields = signature_fields(
        [{"key": SIGNED_BY, "provider_name": "WILLIAM J WALL III, MD", "designation": "MD",
          "signature_date": "01/12/2026", "score": 0.92, "selected": True}],
        [{"value": "Someone Else, DO", "score": 0.99}],
        [{"value": "DO", "accepted": True}],
    )
    assert (fields["provider_name"], fields["provider_credentials"]) == ("WILLIAM J WALL III", "MD")
    assert fields["signature_date"] == "2026-01-12"


def test_credentials_missing_from_the_fields_are_read_from_the_sentence():
    # The signature row has the name but no designation; its sentence has ', DNP'.
    fields = signature_fields(
        [{"key": SIGNED_BY, "provider_name": "Meghan Newman", "designation": "",
          "sentence": "Electronically signed by Meghan Newman , DNP on 05/19/2025 at 09:09 AM MDT",
          "score": 0.96, "selected": True}],
        [{"value": "Meghan Newman, FNP", "score": 0.92}],
        [{"value": "FNP", "provider_name": "Meghan Newman", "accepted": True}],
    )
    assert (fields["provider_name"], fields["provider_credentials"]) == ("Meghan Newman", "DNP")


def test_a_missing_name_comes_from_ner_text_and_credentials_from_the_sentence():
    fields = signature_fields([{"key": SIGNED_BY, "provider_name": "", "ner_text": "WILLIAM J WALL III",
                                "sentence": "AND ELECTRONICALLY SIGNED BY: WILLIAM J WALL III, MD on at 03:36 PM",
                                "score": 0.92, "accepted": True, "selected": True}])
    assert (fields["provider_name"], fields["provider_credentials"]) == ("WILLIAM J WALL III", "MD")


def test_one_signature_falls_back_to_the_page_provider_and_credentials():
    nameless = [{"key": "Signed", "sentence": "Electronically Signed", "score": 0.7, "accepted": True}]
    fields = signature_fields(
        nameless,
        [{"value": "Not Accepted, DO", "score": 0.6, "accepted": False},  # neither accepted nor > 0.7
         {"value": "Daniel J Hamilton, MD", "score": 0.8, "accepted": True}],
        [],
    )
    assert (fields["provider_name"], fields["provider_credentials"]) == ("Daniel J Hamilton", "MD")
    no_creds = [{"key": SIGNED_BY, "provider_name": "Meghan Newman", "sentence": "Signed by Meghan Newman",
                 "score": 0.9, "accepted": True}]
    fields = signature_fields(no_creds, [], [{"value": "NP", "provider_name": "Other Person", "accepted": True},
                                              {"value": "FNP", "provider_name": "Meghan Newman", "accepted": True}])
    assert fields["provider_credentials"] == "FNP"  # the same provider's first


def test_several_signatures_stop_at_their_own_fields_and_drop_incomplete_ones():
    fields = signature_fields(
        [{"key": SIGNED_BY, "provider_name": "WILLIAM J WALL III, MD", "designation": "MD",
          "score": 0.9, "accepted": True, "selected": True},
         {"key": "Cosigned by", "provider_name": "Jane Roe", "sentence": "Cosigned by Jane Roe",
          "score": 0.8, "accepted": True}],  # no credentials anywhere: removed
        [{"value": "Jane Roe, DNP", "score": 0.9, "accepted": True}],
        [{"value": "DNP", "provider_name": "Jane Roe", "accepted": True}],
    )
    assert [s["name"] for s in fields["signers"]] == ["WILLIAM J WALL III"]


def test_split_name_and_credentials():
    from modules.extraction.results import credentials_in_sentence, split_name_credentials

    assert split_name_credentials("LAUBERT CNP, MATTHEW") == ("LAUBERT, MATTHEW", "CNP")
    assert split_name_credentials("Agati, Alicia, APRN.CNP") == ("Agati, Alicia", "APRN.CNP")
    assert split_name_credentials("Ramsey Luce, R.N.") == ("Ramsey Luce", "R.N.")
    assert split_name_credentials("Doe, Ed") == ("Doe, Ed", None)
    assert credentials_in_sentence("AND ELECTRONICALLY SIGNED BY: WILLIAM J WALL III, MD on at 03:36 PM") == "MD"
    assert credentials_in_sentence("Signed by Jane Doe Rd 12 on Md Ave") is None  # mis-cased: not credentials


def test_empty_signature_is_not_present():
    fields = signature_fields(None)
    assert fields["signature_present"] is False
    assert fields["provider_name"] is None
    assert signature_csv_row("c", "1.jpg", 1, fields)["signature_present"] == "n"


def test_additional_row_keeps_page_number_and_header_json():
    headers = [
        {
            "text": "History of Present Illness",
            "level": 1,
            "bbox": [100, 200, 400, 260],
            "norm": {"left": 0.1, "top": 0.1, "width": 0.3, "height": 0.03},
        }
    ]
    fields = additional_fields(
        {
            "key": "Page",
            "region": "footer",
            "sentence": "Page 2 of 5",
            "value": "Page 2 of 5",
            "page_no": "2",
            "page_total": "5",
            "score": 0.8,
            "source": "rule",
        },
        headers,
    )
    assert fields["printed_page_no"] == "2"
    assert fields["printed_page_total"] == "5"
    assert fields["page_number_value"] == "Page 2 of 5"
    assert fields["section_headers"] == headers
    row = additional_csv_row("chart8841", "1.jpg", 2, fields)
    assert set(row) == set(ADDITIONAL_CSV_COLS)
    assert json.loads(row["section_headers"])[0]["text"] == "History of Present Illness"


def test_every_accepted_person_is_selected():
    from modules.extraction.provider_name.extract import ProviderHit, mark_selected

    short = ProviderHit(key="Provider", region="header", sentence="", value="Liane Kirchberger", accepted=True)
    long = ProviderHit(key="Progress Notes", region="header", sentence="", value="Liane Kirchberger, PA", accepted=True)
    other = ProviderHit(key="Cosigner", region="header", sentence="", value="Daniel J Hamilton, MD", accepted=True)
    mark_selected([short, long, other])
    assert not short.selected
    assert long.selected
    assert other.selected


def test_role_without_id_keeps_the_highest_score_above_the_floor():
    from modules.extraction.provider_name.extract import nearest_provider

    sentence = "physician was Dr. Hamilton"
    raws = [
        {"text": "Dr Hamilton", "start": 14, "end": 25, "score": 0.82},
        {"text": "was", "start": 10, "end": 13, "score": 0.40},
    ]
    value, score, _ner, source = nearest_provider(
        sentence, None, raws, require_suffix=False, by_score=True, floor=0.70
    )
    assert value == "Dr Hamilton"
    assert score == 0.82
    assert source == "ner"
    empty, _, _, _ = nearest_provider(
        sentence,
        None,
        [{"text": "Dr Hamilton", "start": 14, "end": 25, "score": 0.61}],
        require_suffix=False,
        by_score=True,
        floor=0.70,
    )
    assert empty == ""
    bare, _, _, _ = nearest_provider(
        sentence,
        None,
        [{"text": "Hamilton", "start": 18, "end": 26, "score": 0.91}],
        require_suffix=False,
        by_score=True,
        floor=0.70,
    )
    assert bare == ""
    plain, _, _, _ = nearest_provider(
        "referred by Robert Erickson today",
        None,
        [{"text": "Robert Erickson", "start": 12, "end": 27, "score": 0.91}],
        require_suffix=False,
        by_score=True,
        floor=0.0,
    )
    assert plain == ""
    low, _, _, _ = nearest_provider(
        "referred by Robert Erickson today",
        None,
        [{"text": "Robert Erickson", "start": 12, "end": 27, "score": 0.40}],
        require_suffix=False,
        by_score=True,
        floor=0.0,
    )
    assert low == ""
    beside, _, _, _ = nearest_provider(
        "Provider: Jane Smith",
        (0, 8),
        [{"text": "Jane Smith", "start": 10, "end": 20, "score": 0.40}],
        require_suffix=False,
    )
    assert beside == "Jane Smith"


def test_a_name_without_dr_or_a_credential_is_left_out():
    from modules.extraction.provider_name.extract import credentialed_providers, has_title_or_credential

    assert has_title_or_credential("Dr Hamilton")
    assert has_title_or_credential("Liane Kirchberger, PA")
    assert has_title_or_credential("Daniel J Hamilton, MD")
    assert not has_title_or_credential("Liane Kirchberger")
    assert not has_title_or_credential("Robert Erickson")
    kept = credentialed_providers(
        [
            {"value": "Liane Kirchberger, PA", "score": 0.4},
            {"value": "Daniel J Hamilton, MD", "score": 0.4},
            {"value": "Liane Kirchberger", "score": 0.9},
            {"value": "Robert Erickson", "score": 0.97},
            {"value": "Jane Smith", "score": 0.4, "key": "Progress Notes"},
            {
                "value": "Ann Lee",
                "score": 0.4,
                "key": "Provider",
                "sentence": "Provider: Ann Lee",
            },
        ]
    )
    assert [row["value"] for row in kept] == [
        "Liane Kirchberger, PA",
        "Daniel J Hamilton, MD",
        "Ann Lee",
    ]


def test_credentials_must_be_in_capitals():
    from modules.extraction.results import caps_credentials_only

    assert caps_credentials_only("Jane Doe, RD") == "Jane Doe, RD"
    assert caps_credentials_only("Jane Doe R.D., LD") == "Jane Doe R.D., LD"
    assert caps_credentials_only("Jane Doe Rd") == "Jane Doe"
    assert caps_credentials_only("Jane Doe, Md") == "Jane Doe"
    assert caps_credentials_only("Jane Doe, Md, NP") == "Jane Doe, NP"
    assert caps_credentials_only("Doe, Ed") == "Doe, Ed"
    assert caps_credentials_only("Jane Doe, PhD") == "Jane Doe, PhD"
    assert caps_credentials_only("Jane Doe, Ph.D.") == "Jane Doe, Ph.D."
    assert caps_credentials_only("Jane Doe, PharmD") == "Jane Doe, PharmD"
    assert caps_credentials_only("Jane Doe, phd") == "Jane Doe"
    assert caps_credentials_only("Richard Roe, MD") == "Richard Roe, MD"
    assert caps_credentials_only(None) is None
    fields = signature_fields({"provider_name": "Jane Doe Rd", "score": 0.9})
    assert fields["provider_name"] == "Jane Doe"


def test_confidence_is_the_signature_rows_model_score_and_the_mean_of_signers():
    """2026-11-14 (user; CONFIDENCE_LOGIC.md section 12): the 0.75 / 0.9 factors are gone."""
    own = signature_fields([{"key": SIGNED_BY, "provider_name": "A. Patel, MD", "score": 0.8, "accepted": True}])
    assert own["confidence"] == 0.6  # rules only: a rules find (2026-11-19)
    outside = signature_fields(
        [{"key": "Signed", "sentence": "Electronically Signed", "score": 0.8, "accepted": True,
          "rule_accepted": True, "model_score": 0.88}],
        [{"value": "Daniel J Hamilton, MD", "score": 0.9, "accepted": True}],
    )
    assert outside["confidence"] == 0.704  # 0.8 x 0.88 (2026-11-19); the name from outside does not lower it
    several = signature_fields([
        {"key": SIGNED_BY, "provider_name": "A. Patel, MD", "score": 0.8, "accepted": True, "selected": True,
         "rule_accepted": True, "model_score": 0.92},
        {"key": "Cosigned by", "provider_name": "Jane Roe, DNP", "score": 0.5, "accepted": True,
         "rule_accepted": True, "model_score": 0.71},
    ])
    assert [s["confidence"] for s in several["signers"]] == [0.736, 0.355]  # score x model_score
    assert several["confidence"] == 0.5455  # several signers: the mean (2026-11-19, user; was the lowest)


def test_the_models_score_is_the_base_and_the_rules_back_it():
    both = signature_fields([{"key": SIGNED_BY, "provider_name": "A. Patel, MD", "score": 0.8, "accepted": True,
                              "rule_accepted": True, "model_score": 0.6}])
    assert both["confidence"] == 0.48  # rule score x model_score (2026-11-19, user)
    against = signature_fields([{"key": SIGNED_BY, "provider_name": "A. Patel, MD", "score": 0.4, "accepted": True,
                                 "rule_accepted": False, "model_score": 0.9}])
    assert against["confidence"] == 0.36  # 2026-11-19: score x model_score, no flipped value


def test_row_and_credentials_confidence_2026_11_14():
    from modules.extraction.results import _named_confidence, row_confidence

    assert row_confidence({"score": 0.9, "model_score": 0.77, "rule_accepted": True, "accepted": True}) == 0.693
    assert row_confidence({"score": 0.9}) == 0.6  # rules only (2026-11-19)
    assert row_confidence({"score": 0.9, "model_score": 0.2, "rule_accepted": True, "accepted": False}) == 0.2  # 0.18 -> floor 0.20
    assert row_confidence({}) is None
    named = {"value": "FNP", "provider_name": "Meghan Newman", "score": 0.9}
    # The provider_name row for the same person carries the model's probability.
    assert _named_confidence(named, [{"value": "Meghan Newman, FNP", "model_score": 0.83, "accepted": True}]) == 0.83
    assert _named_confidence(named, [{"value": "Other Doctor", "model_score": 0.83}]) == 0.6  # elsewhere: a rules find


def test_a_row_counts_when_accepted_or_scored_above_0_7():
    high = signature_fields([{"key": SIGNED_BY, "provider_name": "A. Patel, MD", "score": 0.75, "accepted": False}])
    assert (high["signature_present"], high["provider_name"]) == (True, "A. Patel")
    low = signature_fields([{"key": SIGNED_BY, "provider_name": "A. Patel, MD", "score": 0.7, "accepted": False}])
    assert low["signature_present"] is False


def test_a_missing_name_comes_from_a_credential_row_that_names_its_provider():
    fields = signature_fields(
        [{"key": "Signed", "sentence": "Electronically Signed", "score": 0.8, "accepted": True}],
        [{"value": "Other Doctor, DO", "score": 0.95, "accepted": True}],
        [{"value": "FNP", "provider_name": "Meghan Newman", "score": 0.9, "accepted": False}],  # counts: > 0.7
    )
    assert (fields["provider_name"], fields["provider_credentials"]) == ("Meghan Newman", "FNP")
    assert fields["confidence"] == 0.6  # the signature row's: rules only (2026-11-19)


def test_a_signature_with_no_name_and_no_credentials_anywhere_is_no():
    fields = signature_fields([{"key": "Signed", "sentence": "Electronically Signed", "score": 0.8, "accepted": True}])
    assert (fields["signature_present"], fields["provider_name"], fields["signers"]) == (False, None, [])


def test_no_signature_means_no_provider():
    """2026-11-05 (user): the provider name and credentials are looked for only when an
    Electronic Signature is found."""
    providers = [{"key": "Physician", "value": "Finkelstein Tom I, MD", "score": 0.7728, "accepted": True, "selected": True}]
    credentials = [{"key": "Credential", "value": "MD", "provider_name": "Weidong Huang", "score": 0.8, "accepted": True}]
    fields = signature_fields([], providers, credentials)
    assert (fields["signature_present"], fields["provider_name"], fields["provider_credentials"]) == (False, None, None)
    assert fields["signers"] == []
    # 2026-12-01 (user): credentials scored over 0.8 stand for the signature (here not placed on the
    # page: at most 80%).
    fields = signature_fields([], providers, [{**credentials[0], "score": 0.9}])
    assert (fields["signature_present"], fields["provider_name"], fields["provider_credentials"]) == (True, "Weidong Huang", "MD")
    assert fields["confidence"] == 0.8


def test_rn_and_do_credential_rows_never_fill_a_signer():
    """2026-11-05 (user)."""
    signature = [{"key": SIGNED_BY, "provider_name": "", "ner_text": "", "score": 0.9, "accepted": True, "selected": True}]
    for value in ("RN", "DO", "D.O."):
        credentials = [{"key": "Credential", "value": value, "provider_name": "Jane Roe", "score": 0.9, "accepted": True}]
        fields = signature_fields(signature, [], credentials)
        assert fields["provider_name"] != "Jane Roe" and fields["provider_credentials"] != value
    credentials = [{"key": "Credential", "value": "FNP", "provider_name": "Jane Roe", "score": 0.9, "accepted": True}]
    fields = signature_fields(signature, [], credentials)
    assert (fields["provider_name"], fields["provider_credentials"]) == ("Jane Roe", "FNP")


def test_heading_candidates_keep_every_heading_row_with_the_page_size():
    from modules.extraction import staging
    from modules.extraction.heading.extract import heading_fields
    from modules.extraction.stage import heading_candidates_of

    field_id = heading_fields()[0]
    rows = [
        {"accepted": True, "selected": True, "text": "Assessment", "box": [1, 2, 3, 4]},
        {"accepted": False, "text": "Patient:", "box": [5, 6, 7, 8]},
    ]
    page = staging.StagedPage("1.jpg", {"width": 100, "height": 200, "fields": {field_id: rows}})
    assert heading_candidates_of(page) == {"width": 100, "height": 200, "fields": {field_id: rows}}
    assert heading_candidates_of(None) == {}
    assert heading_candidates_of(staging.StagedPage("2.jpg", {"fields": {}})) == {}
    assert additional_fields(None, [], heading_candidates_of(page))["heading_candidates"]["fields"][field_id] == rows


def test_a_facility_is_never_the_provider_2026_11_19():
    """2026-11-19 (user): Clinic / Hospital / Facility and the like in the name -> dropped; the
    next candidate is tried; nothing left -> Not Found with a confidence."""
    from modules.names import is_facility_name, trim_provider_name

    assert is_facility_name("Valley Family Clinic") and is_facility_name("St Mary Hospital")
    assert is_facility_name("ABC Medical Group LLC") and not is_facility_name("Jane Centerwall")
    assert trim_provider_name("Sunrise Health Center") is None
    only = signature_fields([{"key": SIGNED_BY, "provider_name": "Sunrise Family Clinic", "score": 0.8,
                              "accepted": True, "model_score": 0.9}])
    assert only["provider_name"] is None and only["provider_dropped"] == "facility"
    assert only["signature_present"] is True and only["confidence"] == 0.6  # dropped: 0.60 (2026-11-22, user)
    fallback = signature_fields(
        [{"key": SIGNED_BY, "provider_name": "Sunrise Family Clinic", "designation": "MD", "score": 0.8,
          "accepted": True, "model_score": 0.9}],
        [{"value": "Mercy Hospital", "score": 0.9, "accepted": True},
         {"value": "Jane Roe, MD", "score": 0.8, "accepted": True}],
    )
    assert fallback["provider_name"] == "Jane Roe"


def test_one_signer_twice_is_listed_once_and_a_facility_signature_stays_yes():
    """2026-11-19 (user): "Oliverio Freeland Gerard" and "Freeland G Oliverio October" are one
    signer; a clinic read as the provider keeps Signature Yes, provider Not Found, conf <= 0.30."""
    from modules.names import same_person, trim_signers

    assert same_person("Oliverio Freeland Gerard", "Freeland G Oliverio October")
    assert not same_person("John Smith", "Jane Smith")
    merged = trim_signers([{"name": "Oliverio Freeland Gerard", "credentials": "DO"},
                           {"name": "Freeland G Oliverio October", "credentials": "DO"}])
    assert [s["name"] for s in merged] == ["Oliverio Freeland Gerard"]
    clinic = signature_fields([{"key": SIGNED_BY, "provider_name": "Sunrise Family Clinic", "score": 0.9,
                                "accepted": True, "model_score": 0.9}])
    assert clinic["signature_present"] is True and clinic["provider_name"] is None
    assert clinic["confidence"] == 0.6  # dropped: 0.60 (2026-11-22, user; was 0.30)
