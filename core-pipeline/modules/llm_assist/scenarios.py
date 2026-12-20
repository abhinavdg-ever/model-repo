"""The scenario registry (2026-12-19, user; Desktop/f.md "LLM calls: critique and a decoupled design").

One prompt = one scenario = one question about one field. ``resources/canon/llm_scenarios.json`` holds every
scenario (one row of the design's Modules tables, in check order) with its system prompt, its per-item user
template and its answer spec; ``resources/canon/llm_packs/<NAME>.txt`` the rule packs a prompt names as
``<<NAME>>``. Both reload on change.

* ``system_prompt(sid)``: the scenario's system prompt, packs expanded.
* ``version(sid)``: first 12 hex of SHA-256 of that system prompt + the user template; stored with every answer.
* ``group_system_prompt(group)``: one static system prompt for a call group -- CORE once, the group's packs once,
  then each Send scenario's own block -- so the provider caches it across the group's calls.
* ``answer_model(sid)`` / ``batch_model(asked)``: the strict Pydantic answer (one entry per item, one key per
  scenario asked), built from the scenario's ``answer`` spec.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Literal, Optional, Type

from pydantic import BaseModel, create_model

from modules.canon_store import CANON_DIR, CanonFile

REGISTRY_FILE = CANON_DIR / "llm_scenarios.json"
PACK_DIR = CANON_DIR / "llm_packs"
_CANON: CanonFile[dict[str, Any]] = CanonFile(REGISTRY_FILE)
_PACK = re.compile(r"<<([A-Z_]+)>>")
_PACKS: dict[str, tuple[float, str]] = {}

CORE = "CORE"
METRIC_OF_PREFIX = {"rot": "rotation", "read": "readability", "bj": "blank_junk", "pt": "page_type",
                    "mem": "member", "sig": "signature", "dos": "dos", "chart": "chart"}


def registry() -> dict[str, Any]:
    return _CANON.get() or {}


def all_scenarios() -> list[dict[str, Any]]:
    return sorted(registry().get("scenarios") or [], key=lambda s: int(s.get("order") or 0))


def scenario(sid: str) -> dict[str, Any]:
    for s in registry().get("scenarios") or []:
        if s.get("id") == sid:
            return s
    raise KeyError(f"no LLM scenario {sid!r} in {REGISTRY_FILE.name}")


def sendable(s: dict[str, Any]) -> bool:
    """Only Send rows run (the registry's decision)."""
    return str(s.get("decision") or "").lower() == "send" and bool(s.get("system"))


def scenarios(metric: Optional[str] = None, *, only_send: bool = True) -> list[dict[str, Any]]:
    """The scenarios in check order, one metric's or all; Send rows only unless ``only_send`` is False."""
    return [s for s in all_scenarios() if (metric is None or s.get("metric") == metric)
            and (sendable(s) or not only_send)]


def metric_settings(metric: str) -> dict[str, Any]:
    return dict((registry().get("metrics") or {}).get(metric) or {})


def group_effort(group: Optional[int]) -> Optional[str]:
    """2026-12-20 (user: "per-group effort, low for duplicates and DOS"): the call group's ``reasoning_effort`` from
    its metric in llm_scenarios.json; None = AZURE_OPENAI_REASONING_EFFORT."""
    for m in (registry().get("metrics") or {}).values():
        if isinstance(m, dict) and m.get("call_group") == group and m.get("reasoning_effort"):
            return str(m["reasoning_effort"])
    return None


# --- prompts ------------------------------------------------------------------------------------


def pack(name: str) -> str:
    path = PACK_DIR / f"{name}.txt"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        raise KeyError(f"no rule pack {name!r} ({path.name})") from None
    found = _PACKS.get(name)
    if found is None or found[0] != mtime:
        found = (mtime, path.read_text(encoding="utf-8").rstrip())
        _PACKS[name] = found
    return found[1]


def expand(text: str) -> str:
    """``<<NAME>>`` -> the pack's text (a pack never names another)."""
    return _PACK.sub(lambda m: pack(m.group(1)), text or "")


def packs_of(sid: str) -> list[str]:
    return _PACK.findall(scenario(sid).get("system") or "")


def system_prompt(sid: str) -> str:
    return expand(scenario(sid).get("system") or "")


def user_template(sid: str) -> str:
    return str(scenario(sid).get("user") or "")


def version(sid: str) -> str:
    text = system_prompt(sid) + "\n=== USER ===\n" + user_template(sid)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _own_block(sid: str) -> str:
    """The scenario's system prompt without its pack lines (they are written once for the group)."""
    lines = [ln for ln in (scenario(sid).get("system") or "").splitlines() if not _PACK.fullmatch(ln.strip())]
    return "\n".join(lines).strip()


def group_scenarios(group: int) -> list[dict[str, Any]]:
    return [s for s in scenarios() if int(s.get("call_group") or 0) == int(group)]


def group_system_prompt(group: int) -> str:
    """CORE, the group's other packs once each (in first-use order), then one block per Send scenario."""
    members = group_scenarios(group)
    names: list[str] = []
    for s in members:
        for name in packs_of(s["id"]):
            if name not in names:
                names.append(name)
    parts = [pack(CORE)] if CORE in names or members else []
    parts += [pack(n) for n in names if n != CORE]
    parts.append("Each item names the scenarios asked about it (ASK). Answer every scenario asked, under its id, "
                 "following that scenario's block below.")
    for s in members:
        parts.append(f"=== SCENARIO {s['id']} ===\n{_own_block(s['id'])}")
    return "\n\n".join(p for p in parts if p)


def group_version(group: int) -> str:
    return hashlib.sha256(group_system_prompt(group).encode("utf-8")).hexdigest()[:12]


# --- answers ------------------------------------------------------------------------------------


class _Item(BaseModel):
    pass


def _field_type(spec: dict[str, Any], leaves: Optional[tuple[str, ...]]) -> Any:
    kind = spec.get("type")
    if kind == "enum":
        out: Any = Literal[tuple(spec["values"])]  # type: ignore[valid-type]
    elif kind == "enum_int":
        out = Literal[tuple(int(v) for v in spec["values"])]  # type: ignore[valid-type]
    elif kind == "number":
        out = float
    elif kind == "bool":
        out = bool
    elif kind in ("string", "date"):
        out = str
    elif kind == "leaf":
        out = Literal[leaves] if leaves else str  # type: ignore[valid-type]
    elif kind == "list":
        items = str(spec.get("items") or "string")
        inner: Any = Literal[tuple(items.split(":", 1)[1].split(","))] if items.startswith("enum:") else str  # type: ignore[valid-type]
        out = list[inner]
    elif kind == "proof":
        out = create_model("Proof", key=(str, ...), line=(str, ...))
    elif kind == "copies":  # 2026-12-19 dup.repeated_group: which page copies which ("B" copy_of "A")
        out = list[create_model("Copy", page=(str, ...), copy_of=(str, ...))]
    elif kind == "changes":
        change = create_model("Change", page=(int, ...), to=(str, ...), reason=(str, ...))
        out = list[change]
    else:
        raise ValueError(f"unknown answer type {kind!r}")
    return Optional[out] if spec.get("null") else out


def answer_model(sid: str, leaves: Optional[tuple[str, ...]] = None) -> Type[BaseModel]:
    spec = scenario(sid).get("answer") or {}
    fields = {name: (_field_type(s, leaves), ...) for name, s in spec.items()}
    return create_model("A_" + re.sub(r"[^A-Za-z0-9]", "_", sid), **fields)


def item_model(asked: list[str], leaves: Optional[tuple[str, ...]] = None) -> Type[BaseModel]:
    """One item: its id and one key per scenario asked in the batch (null when not asked about this item)."""
    fields: dict[str, Any] = {"id": (str, ...)}
    for sid in asked:
        fields[sid] = (Optional[answer_model(sid, leaves)], ...)
    return create_model("Item", **fields)


def batch_model(asked: list[str], leaves: Optional[tuple[str, ...]] = None) -> Type[BaseModel]:
    return create_model("Batch_" + "_".join(sorted({s.split(".")[0] for s in asked})),
                        items=(list[item_model(asked, leaves)], ...))  # type: ignore[valid-type]


def check_item(sid: str, found: Any, leaves: Optional[tuple[str, ...]] = None) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """(the answer as the model dumps it) or (None, what did not fit): one item's one scenario."""
    from modules.llm_assist import schemas

    if not isinstance(found, dict):
        return None, "no answer for this item"
    return schemas.validate(answer_model(sid, leaves), found)


def problems() -> list[str]:
    """What is wrong with the registry: a Send row without a prompt or answer, an unknown pack, a bad answer spec."""
    out = []
    for s in scenarios(only_send=False):
        if not sendable(s):
            continue
        sid = s["id"]
        if not s.get("answer"):
            out.append(f"{sid}: no answer spec")
        try:
            system_prompt(sid)
        except KeyError as exc:
            out.append(f"{sid}: {exc}")
        try:
            answer_model(sid)
        except Exception as exc:  # noqa: BLE001
            out.append(f"{sid}: answer spec: {exc}")
    return out


def path() -> Path:
    return REGISTRY_FILE
