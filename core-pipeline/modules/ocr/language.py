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
    return _call(es, en, len(SPANISH_LETTERS.findall(text or "")))


def _call(es: int, en: int, letters: int) -> LanguageCall:
    """The rule, on word counts: one page's, or a whole chart's summed."""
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


def aggregate(calls: Iterable[LanguageCall]) -> LanguageCall:
    """A chart's call from its pages' calls: their word counts summed, then the same rule. Word-weighted, so a
    long page counts more than a short one; every page counts, not a sample."""
    calls = list(calls)
    return _call(sum(c.spanish_words for c in calls), sum(c.english_words for c in calls),
                 sum(c.spanish_letters for c in calls))


def page_calls(pages: list[tuple[int, str]]) -> dict[int, LanguageCall]:
    """Each page's own call, with its Spanish share (stored as page_list.spanish_share)."""
    return {page_id: detect(text or "") for page_id, text in pages}


def chart_call(pages: list[tuple[int, str]]) -> tuple[LanguageCall, dict[int, LanguageCall]]:
    """The chart's call (every page, word-weighted: chart_list.language + chart_list.spanish_share) and each page's
    own (page_list.language + page_list.spanish_share). ``pages``: [(page id, best OCR text)]. A page is Spanish on
    its own text only; no text anywhere: unknown."""
    by_page = page_calls(pages)
    return aggregate(by_page.values()), by_page
