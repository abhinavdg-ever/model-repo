"""Final starts from Extracted (LLM assist) (2026-12-05, user). imaging_final calls these on the rows it
read, so every Final rule after them sees the LLM-assist value as the page's Extracted value.

Applied only where the LLM answered (``llm_method`` 'llm') and the Extracted value it checked is still the
row's (``llm_detail.based_on``): a page re-extracted since keeps its new Extracted value.
"""
from __future__ import annotations

from typing import Any

from modules.llm_assist.cases import iso


def _detail(row: dict[str, Any]) -> dict[str, Any]:
    detail = row.get("llm_detail")
    if isinstance(detail, str):
        import json

        try:
            detail = json.loads(detail)
        except ValueError:
            detail = None
    return detail if isinstance(detail, dict) else {}


def apply_to_dos(dos: dict[int, dict[str, Any]]) -> set[int]:
    """Replace each answered page's DOS and confidence with the LLM-assist ones; the pages changed."""
    used: set[int] = set()
    for pid, row in dos.items():
        if (row or {}).get("llm_method") != "llm":
            continue
        based = _detail(row).get("based_on") or {}
        if based.get("from") != iso(row.get("date_of_service_from")) or based.get("to") != iso(row.get("date_of_service_to")):
            continue
        row["extracted_dos_from"], row["extracted_dos_to"] = row.get("date_of_service_from"), row.get("date_of_service_to")
        row["date_of_service_from"], row["date_of_service_to"] = row.get("llm_dos_from"), row.get("llm_dos_to")
        if row.get("llm_confidence") is not None:
            row["confidence"] = row["llm_confidence"]
        used.add(pid)
    return used


def apply_to_members(members: dict[int, dict[str, Any]]) -> dict[int, set[str]]:
    """Replace each answered page's name / DOB with the LLM-assist ones; {page: fields it changed}
    (``name``, ``dob``) -- those fields take ``llm_confidence``."""
    from modules.llm_assist.cases import _person_key

    used: dict[int, set[str]] = {}
    for pid, row in members.items():
        if (row or {}).get("llm_method") != "llm":
            continue
        based = _detail(row).get("based_on") or {}
        if based.get("name") != (row.get("extracted_name") or None) or based.get("dob") != iso(row.get("extracted_dob")):
            continue
        fields: set[str] = set()
        if _person_key(row.get("llm_name")) != _person_key(row.get("extracted_name")):
            fields.add("name")
        if iso(row.get("llm_dob")) != iso(row.get("extracted_dob")):
            fields.add("dob")
        row["extracted_name_raw"], row["extracted_dob_raw"] = row.get("extracted_name"), row.get("extracted_dob")
        row["extracted_name"], row["extracted_dob"] = row.get("llm_name"), row.get("llm_dob")
        used[pid] = fields
    return used


def apply_to_signatures(signatures: dict[int, dict[str, Any]]) -> set[int]:
    """Replace each answered page's signature, provider and confidence with the LLM-assist ones (the
    provider_signature_results rows imaging_final reads); the pages changed."""
    used: set[int] = set()
    for pid, row in signatures.items():
        if (row or {}).get("llm_method") != "llm":
            continue
        based = _detail(row).get("based_on") or {}
        if bool(based.get("signed")) != bool(row.get("signature_present")) or based.get("name") != (row.get("provider_name") or None):
            continue
        signed = bool(row.get("llm_signature_present"))
        row["extracted_signature_present"], row["extracted_provider_name"] = row.get("signature_present"), row.get("provider_name")
        row["signature_present"] = signed
        row["provider_name"] = row.get("llm_provider_name") if signed else None
        row["provider_credentials"] = row.get("llm_provider_credentials") if signed else None
        if row["provider_name"] != row["extracted_provider_name"]:
            # One signer: the LLM's (the extracted list named someone else, or nobody).
            row["signers"] = ([{"name": row["provider_name"], "credentials": row["provider_credentials"]}]
                              if signed and row["provider_name"] else [])
        if row.get("llm_confidence") is not None:
            row["confidence"] = row["llm_confidence"]
        used.add(pid)
    return used
