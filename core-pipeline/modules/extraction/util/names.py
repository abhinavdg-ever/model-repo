"""Words that are never part of a person's name, shared by the member name and the signer name.

The list lives in Util/not_name_words.txt (one word per line) so it can grow without code changes.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_PATH = Path(__file__).with_name("not_name_words.txt")


@lru_cache(maxsize=1)
def not_name_words() -> frozenset[str]:
    if not _PATH.is_file():
        return frozenset()
    words = set()
    for raw in _PATH.read_text(encoding="utf-8").splitlines():
        word = raw.split("#", 1)[0].strip().casefold()
        if word:
            words.add(word)
    return frozenset(words)


# A long listed word is still recognised with this many OCR slips ('Transcnption'), or by its
# first letters when OCR garbled its end ('Transcnplon', 'Transonption').
_LONG = 9
_LONG_SLIPS = 2
_PREFIX = 6
# Listed words this long (transcription, interpretation) take one slip more.
_VERY_LONG = 12


def _distance(left: str, right: str) -> int:
    """Levenshtein distance (small inputs)."""
    previous = list(range(len(right) + 1))
    for i, char in enumerate(left, start=1):
        current = [i]
        for j, other in enumerate(right, start=1):
            current.append(min(current[j - 1] + 1, previous[j] + 1, previous[j - 1] + (char != other)))
        previous = current
    return previous[-1]


@lru_cache(maxsize=1)
def _long_words() -> tuple[str, ...]:
    return tuple(word for word in not_name_words() if len(word) >= _LONG)


@lru_cache(maxsize=4096)
def is_not_name(text: str) -> bool:
    """A printed word ('Provider', 'ATTENDING', 'Physician:') that is never part of a name. A
    word of nine letters or more also matches with up to two OCR slips ('Transcnption')."""
    word = text.strip(" ,;:.()[]").casefold()
    if word in not_name_words():
        return True
    if len(word) < _LONG or not word.isalpha():
        return False
    return any(
        abs(len(word) - len(listed)) <= _LONG_SLIPS + 1
        and (
            _distance(word, listed) <= _LONG_SLIPS + (len(listed) >= _VERY_LONG)
            or word[:_PREFIX] == listed[:_PREFIX]
        )
        for listed in _long_words()
    )
