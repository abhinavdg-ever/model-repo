"""2026-12-16 Extraction drop: a DOB told by 'born' beside the member's name, on a page with no other DOB. Made up."""
from modules.extraction.member_dob.extract import BORN_SOURCE, extract_born_dates
from modules.extraction.util.geometry import Box, Word


def _line(text, top, start=0):
    words, x = [], 50.0
    for k, token in enumerate(text.split()):
        width = 12.0 * len(token)
        words.append(Word(start + k, token, Box(x, top, x + width, top + 20)))
        x += width + 10
    return words


def _page(first_line):
    lines = [first_line, "Visit Date 03/04/2025 office follow up", "Assessment and plan reviewed today"]
    words = []
    for n, text in enumerate(lines):
        words += _line(text, 100 + 60 * n, start=len(words))
    return words


def test_born_line_beside_the_member_gives_the_dob():
    words = _page("Jane Placeholder - 79 y.o. Female; born Nov. 27, 1945")
    hits = extract_born_dates(words, 1100.0, ["Jane Placeholder"])
    assert hits and hits[0].source == BORN_SOURCE and "1945" in hits[0].value, [h.value for h in hits]


def test_a_relatives_birth_is_not_the_dob():
    words = _page("Her daughter Mary Placeholder was born 03/04/1990")
    assert extract_born_dates(words, 1100.0, ["Jane Placeholder"]) == []
