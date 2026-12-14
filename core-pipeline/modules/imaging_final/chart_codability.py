"""Chart-level codability and the Final provider signature (2026-12-05, user).

1. Demographics: only the chart's first Demographics page (in page order, Main pages) is Codable; every
   other Demographics page is Non-Codable.
2. EKG / ECG: a visual page (stage 1's document_type 'visual': the tracing itself) whose page type is an
   Electrocardiogram is Non-Codable; a printed / text EKG report keeps its type's codability. 2026-12-14
   (user): an Electrocardiogram or Holter page with little text (under SHORT_STUDY_CHARS: the graph) is
   Non-Codable too.
3. Provider signature: a Non-Codable page has no provider signature in Final (signature No, no provider
   name / credentials / signers; its confidence is the page's codability confidence).
   provider_signature_results (Extracted) keeps what was read.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

from modules.page_classify.taxonomy import CATEGORY

CODABLE, NON_CODABLE = "Codable", "Non-Codable"
DEMOGRAPHICS = "Demographics"
EKG = re.compile(r"\b(electrocardiogram|ekg|ecg|holter)\b", re.IGNORECASE)
SHORT_STUDY_CHARS = 500
EKG_READABLE = "EKG"  # readability_rule of an EKG / Holter graph made readable
SET_ASIDE = ("blank", "junk", "duplicate")


def _l1(row: dict[str, Any]) -> str:
    from modules.page_classify.arbitration import path_of

    return str(path_of(row.get("page_type"), row.get("page_subtype"))[0] or "")


def is_ekg(row: dict[str, Any]) -> bool:
    names = f"{row.get('page_type') or ''} {row.get('page_subtype') or ''}"
    return EKG.search(names) is not None


def _set(row: dict[str, Any], codability: str, rule: str) -> None:
    if row.get("codability") == codability:
        return
    row["codability"] = codability
    row["classification_category"] = CATEGORY.get(codability) or row.get("classification_category")
    row["codability_rule"] = rule


def apply(rows: dict[int, dict[str, Any]], order: Iterable[int], document_types: dict[int, Optional[str]],
          texts: Optional[dict[int, Optional[str]]] = None) -> dict[str, int]:
    """Rules 1-3 on the Final rows (in place), pages in ``order``. Counts per rule."""
    counts = {"demographics_first": 0, "demographics_rest": 0, "visual_ekg": 0, "signature_cleared": 0}
    first_seen = False
    for pid in order:
        row = rows.get(pid)
        if row is None or row.get("blank_junk_flag") in SET_ASIDE:
            continue
        if _l1(row) == DEMOGRAPHICS:
            if not first_seen:
                first_seen = True
                counts["demographics_first"] += row.get("codability") != CODABLE
                _set(row, CODABLE, "demographics_first")
            else:
                counts["demographics_rest"] += row.get("codability") != NON_CODABLE
                _set(row, NON_CODABLE, "demographics_rest")
        elif is_ekg(row) and (document_types.get(pid) == "visual"
                              or (texts is not None and len("".join(str(texts.get(pid) or "").split())) < SHORT_STUDY_CHARS)):
            counts["visual_ekg"] += row.get("codability") != NON_CODABLE
            _set(row, NON_CODABLE, "visual_ekg")
            # 2026-12-14 (user: "Readability = Yes on Electrocardiogram of such types"): the graph is readable.
            if row.get("is_readable") is not True:
                row["is_readable"], row["readability_rule"] = True, EKG_READABLE
    counts["signature_cleared"] += clear_non_codable_signatures(rows)
    return counts


def clear_non_codable_signatures(rows: dict[int, dict[str, Any]]) -> int:
    """Rule 3: a Non-Codable page has no provider signature (signature No, no provider; its provider
    confidence is the codability's). imaging_final runs it here and again as its last step, after the
    duplicates, copies and sub-types that change rows later (2026-12-09, user: "Signature shouldn't
    be extracted from pages which are Noncodable"). The pages that had one."""
    from modules import confidence as conf

    cleared = 0
    for row in rows.values():
        if row.get("codability") != NON_CODABLE:
            continue
        had = bool(row.get("signature_present") or row.get("provider_name") or row.get("provider_credentials")
                   or row.get("signers"))
        row.update(signature_present=False, provider_name=None, provider_credentials=None, signers=None)
        confidences = row.get("confidences")
        if not isinstance(confidences, dict):
            confidences = row["confidences"] = {}
        if had:
            # 2026-12-13 (user): a signature this rule removed drops 30 points off its own confidence.
            cleared += 1
            dropped = conf.rule_drop(confidences.get("provider", row.get("provider_confidence")),
                                     confidences.get("codability"))
            if dropped is not None:
                row["provider_confidence"] = confidences["provider"] = dropped
        elif confidences.get("codability") is not None:
            row["provider_confidence"] = confidences["codability"]
            confidences["provider"] = confidences["codability"]
    return cleared


def flipped_confidence(rows: dict[int, dict[str, Any]], classification: dict[int, dict[str, Any]]) -> int:
    """2026-12-13 (user: "if Codable is being made non codable by final or changed - confidence of 99.5%
    doesn't make sense"): a page whose Final codability differs from the classifier's (Extracted) drops
    30 points off its codability confidence (confidence.rule_drop), never under the floor (0.30). Blank / junk /
    duplicate pages keep theirs. Count."""
    from modules import confidence as conf

    extracted_of = {"codeable": CODABLE, "non_codeable": NON_CODABLE}
    changed = 0
    for pid, row in rows.items():
        if row.get("blank_junk_flag") in SET_ASIDE:
            continue
        final = row.get("codability")
        extracted = extracted_of.get(str((classification.get(pid) or {}).get("classification_category") or "").lower())
        confidences = row.get("confidences")
        if final in (CODABLE, NON_CODABLE) and extracted and final != extracted and isinstance(confidences, dict):
            own = confidences.get("codability")
            if own is not None:
                confidences["codability"] = conf.rule_drop(own)
                changed += 1
    return changed
