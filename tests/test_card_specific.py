"""Card step 2 (2026-12-01, user): card-specific patterns (canon card_specific) count as card groups
in the one card rule (no versions)."""
from __future__ import annotations

import modules.blank_junk.stage  # noqa: F401  (puts the blank / junk lib on sys.path)

import card_rules as cards  # noqa: E402
import method  # noqa: E402

COPAY_CARD = ("Aetna\nJane Doe\nPCP $10\nSpecialist $40\nER $150\nUrgent Care $50")
REGISTRATION = ("Patient Registration Form\nPlease complete all fields\nPatient Name: ____________\n"
                "Member ID: ABC123456789  Group Number: 5555\nInsurance Company: Aetna HMO\nRxBIN 610014\n"
                "Emergency Contact: __________ Relationship to Insured: ______\nSignature: ________")


def test_card_specific_kinds():
    assert cards.card_specific(COPAY_CARD) == ["copay table"]
    found = cards.card_specific("RxBIN 610014 RxPCN ADV RxGrp RX1234\nMember ID ABC123456789\nMedicare Advantage HMO")
    assert {"rx bin", "rx pcn / grp", "member id format", "plan type"} <= set(found)
    assert "medicare number" in cards.card_specific("Medicare number 1EG4-TE5-MK73")
    assert "payer name (puerto rico)" in cards.card_specific("MCS Classicare") and cards.card_specific("Plan de Salud Menonita")
    # Not on ordinary text.
    assert cards.card_specific("We take advantage of the visit. BP 120/80. Lab ordered.") == []
    assert cards.card_specific("PCP $10") == []  # one copay line is no table


def test_card_specific_kinds_count_as_groups():
    # Payer + plan words + the copay table: three groups -> strong, no word 'card' needed.
    found = cards.detect(COPAY_CARD, text_area=0.5, name_found=True)
    assert "card-specific: copay table" in found.profile["groups"] and found.is_card and found.strong
    # RxBIN fills the pharmacy-codes group once (never twice): two groups, still needs the word 'card'.
    weak = cards.detect("Aetna\nRxBIN 610014", text_area=0.5)
    assert not weak.is_card and "no_card_word" in weak.profile["gates"] and weak.profile["n_groups"] == 2


def test_a_registration_form_with_insurance_fields_is_never_a_card():
    result = cards.detect(REGISTRATION, text_area=0.6)
    assert not result.is_card and "form_words" in result.profile["gates"]


def test_decide_uses_the_card_specific_kinds():
    page = COPAY_CARD + "\nMember ID ABC123456789"
    v = method.decide(method.PageInputs(text=page, pass_no=2, document_type="printed", text_area=0.5,
                                        member_name_found=True, bert={"p_keep": 0.6, "p_junk": 0.3}))
    assert v.code == method.CODE_CARDS and "card_v2" not in v.votes
