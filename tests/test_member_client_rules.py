"""The client's Member Verification workbook, page level (2026-11-29, user): rows checked through
verify_page with the manifest member Robert Smith (two names) / Robert Smith Jose (three names),
DOB 01/15/1980, member ID 1125469686. A DOB / ID must BE the manifest's; a different full third
name rejects a three-name member."""
from __future__ import annotations

import pytest

from modules.member.engine import verify_page
from modules.member.extractors.rule_based.name_common import find_three_word_name

TWO = {"DummyFirstName": "Robert", "DummyMiddleName": "", "DummyLastName": "Smith",
       "DummyDOB": "01/15/1980", "MemberID": "1125469686"}
THREE = {**TWO, "DummyMiddleName": "Smith", "DummyLastName": "Jose"}
OK_DOB, BAD_DOB, OK_ID, BAD_ID = "01/15/1980", "11/20/1985", "1125469686", "5520613544"


@pytest.mark.parametrize("row,name,dob,mid,process", [
    (13, "Robert S", OK_DOB, OK_ID, True),
    (14, "Robert Smith", BAD_DOB, "N/A", False),
    (15, "Robert Smith", BAD_DOB, OK_ID, True),
    (16, "Robert Smith", "N/A", OK_ID, True),
    (17, "Robert Mark Smith", OK_DOB, "N/A", True),
    (18, "Smith, Robert", OK_DOB, "N/A", True),
    (23, "Robert Smith", "05/20/1991", BAD_ID, False),
    (29, "Robert John", OK_DOB, "N/A", False),
    (7, "Robert Smith", "N/A", "N/A", False),
])
def test_two_name_member(row, name, dob, mid, process):
    assert verify_page(TWO, "2", name, dob, mid) is process, f"row {row}"


@pytest.mark.parametrize("row,text,dob,mid,process", [
    (42, "Patient Name: Robert Smith DOB", OK_DOB, "N/A", True),
    (43, "Patient Name: Ronald Smith Jose DOB", OK_DOB, "N/A", False),
    (45, "Patient Name: Robert Smith John DOB", OK_DOB, "N/A", False),
    (46, "Patient Name: Ronald Smith Jose DOB", OK_DOB, OK_ID, False),
    (48, "Patient Name: Robert Smith John DOB", OK_DOB, OK_ID, False),
    (49, "Patient Name: Jose Robert Smith DOB", OK_DOB, "N/A", True),
    (51, "Patient Name: Robert G Jose DOB", OK_DOB, "N/A", True),
    (55, "Patient Name: Jr Robert Smith Jose DOB", OK_DOB, "N/A", True),
    (60, "Patient Name: Jose, R Smith DOB", OK_DOB, "N/A", True),
])
def test_three_name_member(row, text, dob, mid, process):
    found = find_three_word_name(text, "Robert", "Smith", "Jose")
    assert verify_page(THREE, "3", found, dob, mid) is process, f"row {row}: {found!r}"


def test_a_non_name_word_beside_the_member_is_not_a_third_name():
    found = find_three_word_name("Patient Name: Robert Smith Female DOB", "Robert", "Smith", "Jose")
    assert found == "Robert Smith"
