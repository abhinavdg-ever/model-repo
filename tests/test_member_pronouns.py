"""2026-11-29 (user): a member-name candidate with a pronoun in it ("Young Me", "Thank You", "His Wife")
is not a person -- never extracted or picked -- unless it is the manifest member."""
from __future__ import annotations

from modules.member.engine import verify_record
from modules.member.name_filter import looks_like_person


def test_pronoun_names_are_not_people():
    for name in ("Young Me", "Thank You", "His Wife", "Your Doctor"):
        assert not looks_like_person(name), name
    for name in ("Robert Young", "Alice M Green", "Mary Hale"):
        assert looks_like_person(name), name


def _expected(first, last):
    return {"DummyFirstName": first, "DummyMiddleName": "", "DummyLastName": last,
            "DummyDOB": "01/15/1980", "MemberID": "1125469686"}


def test_the_manifest_member_is_kept_even_with_such_a_word():
    exp = _expected("Young", "Me")
    pages = [{"page_no": 1, "page_name": "1.jpg", "text": "Patient Name: Young Me  DOB: 01/15/1980"}]
    result = verify_record("rec", pages, exp, "2")
    assert result.pages[0].page_verified and result.pages[0].detected_name.lower() == "young me"


def test_a_pronoun_name_is_not_listed_as_another_person():
    exp = _expected("Robert", "Smith")
    pages = [{"page_no": 1, "page_name": "1.jpg",
              "text": "Patient Name: Robert Smith DOB: 01/15/1980\nThank You for choosing us. Young Me clinic"}]
    result = verify_record("rec", pages, exp, "2")
    assert all("me" not in n.lower().split() and "you" not in n.lower().split() for n in result.pages[0].other_names)
