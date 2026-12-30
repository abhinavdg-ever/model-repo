"""Small pure helpers for the one LLM stage (2026-12-06, user): numbers, dates and names compared the
way the answer checks need. Which pages go to the LLM is no longer decided here: each stage writes its
own flags (``common/llm_flags.py``; thresholds in ``resources/canon/llm_canon.json``).
"""
from __future__ import annotations

import re
from typing import Any, Optional


def number(value: Any) -> Optional[float]:
    try:
        return float(value) if value not in (None, "") and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def iso(value: Any) -> Optional[str]:
    """A DATE column / ISO text / any written date as YYYY-MM-DD, else None."""
    if value in (None, ""):
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()[:10]
    from modules.extraction.util.dates import canonical_date, is_iso_date

    text = str(value).strip()
    found = text[:10] if is_iso_date(text[:10]) else canonical_date(text)
    return found if is_iso_date(found) else None


def _person_key(name: Any) -> str:
    """A name compared without case, punctuation or word order ("DOE, JANE" == "Jane Doe")."""
    words = re.findall(r"[a-z]+", str(name or "").casefold())
    return " ".join(sorted(w for w in words if len(w) > 1))


_NAME_WORD = re.compile(r"[A-Za-z]+(?:['-][A-Za-z]+)*")
# Words beside a name on its line that are not part of it (a key, a role, a title).
_NOT_NAME = frozenset({"patient", "name", "client", "legal", "member", "pt", "dob", "mrn", "id", "acct", "account",
                       "printed", "by", "for", "re", "date", "of", "birth", "sex", "age", "dr", "mr", "mrs", "ms",
                       "md", "do", "np", "pa", "rn", "seen", "provider", "the", "and", "to", "from", "page"})


def clean_name(name: str) -> str:
    """2026-12-13 (user: the LLM gave "Robert B - 1076160"): the name's words only -- no numbers, IDs or
    separators."""
    return " ".join(_NAME_WORD.findall(str(name or "")))


def full_name_on_page(name: str, text: str, max_words: int = 5) -> str:
    """2026-12-13 (user: the LLM gave "King" or "Robert B" for "King Robert B - 1076160"): the whole name
    as printed on the line that holds ``name`` -- the run of name words around it, stopping at a number,
    a separator, a key ("Patient:") or a non-name word; ``name`` when it is not found or the run is longer
    than ``max_words``."""
    want = [w.casefold() for w in _NAME_WORD.findall(name or "")]
    if not want:
        return name
    for line in (text or "").splitlines():
        tokens = re.findall(r"[A-Za-z]+(?:['-][A-Za-z]+)*:?|\d+|[^\sA-Za-z\d]", line)
        words = [t.casefold() for t in tokens]
        for start in range(len(words) - len(want) + 1):
            if words[start:start + len(want)] != want:
                continue

            # 2026-12-14 (user; 70088443_56513704 page 2: "Tracy has completed"): a lowercase word beside a
            # capitalised name is prose, not part of the name.
            cased = any(c.isupper() for c in tokens[start])

            def is_name(t: str) -> bool:
                return (bool(_NAME_WORD.fullmatch(t)) and t.casefold() not in _NOT_NAME
                        and not (cased and t.islower()))

            lo, hi = start, start + len(want)
            while lo > 0 and is_name(tokens[lo - 1]):
                lo -= 1
            while hi < len(tokens) and is_name(tokens[hi]):
                hi += 1
            run = tokens[lo:hi]
            return " ".join(run) if len(run) <= max_words else name
    return name

def first_last(name: str, text: str = "") -> str:
    """2026-12-14 (user; 52750469_47615993 page 7: "Stephen R Hart rather than Hart, Stephen D"): another person's
    name shown first name first. "Hart, Stephen G" (a comma after the last name, in the LLM's value or on the page)
    and "Hart Stephen G" (a trailing middle initial) become "Stephen G Hart"; any other name stays as given."""
    words = _NAME_WORD.findall(str(name or ""))
    if len(words) < 2:
        return " ".join(words)
    comma = re.match(r"\s*([A-Za-z'-]+(?:\s+[A-Za-z'-]+)?)\s*,\s*\S", str(name or ""))
    if comma and len(comma.group(1).split()) < len(words):
        last = comma.group(1).split()
        return " ".join(words[len(last):] + last)
    if re.search(rf"\b{re.escape(words[0])}\s*,\s*{re.escape(words[1])}\b", text or "", re.I):
        return " ".join(words[1:] + words[:1])
    if len(words) == 3 and len(words[2]) == 1 and len(words[0]) > 1 and len(words[1]) > 1:
        return " ".join([words[1], words[2], words[0]])
    return " ".join(words)


