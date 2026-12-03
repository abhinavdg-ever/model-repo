"""Algo Generated rows for Manual Review built from the pipeline output
review-ui already shows, instead of an uploaded sheet.

PDF ID is the chart name and Page Number the page number. Values follow
the Accuracy tab: the Final value (imaging_final, after document continuity)
where the run has one, else the page's own extracted value -- for DOS,
codability and page type. A page with no date is left blank, not given
the 2222-02-02 default Download Results ships. Page Type and Page Subtype
are the page classifier's, split back out of its ``Type (Sub-type)``
display. The Extracted value rides beside the Final one (``Extracted Value: <field>``)
and a ground truth matching either is a match, as on the Accuracy tab (2026-10-29).

Values read as Page Details shows them (2026-10-29, user): a blank / junk page's member
and DOS fields are Skipped, a value the stage did not find is Not Found, and a non-visit
page's Final DOS is its own date, or Not Found (2026-12-01, user; was "2222-02-22 (E: <its own date>)").
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable

from app.core.schemas import ImagingDocumentResponse, ImagingPageResult

from .field_comparator import ALTERNATE_FIELDS, ALTERNATE_PREFIX, CONFIDENCE_PREFIX

# Manual Review column -> the Final confidence it shows in brackets (2026-11-25, user). Read as
# the chart view reads them: Page Type / Codability through the calibration curve, a Discharge
# Summary's Codability at most 49%, a member field not found 90% on a scored page (80% before 2026-12-01).
CONFIDENCE_KEYS = {
    "Extracted Name": "member_name",
    "Extracted DOB": "member_dob",
    "Member ID": "member_id",
    "DOS From": "dos",
    "DOS To": "dos",
    "Is Blank or Junk?": "blank_junk",
    "Duplicate": "duplicate",
    "Page Type": "page_type",
    "Page Subtype": "page_type",
    "Codable / Non-Codable": "codability",
    "Provider Credentials": "provider",
}
MEMBER_KEYS = {"member_name", "member_dob", "member_id"}

COLUMNS = [
    "PDF ID",
    "Page Number",
    "Extracted Name",
    "Extracted DOB",
    "Member ID",
    "Type (Printed/HW)",
    "DOS From",
    "DOS To",
    "Is Blank or Junk?",
    "Duplicate",
    "Page Type",
    "Page Subtype",
    "Codable / Non-Codable",
    "Provider Credentials",
    "Current Sequence",
    "Actual Sequence",
    *(ALTERNATE_PREFIX + field for field in sorted(ALTERNATE_FIELDS)),
    *(CONFIDENCE_PREFIX + field for field in CONFIDENCE_KEYS),
]

# The continuity stage's Final DOS for a page with no date: no date.
NO_DATE = "2222-02-02"
# imaging_final's Final DOS for a non-visit document (Demographics, Problem List, ...).
NON_VISIT_DATE = "2222-02-22"

SKIPPED = "Skipped"
NOT_FOUND = "Not Found"


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _date(value: object) -> str:
    text = _text(value)
    return "" if text.startswith(NO_DATE) else text


def _shown(value: object, skipped: bool) -> str:
    """As Page Details shows a stage's value: Skipped on a blank / junk page, else the
    value, else Not Found."""
    if skipped:
        return SKIPPED
    return _text(value) or NOT_FOUND


def _final_date(final: str, own: str) -> str:
    """A non-visit page's Final DOS as Page Details shows it: its own date, else nothing (Not
    Found) -- no 2222-02-22 (2026-12-01, user; older runs still store it)."""
    if final.startswith(NON_VISIT_DATE):
        return own if own and not own.startswith(NON_VISIT_DATE) else ""
    return final


def _is_skipped(page: ImagingPageResult) -> bool:
    """A blank / junk page, not a duplicate (a duplicate shows its original's values), nor an
    Invoice page (2026-12-02, user: read as any other page)."""
    if _text(page.finalPageType or page.pageType).lower().startswith("invoice"):
        return False
    return page.isDuplicate is not True and _text(page.blankOrJunk).lower().startswith("y")


def _yes_no(value: bool | None) -> str:
    return "" if value is None else ("Yes" if value else "No")


def _duplicate(page: ImagingPageResult) -> str:
    """Yes / No; not run stays blank. A "Copy of N" page (2026-11-11, user) stays in the chart
    as a normal page: a No."""
    if page.isDuplicate:
        return "Yes"
    return _yes_no(page.isDuplicate)


def _blank_or_junk(value: str | None) -> str:
    """"Yes (Blank)" / "Yes (Junk)" / "No" (a duplicate too, 2026-10-29) -> Yes / No; not run stays blank."""
    text = _text(value)
    if not text:
        return ""
    return "Yes" if text.lower().startswith("y") else "No"


def _page_type(shown: str | None) -> tuple[str, str]:
    """``Type (Sub-type)`` -> (Type, Sub-type); a bare name is both."""
    text = _text(shown)
    if text.endswith(")") and " (" in text:
        page_type, _, subtype = text[:-1].partition(" (")
        return page_type.strip(), subtype.strip()
    return text, text


def confidence_columns(page: ImagingPageResult, calibration: dict | None = None) -> dict[str, str]:
    """``Confidence: <field>`` -> whole percent, for the fields the page has a confidence for."""
    from app.services.chart_confidence import MEMBER_NOT_FOUND, _num
    from app.services.confidence_calibration import apply

    final = page.finalConfidences or {}
    fallback = {"dos": page.dosConfidence, "page_type": page.pageTypeConfidence, "blank_junk": page.blankJunkConfidence}
    scored = any(_num(v) is not None for v in final.values())
    out: dict[str, str] = {}
    for field, key in CONFIDENCE_KEYS.items():
        value = _num(final.get(key))
        if value is None:
            value = _num(fallback.get(key))
        if value is None and key in MEMBER_KEYS and scored:
            value = MEMBER_NOT_FOUND
        if value is None:
            continue
        value = round(value, 4)
        if key in (calibration or {}):
            value = apply(calibration[key], value)
        out[CONFIDENCE_PREFIX + field] = str(round(value * 100))
    return out


def system_csv(docs: Iterable[tuple[str, ImagingDocumentResponse]], calibration: dict | None = None) -> bytes:
    """The pipeline output as the CSV an uploaded Algo Generated file would be, plus each
    field's confidence (``Confidence: <field>``, never compared)."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS)
    writer.writeheader()
    for chart_name, doc in docs:
        for page in sorted(doc.pages, key=lambda p: p.pageNumber):
            # Final first, then extracted, as accuracy.ts reads them.
            skipped = _is_skipped(page)
            own_from = _date(page.dosFrom)
            own_to = _date(page.dosTo) or own_from
            if page.finalDosDerived:
                # 2026-12-04 (user): the derived Final DOS (services/final_dos.py), no fallback: empty or
                # "Not Found" is Not Found.
                dos_from = _date(page.finalDosFrom)
                dos_to = _date(page.finalDosTo) or dos_from
            else:
                dos_from = _final_date(_date(page.finalDosFrom), own_from) or own_from
                dos_to = _final_date(_date(page.finalDosTo) or _date(page.finalDosFrom), own_to) or own_to
            page_type, page_subtype = _page_type(page.finalPageType or page.pageType)
            own_type, own_subtype = _page_type(page.pageType)
            # 2026-11-29 (user): a duplicate shows its original's type (imaging_overlays copies it).
            writer.writerow(
                {
                    "PDF ID": chart_name,
                    "Page Number": page.pageNumber,
                    "Extracted Name": _shown(page.memberName, skipped),
                    "Extracted DOB": _shown(page.memberDob, skipped),
                    "Member ID": _shown(page.memberId, skipped),
                    # As the chart view's Type: document type, else printed / handwritten.
                    "Type (Printed/HW)": _text(page.documentType) or _text(page.handwrittenOrPrinted),
                    "DOS From": _shown(dos_from, skipped),
                    "DOS To": _shown(dos_to, skipped),
                    "Is Blank or Junk?": _blank_or_junk(page.blankOrJunk),
                    "Duplicate": _duplicate(page),
                    "Page Type": page_type,
                    "Page Subtype": page_subtype,
                    "Codable / Non-Codable": _text(page.finalCodeable) or _text(page.isCodeable),
                    "Provider Credentials": _text(page.providerCredentials),
                    "Current Sequence": _text(page.currentSequence),
                    "Actual Sequence": SKIPPED if skipped else _text(page.actualSequence),
                    ALTERNATE_PREFIX + "DOS From": own_from,
                    ALTERNATE_PREFIX + "DOS To": own_to,
                    ALTERNATE_PREFIX + "Page Type": own_type,
                    ALTERNATE_PREFIX + "Page Subtype": own_subtype,
                    ALTERNATE_PREFIX + "Codable / Non-Codable": _text(page.isCodeable),
                    **confidence_columns(page, calibration),
                }
            )
    return buffer.getvalue().encode("utf-8")


def pdf_ids(data: bytes, filename: str, label: str = "Ground Truth") -> list[str]:
    """The PDF IDs in an uploaded file, read with the tool's own header rules."""
    from .compare import _read_file
    from .record_matcher import normalize_key

    from . import _upload

    frame = _read_file(_upload(data, filename))
    if "PDF ID" not in frame.columns:
        raise ValueError(f"{label} file is missing required column(s): PDF ID.")
    return sorted({normalize_key(value, 0)[0] for value in frame["PDF ID"]} - {""})
