"""The one LLM caller every stage uses (2026-12-12, user; overhaul doc "Imaging pipeline overhaul:
platform and stage order").

Each stage asks its own questions inside the stage: rotation, readability and blank / junk (stages 1-3),
page type (``llm_page_type``), continuity, the Final checks (``llm_final``) and encounter consistency
(``llm_encounter``). A call is

* system: ``llm_prompts.json`` ``shared`` -- the same text every call, so the provider caches it;
* user: the task block(s) (``tasks.<name>``) with their ``{placeholders}`` filled by the stage, then the
  page text or the page images -- never both for one page.

Every call returns JSON with a confidence and a reason. The answer, its model and the prompt version
(the first 12 hex of the SHA-256 of the shared prompt and the task blocks used) are kept beside the
value it checked. Every call is asked (no answer cache, 2026-12-12), tried once, and
their tokens go to run_usage / page_usage. No page text, names, DOB or member IDs are logged.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import re
from pathlib import Path
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def _canon() -> dict[str, Any]:
    from modules.llm_assist import prompts

    return prompts.canon()


def shared_prompt() -> str:
    return str(_canon().get("shared") or "")


def task_template(name: str) -> str:
    found = (_canon().get("tasks") or {}).get(name)
    if not found:
        raise KeyError(f"no LLM task {name!r} in llm_prompts.json")
    return str(found)


def prompt_version(names: Iterable[str]) -> str:
    text = shared_prompt() + "".join(f"\n### {n}\n{task_template(n)}" for n in names)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def show(value: Any) -> str:
    """A placeholder's value as the prompt shows it."""
    if value is None or value == "":
        return "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, default=str, ensure_ascii=False)
    return str(value)


def fill(template: str, values: dict[str, Any]) -> str:
    """``{name}`` -> its value; a name the stage did not give reads "unknown" (JSON braces untouched)."""
    return _PLACEHOLDER.sub(lambda m: show(values[m.group(1)]) if m.group(1) in values else "unknown", template)


def task_text(names: list[str], values: dict[str, Any]) -> str:
    return "\n\n".join(f"### {n}\n{fill(task_template(n), values)}" for n in names)


# --- the page as it is sent ------------------------------------------------------------------------


CROPS = {"bottom_40": (0.0, 0.60, 1.0, 1.0), "header_band": (0.0, 0.0, 1.0, 0.20), "footer_band": (0.0, 0.85, 1.0, 1.0)}


def image_of(path: Optional[Path], side: Optional[int] = None, crop: Optional[str] = None) -> Optional[dict[str, Any]]:
    """A page image, at most ``image_side`` pixels a side, high detail; None when it cannot be read.
    ``crop`` (2026-12-19, LLM design): a named part of the page (``CROPS``: bottom_40 for signatures)."""
    if path is None or not Path(path).is_file():
        return None
    from common import llm_flags

    side = int(side or llm_flags.canon().get("image_side") or 2048)
    try:
        from PIL import Image, ImageOps

        with Image.open(path) as img:
            # 2026-12-23 (user: "180 upturning lot of cases coming"): the page as OpenCV (the rotation algorithm, the
            # corrected page) and the browser see it -- with its EXIF orientation applied.
            img = (ImageOps.exif_transpose(img) or img).convert("RGB")
            if crop in CROPS:
                x0, y0, x1, y1 = CROPS[crop]
                w, h = img.size
                img = img.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)))
            img.thumbnail((side, side))
            buffer = io.BytesIO()
            img.save(buffer, format="JPEG", quality=80)
    except Exception as exc:  # noqa: BLE001 - a page without an image is not sent as one
        logger.warning("LLM caller: a page image was not read (%s)", type(exc).__name__)
        return None
    data = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}", "detail": "high"}}


def page_image(chart_name: str, page_name: Optional[str]) -> Optional[dict[str, Any]]:
    """The page's working image (upright after the rotation stage)."""
    if not page_name:
        return None
    from common.config import page_image_path

    return image_of(page_image_path(chart_name, page_name))


def messages(names: list[str], values: dict[str, Any], *, text: Optional[str] = None,
             images: Optional[list[tuple[str, Optional[dict[str, Any]]]]] = None) -> list[dict[str, Any]]:
    """System = the shared prompt; user = the task block(s), then the page text or the labelled images
    (("this page", image), ("previous page", image) ...; an image that could not be read is left out)."""
    parts: list[dict[str, Any]] = [{"type": "text", "text": task_text(names, values)}]
    if text is not None:
        parts.append({"type": "text", "text": f"PAGE TEXT (y = position on the page):\n{text}"})
    for label, image in images or []:
        if image is not None:
            parts += [{"type": "text", "text": f"IMAGE: {label}"}, image]
    return [{"role": "system", "content": shared_prompt()}, {"role": "user", "content": parts}]


def ask(names: list[str] | str, values: dict[str, Any], *, module: str, text: Optional[str] = None,
        images: Optional[list[tuple[str, Optional[dict[str, Any]]]]] = None, chart_id: Optional[int] = None,
        page_id: Optional[int] = None, codes: tuple[str, ...] = ()) -> dict[str, Any]:
    """One call: {"json", "tokens", "model", "prompt_version", "cached"?} or {"error", "failed"?, ...}.
    ``module`` names the check in run_usage / page_usage; ``codes`` its case codes."""
    from modules.blank_junk.llm_judge import record_usage
    from modules.llm_assist.stage import call

    names = [names] if isinstance(names, str) else list(names)
    version = prompt_version(names)
    from modules.llm_assist.schemas import model_for

    got = call(messages(names, values, text=text, images=images), chart_id, len(names), schema=model_for(names))
    out = {**got, "prompt_version": version}
    if not isinstance(out.get("json"), dict) and "error" not in out:
        out["error"] = "the answer was not the JSON asked for"
    # 2026-12-15 (user: "Can we maintain how many rejects as well?"): every call is counted with its outcome --
    # ok, rejected (an answer that was not JSON or did not fit the schema) or failed (no answer).
    outcome = "failed" if out.get("failed") else "rejected" if out.get("error") else "ok"
    from modules.llm_assist.stage import settings

    record_usage(chart_id, str(got.get("model") or settings().get("deployment") or ""), {}, page_id=page_id,
                 modules=(module,), cases=codes,
                 tokens=got.get("tokens") or {}, outcome=outcome)
    return out


def part(answer: dict[str, Any], key: str) -> Optional[dict[str, Any]]:
    """One question's part of a multi-question answer (llm_final): the object under ``key`` (any
    case or spacing), else the whole answer when it was asked only that question."""
    whole = answer.get("json") if isinstance(answer.get("json"), dict) else None
    if whole is None:
        return None
    norm = {re.sub(r"[^a-z]", "", str(k).lower()): v for k, v in whole.items()}
    found = norm.get(re.sub(r"[^a-z]", "", key.lower()))
    return found if isinstance(found, dict) else None


def stamp(answer: dict[str, Any], *, method: str, confidence: Optional[float], **extra: Any) -> dict[str, Any]:
    """What is stored beside a checked value: method, model, prompt version, confidence, the reason
    and the answer's own fields (never the page text)."""
    found = answer.get("json") if isinstance(answer.get("json"), dict) else {}
    out = {"method": method, "model": answer.get("model"), "prompt_version": answer.get("prompt_version"),
           "confidence": confidence, "reason": str((found or {}).get("reason") or "")[:200] or None}
    if answer.get("error"):
        out["error"] = str(answer["error"])[:200]
    out.update({k: v for k, v in extra.items() if v is not None})
    return out
