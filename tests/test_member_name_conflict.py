"""2026-12-02 (user): the member found by the manifest search and KV Extract's own pick of another
person are both kept (member Yes, other No) unless one name is a close match or contained in the
other; 2026-12-13 (user): the name's confidence is the lower of the two less 10 points (was their
average), and the same for a second DOB."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.member.engine import names_conflict  # noqa: E402
from modules.member import stage  # noqa: E402


def test_close_or_contained_names_are_one_person():
    assert not names_conflict("Jerry W", "Jerry Williams")
    assert not names_conflict("Jerry Williams", "Williams Jerry")
    assert not names_conflict("Jery Williams", "Jerry Williams")  # OCR slip
    assert not names_conflict("Jerry", "Jerry Williams")


def test_different_people():
    assert names_conflict("William Jerry", "Jerry Eduara")
    assert names_conflict("Mary Smith", "Jerry Williams")


class _Staged:
    def __init__(self, rows):
        self._rows = rows

    def rows(self, field_id):
        return self._rows if field_id == "name" else []


def test_model_name_conflict_row_and_average(monkeypatch):
    rows = [{"value": "Jerry Eduara", "accepted": True, "selected": True, "score": 0.8, "model_score": 0.5}]
    page = {"extracted_name": "William Jerry", "other_names": ["Jerry Eduara"]}
    assert stage.model_name_conflict(page, _Staged(rows)) is rows[0]
    # A wrong-member page (its own name among the others) is not this case.
    assert stage.model_name_conflict({"extracted_name": "Jerry Eduara", "other_names": ["Jerry Eduara"]},
                                     _Staged(rows)) is None
    monkeypatch.setattr(stage, "_field_raw", lambda f, *a: (0.9, "kv_row") if f == "name" else (None, "not_found"))
    from modules.extraction.results import row_confidence

    other = row_confidence(rows[0])
    assert stage.member_field_raw(page, _Staged(rows))["name"] == (round(max(0.3, max(0.9, other) - 0.10), 4), "kv_row")  # highest less 10 (2026-12-25)


class _StagedBoth:
    def __init__(self, names, dobs):
        self._rows = {"name": names, "dob": dobs}

    def rows(self, field_id):
        return self._rows.get(field_id, [])


def test_a_second_strong_name_or_dob_takes_the_highest_less_10_points(monkeypatch):
    from modules.extraction.results import row_confidence

    monkeypatch.setattr(stage, "_field_raw", lambda f, *a: (0.9, "kv_row") if f in ("name", "dob") else (None, "not_found"))
    other_name = {"value": "Paula Kord", "accepted": True, "selected": False, "model_score": 0.99, "score": 0.97}
    same_name = {"value": "Kimberly S Anderson", "accepted": True, "selected": True, "model_score": 0.99, "score": 0.99}
    other_dob = {"value": "04/02/1961", "accepted": True, "selected": False, "model_score": 0.99, "score": 0.98}
    weak_dob = {"value": "05/05/1970", "accepted": True, "selected": False, "model_score": 0.6, "score": 0.6}
    page = {"extracted_name": "Kimberly Anderson", "extracted_dob": "1950-01-01", "other_names": []}
    out = stage.member_field_raw(page, _StagedBoth([other_name, same_name], [other_dob, weak_dob]))
    assert out["name"] == (round(max(0.9, row_confidence(other_name)) - 0.10, 4), "kv_row")
    assert out["dob"] == (round(max(0.9, row_confidence(other_dob)) - 0.10, 4), "kv_row")
    # The same person only, and a weak second DOB: untouched.
    alone = stage.member_field_raw(page, _StagedBoth([same_name], [weak_dob]))
    assert alone["name"] == (0.9, "kv_row") and alone["dob"] == (0.9, "kv_row")


def _record(model_score):
    from modules.extraction.staging import StagedPage
    from modules.member.engine import verify_record

    expected = {"DummyFirstName": "Jane", "DummyMiddleName": "", "DummyLastName": "Public",
                "DummyDOB": "03/15/1980", "MemberID": ""}
    staged = StagedPage("1.png", {"fields": {"name": [
        {"key": "Patient", "sentence": "Patient: Mary Major", "value": "Mary Major", "accepted": True,
         "selected": True, "model_score": model_score},
        {"key": "Patient", "sentence": "Patient: Public, Jane", "value": "Public, Jane", "accepted": True, "selected": False},
    ]}})
    return verify_record("c", [{"page_no": 1, "page_name": "1.png", "text": "DOB 03/15/1980", "staged": staged}],
                         expected, "2").pages[0]


def test_sure_model_pick_makes_a_wrong_member_page():
    page = _record(0.95)
    assert page.other_names == ["Mary Major"] and not page.page_verified
    assert page.db_page_status == "wrong_member"


def test_unsure_model_pick_is_ignored():
    page = _record(0.9)
    assert page.other_names == [] and page.page_verified


def test_a_name_under_a_provider_key_is_not_a_second_person(monkeypatch):
    # Only rows read under the member's own keys (Patient, Name, ... keys.json) count.
    monkeypatch.setattr(stage, "_field_raw", lambda f, *a: (0.9, "kv_row") if f == "name" else (None, "not_found"))
    provider = {"key": "Provider", "value": "Jane Doe", "accepted": True, "selected": True, "model_score": 0.99, "score": 1.0}
    page = {"extracted_name": "Karen Romero", "other_names": []}
    assert stage.member_field_raw(page, _StagedBoth([provider], []))["name"] == (0.9, "kv_row")
    patient = {**provider, "key": "Patient"}
    assert stage.member_field_raw(page, _StagedBoth([patient], []))["name"][0] < 0.9


def test_a_keyless_name_beside_the_patients_dob_or_mrn_counts():
    """2026-12-13 (user; 65247852_55368110 page 3): "near:DOB" / "near:MRN" rows (a name beside the
    patient's DOB / ID in the header or footer) are a patient's, so two of them are two people (M2)."""
    from modules.member.stage import contenders, patient_key

    assert patient_key("name", {"key": "near:MRN"}) and patient_key("name", {"key": "near:DOB"})
    assert not patient_key("name", {"key": "Provider"})
    header = {"key": "near:DOB", "value": "Johnson Timothy", "accepted": True, "selected": True, "model_score": 0.9989}
    footer = {"key": "near:MRN", "value": "Doubler, Timothy A", "accepted": True, "selected": False, "model_score": 0.9960}
    people, _dates = contenders("Johnson Timothy", "1964-12-15", "Timothy Johnson", "1964-12-15", [header, footer], [])
    assert len(people) == 2


def test_extracted_other_names_carry_the_second_contender():
    """2026-12-13 (user: "Extracted should show the 2 entries no?")."""
    from modules.member.stage import with_contenders

    class Staged:
        def rows(self, field):
            return ([{"key": "near:DOB", "value": "Johnson Timothy", "accepted": True, "model_score": 0.9989},
                     {"key": "near:MRN", "value": "Doubler, Timothy A", "accepted": True, "model_score": 0.9960}]
                    if field == "name" else [])

    assert with_contenders([], "Johnson Timothy", "1964-12-15", "Timothy Johnson", "1964-12-15", Staged()) == [
        "Doubler, Timothy A"]
    assert with_contenders(None, "Johnson Timothy", None, "Timothy Johnson", None, None) is None


def test_the_llm_member_name_is_finals_or_the_manifests():
    """2026-12-13 (user: "If name near manifest make it manifest or one in Final")."""
    from modules.llm_assist.final_stage import check_member

    page = "Johnson Timothy  DOB 12/15/1964\\nTimothy A Johnson seen today"
    found = {"names": [{"value": "Timothy A Johnson"}], "matches_member": True, "confidence": 0.9}
    member_row = {"provided_name": "Timothy Johnson", "provided_dob": "1964-12-15"}
    got = check_member(found, {"member_name": "Johnson Timothy"}, member_row, page.replace("\\\\n", "\\n"))
    # 2026-12-14 (user: "convert to the manifest name and show"): the manifest's spelling, not Final's.
    assert got["name"] == "Timothy Johnson" and got["match"] is True
    got = check_member(found, {"member_name": None}, member_row, page.replace("\\\\n", "\\n"))
    assert got["name"] == "Timothy Johnson"


def test_a_joined_or_hyphenated_surname_is_one_person():
    """2026-12-17 (user: "why 2 names?"): "Martinez-Cruz Kevin" on the page is the manifest's "Kevin MartinezCruz"."""
    assert not names_conflict("Martinez-Cruz Kevin", "Kevin MartinezCruz")
    assert not names_conflict("Kevin Martinez Cruz", "Kevin MartinezCruz")
    assert names_conflict("Maria Cruz", "Kevin MartinezCruz")
    assert stage.with_contenders(["Martinez-Cruz Kevin"], "Martinez-Cruz Kevin", None, "Kevin MartinezCruz", None, None) == []
