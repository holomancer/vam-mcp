# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""What the hub publishes of a third-party plugin's declared output schema (spec 7, Task 11).

The schema is untrusted text that two parties will EXECUTE: the hub checks every result against it
on its own event loop, and each agent's MCP client checks the same results again. So it is not
published as declared. It is REBUILT from an allow-list of keywords that are cheap, portable and
checked the same way everywhere:

- a regex (`pattern`, `patternProperties`, `propertyNames`) could stall the shared hub (ReDoS) and
  may not even compile in a client's regex dialect;
- `format` is not checked by the hub but may be by a client, so the two would disagree;
- references (`$ref`, `$id`, anchors) could make a validator fetch a document;
- conditionals and `unevaluated*` add cost and dialect differences for no benefit to an agent.

Dropping a keyword LOOSENS the schema, which is safe: the hub and the client check the same
published schema, so they always agree. A schema that is not an object, is too deep or too big,
or still fails the 2020-12 meta-schema is not published at all (the object guarantee stands).

Strings an agent will read (titles, descriptions, enum/const/default values) are cleaned like the
plugin's other prose. The hub may add `untrusted` (and rename a plugin's own `untrusted` to
`untrustedFromSource`) to a flagged result, so a schema with top-level properties is published
with those two keys described, and a closed schema still accepts them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import jsonschema

from vam_mcp.untrusted_text import PROSE_MAX_LEN, clean_prose, hidden

#: Keywords kept. Each is cheap to check and means the same thing in every JSON Schema validator.
_SCHEMA_KEYWORDS = frozenset(
    {
        "type", "properties", "required", "additionalProperties", "items",
        "enum", "const", "default", "title", "description",
        "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
        "minLength", "maxLength", "minItems", "maxItems", "uniqueItems",
        "anyOf", "oneOf", "allOf",
    }
)  # fmt: skip
_PROSE_KEYWORDS = frozenset({"title", "description"})
_SUBSCHEMA_LIST_KEYWORDS = frozenset({"anyOf", "oneOf", "allOf"})
#: A dropped keyword -> the kept keyword whose meaning depends on it (see `_rebuild`).
_DEPENDANTS = {"patternProperties": "additionalProperties", "prefixItems": "items"}
MAX_DEPTH = 16
MAX_NODES = 500
#: What the hub's scan may add to a flagged result (untrusted_text.attach).
HUB_KEYS: dict[str, dict[str, Any]] = {
    "untrusted": {"type": "array"},
    "untrustedFromSource": {},
}


class _Refused(Exception):
    """The schema cannot be published at all (the reason is the message)."""


@dataclass
class Publishable:
    """The outcome for one declared schema: what is published, what was dropped, or why not."""

    schema: dict[str, Any] | None
    dropped: list[str] = field(default_factory=list)
    refused: str = ""


def _clean_value(value: Any) -> Any:
    if isinstance(value, str):
        return clean_prose(value)
    if isinstance(value, list):
        return [_clean_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _clean_value(v) for k, v in value.items()}
    return value


def _rebuild(node: Any, depth: int, budget: list[int], dropped: set[str]) -> dict[str, Any] | bool:
    if depth > MAX_DEPTH:
        raise _Refused(f"nested deeper than {MAX_DEPTH}")
    budget[0] -= 1
    if budget[0] < 0:
        raise _Refused(f"more than {MAX_NODES} schema nodes")
    if isinstance(node, bool):
        return node
    if not isinstance(node, dict):
        raise _Refused("a subschema is not an object")
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key not in _SCHEMA_KEYWORDS:
            dropped.add(str(key))
            continue
        if key == "properties":
            if not isinstance(value, dict):
                raise _Refused("'properties' is not an object")
            props: dict[str, Any] = {}
            for name, sub in value.items():
                if not isinstance(name, str) or hidden(name):
                    raise _Refused("a property name holds hidden characters")
                props[name] = _rebuild(sub, depth + 1, budget, dropped)
            out[key] = props
        elif key in ("items", "additionalProperties"):
            out[key] = _rebuild(value, depth + 1, budget, dropped)
        elif key in _SUBSCHEMA_LIST_KEYWORDS:
            if not isinstance(value, list):
                raise _Refused(f"{key!r} is not a list")
            out[key] = [_rebuild(v, depth + 1, budget, dropped) for v in value]
        elif key in _PROSE_KEYWORDS:
            out[key] = clean_prose(value) if isinstance(value, str) else value
        elif key in ("enum", "const", "default"):
            out[key] = _clean_value(value)
        elif key == "minLength" and isinstance(value, int) and value > PROSE_MAX_LEN:
            # The scan caps prose at PROSE_MAX_LEN: a longer minimum could never be met.
            dropped.add(key)
        else:
            out[key] = value
    # A kept keyword whose meaning depends on a DROPPED sibling would tighten, not loosen:
    # additionalProperties covers what patternProperties did not match, and items covers what
    # follows prefixItems. Drop the dependant with it.
    for sibling, dependant in _DEPENDANTS.items():
        if sibling in node and dependant in out:
            del out[dependant]
            dropped.add(dependant)
    return out


def _admit_hub_keys(schema: dict[str, Any]) -> dict[str, Any]:
    props = schema.get("properties")
    if not isinstance(props, dict):
        return schema
    props = dict(props)
    if "untrusted" in props:
        # The scan renames a plugin's own `untrusted` to `untrustedFromSource`.
        props["untrustedFromSource"] = props.pop("untrusted")
    for key, sub in HUB_KEYS.items():
        props.setdefault(key, sub)
    required = [
        "untrustedFromSource" if r == "untrusted" else r
        for r in schema.get("required", [])
        if isinstance(r, str)
    ]
    out = {**schema, "properties": props}
    if "required" in schema:
        out["required"] = required
    return out


def checkable_input_schema(declared: Any) -> dict[str, Any] | None:
    """What the hub checks a plugin tool's ARGUMENTS against: the declared input schema rebuilt
    from the same allow-list (no regex runs on the hub's event loop), or None when it cannot be
    rebuilt -- then the hub does not check, and the plugin validates its own input as before."""
    if not isinstance(declared, dict):
        return None
    try:
        rebuilt = _rebuild(declared, 0, [MAX_NODES], set())
        assert isinstance(rebuilt, dict)
        jsonschema.Draft202012Validator.check_schema(rebuilt)
    except (_Refused, jsonschema.SchemaError, RecursionError):
        return None
    return rebuilt


def publishable_output_schema(declared: Any) -> Publishable:
    """The output schema the hub publishes for an APPROVED plugin tool (see the module doc)."""
    if not isinstance(declared, dict):
        return Publishable(None, refused="not an object")
    if declared.get("type") != "object":
        return Publishable(None, refused="its top-level type is not 'object'")
    dropped: set[str] = set()
    try:
        rebuilt = _rebuild(declared, 0, [MAX_NODES], dropped)
        assert isinstance(rebuilt, dict)
        schema = _admit_hub_keys(rebuilt)
        jsonschema.Draft202012Validator.check_schema(schema)
    except _Refused as exc:
        return Publishable(None, sorted(dropped), str(exc))
    except (jsonschema.SchemaError, RecursionError) as exc:
        return Publishable(None, sorted(dropped), f"not a valid JSON Schema ({type(exc).__name__})")
    return Publishable(schema, sorted(dropped))
