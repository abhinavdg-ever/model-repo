"""Member verification engine.

Ported from the V1 ``Member_Verification/run.py``. Function names,
call order and decision logic match the reference so a pipeline run is diffable
against a V1 run page for page.

What the reference did that this keeps
--------------------------------------
* **Expected-member driven.** Every field is looked for *because the manifest
  says what to look for* — the page is searched for this member's name, DOB and
  MemberID. It is not a blind "extract a name, then compare".
* **Rules first, NER only on a miss.** ``extract_page_fields`` runs the whole-page
  rules for each of the three fields; only a field the rules did not find
  escalates to the NER layer, which builds a sentence around the matching key
  ("Patient Name: Robert Smith") and reads that. A page the rules already
  matched costs no model time.
* **The wrong-member escalation.** When the rules found a name but the page
  still failed verification, NER runs anyway — to find out whether the page
  names *a different* member. That is the only way a page becomes
  ``wrong_member``, and wrong-member pages are what reject a document.
* **what-if thresholds.** Document decision is Accept/Reject on
  ``wrong pages >= min(5, ceil(10% of pages))``, from ``what_if_rules``.

What differs, and why
---------------------
* ``name_mode`` comes from the manifest row's populated name parts rather than
  from a CSV header set — same two/three-word semantics.
* The NER layer can be switched off (``MEMBER_NER_ENABLED=false``). When it is,
  ``ner_enabled=False`` is stamped on the result so a rules-only run is never
  read as a full one. With the layer on, the reference's fail-loud contract on
  an unloadable model is unchanged.
* Results are returned as dataclasses for the stage to persist, instead of being
  written straight to CSV rows. The reference's CSV column names are preserved
  in :func:`page_result_to_v1_row` for diffing.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from .extractors.ner_based.config import ner_enabled as NER_ENABLED
from .extractors.ner_based.dob import extract_dob_ner
from .extractors.ner_based.member_id import extract_member_id_ner
from .extractors.ner_based.name import name_candidates, pick_name
from .extractors.rule_based.dob import date_parts_match, extract_dob
from .extractors.rule_based.member_id import extract_member_id
from .extractors.rule_based.name_common import tokenize
from .extractors.rule_based.name_2_words import extract_name_2_words
from .extractors.rule_based.name_3_words import extract_name_3_words
from .rules.base_rules import is_present
from .rules.name_2_words_rules import verify_two_word_name
from .rules.name_3_words_rules import verify_three_word_name
from .rules.what_if_rules import (
    ACCEPT,
    PAGE_NOT_VERIFIED,
    PAGE_VERIFIED,
    PAGE_WRONG_MEMBER,
    REJECT,
    SPLIT,
    apply_what_if,
    count_wrong_member,
    page_status,
    reject_threshold,
)
from .rules.wrong_member_rules import wrong_member_on_page

logger = logging.getLogger(__name__)

# V1 page bucket -> member_extraction_results.page_status
PAGE_STATUS_DB = {
    PAGE_VERIFIED: "verified",
    PAGE_WRONG_MEMBER: "wrong_member",
    PAGE_NOT_VERIFIED: "not_verified",
}

# V1 detection source -> member_extraction_results.detection_source_*
DETECTION_SOURCE_DB = {"rule based": "rule_based", "ner": "ner", "": ""}


@dataclass
class PageResult:
    """One page's verification outcome (one member_extraction_results row)."""

    page_no: int
    page_name: str
    detected_name: str
    detected_dob: str
    detected_member_id: str
    detection_source_name: str
    detection_source_dob: str
    detection_source_member_id: str
    ner_key_source_name: str
    ner_key_source_dob: str
    ner_key_source_member_id: str
    page_verified: bool
    page_status: str          # V1 bucket: Verified / Wrong_Member / Not_Verified
    ner_names: list[str] = field(default_factory=list)
    # The people the page names who are not the manifest member (2026-10-27).
    other_names: list[str] = field(default_factory=list)

    @property
    def db_page_status(self) -> str:
        return PAGE_STATUS_DB.get(self.page_status, "not_verified")


@dataclass
class RecordResult:
    """A chart's verification outcome (one member_verification_summary row)."""

    record_id: str
    name_mode: str
    total_pages: int
    pages_checked: int
    pages_verified: int
    pages_wrong_member: int
    pages_not_verified: int
    reject_threshold: int
    document_decision: str    # Accept / Reject / Split (2026-11-29)
    ner_enabled: bool
    model_id: Optional[str]
    pages: list[PageResult] = field(default_factory=list)
    expected: dict[str, str] = field(default_factory=dict)

    @property
    def db_document_decision(self) -> str:
        return {ACCEPT: "accept", SPLIT: "split"}.get(self.document_decision, "reject")


