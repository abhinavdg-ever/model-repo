"""Batched scenario calls (2026-12-19, user; Desktop/f.md "How a prompt and a call are built").

A stage collects the pages its scenarios opened on (``Item``: the page, the scenarios asked, each scenario's
FACTS, the page's layout text or its images) and sends them per call group at the end:

1. ``batches``: items cut by what they send -- text 5, small image 4, full image 2, image pair 2 (the registry's
   ``batch_ceilings``). A ceiling, never a target: three items go as one call of three; charts never mix.
2. Per batch: the group's static system prompt (``scenarios.group_system_prompt``), then one user message: the
   wrapper (ITEMS, one block per item with ASK / FACTS / IMAGE / TEXT, ANSWER) and the images in item order.
3. The answer is checked per item and per scenario (``scenarios.check_item``): a missing or bad entry fails that
   item's scenario only. Every answer carries its scenario's prompt version and the model.
4. An unchanged page, prompt version and FACTS reuse the cached answer (``common/llm_cache.py``): no call.

Never sent: the manifest member, any page text in logs. Usage goes to run_usage / page_usage per scenario.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from modules.llm_assist import scenarios as sc

logger = logging.getLogger(__name__)

# Image order inside an item: the previous page first. 2026-12-19 (duplicates, call group 9): pages A-D and a known
# copy of A (ref); an optional image's number also fills ``{<key>_opt}`` as ", N" (empty when the item has none).
ROLES = ("prev", "this", "next", "other", "first", "a", "b", "c", "d", "ref")
_ROLE_KEY = {"this": "k", "prev": "k_prev", "next": "k_next", "other": "k_other", "first": "k_first",
             "a": "k_a", "b": "k_b", "c": "k_c", "d": "k_d", "ref": "k_ref"}
IMAGE_KINDS = ("small_image", "full_image", "image_pair")


@dataclass
class Item:
    """One page's questions in one call group."""
    page_id: int
    asked: list[str]  # scenario ids, check order
    facts: dict[str, dict[str, Any]] = field(default_factory=dict)  # scenario id -> its template's values
    text: Optional[str] = None  # the page's layout text (text scenarios on a printed page)
    images: dict[str, Path] = field(default_factory=dict)  # role (this / prev / next / other / first) -> image
    as_image: bool = False  # an image page: its image instead of its text, whatever the scenario sends
    page_name: Optional[str] = None

    @property
    def key(self) -> str:
        return str(self.page_id)


def kind_of(item: Item) -> str:
    """What the item sends, for its batch ceiling: the widest of its scenarios' inputs."""
    kinds = {sc.scenario(s).get("input") for s in item.asked}
    if "image_pair" in kinds or len(item.images) > 1:
        return "image_pair"
    if "full_image" in kinds or (item.as_image and "text" in kinds):
        return "full_image"
    if "small_image" in kinds:
        return "small_image"
    return "page_list" if "page_list" in kinds else "text"


def ceiling(kind: str) -> int:
    found = (sc.registry().get("batch_ceilings") or {}).get(kind)
    return max(1, int(found or 1))


def batches(items: list[Item]) -> list[list[Item]]:
    """Items cut into calls by what they send, each at most its ceiling, in the order given."""
    by_kind: dict[str, list[Item]] = {}
    for item in items:
        by_kind.setdefault(kind_of(item), []).append(item)
    out: list[list[Item]] = []
    for kind, group in by_kind.items():
        size = ceiling(kind)
        out += [group[i:i + size] for i in range(0, len(group), size)]
    return out


# --- the user message ---------------------------------------------------------------------------


def _numbers(items: list[Item]) -> tuple[list[tuple[Item, str, Path]], dict[tuple[str, str], int]]:
    """Every image in item order (within an item: previous, this, next, other, first) and its number."""
    order, number = [], {}
    for item in items:
        if not _needs_image(item):
            continue  # a printed page asked only text questions: its text, no image
        for role in ROLES:
            if role in item.images:
                order.append((item, role, item.images[role]))
                number[(item.key, role)] = len(order)
    return order, number


def _needs_image(item: Item) -> bool:
    return item.as_image or any(sc.scenario(s).get("input") in IMAGE_KINDS for s in item.asked)


