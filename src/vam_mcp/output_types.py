# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-1 (c): give the bridge's quoted primitives their real JSON types -- where, and only where, a
tool's outputSchema declares them.

VaM's SimpleJSON serialises every primitive as a QUOTED STRING ("frozen": "true", "min": "0.7";
audit 02 sec 3.8). Guessing types from the strings would be wrong exactly where it matters: a uid or
a string param that reads "10" or "true" would silently change type. The declared schema says which
fields ARE numbers or booleans, so this coerces those and leaves everything else exactly as sent.

A declared field that will not parse ("NaN", "yes", "1.5" for an integer) is LEFT as the string: the
hub's own schema check (server._schema_mismatch) then refuses the result loudly, rather than
inventing a value.
"""

from __future__ import annotations

import math
from typing import Any


def coerce(value: Any, schema: dict[str, Any] | None) -> Any:
    """``value`` with the primitives ``schema`` declares converted; the input is not mutated."""
    if not isinstance(schema, dict):
        return value
    types = schema.get("type")
    kinds = types if isinstance(types, list) else [types]
    if isinstance(value, dict) and "object" in kinds:
        props = schema.get("properties")
        props = props if isinstance(props, dict) else {}
        # A map with caller-chosen keys (counts per category) is typed by additionalProperties.
        extra = schema.get("additionalProperties")
        extra = extra if isinstance(extra, dict) else None
        return {k: coerce(v, props[k] if k in props else extra) for k, v in value.items()}
    if isinstance(value, list) and "array" in kinds:
        items = schema.get("items")
        return [coerce(v, items) for v in value]
    if isinstance(value, str):
        if "string" in kinds:
            return value  # already valid: retyping "10" would change what it means
        for kind in kinds:
            parsed = _parse(value, kind)
            if parsed is not None:
                return parsed
    return value


def _parse(text: str, kind: Any) -> Any:
    if kind == "boolean":
        low = text.strip().lower()
        if low == "true":
            return True
        if low == "false":
            return False
        return None
    if kind in ("number", "integer"):
        number = _number(text)
        if number is None:
            return None
        if kind == "integer":
            return int(number) if number.is_integer() else None
        return number
    return None


def _number(text: str) -> float | None:
    # Some culture tables format negatives with U+2212 MINUS SIGN, which float() rejects (review of
    # P1-1 c).
    s = text.strip().replace("\u2212", "-")
    # VaM formats AsFloat with the CURRENT culture: on a decimal-comma machine "0,85" arrives. A
    # single comma is read as the decimal point; "1,234.5" then fails float() and "1,2,3" is refused
    # here.
    if "," in s:
        if s.count(",") != 1:
            return None
        s = s.replace(",", ".")
    try:
        number = float(s)
    except ValueError:
        return None
    return number if math.isfinite(number) else None
