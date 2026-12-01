"""2026-11-28 (user): strengthen the card logic -- a licence + insurance card page whose card back
prints authorization / claims wording is still Junk / Cards; a registration form is not."""
from __future__ import annotations

import modules.blank_junk.stage  # noqa: F401  — puts the blank_junk lib on sys.path

from card_rules import detect  # noqa: E402

CARDS = """UTAH DRIVER LICENSE 4 DLN 148817036 DOB 08/17/55 EXP 08/17/2030 1 MADEUP 2 RANAE OAK CLASS D SEX F HGT 5-05
UnitedHealthcare UCard Member ID 929752122-00 AARP Medicare Advantage Essentials from UHC UT-4 (HMO-POS)
Group Number 90501 Payer ID LIFE1 RxBIN 610097 RxPCN 9999 RxGRP COS Referral from Primary Care Required PCP $0 Specialist $40
MedicareRx Prescription Drug Coverage
Benefit Award Card For Members: myAARPMedicare.com 1-844-876-6170 TTY 711 Provider Authorization: 1-877-370-2845
Prior Authorization requested by provider. Med Claims: P.O. Box 30555 Salt Lake City UT Rx Claims: OptumRx P.O. Box 650287 Dallas TX"""

REGISTRATION = """PATIENT INFORMATION Madeup, Edith 165 S Lane DOB 03/15/1966 Marital Status Employer SELF EMPLOYED
EMERGENCY CONTACT Madeup HUSBAND Relationship to Insured 18-Self PRIMARY INSURANCE AARP MEDICARE COMPLETE
Insured's ID No 92975212200 Group No Authorization SECONDARY INSURANCE RESPONSIBLE PARTY Guarantor SSN
I hereby certify that the information above regarding my health insurance coverage is true. I authorize the release."""


def test_licence_and_insurance_card_page_is_a_card():
    result = detect(CARDS, visual=True)
    assert result.is_card and result.strong, result.blocked_by


def test_registration_form_is_not_a_card():
    assert not detect(REGISTRATION).is_card


def test_a_spanish_insurance_card_is_a_card():
    """2026-12-01 (user): a Spanish Medicare Advantage card (Grupo, BIN/PCN, Especialista $0 ...) with
    no word "card" slipped; its own labels are three groups, strong evidence."""
    import card_rules as cards

    text = ("TRIPLE-S ADVANTAGE\nDoe, Jane PCP: JOHN ROE\nID: ZUH1000000001\nGrupo PL. ADVANCE OESTE PCP $0\n"
            "Plan 80840 Especialista $0\nEfectividad 07/01/2025 Hospital $0\nNúm. Contrato H5774 - 041 Laboratorio $0\n"
            "Grupo RX TSSD Radiologia $0\nBIN/PCN 610674 / abcd\nMedicareRx MEDICARE ADVANTAGE HMO")
    found = cards.detect(text, text_area=0.6)
    assert found.is_card and found.card_type == "insurance" and found.strong
    # Near miss: a Spanish visit note naming a lab and a copay is no card.
    note = ("Nota de progreso\nEl paciente refiere dolor abdominal desde hace tres dias.\nPlan: laboratorio y "
            "seguimiento en dos semanas.\nCopago del laboratorio pendiente.\nFirmado por Dr. Roe")
    assert not cards.detect(note, text_area=0.6).is_card


def test_card_words_come_from_canon_accent_and_case_free():
    """2026-12-01 (user): the insurance card words are canon (card_words_canon.json), English and
    Spanish in the same groups, matched without accents or case; plan / hospital never count."""
    import card_rules as cards

    groups = cards.insurance_groups()
    hit = lambda group, text: any(p.search(cards.fold(text)) for p in groups[group])  # noqa: E731
    assert hit("member id", "NUMERO DE MIEMBRO 123") and hit("member id", "Asegurado: Jane Doe")
    assert hit("member id", "Member ID 123456")
    assert hit("group number", "Grupo 80840") and hit("pharmacy codes", "Grupo RX TSSD")
    assert hit("plan words", "Núm. Contrato H5774") and hit("plan words", "RADIOLOGÍA") and hit("plan words", "Médico Primario")
    assert hit("plan words", "Copago $10") and hit("plan words", "Deducible")
    assert not any(hit(g, "Plan Hospital") for g in groups)  # generic words: no group
    assert cards.card_word("TARJETA DE MIEMBRO") and cards.card_word("Insurance Card") and not cards.card_word("discard")