def expected_from_manifest(row: dict[str, Any]) -> dict[str, str]:
    """manifest_member_list row -> the reference's `expected` dict.

    Key names are the reference's (DummyFirstName, ...) so every ported rule
    reads them unchanged.
    """

    def _s(value: Any) -> str:
        return "" if value is None else str(value).strip()

    dob = row.get("member_dob")
    dob_text = ""
    if dob:
        # The reference's rule extractor parses DummyDOB as MM/DD/YYYY.
        if hasattr(dob, "strftime"):
            dob_text = dob.strftime("%m/%d/%Y")
        else:
            dob_text = _s(dob)

    first = _s(row.get("first_name"))
    middle = _s(row.get("middle_name"))
    last = _s(row.get("last_name"))

    # Fall back to splitting member_name when the parts were never populated.
    if not first and not last:
        parts = [p for p in _s(row.get("member_name")).split() if p]
        if len(parts) == 2:
            first, last = parts
        elif len(parts) >= 3:
            first, middle, last = parts[0], parts[1], parts[-1]
        elif len(parts) == 1:
            first = parts[0]

    return {
        "DummyFirstName": first,
        "DummyMiddleName": middle,
        "DummyLastName": last,
        "DummyDOB": dob_text,
        "MemberID": _s(row.get("external_member_id")),
    }


def detect_name_mode(expected: dict[str, str]) -> str:
    """'3' when a middle name is known, '2' for first+last, '' when unusable.

    The reference read this off the system-input CSV's header set; the manifest
    carries the same information in which name parts are populated.
    """
    first = (expected.get("DummyFirstName") or "").strip()
    middle = (expected.get("DummyMiddleName") or "").strip()
    last = (expected.get("DummyLastName") or "").strip()
    if first and middle and last:
        return "3"
    if first and last:
        return "2"
    return ""


# --- ported verbatim from run.py -------------------------------------------


def extract_full_name_rule(ocr_text: str, expected: dict[str, str], name_mode: str) -> str:
    if name_mode == "3":
        return extract_name_3_words(
            ocr_text,
            expected["DummyFirstName"],
            expected["DummyMiddleName"],
            expected["DummyLastName"],
        )
    if name_mode == "2":
        return extract_name_2_words(
            ocr_text,
            expected["DummyFirstName"],
            expected["DummyLastName"],
        )
    return "N/A"


def extract_page_fields(
    ocr_text: str,
    expected: dict[str, str],
    name_mode: str,
    model_id: Optional[str],
) -> tuple[dict[str, str], Optional[list[tuple[float, str, str]]]]:
    """Return (page fields, NER name candidates or None if NER never ran).

    Every field is looked for with the rules over the whole page first. Only
    where the rules find nothing does the page go to the NER layer, which
    builds a sentence around the matching key and reads that. So a page whose
    details the rules already matched costs no model time at all.
    """
    people: Optional[list[tuple[float, str, str]]] = None

    name = extract_full_name_rule(ocr_text, expected, name_mode)
    if is_present(name):
        name_source, name_key = "rule based", ""
    else:
        # The rules found no name on this page, so escalate to NER: build the
        # sentence around each patient-name key and read it with the model.
        people = name_candidates(ocr_text, model_id)
        name, name_key = pick_name(
            people,
            expected["DummyFirstName"],
            expected["DummyLastName"],
            expected["DummyMiddleName"],
            name_mode,
        )
        name_source = "ner" if is_present(name) else ""
        if not is_present(name):
            name_key = ""

    dob = extract_dob(ocr_text, expected["DummyDOB"])
    if is_present(dob):
        dob_source, dob_key = "rule based", ""
    else:
        dob, dob_key = extract_dob_ner(ocr_text, expected["DummyDOB"], model_id)
        dob_source = "ner" if is_present(dob) else ""
        if not is_present(dob):
            dob_key = ""

    member_id = extract_member_id(ocr_text, expected["MemberID"])
    if is_present(member_id):
        id_source, id_key = "rule based", ""
    else:
        member_id, id_key = extract_member_id_ner(ocr_text, expected["MemberID"], model_id)
        id_source = "ner" if is_present(member_id) else ""
        if not is_present(member_id):
            id_key = ""

    fields = {
        "Detected_Full_Name": name,
        "Detection_Source_Name": name_source,
        "ner_key_source_Name": name_key,
        "Detected_DOB": dob,
        "Detection_Source_DOB": dob_source,
        "ner_key_source_DOB": dob_key,
        "Detected_MemberID": member_id,
        "Detection_Source_MemberID": id_source,
        "ner_key_source_MemberID": id_key,
    }
    return fields, people


