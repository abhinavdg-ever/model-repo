"""The Cosmos page document's layout, both ways. No imports from core-pipeline or review-ui: the same file is in
review-ui (app/store/cosmos/cosmos_layout.py) and tests/test_cosmos_layout.py keeps the two copies identical.

    {id: "page-<page_id>", chart_name, page_id,
     page:      the page_list row,
     extracted: {metric: {value, confidence, source}}   the stages' answers (built from evidence; read by people)
     final:     {metric: {value, confidence, source}}   imaging_final
     final_llm: {metric: {value, confidence, source}}   imaging_final_llm
     llm_review_required: why the page needed an LLM review ("" when it did not)
     common:    {quality, ocr}                          read by many stages
     evidence:  {blank_junk, duplicate, dos, classification, encounter, sequencing, continuity,
                 additional_details, provider_signature, member_extraction, stages}   one stage's own rows

Metric names are the Cosmos names (``rename``: Postgres column -> Cosmos field, the same map for all three layers).
``final`` / ``final_llm`` hold every imaging_final column: the ``confidences`` map, ``page_type_source``,
``dos_source``, ``readability_confidence`` and ``readability_rule`` are folded into their metrics' confidence and
source, and come back out unchanged (``final_row``). ``extracted`` is for reading only; nothing loads it back.
"""
from __future__ import annotations

from typing import Any, Callable, Optional

# Final: the column's key in the ``confidences`` map.
CONFIDENCE_KEY = {
    "member_name": "member_name", "member_dob": "member_dob", "member_id": "member_id",
    "printed_or_handwritten": "handwriting", "blank_junk_flag": "blank_junk", "page_type": "page_type",
    "codability": "codability", "specialty": "specialty", "dos_from": "dos", "dos_to": "dos",
    "encounter_type": "encounter_type", "provider_name": "provider", "signature_present": "provider",
}
# Final: columns whose confidence / source is another column.
CONFIDENCE_COLUMN = {"is_readable": "readability_confidence"}
SOURCE_COLUMN = {"page_type": "page_type_source", "dos_from": "dos_source", "dos_to": "dos_source",
                 "is_readable": "readability_rule"}
MEMBER_RAW = {"member_name": "name", "member_dob": "dob"}   # confidences.member_raw keys
FOLDED = {"confidences"} | set(CONFIDENCE_COLUMN.values()) | set(SOURCE_COLUMN.values())
ROW_META = {"id", "chart_id", "page_id", "created_at", "updated_at"}
OTHER_CONFIDENCES = "confidences_other"   # a confidences key no column claims (kept, never lost)

# blank_junk_classification pass -> evidence name (pass 1 was removed 2026-12-06).
BLANK_JUNK_PASS = {2: "blank_junk", 3: "duplicate"}

Rename = dict[str, str]


def _entry(value: Any, confidence: Any = None, source: Any = None, **more: Any) -> dict[str, Any]:
    out = {"value": value}
    if confidence is not None:
        out["confidence"] = confidence
    if source not in (None, ""):
        out["source"] = source
    out.update({k: v for k, v in more.items() if v is not None})
    return out


def final_layer(row: Optional[dict[str, Any]], rename: Rename) -> Optional[dict[str, Any]]:
    """An imaging_final / imaging_final_llm row (Postgres names) -> {metric: {value, confidence, source}}."""
    if not isinstance(row, dict):
        return None
    confidences = dict(row.get("confidences") or {})
    raw = confidences.pop("member_raw", None) or {}
    used: set[str] = set()
    out: dict[str, Any] = {}
    for column, value in row.items():
        if column in ROW_META or column in FOLDED:
            continue
        key = CONFIDENCE_KEY.get(column)
        confidence = row.get(CONFIDENCE_COLUMN[column]) if column in CONFIDENCE_COLUMN else confidences.get(key)
        if key:
            used.add(key)
        source = row.get(SOURCE_COLUMN[column]) if column in SOURCE_COLUMN else None
        extra = raw.get(MEMBER_RAW.get(column, "")) or {}
        out[rename.get(column, column)] = _entry(value, confidence, source, raw=extra.get("raw"),
                                                 raw_source=extra.get("source"))
    other = {k: v for k, v in confidences.items() if k not in used}
    if other:
        out[OTHER_CONFIDENCES] = other
    return out


def final_row(layer: Optional[dict[str, Any]], rename: Rename) -> Optional[dict[str, Any]]:
    """``final_layer`` back to the row (Postgres names), as imaging_final stored it."""
    if not isinstance(layer, dict):
        return None
    back = {cosmos: pg for pg, cosmos in rename.items()}
    row: dict[str, Any] = {}
    confidences: dict[str, Any] = dict(layer.get(OTHER_CONFIDENCES) or {})
    raw: dict[str, Any] = {}
    for name, entry in layer.items():
        if name == OTHER_CONFIDENCES or not isinstance(entry, dict):
            continue
        column = back.get(name, name)
        row[column] = entry.get("value")
        if column in CONFIDENCE_COLUMN:
            row[CONFIDENCE_COLUMN[column]] = entry.get("confidence")
        elif column in CONFIDENCE_KEY and "confidence" in entry:
            confidences[CONFIDENCE_KEY[column]] = entry["confidence"]
        if column in SOURCE_COLUMN:
            row[SOURCE_COLUMN[column]] = entry.get("source")
        if column in MEMBER_RAW and ("raw" in entry or "raw_source" in entry):
            raw[MEMBER_RAW[column]] = {"raw": entry.get("raw"), "source": entry.get("raw_source")}
    if raw:
        confidences["member_raw"] = raw
    row["confidences"] = confidences
    return row


