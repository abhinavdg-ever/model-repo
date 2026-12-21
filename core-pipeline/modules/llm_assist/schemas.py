"""The page-type LLM's answer as a Pydantic model (2026-12-15, user: "are we getting like a pydantic response from the
LLM? if not please implement").

2026-12-20 (user: "Please clean the llm_assist"): only page type is still asked the old way (llm_prompts.json task
``page_type``); every other call is a scenario whose answer model comes from resources/canon/llm_scenarios.json
(``scenarios.answer_model``). The call sends the model as the strict response schema and validates the answer
against it before the stage reads it.
"""
from __future__ import annotations

from typing import Any, Literal, Optional, Type

from pydantic import BaseModel, ConfigDict, ValidationError


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class _Judged(_Answer):
    confidence: float
    reason: str


# 2026-12-21 (user: "It can make a page junk also!"): the invoice check (flag T3) may call the page junk.
JUNK_ANSWERS = ("Cover Page", "Letter/Fax", "Record Request/Transmittal", "Instructions", "Others")


class PageType(_Judged):
    leaf: str
    encounter_type: Optional[str]
    encounter_confidence: Optional[float]
    junk: Optional[str] = None  # a reply without it validates (the provider's schema still asks for it)


TASKS: dict[str, Type[BaseModel]] = {"page_type": PageType}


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


_PAGE_TYPE_CACHE: dict[tuple[tuple[str, ...], tuple[str, ...]], Type[BaseModel]] = {}


def page_type_model() -> Type[BaseModel]:
    """PageType with ``leaf`` limited to the taxonomy's valid paths and ``encounter_type`` to the encounter classes
    (2026-12-15, user): the provider cannot return a path that is not in the taxonomy. The plain model when the
    lists cannot be read."""
    from pydantic import create_model

    try:
        from modules.llm_assist import prompts
        from modules.llm_assist.page_type_stage import encounter_types

        paths, encounters = tuple(prompts.page_type_paths()), tuple(encounter_types())
    except Exception:  # noqa: BLE001 - the plain model still validates the shape
        return PageType
    if not paths:
        return PageType
    key = (paths, encounters)
    if key not in _PAGE_TYPE_CACHE:
        encounter: Any = Optional[Literal[encounters]] if encounters else Optional[str]  # type: ignore[valid-type]
        _PAGE_TYPE_CACHE[key] = create_model("PageType", __base__=_Judged, leaf=(Literal[paths], ...),  # type: ignore[valid-type]
                                             encounter_type=(encounter, ...), encounter_confidence=(Optional[float], ...),
                                             junk=(Optional[Literal[JUNK_ANSWERS]], None))  # type: ignore[valid-type]
    return _PAGE_TYPE_CACHE[key]


def model_for(names: list[str]) -> Optional[Type[BaseModel]]:
    """The answer's model for the task asked (page_type only), or None (the call then asks for plain JSON)."""
    return page_type_model() if list(names) == ["page_type"] else None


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
