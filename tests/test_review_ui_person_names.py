"""2026-12-25 (user; 66593523_56318774 page 8): an archive label read as another name ("Cw Historical") is no
second patient in review-ui either -- older runs are filtered on display, so the page scores Yes."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "review-ui" / "backend"))

from app.store.rows import person_names  # noqa: E402


def test_an_archive_label_is_not_another_patient():
    assert person_names(["Cw Historical", "Jane Doe"]) == ["Jane Doe"]
