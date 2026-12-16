"""2026-12-16 (user: "Regex not matching Anderson-Lee on the whole?"): a one-word manifest last name written on the
page with a hyphen or a space is found whole, not cut to the first name. Made-up names."""
from modules.member.extractors.rule_based import name_common as n


def test_hyphenated_last_name_is_found_whole():
    for text in ("Nombre de paciente: Janet Moore-Bell", "Name:\nJanet Moore Bell\nMRN 000"):
        found = n.find_two_word_name(text, "Janet", "MooreBell")
        assert found == "Janet Moore Bell", found
        assert n.name_matches(found, "Janet", "MooreBell", "", "2")


def test_another_last_name_is_still_not_the_member():
    assert n.find_two_word_name("Name: Janet Smith", "Janet", "MooreBell") == "N/A"


def test_every_spelling_of_the_surname_matches_every_other():
    """2026-12-16 (user: "should match with Anderson Lee AndersonLee and Anderson-Lee as surnames?")."""
    spellings = ("MooreBell", "Moore-Bell", "Moore Bell")
    for manifest in spellings:
        for page in spellings:
            found = n.find_two_word_name(f"Name: Janet {page}\nMRN 1", "Janet", manifest)
            assert found != "N/A" and n.name_matches(found, "Janet", manifest, "", "2"), (manifest, page, found)
