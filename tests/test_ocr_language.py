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
    """2026-12-17 (user: "--pages write page_list"); 2026-12-19: each page's own call (strong evidence only) and its
    Spanish share."""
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
    assert written[:3] == [("unknown", "A", "1.jpg"), ("spanish", "A", "2.jpg"), ("english", "A", "3.jpg")]
    assert written[3:] == [(0.0, "A", "1.jpg"), (1.0, "A", "2.jpg"), (0.0, "A", "3.jpg")]


# 2026-12-19 (user: "can spanish check be run during the pipeline and updates?")

def test_the_chart_call_is_every_page_word_weighted():
    from modules.ocr.language import chart_call

    short = "Firma"  # too few words: unknown on its own, and stays unknown in a Spanish chart (strong evidence only)
    whole, pages = chart_call([(1, SPANISH), (2, SPANISH), (3, short), (4, ""), (5, SPANISH)])
    assert whole.language == "spanish" and whole.spanish_share > 0.80
    assert {p: c.language for p, c in pages.items()} == {1: "spanish", 2: "spanish", 3: "unknown", 4: "unknown",
                                                          5: "spanish"}
    # An English page late in the chart now counts (the first-3-pages sample missed it).
    assert chart_call([(1, SPANISH), (2, SPANISH), (3, SPANISH), (4, ENGLISH)])[0].language == "mixed"
    assert chart_call([(1, SPANISH), (2, SPANISH), (3, ENGLISH)])[0].language == "mixed"  # 69% Spanish: not strong
    assert chart_call([(1, ENGLISH), (2, short)])[0].language == "english"
    whole, pages = chart_call([(1, ""), (2, "  ")])
    assert whole.language == "unknown" and whole.spanish_share == 0.0


def test_spanish_needs_very_strong_evidence():
    """2026-12-19 (user: "only very strong evidence"): over 80% Spanish and 20+ Spanish words."""
    from modules.ocr.language import detect

    few = "El paciente de la clinica con dolor en el pecho y la cabeza para su cita"  # Spanish, under 20 words
    assert detect(few).language != "spanish"
    two_thirds = SPANISH + " " + ENGLISH[: len(ENGLISH) // 2]
    call = detect(two_thirds)
    assert 0.25 <= call.spanish_share <= 0.80 and call.language == "mixed"
    assert detect(SPANISH).language == "spanish" and detect(SPANISH).spanish_share > 0.8





def test_the_section_headers_stage_writes_the_languages(monkeypatch):
    import contextlib

    import common.db as db
    from common.db.memory_store import MemoryStore
    from modules.ocr import stage_section_headers as stage

    store = MemoryStore()
    store.charts[7] = {"id": 7}
    store.pages[1] = {"id": 1, "chart_id": 7, "page_number": 1}
    store.pages[2] = {"id": 2, "chart_id": 7, "page_number": 2}
    texts = {"azuredocintel": {1: SPANISH}, "docling": {2: SPANISH}, "tesseract": {2: ENGLISH}}
    monkeypatch.setattr(stage, "connect", lambda: contextlib.nullcontext(store))
    monkeypatch.setattr(stage, "get_ocr_texts", lambda conn, chart_id, engine: texts[engine])
    monkeypatch.setattr(db, "list_pages", lambda conn, chart_id: [store.pages[1], store.pages[2]])

    assert stage.tag_language(7) == {"language": "spanish", "spanish_share": 1.0, "spanish_pages": 2}
    assert store.charts[7]["language"] == "spanish" and store.charts[7]["spanish_share"] == 1.0
    assert store.pages[1]["spanish_share"] == 1.0
    assert store.pages[1]["language"] == "spanish" and store.pages[2]["language"] == "spanish"


def test_a_language_problem_never_stops_the_stage(monkeypatch):
    from modules.ocr import stage_section_headers as stage

    def broken():
        raise RuntimeError("no database")

    monkeypatch.setattr(stage, "connect", broken)
    out = stage.tag_language(7)
    assert out["language"] is None and "no database" in out["language_error"]