def verify_page(
    expected: dict[str, str],
    name_mode: str,
    found_name: str,
    dob: str,
    member_id: str,
) -> bool:
    # 2026-11-29 (user; client workbook rows 14, 23): the DOB / member ID read must BE the
    # manifest's, not merely be there. A wrong DOB and an unreadable one both count as no DOB.
    # A manifest without the value keeps the old test (present).
    from .rules.field_match import dob_matches, member_id_matches

    want_dob = (expected.get("DummyDOB") or "").strip()
    want_id = (expected.get("MemberID") or "").strip()
    dob_ok = is_present(dob) and (dob_matches(dob, want_dob) if is_present(want_dob) else True)
    id_ok = is_present(member_id) and (member_id_matches(member_id, want_id) if is_present(want_id) else True)
    if name_mode == "3":
        status = verify_three_word_name(
            found_name,
            expected["DummyFirstName"],
            expected["DummyMiddleName"],
            expected["DummyLastName"],
            dob_ok,
            id_ok,
        )
    elif name_mode == "2":
        status = verify_two_word_name(
            found_name,
            expected["DummyFirstName"],
            expected["DummyLastName"],
            dob_ok,
            id_ok,
        )
    else:
        status = "Reject"
    return status == "Accept"


def classify_page(
    ocr_text: str,
    ner_names: list[str],
    expected: dict[str, str],
    name_mode: str,
    verified: bool,
) -> str:
    """Verified / wrong member / not verified for one page.

    A page counts as wrong member only when a patient-name context on the page
    names someone other than the expected member. A page with nothing detected
    is not considered.
    """
    wrong_member = not verified and wrong_member_on_page(
        ocr_text,
        expected,
        name_mode,
        ner_names,
    )
    return page_status(verified=verified, wrong_member=wrong_member)


def document_verified(page_statuses: list[str], total: int,
                      wrong_page_numbers: Optional[list[int]] = None) -> str:
    return apply_what_if(page_statuses, total, wrong_page_numbers)


# --- chart-level driver -----------------------------------------------------


def trim_extracted_name(extracted: str, expected: dict[str, str]) -> str:
    """Drop words before the member's name and after it.

    "Abhinav X Dasgupta alias of" against manifest "Abhinav Dasgupta" becomes
    "Abhinav X Dasgupta". Words between the first and last name stay, and the
    names may sit in either order. A name that is not this member is left
    unchanged.
    """
    raw = (extracted or "").strip()
    if not raw or raw.upper() == "N/A":
        return extracted
    first = (expected.get("DummyFirstName") or "").strip()
    middle = (expected.get("DummyMiddleName") or "").strip()
    last = (expected.get("DummyLastName") or "").strip()
    if not first or not last:
        return extracted
    # Every word of every part: a part of several words ("Le Blanc") anchors on each.
    anchors = {word.casefold() for part in (first, middle, last) if part for word in tokenize(part)}
    tokens = tokenize(raw)
    hits = [index for index, token in enumerate(tokens) if token.casefold() in anchors]
    found = {tokens[index].casefold() for index in hits}
    if not all(word.casefold() in found for part in (first, last) for word in tokenize(part)):
        return extracted
    start, end = hits[0], hits[-1]
    if start == 0 and end == len(tokens) - 1:
        return extracted
    return " ".join(tokens[start : end + 1])


# 2026-12-02 (user): KV Extract's other person counts only when its model_score is above this.
MODEL_CONFLICT_MIN_SCORE = 0.9


def _same_word(a: str, b: str) -> bool:
    """One name word against another: equal, an initial of it, or an OCR slip (ratio >= 0.85)."""
    from difflib import SequenceMatcher

    # 2026-12-29 (user): a capital I and a small l are one letter on a scan ("AI" = "Al").
    a, b = a.replace("l", "i"), b.replace("l", "i")
    if a == b:
        return True
    if len(a) == 1 or len(b) == 1:
        return a[0] == b[0]
    return min(len(a), len(b)) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.85


