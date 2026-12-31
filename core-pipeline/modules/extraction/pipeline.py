"""Run every KV extractor on a page in one pass.

Each page is parsed once and its catalog keys are found once; every field reads the
same key list. Provider runs before Member Name so the member names found above
provider designation blocks are reused, not recomputed. DOB and Name then get
a copy of each accepted value at its other occurrences on the page (util/mentions.py).
Once every page is read, a record's established patient name is copied onto later pages
that print it without a name key (member_name.extract.propagate_names).

Headings run after the KV fields on the same words and keys (a heading candidate knows
whether its words are a KV key); each layout detector is its own field (heading/extract.py).
A page header that repeats on two or more pages (a fax line, a letterhead) is a running
header, not a heading.

Overlays and the Excel workbook of the standalone tool are not part of the pipeline: what
a run extracted is staged (staging.py) for the stages that use it, then dropped.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from types import ModuleType

import pandas as pd

from .dos import output as dos_output
from .dos.extract import extract_page as dos_page
from .electronic_signature import output as esig_output
from .electronic_signature.extract import extract_page as esig_page
from .heading.extract import ACCEPT_SCORE, common_heading, strong_heading
from .heading.extract import extract_page as heading_page
from .heading.extract import heading_fields
from .member_dob import output as dob_output
from .member_dob.extract import extract_page as dob_page
from .member_id import output as id_output
from .member_id.extract import extract_page as id_page
from .member_name import output as name_output
from .member_name.extract import extract_page as name_page
from .member_name.extract import propagate_names
from .page_no import output as page_no_output
from .page_no.extract import extract_page as page_no_page
from .provider_credentials import output as credential_output
from .provider_credentials.extract import extract_page as credential_page
from .provider_name import output as provider_output
from .provider_name.extract import extract_provider_hits, role_member_hints
from .training.features import COLUMNS as CANDIDATE_COLUMNS
from .training.features import document_rows, field_value, kv_value_words
from .training.normalize import norm_heading
from .util.geometry import Word, page_size, words_from_page
from .util.keys import KeyHit, find_key_hits
from .util.mentions import PRINT_SOURCE, REPEAT_FIELDS, repeat_mentions

# v0 = the hand-written rules pick the value; vNNN = a trained version (training/model.py) picks.
MODEL_VERSION = "v0"


@dataclass(frozen=True)
class FieldSpec:
    id: str
    label: str
    output: ModuleType  # COLUMNS, to_row, SUMMARY_COLUMNS, summarize


FIELDS: list[FieldSpec] = [
    FieldSpec("dob", "Member DOB", dob_output),
    FieldSpec("member_id", "Member ID", id_output),
    FieldSpec("name", "Member Name", name_output),
    FieldSpec("provider_name", "Provider Name", provider_output),
    FieldSpec("provider_credentials", "Provider Credentials", credential_output),
    FieldSpec("electronic_signature", "Electronic Signature", esig_output),
    FieldSpec("dos", "DOS", dos_output),
    FieldSpec("page_no", "Page No", page_no_output),
]


@dataclass
class PageResult:
    page: dict
    page_w: float
    page_h: float
    hits: list[KeyHit]
    words: list[Word] = field(default_factory=list)
    rows: dict[str, list] = field(default_factory=dict)


def extract_page_all(page: dict) -> PageResult:
    """Every field for one page from a single word parse and key search."""
    words = words_from_page(page)
    page_w, page_h = page_size(page, words)
    hits = find_key_hits(words, page_w, page_h)
    provider = extract_provider_hits(hits, words, page_w, page_h)
    # 2026-12-16 drop: the member names are read first; the DOB step uses them for a 'born' line.
    name_rows = name_page(hits, words, page_w, page_h, role_hints=role_member_hints(provider))
    names = [
        value for row in name_rows
        if row.accepted and row.source != PRINT_SOURCE and (value := field_value("name", row)[0])
    ]
    dob_rows = dob_page(hits, words, page_w, page_h, names)
    rows = {
        "dob": dob_rows,
        "member_id": id_page(hits, words),
        "name": name_rows,
        "provider_name": provider,
        "provider_credentials": credential_page(words),
        "electronic_signature": esig_page(hits, words),
        "dos": dos_page(hits, words, page_h, dob_rows),
        "page_no": page_no_page(words, page_h),
    }
    for name in REPEAT_FIELDS:
        rows[name] = rows[name] + repeat_mentions(name, rows[name], words, page_h)
    return PageResult(page=page, page_w=page_w, page_h=page_h, hits=hits, words=words, rows=rows)


@dataclass
class DocumentResult:
    record_id: str
    pages: list[PageResult]
    time_seconds: float

    def frames(self, spec: FieldSpec) -> tuple[pd.DataFrame, pd.DataFrame]:
        """(detail rows, one-row record summary) for one field."""
        output = spec.output
        detail = pd.DataFrame(
            [
                output.to_row(self.record_id, result.page, hit)
                for result in self.pages
                for hit in result.rows[spec.id]
            ],
            columns=output.COLUMNS,
        )
        summary = pd.DataFrame(
            [
                {
                    "RecordId": self.record_id,
                    "PageCount": str(len(self.pages)),
                    **output.summarize([result.rows[spec.id] for result in self.pages]),
                    "TimeSeconds": f"{self.time_seconds:.3f}",
                }
            ],
            columns=output.SUMMARY_COLUMNS,
        )
        return detail, summary

    def candidates(self, run_id: str, model_version: str = MODEL_VERSION) -> pd.DataFrame:
        """Candidate log: every field's candidates on every page, with features."""
        # Heading fields only when their detector ran, so a skipped detector is not logged as "no headings".
        ran = [name for name in heading_fields() if any(name in page.rows for page in self.pages)]
        rows = document_rows(self, run_id, model_version, [spec.id for spec in FIELDS] + ran)
        return pd.DataFrame(rows, columns=CANDIDATE_COLUMNS)


