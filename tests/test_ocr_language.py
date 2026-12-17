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


def test_the_check_writes_each_charts_language_to_chart_list():
    """2026-12-17 (user): utilities/spanish_check.py writes chart_list.language, pausing the updated_at trigger."""
    import contextlib
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "spanish_check", Path(__file__).resolve().parents[1] / "utilities" / "spanish_check.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)

    class Conn:
        def __init__(self):
            self.sql, self.rows = [], []

        @contextlib.contextmanager
        def transaction(self):
            yield

        def execute(self, sql, *args):
            self.sql.append(sql)

        @contextlib.contextmanager
        def cursor(self):
            conn = self

            class Cur:
                def executemany(self, sql, rows):
                    conn.rows = list(rows)
            yield Cur()

    conn = Conn()
    check.write_languages(conn, [{"chart": "A", "language": "spanish"}, {"chart": "B", "language": "english"},
                                 {"chart": "C", "language": "not found"}])
    assert conn.rows == [("spanish", "A"), ("english", "B")]
    assert any("DISABLE TRIGGER" in s for s in conn.sql) and any("ENABLE TRIGGER" in s for s in conn.sql)


def test_the_check_writes_each_pages_language_to_page_list():
    """2026-12-17 (user: "--pages write page_list"): a page marked Spanish is written spanish, else its own call."""
    import contextlib
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "spanish_check", Path(__file__).resolve().parents[1] / "utilities" / "spanish_check.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    written = []

    class Conn:
        @contextlib.contextmanager
        def transaction(self):
            yield

        @contextlib.contextmanager
        def cursor(self):
            class Cur:
                def executemany(self, sql, rows):
                    assert "UPDATE page_list" in sql
                    written.extend(rows)
            yield Cur()

    pages = [("page 1 (1.jpg)", "Fax"), ("page 2 (2.jpg)", SPANISH), ("page 3 (3.jpg)", ENGLISH)]
    check.write_page_languages(Conn(), check.page_rows("A", pages, "spanish"))
    assert written == [("spanish", "A", "1.jpg"), ("spanish", "A", "2.jpg"), ("english", "A", "3.jpg")]