NAME_SUFFIXES = frozenset({"sr", "jr", "ii", "iii", "iv"})


def names_conflict(model: str, member: str) -> bool:
    """2026-12-02 (user): the model's name and the member's name are two people -- not a close
    match and neither contained in the other. Every word of the shorter name found in the longer
    (an initial or an OCR slip counts) is one person: "Jerry Williams" / "Jerry W". "William
    Jerry" / "Jerry Eduara": two."""
    # 2026-12-14 (user; 70097908_56517826: "Barbara Sr contained so should be 1 name"): a suffix (Sr, Jr, II ...)
    # is not a name word.
    a = [w.casefold() for w in tokenize(model) if w and w.casefold().rstrip(".") not in NAME_SUFFIXES]
    b = [w.casefold() for w in tokenize(member) if w and w.casefold().rstrip(".") not in NAME_SUFFIXES]
    if not a or not b:
        return False
    # 2026-12-17 (user; 56188460_51108016 "why 2 names?"): a surname written joined or split
    # ("Martinez-Cruz" / "MartinezCruz") is one word: next words are also tried joined.
    def found(short: list[str], long_: list[str]) -> bool:
        pool = long_ + [x + y for x, y in zip(long_, long_[1:])]
        return all(any(_same_word(w, other) for other in pool) for w in short)

    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return not (found(short, long_) or found(long_, short))



def _soundex(word: str) -> str:
    """Soundex of one name word ("Anderson" / "Andersen" -> A536), the first letter by its sound group."""
    codes = {**dict.fromkeys("bfpv", "1"), **dict.fromkeys("cgjkqsxz", "2"), **dict.fromkeys("dt", "3"),
             "l": "4", **dict.fromkeys("mn", "5"), "r": "6"}
    letters = [c for c in word.casefold() if c.isalpha()]
    if not letters:
        return ""
    # The first letter by its sound group, so "Kathy" / "Cathy" agree (classic Soundex keeps K / C).
    out, last = codes.get(letters[0], letters[0].upper()), codes.get(letters[0], "")
    for c in letters[1:]:
        code = codes.get(c, "")
        if code and code != last:
            out += code
        if c not in "hw":
            last = code
    return (out + "000")[:4]


def sounds_same(a: str, b: str) -> bool:
    """2026-12-13 (user: "if they sound same names - then keep one"): one person written two ways --
    every word of the shorter name matches a word of the longer one (equal, an initial, an OCR slip,
    or the same Soundex with a 60% alike spelling: "Kathy Andersen" / "Cathy Anderson")."""
    wa = [w.casefold() for w in tokenize(a) if w]
    wb = [w.casefold() for w in tokenize(b) if w]
    if not wa or not wb:
        return False
    from difflib import SequenceMatcher

    def alike(w: str, o: str) -> bool:
        # Soundex alone is coarse ("John" / "Jane"): the spelling must also be 60% alike.
        return _same_word(w, o) or (len(w) > 1 and len(o) > 1 and _soundex(w) == _soundex(o)
                                    and SequenceMatcher(None, w, o).ratio() >= 0.6)

    short, long_ = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    return all(any(alike(w, o) for o in long_) for w in short)


def closest_name(names: list[str], member: str) -> Optional[str]:
    """The name written closest to the manifest member's (the first when there is no member)."""
    from difflib import SequenceMatcher

    if not names:
        return None
    target = " ".join(str(member or "").casefold().split())
    if not target:
        return names[0]
    return max(names, key=lambda n: SequenceMatcher(None, " ".join(n.casefold().split()), target).ratio())


def distinct_people(names: list[str], member: str = "") -> list[str]:
    """``names`` with every set that sounds the same kept once, as the spelling closest to the member's."""
    groups: list[list[str]] = []
    for name in names:
        for group in groups:
            if any(sounds_same(name, other) for other in group):
                group.append(name)
                break
        else:
            groups.append([name])
    return [closest_name(group, member) or group[0] for group in groups]

