"""Is a page's (or a note's) OCR text Spanish? (2026-12-17, user: "reads the ocr text of 2-3 pages of a note and
tells if it is spanish or not").

No model and no extra package: common function words of each language are counted, words both languages share
("a", "no", "o", "me" ...) left out, plus Spanish-only letters (ñ, ¿, ¡, accented vowels). Medical charts carry
English and Spanish headers side by side, so the call is by share, not by any single word:

* ``spanish``: only on very strong evidence (2026-12-19, user; LLM design "Spanish pages: budget 100%"): Spanish
  words are more than ``SPANISH_SHARE`` (80%) of the function words found, and there are at least
  ``MIN_SPANISH_WORDS`` Spanish words (was 60% and 12 words, 2026-12-17);
* ``mixed``: Spanish at least ``MIXED_SHARE`` (a bilingual form, or English with Spanish sections);
* ``english``: otherwise;
* ``unknown``: too few function words to tell (a short or unreadable page).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

SPANISH_SHARE = 0.80
MIN_SPANISH_WORDS = 20
MIXED_SHARE = 0.25
MIN_WORDS = 12

# Function words and very common chart words; nothing that is also an English word.
SPANISH_WORDS = frozenset("""
de la que el en y los del se las por un para con una su al lo como más mas pero sus le ya este esta
porque entre cuando muy sin sobre también tambien hasta hay donde quien desde todo nos durante todos uno les
ni contra otros ese eso ante ellos e esto mí antes algunos qué unos yo otro otras otra él tanto esa estos mucho
quienes nada muchos cual poco ella estar estas algunas algo nosotros mi mis tú te ti tu tus ellas nosotras
vosotros os mío mía tuyo suyo nuestro nuestra fue ser es son está están estaba tiene tienen tenía
paciente médico medico fecha nombre dolor años edad historia examen diagnóstico diagnostico tratamiento
medicamentos medicamento cita consulta dirección direccion teléfono telefono firma doctor enfermera
hospital clínica clinica sexo masculino femenino presión presion arterial cabeza pecho abdomen piel
síntomas sintomas alergias ninguna ninguno sí
""".split())

ENGLISH_WORDS = frozenset("""
the and of to in is for with on was are as at by this that be or from has have had were will an it its
not but which their there been they he she his her we our you your who what when where would should could
patient date name pain history exam diagnosis treatment medications medication visit address phone
signature doctor nurse clinic sex male female pressure blood head chest abdomen skin symptoms allergies none
yes reviewed denies reports
""".split())

SPANISH_LETTERS = re.compile(r"[ñÑ¿¡]|[áéíóúÁÉÍÓÚ]")
WORD = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+")


@dataclass(frozen=True)
class LanguageCall:
    language: str  # spanish | mixed | english | unknown
    spanish_share: float  # Spanish words / (Spanish + English words), 0-1
    spanish_words: int
    english_words: int
    spanish_letters: int  # ñ, ¿, ¡ and accented vowels

    @property
    def is_spanish(self) -> bool:
        return self.language == "spanish"

    def as_dict(self) -> dict[str, object]:
        return {"language": self.language, "spanish_share": round(self.spanish_share, 3),
                "spanish_words": self.spanish_words, "english_words": self.english_words,
                "spanish_letters": self.spanish_letters}


def detect(text: str) -> LanguageCall:
    """The language of one text (a page, or several pages joined)."""
    words = [w.lower() for w in WORD.findall(text or "")]
    es = sum(1 for w in words if w in SPANISH_WORDS)
    en = sum(1 for w in words if w in ENGLISH_WORDS)
    letters = len(SPANISH_LETTERS.findall(text or ""))
    # Accented letters back the words up (OCR often drops them, so they only ever add).
    es_weight = es + min(letters, es) * 0.5
    found = es_weight + en
    share = es_weight / found if found else 0.0
    if es + en < MIN_WORDS:
        language = "unknown"
    elif share > SPANISH_SHARE and es >= MIN_SPANISH_WORDS:
        language = "spanish"
    elif share >= MIXED_SHARE:
        language = "mixed"
    else:
        language = "english"
    return LanguageCall(language, share, es, en, letters)


def detect_note(pages: Iterable[str]) -> LanguageCall:
    """The language of a note from its pages' texts (2-3 pages are enough): the pages read as one text."""
    return detect("\n".join(p for p in pages if p))


SAMPLE_PAGES = 3


def chart_call(pages: list[tuple[int, str]], sample: int = SAMPLE_PAGES) -> tuple[str, dict[int, str]]:
    """A chart's language and each page's (2026-12-19, user: "can spanish check be run during the pipeline"): the
    chart's call is its first ``sample`` pages with enough words, read together; each page is its own call. ``pages``: [(page id, best OCR text)] in page order. No text anywhere: unknown."""
    calls = [(page_id, text or "", detect(text or "")) for page_id, text in pages]
    if not any(text.strip() for _, text, _ in calls):
        return "unknown", {page_id: "unknown" for page_id, _, _ in calls}
    readable = [text for _, text, call in calls if call.language != "unknown"][:sample]
    chart = detect_note(readable or [text for _, text, _ in calls][:sample]).language
    out = {}
    # 2026-12-19 (user: "only very strong evidence"): a page is Spanish on its own text only; a short or mixed page
    # in a Spanish chart keeps its own call (it was marked Spanish with the chart).
    return chart, {page_id: call.language for page_id, _, call in calls}


def page_calls(pages: list[tuple[int, str]]) -> dict[int, LanguageCall]:
    """Each page's own call, with its Spanish share (stored as page_list.spanish_share)."""
    return {page_id: detect(text or "") for page_id, text in pages}
