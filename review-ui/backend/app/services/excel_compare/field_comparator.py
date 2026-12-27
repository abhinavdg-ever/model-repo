import re

import pandas as pd

from .normalizer import (
    clean_text,
    clean_date,
    clean_identifier,
    credentials_match,
    display_date,
    display_name,
    has_value,
    identifiers_match,
    names_match,
    normalize_yes_no,
    normalize_codable,
    normalize_labelled_yes_no,
    normalize_name,
    normalize_print_type,
)


# =============================================================
# COMPARISON FIELDS
#
# ACTIVE_COMPARISON_FIELDS are the fields actually compared
# between a matched Ground Truth row and Algo Generated row
# (subject also to being present in both files -- see
# generate_report.py for the per-run "present in both" filter).
#
# ALWAYS_EXEMPT_FIELDS are recognized canonical columns that are
# never compared, by design: they hold subjective/judgment-call
# values where an automated match/mismatch wouldn't produce a
# meaningful signal. They are still recognized by header
# normalization and always listed in the exemption notice.
#
# PDF ID and Page Number are matching keys, not comparison
# fields, and never appear in either list.
# =============================================================

ACTIVE_COMPARISON_FIELDS = [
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
]

ALWAYS_EXEMPT_FIELDS = [
    "Handwritten %",
    "Visibility",
    "Quality",
    "Orient. (CW)",
    "Tilt",
    "Mirrored",
]

ALWAYS_EXEMPT_REASON = (
    "Subjective field; comparison would not produce meaningful insights."
)

# All canonical fields in this family, recognized by header
# normalization regardless of whether they end up compared.
COMPARISON_FIELDS = ACTIVE_COMPARISON_FIELDS + ALWAYS_EXEMPT_FIELDS


DATE_FIELDS = {
    "Extracted DOB",
    "DOS From",
    "DOS To",
}

YES_NO_FIELDS = {
    "Is Blank or Junk?",
    "Duplicate",
}

CREDENTIAL_FIELDS = {
    "Provider Credentials",
}

# Ground truth may label these as present / absent (Yes / No, as
# page_ground_truth does) rather than with the value itself.
PRESENCE_FIELDS = {
    "Extracted Name",
    "Extracted DOB",
    "Member ID",
}

CODABLE_FIELDS = {
    "Codable / Non-Codable",
}

PRINT_TYPE_FIELDS = {
    "Type (Printed/HW)",
}

# The same words in any order are the same name; shown as display_name()
# on both sides ("Lisa, Anderson" reads "Lisa Anderson").
NAME_FIELDS = {
    "Extracted Name",
}

# Read as text, but a float-read "204568.0" is the ID 204568 -- in the
# comparison and in what is shown.
IDENTIFIER_FIELDS = {
    "Member ID",
    "Current Sequence",
    "Actual Sequence",
}


# Free-text category labels: a plural or a one-letter typo is the same label
# (2026-10-26, from the standalone ExcelCompare; its whole-phrase subset rule was not
# taken: "Note" would match "Operative Note").
TEXT_CLASSIFICATION_FIELDS = {
    "Page Type",
    "Page Subtype",
}

BLANK_OR_JUNK_FIELD = "Is Blank or Junk?"
# 2026-12-24 (user): the fields an algorithm-tagged Invoice page is compared on; the rest show this label.
INVOICE_COMPARED_FIELDS = {"Page Type", "DOS From", "DOS To"}
INVOICE_OUT_LABEL = "Not scored (Invoice)"

# The chart view's ground truth for a blank / junk page: every field Skipped
# (2026-10-29, user). A Skipped field agrees with an algo that skipped the page too.
SKIPPED = "skipped"
SKIPPED_LABEL = "Skipped"

# Labels that say "nothing to score" for a page type: not scored, as on the Accuracy tab.
_UNSCORED_TYPE_LABELS = {"", "-", "--", "—", "na", "n/a", "not available", "none"}

# A second algo value a field also matches (the pipeline's Extracted value beside its
# Final one), as the Accuracy tab takes either. Only the database Algo side has them.
ALTERNATE_PREFIX = "Extracted Value: "
ALTERNATE_FIELDS = {
    "DOS From",
    "DOS To",
    "Page Type",
    "Page Subtype",
    "Codable / Non-Codable",
}

# The pipeline's confidence in a field, as a whole percent (2026-11-25, user: Manual Review shows
# it in brackets after the pipeline value). Only the database Algo side has these columns; they
# are never compared.
CONFIDENCE_PREFIX = "Confidence: "