def overlay_staged_fields(
    fields: dict[str, str],
    people: Optional[list[tuple[float, str, str]]],
    staged: Any,
    expected: dict[str, str],
    name_mode: str,
) -> tuple[dict[str, str], Optional[list[tuple[float, str, str]]], list[str]]:
    """Fill name, DOB and member ID from the key/value extraction when it found them.

    A page the extraction did not read (``staged`` is None, or the field is
    empty) keeps the rule or NER value. Returns the extra member names so a
    page that names someone else can still be ``wrong_member``.
    """
    if staged is None:
        return fields, people, []
    from datetime import datetime

    from .extractors.rule_based.name_common import name_matches
    from .rules.field_match import dob_matches, member_id_matches
    from modules.extraction.util.dates import canonical_date

    def source(row: dict[str, Any]) -> str:
        return "ner" if row.get("ner_text") else "rule based"

    def dob_text(value: str) -> str:
        iso = canonical_date(value)
        try:
            return datetime.strptime(iso, "%Y-%m-%d").strftime("%m/%d/%Y")
        except ValueError:
            return value

    def chosen(field_id: str) -> list[dict[str, Any]]:
        rows = [
            row for row in staged.accepted(field_id)
            if str(row.get("value") or "").strip()
        ]
        return sorted(rows, key=lambda row: not row.get("selected"))

    from modules.member.extractors.ner_based.name import is_age_name

    names = [row for row in chosen("name") if not is_age_name(str(row.get("value") or ""))]
    first = expected.get("DummyFirstName", "")
    middle = expected.get("DummyMiddleName", "")
    last = expected.get("DummyLastName", "")

    def ours(value: str) -> bool:
        return bool(name_mode) and name_matches(value, first, last, middle, name_mode)

    # 2026-11-01 (user), in this order:
    #  1. The extraction's name rows (accepted or not, the selected first): a value, else an
    #     ner_text, that is the manifest member (name_matches) is the name, as written. One
    #     that only contains the member: the member's phrase in it, as written.
    #  2. Else the member in the text of the extraction's name rows (their sentences: name
    #     only, no other field), and the rules' whole-page find: the shortest phrase that
    #     matches.
    #  3. Else the accepted / selected name (a person at all: name_filter).
    import re as _re

    def written(phrase: str, text: str) -> str:
        """``phrase`` (words joined by spaces) as it is written in ``text``."""
        words = tokenize(phrase)
        if not words:
            return phrase
        hit = _re.search(r"\W+".join(_re.escape(word) for word in words), text, _re.IGNORECASE)
        return hit.group(0).strip() if hit else phrase

    def as_member(text: str, *, whole: bool) -> str:
        """The member in ``text``: the whole text when ``whole`` and it is the member
        (a clean value), else the member's phrase in it, as written."""
        text = (text or "").strip()
        if not text or is_age_name(text):
            return ""
        if whole and ours(text):
            return text
        found = extract_full_name_rule(text, expected, name_mode)
        return written(found, text) if is_present(found) and ours(found) else ""

    name_rows = sorted(
        (row for row in staged.rows("name") if isinstance(row, dict)),
        key=lambda row: (not row.get("selected"), not row.get("accepted")),
    )
    in_name = next(
        (
            (found, row) for row in name_rows
            for found in [
                as_member(str(row.get("value") or ""), whole=True)
                or as_member(str(row.get("ner_text") or ""), whole=False)
            ]
            if found
        ),
        None,
    )
    phrases: list[tuple[str, str]] = []  # (phrase, where)
    if in_name is None:
        for row in name_rows:
            sentence = str(row.get("sentence") or "").strip()
            if not sentence:
                continue
            found = extract_full_name_rule(sentence, expected, name_mode)
            if is_present(found) and ours(found):
                phrases.append((found.strip(), f"sentence: {row.get('key') or ''}"[:100]))
        whole_page = fields.get("Detected_Full_Name", "")
        if is_present(whole_page) and ours(whole_page) and fields.get("Detection_Source_Name") == "rule based":
            phrases.append((whole_page.strip(), fields.get("ner_key_source_Name") or ""))
    if in_name is not None:
        found, row = in_name
        fields["Detected_Full_Name"] = found
        fields["Detection_Source_Name"] = source(row)
        fields["ner_key_source_Name"] = row.get("key") or ""
    elif phrases:
        found, where = min(phrases, key=lambda item: (len(tokenize(item[0])), len(item[0])))
        fields["Detected_Full_Name"] = found
        fields["Detection_Source_Name"] = "rule based"
        fields["ner_key_source_Name"] = where
    elif not (is_present(fields.get("Detected_Full_Name", "")) and ours(fields["Detected_Full_Name"])):
        from .name_filter import looks_like_person

        people_names = [row for row in names if looks_like_person(str(row.get("value") or ""))]
        pick = people_names[0] if people_names else None
        if pick is not None:
            fields["Detected_Full_Name"] = pick["value"].strip()
            fields["Detection_Source_Name"] = source(pick)
            fields["ner_key_source_Name"] = pick.get("key") or ""

    # 2026-12-02 (user): KV Extract's own pick (accepted and selected, a person): kept beside the
    # member's name when they are two people (verify_record, names_conflict).
    from .name_filter import looks_like_person as _person

    def _model_sure(row: dict[str, Any]) -> bool:
        try:
            return float(row.get("model_score")) > MODEL_CONFLICT_MIN_SCORE
        except (TypeError, ValueError):
            return False

    model_row = next((row for row in name_rows
                      if row.get("accepted") and row.get("selected") and _model_sure(row)
                      and str(row.get("value") or "").strip()
                      and not is_age_name(str(row.get("value") or ""))
                      and _person(str(row.get("value") or ""))), None)
    fields["Model_Name"] = " ".join(str(model_row.get("value") or "").split()) if model_row is not None else ""

    # DOB and member ID: the manifest's value in the sentences of their own field first
    # (2026-11-01, user: each field searches its own rows only).
    def own_sentences(field_id: str) -> list[dict[str, Any]]:
        # KV Extract's accepted + selected rows first (2026-11-20, user): the member's date or ID
        # is credited to the row KV Extract chose, not a rejected row with the same sentence.
        return sorted(
            (row for row in staged.rows(field_id) if str(row.get("sentence") or "").strip()),
            key=lambda row: (not (row.get("accepted") and row.get("selected")), not row.get("accepted")),
        )

    dob_expected = expected.get("DummyDOB", "")
    dob_sentence = next((row for row in own_sentences("dob") if date_parts_match(str(row["sentence"]), dob_expected)), None)
    dobs = chosen("dob")
    if dob_sentence is not None:
        fields["Detected_DOB"] = dob_expected
        fields["Detection_Source_DOB"] = "rule based"
        fields["ner_key_source_DOB"] = f"sentence: {dob_sentence.get('key') or ''}"[:100]
    elif not is_present(fields.get("Detected_DOB", "")):
        dob_hit = next((row for row in dobs if dob_matches(row["value"], dob_expected)), None)
        dob_pick = dob_hit or (dobs[0] if dobs else None)
        if dob_pick is not None:
            fields["Detected_DOB"] = dob_text(dob_pick["value"])
            fields["Detection_Source_DOB"] = source(dob_pick)
            fields["ner_key_source_DOB"] = dob_pick.get("key") or ""

    id_expected = expected.get("MemberID", "")
    id_sentence = next(
        (row for row in own_sentences("member_id") if is_present(extract_member_id(str(row["sentence"]), id_expected))),
        None,
    )
    ids = chosen("member_id")
    if id_sentence is not None:
        fields["Detected_MemberID"] = id_expected.strip()
        fields["Detection_Source_MemberID"] = "rule based"
        fields["ner_key_source_MemberID"] = f"sentence: {id_sentence.get('key') or ''}"[:100]
    elif not is_present(fields.get("Detected_MemberID", "")):
        id_hit = next((row for row in ids if member_id_matches(row["value"], id_expected)), None)
        id_pick = id_hit or (ids[0] if ids else None)
        if id_pick is not None:
            fields["Detected_MemberID"] = id_pick["value"].strip()
            fields["Detection_Source_MemberID"] = source(id_pick)
            fields["ner_key_source_MemberID"] = id_pick.get("key") or ""

    from .name_filter import looks_like_person

    found = [
        row["value"].strip() for row in names
        if not is_age_name(row["value"]) and (ours(row["value"]) or looks_like_person(row["value"]))
    ]
    return fields, people, found


