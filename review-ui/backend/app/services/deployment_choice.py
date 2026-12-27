"""Which deployment's output a request reads on Cosmos (2026-12-27, user): ``X-Deployment`` (a version, or latest,
the default) and ``X-Deployment-Exclude`` (versions, comma-separated). Set per request by app.main.ExtractedSwitch;
store/cosmos/deployment.py picks each chart's version. Postgres keeps no versions and ignores both."""
from __future__ import annotations

import contextvars
from typing import Optional

from app.store.cosmos.deployment import LATEST, available, choose

HEADER = "x-deployment"
EXCLUDE_HEADER = "x-deployment-exclude"
_CHOICE: contextvars.ContextVar[tuple[str, tuple[str, ...]]] = contextvars.ContextVar(
    "deployment_choice", default=(LATEST, ()))


def use(wanted: Optional[str], exclude: Optional[str]) -> contextvars.Token:
    version = (wanted or "").strip() or LATEST
    skip = tuple(sorted({v.strip() for v in (exclude or "").split(",") if v.strip()}))
    return _CHOICE.set((version, skip))


def reset(token: contextvars.Token) -> None:
    _CHOICE.reset(token)


def choice() -> tuple[str, tuple[str, ...]]:
    return _CHOICE.get()


def key() -> str:
    """The choice as text, for cache keys and summary ids."""
    version, skip = _CHOICE.get()
    return version + ("|-" + ",".join(skip) if skip else "")


def for_chart(chart_doc: Optional[dict]) -> Optional[str]:
    """The version of this chart to show; None when every version it has is excluded."""
    version, skip = _CHOICE.get()
    return choose(available(chart_doc), version, skip)