def pipeline_confidences(row, fields):
    """{field: whole percent} from a pipeline row's ``Confidence: <field>`` columns."""
    out = {}
    for field_name in fields:
        text = _raw_value(row, CONFIDENCE_PREFIX + field_name)
        try:
            out[field_name] = int(round(float(text)))
        except ValueError:
            continue
    return out


UNVALIDATED_REASON = (
    "No comparison fields were available for this record. PDF ID + "
    "Page Number were matched, but no field-level validation was "
    "performed -- this is not evidence that field values agree."
)


def _raw_value(row, field_name):

    value = row.get(field_name, "")

    if pd.isna(value):
        return ""

    if field_name in IDENTIFIER_FIELDS:
        return clean_identifier(value)

    if field_name in NAME_FIELDS:
        return display_name(value)

    return str(value).strip()


def normalize_field_value(field_name, value):
    """
    Normalize a single field's value for comparison purposes
    only. The raw value shown in the report is never replaced
    by this normalized form.
    """

    if field_name in DATE_FIELDS:
        return clean_date(value)

    if field_name in YES_NO_FIELDS:
        return normalize_labelled_yes_no(value)

    if field_name in CODABLE_FIELDS:
        return normalize_codable(value)

    if field_name in PRINT_TYPE_FIELDS:
        return normalize_print_type(value)

    if field_name in NAME_FIELDS:
        return normalize_name(value)

    return clean_text(value)


# Values with no content: never matched as a plural or typo of real text.
_BLANK_LIKE_TEXT_VALUES = {"", "-", "--", "n/a", "na"}
_WORD_TOKEN_RE = re.compile(r"[a-z0-9]+")
# A typo is only forgiven on words this long or longer ("ED" vs "ID" never is).
_MIN_TYPO_TOLERANT_TOKEN_LENGTH = 5


def _is_one_edit_away(token_a, token_b):
    """Exactly one inserted, deleted or substituted character."""

    len_a, len_b = len(token_a), len(token_b)

    if abs(len_a - len_b) > 1:
        return False

    if len_a == len_b:
        return sum(1 for x, y in zip(token_a, token_b) if x != y) == 1

    shorter, longer = (token_a, token_b) if len_a < len_b else (token_b, token_a)
    i = j = 0
    skipped = False

    while i < len(shorter) and j < len(longer):
        if shorter[i] == longer[j]:
            i += 1
            j += 1
            continue
        if skipped:
            return False
        skipped = True
        j += 1

    return True


def _tokens_equivalent(token_a, token_b):

    if token_a == token_b:
        return True

    if min(len(token_a), len(token_b)) < _MIN_TYPO_TOLERANT_TOKEN_LENGTH:
        return False

    return _is_one_edit_away(token_a, token_b)


def compare_text_classification(gt_raw, system_raw):
    """
    Page Type / Page Subtype: equal after clean_text; else, when neither side is
    blank-like, the same label with or without a trailing "s" ("Procedure Note" /
    "Procedure Notes"), or the same words where a word of 5+ letters may differ by
    one character ("Imaging" / "Imahing"). Unrelated labels never match. Symmetric.
    """

    gt_clean = clean_text(gt_raw)
    system_clean = clean_text(system_raw)

    if gt_clean == system_clean:
        return True

    if gt_clean in _BLANK_LIKE_TEXT_VALUES or system_clean in _BLANK_LIKE_TEXT_VALUES:
        return False

    gt_tokens = _WORD_TOKEN_RE.findall(gt_clean)
    system_tokens = _WORD_TOKEN_RE.findall(system_clean)

    if not gt_tokens or not system_tokens:
        return False

    gt_norm, system_norm = " ".join(gt_tokens), " ".join(system_tokens)

    if gt_norm == system_norm or gt_norm + "s" == system_norm or system_norm + "s" == gt_norm:
        return True

    return len(gt_tokens) == len(system_tokens) and all(
        _tokens_equivalent(a, b) for a, b in zip(gt_tokens, system_tokens)
    )


def classify_blank_or_junk(row):
    """
    "blank" / "junk" / None from Is Blank or Junk?: "Yes (Blank)" or "Blank" is blank,
    "Yes (Junk)" or "Junk" is junk. A plain "Yes", "No", "-", N/A or an empty cell is
    neither -- nothing is guessed.
    """

    text = clean_text(_raw_value(row, BLANK_OR_JUNK_FIELD))
    match = re.fullmatch(r"(?:yes\s*\(\s*)?(blank|junk)\s*\)?", text)

    return match.group(1) if match else None