def verify_record(
    record_id: str,
    pages: list[dict[str, Any]],
    expected: dict[str, str],
    name_mode: str,
    model_id: Optional[str] = None,
    total_pages: Optional[int] = None,
) -> RecordResult:
    """Verify one chart. `pages` is [{page_no, page_name, text}, ...].

    Mirrors run.py::verify_record. `total_pages` is the chart's full page count,
    which can exceed len(pages) once blank/junk pages are excluded — the
    reject threshold is a proportion of the *document*, so it must be computed
    on the real total, not on the subset that reached this stage.
    """
    if model_id is not None and NER_ENABLED:
        from .extractors.ner_based.model import use_model

        use_model(model_id)

    total = int(total_pages if total_pages is not None else len(pages))
    results: list[PageResult] = []
    read: list[tuple[Any, str, int, dict[str, str], Any, list[str]]] = []

    for index, page in enumerate(pages, start=1):
        text = str(page.get("text") or "")
        page_no = int(page.get("page_no") or index)

        fields, people = extract_page_fields(text, expected, name_mode, model_id)
        fields, people, kv_names = overlay_staged_fields(
            fields, people, page.get("staged"), expected, name_mode
        )
        from modules.names import trim_name

        fields["Detected_Full_Name"] = trim_name(trim_extracted_name(
            fields["Detected_Full_Name"], expected
        )) or "N/A"
        from modules.member.extractors.ner_based.name import is_age_name
        from .extractors.rule_based.name_common import name_matches as _is_member
        from .name_filter import looks_like_person

        shown = fields["Detected_Full_Name"]
        # A phrase that is not a person ("Elderly Woman") is no name (name_filter, 2026-10-28).
        not_a_person = is_present(shown) and not looks_like_person(shown) and not (
            name_mode and _is_member(shown, expected.get("DummyFirstName", ""), expected.get("DummyLastName", ""),
                                     expected.get("DummyMiddleName", ""), name_mode)
        )
        if is_age_name(shown) or not_a_person:
            fields["Detected_Full_Name"] = "N/A"
            fields["Detection_Source_Name"] = ""
            fields["ner_key_source_Name"] = ""
        kv_names = [name for name in kv_names if not is_age_name(name)]
        read.append((page, text, page_no, fields, people, kv_names))

    # The DOBs across the chart (2026-11-19, user): a date after 2000 far from the manifest's,
    # or not the chart's majority DOB, is dropped before any page is verified.
    from .dob_filter import drop_reasons

    reasons = drop_reasons([r[3]["Detected_DOB"] for r in read], expected.get("DummyDOB", ""))
    for (_page, _text, _no, fields, _people, _kv), why in zip(read, reasons):
        if why:
            fields["Detected_DOB"] = "N/A"
            fields["Detection_Source_DOB"] = ""
            fields["ner_key_source_DOB"] = why[:100]

    from modules.member.extractors.ner_based.name import is_age_name
    from .extractors.rule_based.name_common import name_matches
    from .name_filter import looks_like_person

    for page, text, page_no, fields, people, kv_names in read:
        page_ok = verify_page(
            expected,
            name_mode,
            fields["Detected_Full_Name"],
            fields["Detected_DOB"],
            fields["Detected_MemberID"],
        )
        if not page_ok and people is None:
            # The rules matched a name but the page still failed. Escalate to
            # NER to find out whether another member is named on it.
            people = name_candidates(text, model_id)

        ner_names = [name for _score, name, _key in people or []]
        for name in kv_names:
            if name not in ner_names:
                ner_names.append(name)
        status = classify_page(text, ner_names, expected, name_mode, page_ok)
        from .extractors.rule_based.name_common import name_matches
        others: list[str] = []
        # A page whose name is the member's lists no other names: the extraction's pick
        # beside it (a drug name read as the patient) was the mistake (2026-10-27, user).
        member_on_page = bool(name_mode) and is_present(fields["Detected_Full_Name"]) and name_matches(
            fields["Detected_Full_Name"], expected.get("DummyFirstName", ""), expected.get("DummyLastName", ""),
            expected.get("DummyMiddleName", ""), name_mode,
        )
        model_name = fields.get("Model_Name") or ""
        if (member_on_page and model_name
                and not name_matches(model_name, expected.get("DummyFirstName", ""), expected.get("DummyLastName", ""),
                                     expected.get("DummyMiddleName", ""), name_mode)
                and names_conflict(model_name, fields["Detected_Full_Name"])
                and names_conflict(model_name, " ".join(filter(None, (expected.get("DummyFirstName", ""),
                                                                      expected.get("DummyMiddleName", ""),
                                                                      expected.get("DummyLastName", "")))))):
            # 2026-12-02 (user): the member was found by the manifest search, but the model chose
            # another person (accepted, selected, model_score > 0.9): both are shown -- the member
            # (Yes) and this name (No) -- the page is a wrong-member page (a candidate for
            # rejection), and the name's confidence is the average of the two.
            others.append(model_name)
            page_ok = False
            status = PAGE_WRONG_MEMBER
        for name in [] if member_on_page else ner_names:
            cleaned = " ".join(name.split())
            if not cleaned or is_age_name(cleaned) or cleaned.casefold() in {o.casefold() for o in others}:
                continue
            if not looks_like_person(cleaned):
                continue  # "Sars Cov 2", "Dear Ms": not a person (name_filter)
            if name_mode and name_matches(
                cleaned, expected.get("DummyFirstName", ""), expected.get("DummyLastName", ""),
                expected.get("DummyMiddleName", ""), name_mode,
            ):
                continue
            others.append(cleaned)

        results.append(
            PageResult(
                page_no=page_no,
                page_name=str(page.get("page_name") or ""),
                detected_name=fields["Detected_Full_Name"],
                detected_dob=fields["Detected_DOB"],
                detected_member_id=fields["Detected_MemberID"],
                detection_source_name=fields["Detection_Source_Name"],
                detection_source_dob=fields["Detection_Source_DOB"],
                detection_source_member_id=fields["Detection_Source_MemberID"],
                ner_key_source_name=fields["ner_key_source_Name"],
                ner_key_source_dob=fields["ner_key_source_DOB"],
                ner_key_source_member_id=fields["ner_key_source_MemberID"],
                page_verified=page_ok,
                page_status=status,
                ner_names=ner_names,
                other_names=others,
            )
        )

    results.sort(key=lambda r: r.page_no)
    statuses = [r.page_status for r in results]
    doc_status = document_verified(
        statuses, total, [r.page_no for r in results if r.page_status == PAGE_WRONG_MEMBER])
    threshold = reject_threshold(total)

    logger.info(
        "record %s model %s: pages=%s checked=%s verified=%s wrong_member=%s "
        "not_verified=%s reject_at=%s document=%s ner=%s",
        record_id,
        model_id,
        total,
        len(results),
        statuses.count(PAGE_VERIFIED),
        count_wrong_member(statuses),
        statuses.count(PAGE_NOT_VERIFIED),
        threshold,
        doc_status,
        NER_ENABLED,
    )

    return RecordResult(
        record_id=record_id,
        name_mode=name_mode,
        total_pages=total,
        pages_checked=len(results),
        pages_verified=statuses.count(PAGE_VERIFIED),
        pages_wrong_member=count_wrong_member(statuses),
        pages_not_verified=statuses.count(PAGE_NOT_VERIFIED),
        reject_threshold=threshold,
        document_decision=doc_status,
        ner_enabled=NER_ENABLED,
        model_id=model_id,
        pages=results,
        expected=expected,
    )