def _mark_running_headers(pages: list[PageResult]) -> None:
    """A page header that is the same text on more than one page of a document (a fax line, a
    letterhead) is a running header, not a heading of any page's content."""
    if len(pages) < 2:
        return
    for name in heading_fields():
        seen: dict[str, set[int]] = {}
        for number, page in enumerate(pages):
            for row in page.rows.get(name, []):
                if row.kind == "page_header" and row.accepted:
                    seen.setdefault(norm_heading(row.text), set()).add(number)
        for page in pages:
            for row in page.rows.get(name, []):
                if row.kind == "page_header" and row.accepted and len(seen.get(norm_heading(row.text), ())) >= 2:
                    row.accepted, row.note = False, "running header"


# A heading made mostly of words the key-value model read (the patient name in the page header,
# "DOB 01/02/1970", "Page 3 of 5") is the page's data, not a section heading.
KV_WORDS_SHARE = 0.6


def _kv_words(result: PageResult) -> set[int]:
    """Every word of every trusted key and accepted value the key-value extractors found on the page."""
    taken: set[int] = set()
    for hit in result.hits:
        if hit.trusted:
            taken.update(hit.word_indexes)
    for name, rows in result.rows.items():
        for row in rows:
            if not getattr(row, "accepted", False) or getattr(row, "source", "") == PRINT_SOURCE:
                continue
            value = field_value(name, row)[0]
            taken.update(word.index for word in kv_value_words(name, row, value, result.words))
            key_hit = getattr(row, "key_hit", None)
            if key_hit is not None:
                taken.update(key_hit.word_indexes)
    return taken


def extract_page_headings(record_id: str, result: PageResult) -> None:
    """Heading candidates of every configured detector, added to the page's rows (needs the page image)."""
    kv_words = _kv_words(result)
    found = heading_page(record_id, result.page, result.words, result.hits, result.page_w, result.page_h)
    for rows in found.values():
        for row in rows:
            indexes = {word.index for word in row.words}
            share = len(indexes & kv_words) / len(indexes) if indexes else 0.0
            row.value_overlap = max(row.value_overlap, round(share, 3))
            if row.accepted and share >= KV_WORDS_SHARE:
                row.accepted, row.note = False, "KV key / value"
    result.rows.update(found)