def name_on_page(name: str, text: str) -> bool:
    """Every word of the LLM's name is on the page (it may not invent one). 2026-12-29 (user: "Not found when LLM is
    giving name"; the LLM read "Kastenia" where the OCR has "Kastania"): a word of MISREAD_MIN_LETTERS or more letters
    also counts when a page word is one letter away (an OCR misread)."""
    words = re.findall(r"[a-z]+", (name or "").casefold())
    page = set(re.findall(r"[a-z]+", (text or "").casefold()))

    def found(word: str) -> bool:
        if word in page:
            return True
        return len(word) >= MISREAD_MIN_LETTERS and any(abs(len(p) - len(word)) <= 1 and _one_edit(word, p) for p in page)

    return bool(words) and all(found(w) for w in words if len(w) > 1)


MISREAD_MIN_LETTERS = 5


def _one_edit(a: str, b: str) -> bool:
    """``a`` and ``b`` differ by at most one letter changed, added or dropped."""
    if a == b:
        return True
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    if len(a) > len(b):
        a, b = b, a
    return any(b[:i] + b[i + 1:] == a for i in range(len(b)))


def date_on_page(value: Any, text: str) -> bool:
    """The date is written on the page, in any form (2026-12-15, user: the LLM gave the manifest's DOB, not
    printed on the page)."""
    from modules.extraction.util.dates import find_dates

    wanted = iso(value)
    if not wanted:
        return False
    found = [iso(m.group(1)) for m in find_dates(text or "", ocr=True)]
    if wanted in found:
        return True
    # 2026-12-30 (user: "DOB found but not sent back"): a small printed date the OCR broke up
    # ("05/1 4/1970", "05/14/ 1970") is still the date the LLM read off the image: its month, day and year digits in
    # order with only spaces / punctuation between. A date one digit off is not (it may be the manifest's, 2026-12-15).
    y, m, d = wanted.split("-")
    for digits in (f"{m}{d}{y}", f"{int(m)}{int(d)}{y}", f"{m}{d}{y[2:]}"):
        if re.search(r"(?<!\d)" + r"[\s/.\-]{0,2}".join(digits) + r"(?!\d)", text or ""):
            return True
    return False


# 2026-12-14 (user; 52745170_48221115 page 9: "Legal name is not needed"): the label of another name of the same
# patient -- a legal name, AKA, preferred, maiden, former or nickname.
_ALIAS_LABEL = r"(?:legal\s+name|a\.?\s?k\.?\s?a\.?|also\s+known\s+as|preferred(?:\s+name)?|maiden(?:\s+name)?|former(?:ly|\s+name)?|original(?:\s+name)?|nick\s*name|alias)"


def labels_as(name: str, form: str, text: str) -> bool:
    """``name`` is printed right before an alias label that carries ``form`` ("Mary Roe (Legal name: Jane Smith)"):
    one patient in two forms (2026-12-27, user)."""
    def body(n: str) -> str:
        return r"\W+".join(re.escape(w) for w in re.findall(r"[A-Za-z]+", n or ""))
    a, b = body(name), body(form)
    return bool(a and b) and re.search(rf"(?i){a}\W{{0,4}}{_ALIAS_LABEL}\W{{0,4}}{b}", text or "") is not None


def alias_name(name: str, text: str) -> bool:
    """The name is printed right after an alias label ("(Legal name: Elizabeth McCall)"): the patient's other
    name, not another patient."""
    words = re.findall(r"[A-Za-z]+", name or "")
    if not words:
        return False
    body = r"\W+".join(re.escape(w) for w in words)
    return re.search(rf"(?i){_ALIAS_LABEL}\W{{0,4}}{body}", text or "") is not None
