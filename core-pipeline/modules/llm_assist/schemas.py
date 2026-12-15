"""The LLM's answers as Pydantic models (2026-12-15, user: "are we getting like a pydantic response from the LLM?
if not please implement").

Each task in ``llm_prompts.json`` ``tasks`` has a model here, written from the task's ANSWER shape. The call
sends the model as the response schema (``response_format`` ``json_schema``, strict), so the provider returns
exactly those keys and types, and the answer is validated against the same model before any stage reads it.
llm_final asks several questions at once: its answer is one object with a key per question asked
(``final_page`` adds none of its own).
"""
from __future__ import annotations

from typing import Any, Literal, Optional, Type

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class _Judged(_Answer):
    confidence: float
    reason: str


class Rotation(_Judged):
    degrees: Literal[0, 90, 180, 270]
    majority: Literal["text", "picture", "none"]


class Readability(_Judged):
    readable: bool
    unreadable_part: Literal["none", "top", "bottom", "left", "right", "most", "all"]
    cut_at_edge: bool
    cut_matters: Optional[bool]


class BlankWithText(_Judged):
    verdict: Literal["blank", "main", "junk"]
    junk_subtype: Optional[str]
    continues_note: bool


class SpillOver(_Judged):
    verdict: Literal["main", "junk"]
    junk_subtype: Optional[str]
    continues_note: bool


class HeaderOnly(_Judged):
    verdict: Literal["main", "junk"]
    junk_subtype: Optional[str]
    covers_next_page: bool
    repeats_previous_header: bool


class Placeholder(_Judged):
    verdict: Literal["main", "junk"]
    junk_subtype: Optional[str]


class FaxCover(_Judged):
    verdict: Literal["main", "junk"]
    junk_subtype: Optional[str]
    clinical_record_below_header: bool
    signed: bool


class Card(_Judged):
    verdict: Literal["card_front", "card_back", "not_card"]


class Overturned(_Judged):
    verdict: Literal["main", "junk", "blank"]
    junk_subtype: Optional[str]
    right_side: Literal["model", "rule", "neither"]
    continues_note: bool


class LowConfidence(_Judged):
    verdict: Literal["main", "junk", "blank"]
    junk_subtype: Optional[str]
    continues_note: bool


class PageType(_Judged):
    leaf: str
    candidate: Optional[int]
    encounter_type: Optional[str]
    encounter_confidence: Optional[float]


class Continuity(_Judged):
    break_: bool = Field(alias="break")
    section: Literal["main", "additional"]
    split_inside_b: bool
    split_line: Optional[str]


class Found(_Answer):
    value: str
    line: str


class Member(_Judged):
    names: list[Found]
    dobs: list[Found]
    matches_member: Optional[bool]


class Signature(_Judged):
    signed: Literal["yes", "no"]
    provider_name: Optional[str]
    credentials: Optional[str]


class Proof(_Answer):
    key: str
    line: str


class Dos(_Judged):
    dos_from: Optional[str]
    dos_to: Optional[str]
    not_found: bool
    right_value: Literal["extracted", "final", "both", "neither"]
    wrong_because: Optional[Literal["dob", "print_stamp", "fax_stamp", "signature_date", "future_or_next_visit",
                                    "other_page", "not_on_page", "list_date", "admit_discharge_header",
                                    "header_mismatch", "other"]]
    new_visit: Optional[bool]
    proof: Optional[Proof]


class Change(_Answer):
    page: int
    from_: str = Field(alias="from")
    to: str
    reason: str


class EncounterConsistency(_Answer):
    changes: list[Change]


TASKS: dict[str, Type[BaseModel]] = {
    "rotation": Rotation,
    "readability": Readability,
    "bj_blank_with_text": BlankWithText,
    "bj_spill_over": SpillOver,
    "bj_header_only": HeaderOnly,
    "bj_placeholder": Placeholder,
    "bj_fax_cover": FaxCover,
    "bj_card": Card,
    "bj_overturned": Overturned,
    "bj_low_confidence": LowConfidence,
    "page_type": PageType,
    "continuity": Continuity,
    "member": Member,
    "signature": Signature,
    "dos": Dos,
    "encounter_consistency": EncounterConsistency,
}
# A task that only frames the questions after it (llm_final's page facts): no key of its own.
FRAMING = frozenset({"final_page"})


def _strict(schema: dict[str, Any]) -> dict[str, Any]:
    """The provider's strict mode: every object closed and every property required (an optional value is a
    nullable one), no defaults or titles."""
    if isinstance(schema, dict):
        schema.pop("default", None)
        schema.pop("title", None)
        if schema.get("type") == "object" and "properties" in schema:
            schema["additionalProperties"] = False
            schema["required"] = list(schema["properties"])
        for value in list(schema.values()):
            _strict(value)
    elif isinstance(schema, list):
        for value in schema:
            _strict(value)
    return schema


def model_for(names: list[str]) -> Optional[Type[BaseModel]]:
    """The answer's model for the tasks asked, or None when a task has none (the call then asks for plain JSON).
    One task: its model. A framing task plus questions: one object with a key per question."""
    asked = [n for n in names if n not in FRAMING]
    if not asked or any(n not in TASKS for n in asked):
        return None
    if len(asked) == 1 and not any(n in FRAMING for n in names):
        return TASKS[asked[0]]
    from pydantic import create_model

    fields: dict[str, Any] = {n: (TASKS[n], ...) for n in asked}
    return create_model("_".join(["Answer", *asked]), __base__=_Answer, **fields)


def response_format(model: Type[BaseModel]) -> dict[str, Any]:
    """``response_format`` for the chat call: the model's JSON schema, strict."""
    schema = _strict(model.model_json_schema(by_alias=True))
    return {"type": "json_schema", "json_schema": {"name": model.__name__[:64], "strict": True, "schema": schema}}


def validate(model: Type[BaseModel], found: Any) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """(the answer as the model dumps it, keys as asked) or (None, what did not fit)."""
    try:
        return model.model_validate(found).model_dump(by_alias=True), None
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc") or ())
        return None, f"the answer did not fit the schema ({exc.error_count()} errors; {where}: {first.get('msg', '')})"[:200]
