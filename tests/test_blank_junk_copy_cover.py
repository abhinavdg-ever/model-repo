"""2026-12-16 (user: "Yes!" -- a "Copia de Expediente Medico" records-copy cover is Junk / Cover Page). Made up."""
from modules.blank_junk import method

FOOTER = "Certifico que este documento es copia fiel y exacta del original en poder de la clinica " * 3
COVER = "\n".join(["Clinica Placeholder", "Nombre de paciente: Nombre Apellido", "Numero de Expediente: 000-00-00000",
                   "Clinica: RECORD MEDICO", "Copia de Expediente Médico", FOOTER])


def _decide(text, **kw):
    inputs = method.PageInputs(text=text, pass_no=2, **kw)
    inputs.bert = {"p_keep": 0.995, "p_junk": 0.004, "p_blank": 0.001}
    return method.decide(inputs)


def test_records_copy_cover_is_junk_cover_page_even_when_the_model_keeps_it():
    verdict = _decide(COVER)
    assert verdict.code == method._junk_code("Cover Page") and verdict.rule == "R4h", verdict.reason


def test_not_on_a_signed_page_or_a_footer_only_mention():
    assert _decide(COVER, signed=True).rule != "R4h"
    note = "\n".join(["Historial y Evaluacion Inicial"] + ["Diagnostico: texto clinico de la nota"] * 10 + [FOOTER])
    assert method.copy_cover(note) is None


def test_not_on_a_long_page():
    assert method.copy_cover(COVER + "\n" + "palabra " * 200) is None