def says_blank_or_junk(row):
    """The row calls the page blank or junk: Is Blank or Junk? is Yes (any note), Blank,
    Junk or Skipped, or the Page Type is Blank / Junk."""

    if classify_blank_or_junk(row) is not None:
        return True
    text = clean_text(_raw_value(row, BLANK_OR_JUNK_FIELD))
    if text == SKIPPED or normalize_labelled_yes_no(text) == "yes":
        return True
    return clean_text(_raw_value(row, "Page Type")) in ("blank", "junk")


def mutual_blank_or_junk(gt_row, system_row):
    """
    "blank" or "junk" when both sides call the page blank or junk (Blank against Junk
    included, as on the Accuracy tab): Is Blank or Junk? matches, so every field of the
    page matches (2026-10-29, user). Either side neither is compared field by field.
    """

    if not (says_blank_or_junk(gt_row) and says_blank_or_junk(system_row)):
        return None

    return classify_blank_or_junk(gt_row) or classify_blank_or_junk(system_row) or "junk"


def says_duplicate(row):
    """The row calls the page a duplicate: Duplicate = Yes ("Yes (to page 4)", "Duplicate of
    4"); Partial is not one (2026-11-16, user)."""

    return normalize_labelled_yes_no(_raw_value(row, "Duplicate")) == "yes"


def mutual_duplicate(gt_row, system_row):
    """2026-12-17 (user): both sides call the page a Duplicate (Yes): every field matches, said so."""
    return says_duplicate(gt_row) and says_duplicate(system_row)


def says_invoice(row):
    """2026-12-02 (user): the row calls the page an Invoice (its Page Type, or its Blank / Junk
    note); such a page is compared as any other page, never left out as blank / junk."""
    return (clean_text(_raw_value(row, "Page Type")).startswith("invoice")
            or "invoice" in clean_text(_raw_value(row, BLANK_OR_JUNK_FIELD)))


def page_type_out(row):
    """The row gives the page no type of its own (2026-11-16, user, as accuracy.ts
    pageTypeOut): it calls the page blank / junk, or a duplicate (Yes, not Partial)."""

    return says_blank_or_junk(row) or says_duplicate(row)


def _page_type_canon(gt_raw, system_row):
    """The Accuracy View's Page Type verdict (page_type_canon): the better of the algo's
    Final and Extracted path; None when the canon does not know the label."""
    from .page_type_canon import verdict

    sides = [
        (_raw_value(system_row, "Page Type"), _raw_value(system_row, "Page Subtype")),
        (_alternate(system_row, "Page Type"), _alternate(system_row, "Page Subtype")),
    ]
    found = [verdict(gt_raw, family, sub) for family, sub in sides if family]
    found = [v for v in found if v]
    order = {"match": 3, "partial": 2, "mismatch": 1}
    best = max(found, key=order.get) if found else None
    # 2026-12-13 (user): a label naming the page's specialty is at least a Partial.
    from .page_type_canon import specialty_partial

    specialties = [_raw_value(system_row, "Specialty"), _alternate(system_row, "Specialty")]
    if best != "match" and any(specialty_partial(gt_raw, s) for s in specialties if s):
        return "partial"
    return best


def _alternate(row, field_name):
    """The algo row's second value for a field ("" when none)."""

    return _raw_value(row, ALTERNATE_PREFIX + field_name) if field_name in ALTERNATE_FIELDS else ""


# Several values in one cell: "a | b", one per line, or "a; b".
_MANY = re.compile(r"\s*(?:\||\n|;)\s*")
# A listed value's own marks: the Member ID list's "(Yes)" / "(No)".
_LIST_MARK = re.compile(r"\s*\((?:yes|no)\)\s*$", re.IGNORECASE)


def _parts(value):
    """The values in one cell, marks dropped; the cell itself when it holds one."""
    parts = [_LIST_MARK.sub("", part).strip() for part in _MANY.split(str(value or ""))]
    parts = [part for part in parts if part]
    return parts or [str(value or "")]


def two_dobs(value):
    """Two or more different dates in one DOB cell ("1950-01-02; 1951-03-04"); one date written two ways is one."""
    days = {clean_date(part) or part for part in _parts(value) if has_value(part)}
    return len(days) > 1