def _render(template: str, values: dict[str, Any], use_text: bool) -> list[str]:
    """One scenario's user template for one item: ``TEXT ... or IMAGE ...`` takes the branch the item sends; the
    TEXT line itself is written once per item (``item_block``)."""
    from modules.llm_assist.caller import fill

    out = []
    for line in template.splitlines():
        if "   or   " in line:
            text_part, image_part = (p.strip() for p in line.split("   or   ", 1))
            line = text_part if use_text and text_part.startswith("TEXT") else image_part
        if line.strip().startswith("TEXT:"):
            continue
        out.append(fill(line, values))
    return out


def item_block(item: Item, number: dict[tuple[str, str], int]) -> str:
    use_text = item.text is not None and not item.as_image
    images = {_ROLE_KEY[role]: number[(item.key, role)] for role in ROLES if (item.key, role) in number}
    optional = {f"{key}_opt": (f", {images[key]}" if key in images else "") for key in _ROLE_KEY.values()}
    lines = [f"[item {item.key}]", "ASK: " + ", ".join(item.asked)]
    for sid in item.asked:
        values = {**(item.facts.get(sid) or {}), **images}
        lines.append(f"-- {sid}")
        template = sc.user_template(sid)
        for key, value in optional.items():  # filled before ``fill``, which reads an empty value as "none"
            template = template.replace("{" + key + "}", value)
        lines += _render(template, values, use_text)
    if images and not any(ln.strip().startswith("IMAGE") or "IMAGE:" in ln for ln in lines):
        # A text scenario on an image page (2026-12-19: image pages always go as their image).
        lines.append("IMAGE: " + ", ".join(str(images[_ROLE_KEY[r]]) for r in ROLES if _ROLE_KEY[r] in images))
    if use_text and any("TEXT:" in sc.user_template(s) for s in item.asked):
        lines += ["TEXT:", item.text or ""]
    return "\n".join(lines)


def user_message(items: list[Item]) -> tuple[list[dict[str, Any]], list[tuple[Item, str, Path]]]:
    order, number = _numbers(items)
    head = (f"ITEMS: {len(items)}. Judge each item on its own: never use one item's values,\n"
            "words or images for another.")
    blocks = [item_block(item, number) for item in items]
    tail = ('ANSWER: {"items": [{"id": "<item id>", "<scenario id>": {...that scenario\'s fields...}, ...}, ...]} '
            "-- one entry per item; a scenario not asked about an item is null.")
    return [{"type": "text", "text": "\n\n".join([head, *blocks, tail])}], order


def _image_parts(order: list[tuple[Item, str, Path]]) -> list[dict[str, Any]]:
    from modules.llm_assist.caller import image_of

    parts: list[dict[str, Any]] = []
    for k, (item, role, path) in enumerate(order, start=1):
        sids = item.asked
        side = max(int(sc.scenario(s).get("image_px") or 1536) for s in sids)
        crop = next((sc.scenario(s).get("crop") for s in sids if sc.scenario(s).get("crop") and role == "this"), None)
        image = image_of(path, side, crop=crop)
        if image is not None:
            parts += [{"type": "text", "text": f"IMAGE {k}: item {item.key}, {role} page"}, image]
    return parts


# --- the call -----------------------------------------------------------------------------------


def content_hash(item: Item) -> str:
    """The page as sent: its text, or its images' bytes."""
    h = hashlib.sha256()
    if item.text is not None and not item.as_image:
        h.update(item.text.encode("utf-8"))
    for role in ROLES:
        path = item.images.get(role)
        if path is not None and Path(path).is_file():
            h.update(role.encode())
            h.update(Path(path).read_bytes())
    return h.hexdigest()


def facts_hash(item: Item, sid: str) -> str:
    return hashlib.sha256(json.dumps(item.facts.get(sid) or {}, sort_keys=True, default=str).encode()).hexdigest()


def cache_version(group: int, sid: str) -> str:
    """The prompt version plus the reasoning effort sent (2026-12-20): a changed effort asks again, not the cache."""
    from modules.blank_junk.llm_judge import effort_for
    from modules.llm_assist.stage import settings

    s = settings()
    return f"{sc.version(sid)}|{effort_for(s.get('deployment') or '', sc.group_effort(group) or s.get('reasoning_effort') or 'minimal')}"


