"""2026-12-13 (user: "how is this cardiology man? We can hardcode for some subtypes"; "continue logic
shouldn't change speciality"): a type with a fixed specialty takes it; a page keeps its own specialty."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.page_classify.type_specialty import fixed_specialty  # noqa: E402


def test_fixed_specialties():
    assert fixed_specialty("Diagnostic Study (Corneal Topography)", "Lab Report") == "Ophthalmology"
    assert fixed_specialty("Corneal Topography") == "Ophthalmology"
    assert fixed_specialty("Diagnostic Study (Echocardiogram Report)") == "Cardiology"
    assert fixed_specialty("Diagnostic Study (Electrocardiogram (EKG/ECG) Report)") == "Cardiology"
    assert fixed_specialty("Diagnostic Study (Carotid Duplex Report)") is None
    assert fixed_specialty("Assessment and Plan", "Progress Note") is None


def test_continuity_no_longer_sets_the_specialty():
    import inspect

    from modules.imaging_final import stage

    source = inspect.getsource(stage)
    assert "specialty_of = encounter_specialties(" not in source