def _values_match(field_name, gt_raw, system_raw, gt_normalized, system_normalized):
    """Any one match is a match (2026-11-01, user): a cell with several values (names,
    IDs, dates ...) matches when one of its values matches one on the other side.
    Credentials and page types keep their own rules."""
    if field_name in CREDENTIAL_FIELDS or field_name in TEXT_CLASSIFICATION_FIELDS:
        return _one_value_match(field_name, gt_raw, system_raw, gt_normalized, system_normalized)
    gt_parts, system_parts = _parts(gt_raw), _parts(system_raw)
    if len(gt_parts) == 1 and len(system_parts) == 1:
        return _one_value_match(field_name, gt_raw, system_raw, gt_normalized, system_normalized)
    return any(
        _one_value_match(
            field_name, gt, found,
            normalize_field_value(field_name, gt), normalize_field_value(field_name, found),
        )
        for gt in gt_parts
        for found in system_parts
    )


def _codable_side(value):
    text = normalize_codable(value)
    if "discharge" in text:
        return "discharge"
    if text.startswith(("non", "not ")):
        return "non codable"
    return "codable" if text == "codable" else text


def codable_match(gt_raw, system_raw):
    """2026-11-30 (user): pipeline Codable vs ground truth Codable, pipeline Discharge vs ground truth
    Codable, pipeline Non-Codable vs ground truth Non-Codable -- a match; anything else is not (a
    ground-truth Discharge too)."""
    gt, system = _codable_side(gt_raw), _codable_side(system_raw)
    return (gt == "codable" and system in ("codable", "discharge")) or (gt == "non codable" and system == "non codable")


def _one_value_match(field_name, gt_raw, system_raw, gt_normalized, system_normalized):
    if not has_value(gt_raw) and not has_value(system_raw):
        # "-" / N/A against the chart view's Not Found: none on both sides.
        return True
    if field_name == "Codable / Non-Codable":
        return codable_match(gt_raw, system_raw)
    if field_name in CREDENTIAL_FIELDS:
        return credentials_match(gt_raw, system_raw)
    if field_name in TEXT_CLASSIFICATION_FIELDS:
        return compare_text_classification(gt_raw, system_raw)
    if field_name in NAME_FIELDS:
        return gt_normalized == system_normalized or names_match(gt_raw, system_raw)
    if field_name == "Member ID":
        return identifiers_match(gt_raw, system_raw)
    return gt_normalized == system_normalized


def _presence(field_name, raw):
    """A ground-truth presence label as "yes" / "no": Yes / No, or Not Found (no).
    "" when the cell holds a value (or nothing) rather than a label."""

    label = normalize_yes_no(raw)
    if label in ("yes", "no"):
        return label
    if clean_text(raw) == "not found":
        return "no"
    return ""