def ask_items(group: int, items: list[Item], *, chart_id: Optional[int], chart_name: Optional[str] = None,
              leaves: Optional[tuple[str, ...]] = None, use_cache: bool = True) -> dict[int, dict[str, dict[str, Any]]]:
    """Every item's answers: {page_id: {scenario id: {"json", "version", "model", "cached"?} or {"error",
    "failed"?, "version"}}}. Cached answers are reused; the rest go in batches."""
    from common import llm_cache

    out: dict[int, dict[str, dict[str, Any]]] = {}
    todo: list[Item] = []
    cache = llm_cache.load(chart_name) if (use_cache and chart_name) else {}
    for item in items:
        hit, left = {}, []
        for sid in item.asked:
            key = llm_cache.key(cache_version(group, sid), content_hash(item), facts_hash(item, sid))
            if key in cache:
                hit[sid] = {**cache[key], "cached": True}
            else:
                left.append(sid)
        out[item.page_id] = hit
        if left:
            todo.append(Item(**{**item.__dict__, "asked": left}))
    fresh: dict[tuple[int, str], dict[str, Any]] = {}
    for batch in batches(todo):
        for pid, answers in ask_batch(group, batch, chart_id=chart_id, leaves=leaves).items():
            out.setdefault(pid, {}).update(answers)
            for sid, answer in answers.items():
                fresh[(pid, sid)] = answer
    if chart_name and use_cache and fresh:
        by_id = {i.page_id: i for i in todo}
        llm_cache.store(chart_name, {
            llm_cache.key(cache_version(group, sid), content_hash(by_id[pid]), facts_hash(by_id[pid], sid)): a
            for (pid, sid), a in fresh.items() if "json" in a and "error" not in a})
    return out


def ask_batch(group: int, batch: list[Item], *, chart_id: Optional[int],
              leaves: Optional[tuple[str, ...]] = None) -> dict[int, dict[str, dict[str, Any]]]:
    """One call for one batch; each item's scenarios checked on their own."""
    from modules.blank_junk.llm_judge import record_usage
    from modules.llm_assist.stage import call, settings

    asked = sorted({s for item in batch for s in item.asked}, key=lambda s: int(sc.scenario(s).get("order") or 0))
    parts, order = user_message(batch)
    parts += _image_parts(order)
    messages = [{"role": "system", "content": sc.group_system_prompt(group)}, {"role": "user", "content": parts}]
    got = call(messages, chart_id, len(batch), schema=sc.batch_model(asked, leaves), effort=sc.group_effort(group))
    model = str(got.get("model") or settings().get("deployment") or "")
    raw = got.get("raw_json") if isinstance(got.get("raw_json"), dict) else got.get("json")
    entries = {str(e.get("id")): e for e in ((raw or {}).get("items") or []) if isinstance(e, dict)}
    out: dict[int, dict[str, dict[str, Any]]] = {}
    for item in batch:
        entry = entries.get(item.key)
        answers: dict[str, dict[str, Any]] = {}
        for sid in item.asked:
            version = sc.version(sid)
            if got.get("failed"):
                answers[sid] = {"error": str(got.get("error") or "failed"), "failed": True, "version": version,
                                "model": model}
                continue
            found, problem = sc.check_item(sid, (entry or {}).get(sid), leaves)
            answers[sid] = ({"json": found, "version": version, "model": model} if problem is None
                            else {"error": problem, "version": version, "model": model})
        out[item.page_id] = answers
    outcome = "failed" if got.get("failed") else ("rejected" if not entries else "ok")
    metrics = tuple(sorted({sc.scenario(s).get("metric") for s in asked}))
    record_usage(chart_id, model, {}, page_id=batch[0].page_id if len(batch) == 1 else None, modules=metrics,
                 cases=tuple(asked), tokens=got.get("tokens") or {}, outcome=outcome)
    logger.info("LLM group %s chart=%s: %d item(s), %s, %s", group, chart_id, len(batch), ", ".join(asked), outcome)
    return out


def clean_reason(answer: dict[str, Any]) -> Optional[str]:
    found = answer.get("json") if isinstance(answer.get("json"), dict) else {}
    reason = re.sub(r"\s+", " ", str((found or {}).get("reason") or "")).strip()
    return reason[:200] or None
