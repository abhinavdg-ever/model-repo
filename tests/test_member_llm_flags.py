

def test_a_diagnosis_is_not_a_second_patient():
    """2026-12-15 (user; 52752338_46399222 page 2: "Malignant Neoplasm" read as a name at 95%)."""
    from modules.member.stage import is_person_name

    assert not is_person_name("Malignant Neoplasm")
    assert is_person_name("Doe Jane")