def compare_fields(gt_row, system_row, fields_to_compare=None, second_is_ground=False):
    """
    Compare a matched Ground Truth row against its System
    Generated row across the given fields (defaults to every
    active comparison field).

    `fields_to_compare` lets the caller pass the subset of
    ACTIVE_COMPARISON_FIELDS that is actually present in both
    files for this run -- fields missing from either file are
    exempted upstream and never reach this function.

    This is the ONLY place correctness is decided. It is run
    after matching and does not know or care how the two rows
    were determined to correspond.

    ``second_is_ground``: the second row is a ground-truth sheet too (QA
    against Client ground truth), so its labels read as the first side's do,
    both ways: an unlabelled cell on either side is not scored, Skipped on
    either side agrees with a page the other calls blank / junk, an
    unscored page type ("-", N/A) on either side is not scored, and a
    presence label (Yes / No / Not Found) on either side is compared as
    "was a value found" against the other side's label or value.
    """

    if fields_to_compare is None:
        fields_to_compare = ACTIVE_COMPARISON_FIELDS

    field_results = {}
    system_skipped = says_blank_or_junk(system_row)
    # Page Type / Subtype (2026-11-16, user, as the Accuracy View): a page blank / junk or a
    # duplicate (Yes) on both sides matches whatever its type. 2026-12-02 (user): on one side
    # only, the types are compared as on any page (the algo's blank / junk page and duplicate
    # carry their own type).
    # 2026-12-23 (user: "shouldn't show as x against invoice since it is junk"): a page both sides
    # call blank / junk is left out even if a side's Page Type says Invoice (a real invoice is Main).
    both_junk = system_skipped and says_blank_or_junk(gt_row)
    invoice = (says_invoice(gt_row) or says_invoice(system_row)) and not both_junk
    both_out = page_type_out(gt_row) and page_type_out(system_row) and not invoice
    # Both sides blank / junk: the page agrees, every field with it (2026-10-29, user). So does a
    # page both sides call a Duplicate (Yes) (2026-12-17, user: not scored, as the Accuracy View).
    both_skipped = ((system_skipped and says_blank_or_junk(gt_row)) or mutual_duplicate(gt_row, system_row)) \
        and not invoice
    # 2026-12-24 (user: "Invoice pages only Page type, DOS and Orientation to be compared"; the Accuracy View's rule).
    algo_invoice = (not second_is_ground and says_invoice(system_row) and not system_skipped
                    and not says_duplicate(system_row))

    for field_name in fields_to_compare:

        partial = False
        gt_raw = _raw_value(gt_row, field_name)
        system_raw = _raw_value(system_row, field_name)

        gt_normalized = normalize_field_value(field_name, gt_raw)
        system_normalized = normalize_field_value(field_name, system_raw)
        presence = normalize_yes_no(gt_raw) if field_name in PRESENCE_FIELDS else ""
        second_presence = (
            _presence(field_name, system_raw) if second_is_ground and field_name in PRESENCE_FIELDS else ""
        )
        first_presence = (
            _presence(field_name, gt_raw) or ("yes" if has_value(gt_raw) else "no")
            if second_presence else ""
        )

        invoice_out = algo_invoice and field_name not in INVOICE_COMPARED_FIELDS
        if invoice_out:
            # 2026-12-24 (user): a page the algorithm tagged Invoice is compared on Page Type and DOS only (Orientation is
            # not in this sheet's comparison): every other field is left out.
            is_match = True
        elif algo_invoice and field_name == "Page Type":
            # Its Page Type is Invoice: a match when the ground truth calls the page an Invoice.
            is_match = says_invoice(gt_row)
        elif second_is_ground and (not gt_raw or not system_raw or both_skipped):
            # Either sheet left the field unlabelled: nothing to score.
            is_match = True
        elif field_name in TEXT_CLASSIFICATION_FIELDS and both_out:
            is_match = True
        elif second_is_ground and clean_text(system_raw) == SKIPPED:
            # The second reviewer skipped the page as blank / junk: right when the first did too.
            is_match = clean_text(gt_raw) == SKIPPED or says_blank_or_junk(gt_row)
        elif (
            second_is_ground
            and field_name in TEXT_CLASSIFICATION_FIELDS
            and clean_text(system_raw) in _UNSCORED_TYPE_LABELS
        ):
            is_match = True
        elif (
            second_is_ground
            and field_name == BLANK_OR_JUNK_FIELD
            and normalize_labelled_yes_no(system_raw) == "yes"
            and normalize_labelled_yes_no(_raw_value(gt_row, "Duplicate")) == "yes"
        ):
            is_match = True
        elif second_presence and clean_text(gt_raw) != SKIPPED:
            # A presence label on the second sheet: found on both, or on neither.
            is_match = first_presence == second_presence
        elif field_name == "Duplicate" and clean_text(gt_raw).startswith("partial"):
            # 2026-12-19 (user: "Duplicates: logic and LLM calls"): the call is Yes / No; a ground-truth Partial
            # is not scored for duplicates (left out, not counted as No) -- as a cell with no label.
            is_match = True
        elif not gt_raw or both_skipped:
            # Not labelled: ground truth says nothing, so it is not an error.
            # ("-" or "N/A" is a label -- "none" -- and is compared.)
            is_match = True
        elif field_name in DATE_FIELDS and str(gt_raw).strip().startswith("2222-02-22"):
            # 2026-12-01 (user): a ground truth of 2222-02-22 (a non-visit page, entered before) matches
            # whatever the page shows, its own date or none.
            is_match = True
        elif clean_text(gt_raw) == SKIPPED:
            # The reviewer skipped the page as blank / junk: right when the algo did too.
            is_match = system_skipped
        elif field_name in TEXT_CLASSIFICATION_FIELDS and clean_text(gt_raw) in _UNSCORED_TYPE_LABELS:
            # "-" / NA / Not Available page type: not scored, as on the Accuracy tab.
            is_match = True
        elif (
            field_name == BLANK_OR_JUNK_FIELD
            and normalize_labelled_yes_no(gt_raw) == "yes"
            and normalize_labelled_yes_no(_raw_value(system_row, "Duplicate")) == "yes"
        ):
            # A full duplicate the reviewer called junk or blank: a match (2026-11-03, user).
            is_match = True
        elif field_name == "Extracted DOB" and not second_is_ground and two_dobs(system_raw):
            # 2026-12-27 (user, member spec): two or more different DOBs on the page are not the member's DOB -- as two
            # names on the page (the Accuracy view's rule).
            is_match = False
        elif presence in ("yes", "no"):
            # "Is a member ID on the page?" -- found or not, not the value.
            # An algo "-" or "N/A" is "none found", as a blank is.
            is_match = (presence == "yes") == has_value(system_raw)
        elif field_name in PRESENCE_FIELDS and clean_text(gt_raw) == "not found":
            # Not Found: none on the page.
            is_match = not has_value(system_raw)
        elif (
            field_name == "Page Type"
            and not second_is_ground
            and (canon := _page_type_canon(gt_raw, system_row)) is not None
        ):
            # The client label scored as on the Accuracy View (2026-11-16, user). Manual Review is
            # Match / No Match, so a Partial counts as a match here, still marked "!" (2026-12-03,
            # user); the Accuracy View scores it 0.5.
            is_match = canon in ("match", "partial")
            partial = canon == "partial"
        else:
            is_match = _values_match(field_name, gt_raw, system_raw, gt_normalized, system_normalized)
            if is_match and field_name == "Member ID" and len(_parts(system_raw)) > 1:
                # The page's IDs (2026-11-03, user): show the one that matched.
                system_raw = next(
                    (found for found in _parts(system_raw) for gt in _parts(gt_raw) if identifiers_match(gt, found)),
                    system_raw,
                )
            alternate = _alternate(system_row, field_name)
            if not is_match and alternate:
                # The pipeline's Extracted value is right: a match, as on the Accuracy tab.
                is_match = _values_match(
                    field_name, gt_raw, alternate, gt_normalized, normalize_field_value(field_name, alternate)
                )

        if field_name in DATE_FIELDS:
            gt_raw = display_date(gt_raw)
            system_raw = display_date(system_raw)

        # Both sides are shown when they read differently but still count as a
        # match: credentials ("MD" / "MD, PhD"), a Yes / No presence label, or
        # an unlabelled field next to an algo value. A matching name is one
        # value: the ground truth's, normalized.
        differs = (
            field_name in CREDENTIAL_FIELDS
            or field_name in NAME_FIELDS
            or field_name == "Member ID"
            or field_name in ALTERNATE_FIELDS
            or presence in ("yes", "no")
            or bool(second_presence)
            or not gt_raw
            or (second_is_ground and not system_raw)
        ) and normalize_field_value(field_name, gt_raw) != normalize_field_value(field_name, system_raw)

        if invoice_out:
            display_value = INVOICE_OUT_LABEL
        elif both_skipped:
            # One value, Skipped, as the chart view shows a blank / junk page (2026-10-29, user).
            display_value = SKIPPED_LABEL
        elif is_match and not differs:
            display_value = gt_raw
        else:
            display_value = f"GT: {gt_raw} | Algo: {system_raw}"

        field_results[field_name] = {
            "match": is_match,
            "display": display_value,
            "gt_raw": gt_raw,
            "system_raw": system_raw,
            # Only on a Partial Page Type (the Accuracy View's 0.5): shown "!".
            **({"partial": True} if partial else {}),
        }

    return field_results


def determine_status(field_results):
    """
    UNVALIDATED if there were zero fields to compare -- a record
    matched by key alone is NOT evidence that its fields agree,
    so this must never collapse into CORRECT.

    Otherwise: CORRECT only if every compared field matches;
    ERROR otherwise. This never considers association/matching
    evidence.
    """

    if not field_results:
        return "UNVALIDATED"

    if all(result["match"] for result in field_results.values()):
        return "CORRECT"

    return "ERROR"


def build_reason(status, field_results):
    """
    Human-readable explanation of the Status.
    """

    if status == "UNVALIDATED":
        return UNVALIDATED_REASON

    if status == "CORRECT":
        return "All fields match."

    if status == "BLANK_JUNK":
        return "Blank / Junk on both sides: every field matches."

    if status == "DUPLICATE":
        return "Duplicate on both sides: not scored, every field matches."

    mismatched_fields = [
        field_name
        for field_name, result in field_results.items()
        if not result["match"]
    ]

    return "Mismatched fields: " + ", ".join(mismatched_fields)
