"""2026-12-17 (user): is a note Spanish? Made-up text."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core-pipeline"))

from modules.ocr.language import detect, detect_note  # noqa: E402

SPANISH = ("Nombre del paciente: Juan Pérez. Fecha de la cita: 12/03/2025. El paciente refiere dolor de cabeza "
           "desde hace tres días, sin fiebre. Se le indica tratamiento con los medicamentos de su médico y "
           "control en una semana para la revisión de la presión arterial. No hay alergias conocidas.")
ENGLISH = ("Patient name: John Doe. Date of visit: 03/12/2025. The patient reports a headache for three days with "
           "no fever. He was given treatment with his medications and will return in one week for a review of "
           "the blood pressure. There are no known allergies and the exam is normal.")


def test_a_spanish_note_is_spanish():
    assert detect(SPANISH).language == "spanish"
    assert detect_note([SPANISH, SPANISH]).is_spanish


def test_an_english_note_is_english():
    assert detect(ENGLISH).language == "english"


def test_a_bilingual_note_is_mixed_and_a_short_page_unknown():
    assert detect_note([ENGLISH, SPANISH]).language in ("mixed", "spanish")
    assert detect("Fecha 12/03/2025").language == "unknown"
