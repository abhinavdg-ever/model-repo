"""Card step 1 (2026-12-01, user): every page with a card word gets a card profile -- groups, gates and
numbers, never page text -- so the near misses can be counted."""
from __future__ import annotations

import json

import modules.blank_junk.stage  # noqa: F401  (puts the blank / junk lib on sys.path)

import card_rules as cards  # noqa: E402
import method  # noqa: E402

SPANISH = ("TRIPLE-S ADVANTAGE\nDoe, Jane PCP: JOHN ROE\nID: ZUH1000000001\nGrupo PL. ADVANCE OESTE PCP $0\n"
           "Plan 80840 Especialista $0\nEfectividad 07/01/2025 Hospital $0\nNúm. Contrato H5774 - 041\n"
           "Grupo RX TSSD Radiologia $0\nBIN/PCN 610674 / abcd\nMedicareRx MEDICARE ADVANTAGE HMO")
REGISTRATION = ("Patient Registration Form\nPlease complete all fields\nPatient Name: ____________\n"
                "Member ID: ____________  Group Number: ________\nInsurance Company: Aetna\n"
                "Emergency Contact: __________ Relationship to Insured: ______\nSignature: ________")


def _no_text(profile: dict, text: str) -> None:
    """Every string in a profile is a group name, a gate code or a card kind -- never page text."""
    kinds = set(cards._card_canon()["specific"]) | {"copay table"}
    allowed = set(cards.insurance_groups()) | kinds | {f"card-specific: {k}" for k in kinds} | {
        "stamp", "under_2_groups"} | {code for _, code in cards.GATE_CODES} | {
        "", "insurance", "medicare", "drivers_license", "state_id", "drivers_license_or_id", "ssn_card", "passport",
        "green_card", "military_id", "printed", "visual", "uncertain", "handwritten"}
    strings = [v for v in profile.values() if isinstance(v, str)]
    strings += [x for v in profile.values() if isinstance(v, list) for x in v]
    assert all(x in allowed for x in strings), [x for x in strings if x not in allowed]


def test_one_group_page_is_profiled_with_its_gate():
    text = "Aetna\nThank you for your visit today."
    prof = cards.detect(text, text_area=0.4).profile
    assert prof["groups"] == ["payer name"] and prof["gates"] == ["under_2_groups"] and prof["n_groups"] == 1
    assert not cards.detect("Progress note. Blood pressure stable.", text_area=0.4).profile  # no card word


def test_spanish_card_profile():
    found = cards.detect(SPANISH, text_area=0.6)
    assert found.is_card and found.profile["strong"] and found.profile["gates"] == []
    assert {"member id", "group number", "pharmacy codes", "payer name", "plan words"} <= set(found.profile["groups"])
    _no_text(found.profile, SPANISH)


def test_registration_form_is_blocked_by_form_words():
    found = cards.detect(REGISTRATION, text_area=0.6)
    assert not found.is_card and "form_words" in found.profile["gates"]
    _no_text(found.profile, REGISTRATION)


def test_decide_records_the_profile_without_text():
    v = method.decide(method.PageInputs(text=SPANISH, pass_no=2, document_type="printed", text_area=0.6))
    prof = v.votes["card_profile"]
    assert prof["rule_runs"] is True and prof["document_type"] == "printed"
    assert "zuh1000000001" not in json.dumps(v.votes).lower() and "zuh1000000001" not in v.reason.lower()
    # A handwritten page: profiled, but the rule does not run on it.
    v = method.decide(method.PageInputs(text=SPANISH, pass_no=2, document_type="handwritten", text_area=0.6))
    assert v.votes["card_profile"]["rule_runs"] is False
