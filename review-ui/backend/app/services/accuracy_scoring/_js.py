"""JavaScript semantics the TypeScript scorer relies on, so the port gives the same answers.

trim / toLowerCase whitespace, Math.round (half up), Number("...") parsing, String(n) for numbers,
and regexes compiled as JS reads them (ASCII \\d \\w \\b, Unicode \\s, ``$`` only at the very end).
"""
from __future__ import annotations

import math
import re
from typing import Any

# JS String.prototype.trim / \s: WhiteSpace + LineTerminator.
_WS_CHARS = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_WS_CLASS_BODY = r"\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"


def trim(value: Any) -> str:
    """``(value ?? "").trim()``."""
    return "" if value is None else str(value).strip(_WS_CHARS)


def text(value: Any) -> str:
    return trim(value)


def js_round(x: float) -> int:
    """Math.round: halves go up (towards +infinity)."""
    r = math.floor(x)
    return int(r + 1) if x - r >= 0.5 else int(r)


_DEC = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z")


def js_number(value: Any) -> float:
    """Number(value) for a string / number / null (NaN when it is not a number)."""
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    t = trim(value)
    if t == "":
        return 0.0
    if t in ("Infinity", "+Infinity"):
        return math.inf
    if t == "-Infinity":
        return -math.inf
    low = t[:2].lower()
    for prefix, base, digits in (("0x", 16, "0123456789abcdefABCDEF"), ("0o", 8, "01234567"), ("0b", 2, "01")):
        if low == prefix:
            body = t[2:]
            if body and all(c in digits for c in body):
                return float(int(body, base))
            return math.nan
    if _DEC.match(t):
        return float(t)
    return math.nan


def is_finite(x: float) -> bool:
    return not (math.isnan(x) or math.isinf(x))


def num(value: Any) -> float | None:
    """``typeof value === "number" && Number.isFinite(value) ? value : null``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if is_finite(float(value)) else None


def js_string(value: Any) -> str:
    """String(value) for a number / string (null -> "null")."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        if value == int(value) and abs(value) < 1e21:
            return str(int(value))
        return repr(value)
    return str(value)


def rx(pattern: str, flags: int = 0) -> re.Pattern[str]:
    """Compile a JS regex literal's body: \\d / \\w / \\b ASCII, \\s JS whitespace, ``$`` end of input,
    ``.`` no line terminator."""
    out: list[str] = []
    in_class = False
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\" and i + 1 < len(pattern):
            nxt = pattern[i + 1]
            if nxt == "s":
                out.append(_WS_CLASS_BODY if in_class else f"[{_WS_CLASS_BODY}]")
            else:
                out.append(c + nxt)
            i += 2
            continue
        if in_class:
            if c == "]":
                in_class = False
        elif c == "[":
            in_class = True
        elif c == "$":
            out.append(r"\Z")
            i += 1
            continue
        elif c == ".":
            out.append(r"[^\n\r\u2028\u2029]")
            i += 1
            continue
        out.append(c)
        i += 1
    return re.compile("".join(out), flags | re.ASCII)


def lower(value: str) -> str:
    return value.lower()
