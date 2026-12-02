"""2026-12-02 (user): the member found by the manifest search and KV Extract's own pick of another
person are both kept (member Yes, other No) unless one name is a close match or contained in the
other; the name's confidence is the average of the two rows'."""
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
    assert stage.member_field_raw(page, _Staged(rows))["name"] == (round((0.9 + other) / 2, 4), "kv_row")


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