def summary_status(result: RecordResult) -> tuple[str, str]:
    """(member_verification_summary.final_status, decision_reason).

    The reference produced Accept/Reject; the schema also carries a
    verified/failed/needs_review triage value for the review UI.
    """
    # No pages were checked — every page was blank/junk/duplicate, or none
    # reached this stage. The what-if rule rejects an empty list; that is not
    # a member failure, and it must not mark a one-page junk chart failed.
    if result.pages_checked == 0:
        return "skipped", "all_blank_junk"
    if not result.name_mode:
        return "needs_review", "manifest_name_incomplete"
    if result.document_decision == SPLIT:
        # 2026-11-29 (user): another member's pages, over the limit, all in the first / last 5 pages.
        return "split", "wrong_member_at_chart_edges"
    if result.document_decision == REJECT:
        if result.pages_verified == 0:
            return "failed", "requested_member_not_found"
        return "failed", "wrong_member_threshold"
    return "verified", "pages_verified"


def page_result_to_v1_row(
    result: RecordResult, page: PageResult
) -> dict[str, Any]:
    """One row in the reference's Member CSV column order, for diffing."""
    return {
        "RecordId": result.record_id,
        "Total_Page_Count": result.total_pages,
        "Page_No": page.page_no,
        "Detection_Source_Name": page.detection_source_name,
        "ner_key_source_Name": page.ner_key_source_name,
        "Detected_Full_Name": page.detected_name,
        "Detection_Source_DOB": page.detection_source_dob,
        "ner_key_source_DOB": page.ner_key_source_dob,
        "Detected_DOB": page.detected_dob,
        "Detection_Source_MemberID": page.detection_source_member_id,
        "ner_key_source_MemberID": page.ner_key_source_member_id,
        "Detected_MemberID": page.detected_member_id,
        "Page_Verified": page.page_verified,
        "Document_Verified": result.document_decision,
        "Page_Detection_Correct": page.page_status == PAGE_VERIFIED,
        "Page_Detection_InCorrect": page.page_status == PAGE_WRONG_MEMBER,
    }