# Extracted: metric (Postgres name) -> (evidence / common field, value key, confidence key, source key).
EXTRACTED = (
    ("member_name", "member_extraction", "extracted_name", "confidence", "detection_source_name"),
    ("member_dob", "member_extraction", "extracted_dob", "confidence", "detection_source_dob"),
    ("member_id", "member_extraction", "extracted_member_id", "confidence", "detection_source_member_id"),
    ("printed_or_handwritten", "quality", "printed_or_handwritten", "hw_confidence", "hw_method"),
    ("handwritten_area_pct", "quality", "handwritten_area_pct", None, None),
    ("is_visible", "quality", "is_visible", None, None),
    ("quality_tag", "quality", "quality_tag", "quality_score", None),
    ("orientation_angle", "quality", "orientation_angle", None, None),
    ("tilt_angle", "quality", "tilt_angle", None, None),
    ("mirrored", "quality", "mirrored", None, None),
    ("is_readable", "quality", "is_readable", "readability_confidence", "readability_rule"),
    ("blank_junk_flag", "blank_junk", "blank_junk_flag", "confidence", "junk_subtype"),
    ("page_type", "classification", "page_type", "confidence", "decided_by"),
    ("page_subtype", "classification", "page_subtype", None, None),
    ("model_type", "classification", "model_type", None, None),
    ("dos_from", "dos", "date_of_service_from", "confidence", "extraction_method"),
    ("dos_to", "dos", "date_of_service_to", "confidence", "extraction_method"),
    ("encounter_type", "encounter", "encounter_type", "confidence", "decided_by"),
    ("provider_name", "provider_signature", "provider_name", "confidence", "source"),
    ("provider_credentials", "provider_signature", "provider_credentials", None, None),
    ("signature_present", "provider_signature", "signature_present", "confidence", "source"),
    ("seq", "sequencing", "seq", "confidence", "sequence_method"),
    ("document_seq", "continuity", "document_seq", "confidence", "decided_by"),
)


def extracted_layer(rows: dict[str, Any], rename: Rename) -> dict[str, Any]:
    """The stages' answers in the Final shape, from the page's common + evidence rows. Read by people only."""
    out: dict[str, Any] = {}
    for metric, field, value_key, confidence_key, source_key in EXTRACTED:
        row = rows.get(field)
        if not isinstance(row, dict) or row.get(value_key) is None:
            continue
        out[rename.get(metric, metric)] = _entry(row[value_key], row.get(confidence_key) if confidence_key else None,
                                                 row.get(source_key) if source_key else None)
    dup = rows.get("duplicate")
    if isinstance(dup, dict) and dup.get("duplicate_of_page_id") is not None:
        out["is_duplicate"] = _entry(True, dup.get("duplicate_confidence"), f"page {dup['duplicate_of_page_id']}")
    return out


def blank_junk_name(pass_no: int) -> str:
    return BLANK_JUNK_PASS.get(int(pass_no), f"blank_junk_{int(pass_no)}")


def blank_junk_pass(name: str) -> Optional[int]:
    for pass_no, known in BLANK_JUNK_PASS.items():
        if known == name:
            return pass_no
    return int(name.rsplit("_", 1)[1]) if name.startswith("blank_junk_") and name.rsplit("_", 1)[1].isdigit() else None


def flat(doc: dict[str, Any], rename: Rename, *, final_names: Callable[[Any], Any] = lambda r: r) -> dict[str, Any]:
    """One page document as one flat dict: page, every common / evidence field at the top, blank_junk by pass
    ({"2": verdict, "3": duplicate check}), imaging_final / imaging_final_llm as rows (``final_names`` applied:
    review-ui keeps the Cosmos names), llm_review_required, extracted."""
    common = doc.get("common") or {}
    evidence = dict(doc.get("evidence") or {})
    blank_junk = {}
    for name in list(evidence):
        pass_no = blank_junk_pass(name)
        if pass_no is not None:
            blank_junk[str(pass_no)] = evidence.pop(name)
    out = {k: v for k, v in doc.items() if k not in ("common", "evidence", "final", "final_llm")}
    out.update(common)
    out.update(evidence)
    out["blank_junk"] = blank_junk
    out["imaging_final"] = final_names(final_row(doc.get("final"), rename))
    out["imaging_final_llm"] = final_names(final_row(doc.get("final_llm"), rename))
    return out