def extract_document(document, *, headings: bool = True, signatures: bool = True) -> DocumentResult:
    started = time.perf_counter()
    pages = [extract_page_all(page) for page in document.pages]
    propagate_names(pages)
    if signatures:
        # 2026-12-05 (user): handwritten signatures, read off the page image where the text ends
        # (optional detector, models/signature_detr; electronic_signature/handwritten.py).
        from .electronic_signature.handwritten import add_handwritten

        for result in pages:
            add_handwritten(document.record_id, result)
    if headings:
        for result in pages:
            extract_page_headings(document.record_id, result)
        _mark_running_headers(pages)
    return DocumentResult(
        record_id=document.record_id,
        pages=pages,
        time_seconds=round(time.perf_counter() - started, 3),
    )


def _names_service(hit) -> bool:
    from .dos.extract import is_service_label

    return bool(getattr(hit, "dos_from", None)) and is_service_label(str(getattr(hit, "key", "") or ""))


def apply_model_selection(result: DocumentResult, log: pd.DataFrame) -> None:
    """Push a trained version's choices (model_accepted / model_selected / model_level) into
    the rule rows, so detail CSVs, the workbook, record summaries and overlays show what the
    model extracted and picked.

    The candidate log lists each page-field's rows in the same order as result.rows. A value
    the model selects is also marked accepted (outputs need both); the rules' own decision is
    kept in the log as rule_accepted / rule_selected.
    """
    headings = set(heading_fields())
    rows = log[~log["is_placeholder"].astype(str).isin({"1", "True", "true"})]
    for page in result.pages:
        number = str(page.page.get("pageNumber") or "")
        name = str(page.page.get("fileName") or "")
        mine = rows[(rows["page_number"].astype(str) == number) & (rows["file_name"].astype(str) == name)]
        for field_id, part in mine.groupby("field", sort=False):
            hits = page.rows.get(field_id) or []
            if len(hits) != len(part):
                raise RuntimeError(f"{result.record_id} p{number} {field_id}: {len(hits)} rows vs {len(part)} logged")
            columns = (
                part[name].astype(str)
                for name in ("model_accepted", "model_selected", "model_level", "model_score")
            )
            for hit, accepted, chosen, level, score in zip(hits, *columns):
                if field_id in headings:
                    # Two of the three is enough: Heron, the common-heading list, the ranker.
                    # A strong Heron box that reads like a heading is enough alone. A running
                    # header (_mark_running_headers) and a box made of KV words
                    # (extract_page_headings) stay rejected.
                    heron_ok = float(getattr(hit, "score", 0) or 0) >= ACCEPT_SCORE
                    on_list = common_heading(str(getattr(hit, "text", "") or "")) > 0
                    ranker_ok = chosen == "1"
                    hit.accepted = hit.note not in {"running header", "KV key / value"} and (
                        sum((heron_ok, on_list, ranker_ok)) >= 2 or strong_heading(hit)
                    )
                    if level:
                        hit.level = level
                    continue
                if not chosen:
                    continue
                # Kept for a low-confidence fallback (DOS reads them when the model chose nothing).
                hit.rule_accepted = bool(hit.accepted)
                hit.model_score = float(score) if score else None
                hit.selected = chosen == "1"
                hit.accepted = accepted == "1" or hit.selected
                if field_id == "dos" and not hit.accepted and hit.rule_accepted and _names_service(hit):
                    # 2026-12-31 (user: a page took 'Disch' while 'SERVICE DATE/TIME: <date>' was read cleanly): a key
                    # that names the date of service itself ('DOS', 'Date of Service', 'Service Date/Time'), whose
                    # date the rules accepted, stays accepted when the model rejects it -- the rules already drop
                    # such a key when it says another visit ('Last Visit Date', 'Amended').
                    hit.accepted = True
                    hit.note = (str(getattr(hit, "note", "") or "") + "; service key kept over the model").lstrip("; ")
            if field_id == "member_id":
                # 2026-11-03 (user): two keys that read the same ID stay one ID.
                from .member_id.extract import one_per_value

                one_per_value(hits)
