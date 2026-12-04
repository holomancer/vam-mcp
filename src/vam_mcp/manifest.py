# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Third-party manifest ABI schema + parser (P2-01, SPEC sec 5). UNTRUSTED input, fails closed.

A plugin declares its tools in a manifest storable (the 4-storable ABI). That manifest is authored
by untrusted plugin code and flows into the agent's privileged tool catalog, so it is a prompt-
injection / tool-poisoning channel. This parser turns a raw manifest into validated decls and:

* **fails closed** - an unknown/absent/``unsafe`` ``permissionClass`` becomes ``destructive``, NEVER
  ``read`` (a plugin can't self-classify down to dodge gating, nor claim the core-only ``unsafe``);
* **forces PLUGIN kind** - a manifest cannot express trust: ``ToolDeclaration`` carries no ``kind``
  and any ``kind`` field is ignored, so the registry always assigns PLUGIN (D-015);
* **defends against injection** - it walks the WHOLE input/output JSON Schema (nested
  ``description`` / ``title`` / ``$comment``), strips control chars, caps every string, and FLAGS
  imperative / meta / cross-tool / safety text into ``quarantined`` (defense-in-depth provenance -
  the real boundary is default-destructive + off-by-default, not this);
* **bounds resources** - whole-manifest size cap, per-provider tool cap, per-string caps, and a
  schema-node cap (anti-DoS on a deeply nested schema).

The exact caps are constants so the CI budget gate (P1-16) can assert them. Pure logic, no VaM.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any

from vam_mcp.models import PermissionClass, ToolDeclaration
from vam_mcp.untrusted_text import CONTROL_RE, INJECTION_TOKENS, neutralize

#: Explicit marker key a manifest MUST carry - a tool set is only enumerated from a real manifest,
#: never inferred from arbitrary plugin config params (SPEC sec 5).
MANIFEST_MARKER = "vam_mcp_manifest"

#: Phase 5 E-3 (audit 06 I5): the manifest ABI versions this hub speaks. The ABI already changed
#: once under authors (callId, pending), so a plugin now says which one it speaks, and a version the
#: hub does not know is skipped WITH A REASON rather than half-understood. Absent = 1: every plugin
#: written before the field existed speaks version 1.
SUPPORTED_ABI_VERSIONS = range(1, 2)

MAX_MANIFEST_BYTES = 64 * 1024  # 64 KiB whole-manifest cap
MAX_TOOLS_PER_PROVIDER = 64
MAX_NAME_LEN = 64  # D-009 tool-name budget
MAX_TEXT_LEN = 1024  # a title / description
MAX_SCHEMA_STR_LEN = 512  # a nested schema string (description/title/$comment/enum member)
MAX_SCHEMA_NODES = 1000  # anti-DoS: reject a schema with more nodes than this
# anti-DoS: reject nesting deeper than this (well under Python's recursion limit).
MAX_SCHEMA_DEPTH = 64

_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")  # local tool name charset (D-009)
_CONTROL_RE = CONTROL_RE  # SHARED -- see untrusted_text (P2-25)

#: Imperative / meta / cross-tool / safety-referencing tokens -> FLAG (quarantine), not reject. The
#: text stays as untrusted DATA with a provenance flag; the boundary is default-destructive.
_INJECTION_TOKENS: tuple[str, ...] = INJECTION_TOKENS  # SHARED -- see untrusted_text


class ManifestError(ValueError):
    """A manifest that is structurally malformed, oversized, or too complex (hard reject)."""


@dataclass(frozen=True)
class ParsedManifest:
    """A validated manifest. ``quarantined`` lists tools whose text tripped an injection flag."""

    provider_id: str
    declarations: tuple[ToolDeclaration, ...]
    quarantined: tuple[str, ...]


def parse_manifest(raw: Any, *, provider_id: str) -> ParsedManifest:
    """Validate + sanitize a raw manifest into declarations; raise ``ManifestError`` on faults."""
    if not isinstance(raw, dict):
        raise ManifestError("manifest must be a JSON object")
    marker = raw.get(MANIFEST_MARKER)
    # `true`, or "true" as VaM's SimpleJSON writes a bool. It used to accept ANY truthy value, so a
    # marker of "false" switched a manifest ON (review of E-3).
    if marker is not True and not (isinstance(marker, str) and marker.strip().lower() == "true"):
        raise ManifestError(f"manifest missing the required {MANIFEST_MARKER!r} marker")
    if _byte_len(raw) > MAX_MANIFEST_BYTES:
        raise ManifestError(f"manifest exceeds the {MAX_MANIFEST_BYTES}-byte cap")
    raw_abi = raw.get("abiVersion", 1)
    abi = _abi_version(raw_abi)
    if abi is None or abi not in SUPPORTED_ABI_VERSIONS:
        supported = ", ".join(str(v) for v in SUPPORTED_ABI_VERSIONS)
        raise ManifestError(
            f"abiVersion must be an integer this hub supports ({supported}); got {raw_abi!r}"
        )

    tools = raw.get("tools")
    if not isinstance(tools, list):
        raise ManifestError("manifest 'tools' must be a list")
    if len(tools) > MAX_TOOLS_PER_PROVIDER:
        raise ManifestError(f"manifest declares more than {MAX_TOOLS_PER_PROVIDER} tools")

    declarations: list[ToolDeclaration] = []
    quarantined: list[str] = []
    seen: set[str] = set()
    for entry in tools:
        decl, flagged = _parse_tool(entry)
        # Case-fold the dedup so near-homograph names (Go/go) can't both register and confuse
        # LLM tool selection (review MINOR-3).
        key = decl.local_name.lower()
        if key in seen:
            raise ManifestError(
                f"duplicate/near-duplicate tool name {decl.local_name!r} in manifest"
            )
        seen.add(key)
        declarations.append(decl)
        if flagged:
            quarantined.append(decl.local_name)
    return ParsedManifest(provider_id, tuple(declarations), tuple(quarantined))


def _abi_version(value: Any) -> int | None:
    """An integer version from what a plugin can actually send, or None.

    VaM's SimpleJSON writes an int as a QUOTED string, so ``"1"`` is what a plugin building its
    manifest with ``jc["abiVersion"].AsInt = 1`` sends (review of E-3, I1). ``1.0`` is an integer in
    JSON. A bool is not a version, although Python treats it as an int.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return None


@cache
def load_manifest_schema() -> dict[str, Any]:
    """The manifest JSON Schema shipped with the hub (Phase 5 E-3), for authors and `plugin check`.

    The PARSER is the authority; tests/test_author_kit.py keeps the two in agreement both ways.
    """
    text = resources.files("vam_mcp").joinpath("manifest.schema.json").read_text(encoding="utf-8")
    schema: dict[str, Any] = json.loads(text)
    return schema


def _parse_tool(entry: Any) -> tuple[ToolDeclaration, bool]:
    if not isinstance(entry, dict):
        raise ManifestError("each tool must be a JSON object")
    name = entry.get("name")
    # fullmatch: `$` also matches before a trailing "\n", which let "abc\n" through (review M5).
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or len(name) > MAX_NAME_LEN:
        raise ManifestError(f"tool name {name!r} is missing or violates the charset/length rule")

    title, t_flag = _sanitize_text(entry.get("title", ""), MAX_TEXT_LEN)
    description, d_flag = _sanitize_text(entry.get("description", ""), MAX_TEXT_LEN)
    input_schema, in_flag = _walk_schema(entry.get("inputSchema"))
    output_schema, out_flag = _walk_schema(entry.get("outputSchema"))
    permission = _parse_permission(entry.get("permissionClass"))
    flagged = t_flag or d_flag or in_flag or out_flag

    decl = ToolDeclaration(
        local_name=name,
        title=title,
        description=description,
        input_schema=input_schema if isinstance(input_schema, dict) else {},
        declared_permission=permission,
        output_schema=output_schema if isinstance(output_schema, dict) else None,
        requires_polling=_as_bool(entry.get("requiresPolling")),
    )
    return decl, flagged


def _parse_permission(raw_value: Any) -> PermissionClass:
    """Fail-closed: unknown/absent/``unsafe`` -> ``destructive`` (a plugin never gets ``read``)."""
    try:
        perm = PermissionClass(str(raw_value).strip().lower())
    except ValueError:
        return PermissionClass.DESTRUCTIVE  # unknown / absent -> destructive (D-005)
    if perm is PermissionClass.UNSAFE:
        return PermissionClass.DESTRUCTIVE  # a plugin may NOT claim the core-only unsafe class
    return perm


def declaration_is_flagged(declaration: ToolDeclaration) -> bool:
    """Does this declaration's TEXT trip the injection heuristic?

    Exposed so the WIRE path can derive the flags itself. `parse_manifest` computes them while
    parsing raw JSON, but a provider that arrives as an already-parsed event never went through
    that -- and the flags must NEVER be read off the wire, because a plugin could then send an
    empty list and clear its own quarantine. Same stance as `kind` (the registry forces PLUGIN)
    and the stall's provider id (hub-derived, never plugin-named).
    """
    _, title_flag = _sanitize_text(declaration.title, MAX_TEXT_LEN)
    _, desc_flag = _sanitize_text(declaration.description, MAX_TEXT_LEN)
    _, in_flag = _walk_schema(declaration.input_schema)
    _, out_flag = _walk_schema(declaration.output_schema)
    return title_flag or desc_flag or in_flag or out_flag


#: At most this many flagged schema strings are shown per tool in the approval listing.
MAX_FLAGGED_SCHEMA_TEXTS = 8


def flagged_schema_texts(schema: Any) -> list[str]:
    """The schema strings (keys and values) that trip the injection heuristic, in walk order.

    Final security review M1: a tool can be flagged by its schema alone, and the approval listing
    showed only its title and description, so the person was asked to acknowledge text they could
    not see. Same test as the flag (`neutralize`), capped at MAX_FLAGGED_SCHEMA_TEXTS.
    """
    found: list[str] = []

    def visit(node: Any) -> None:
        if len(found) >= MAX_FLAGGED_SCHEMA_TEXTS:
            return
        if isinstance(node, dict):
            for key, val in node.items():
                visit(key)
                visit(val)
        elif isinstance(node, list):
            for val in node:
                visit(val)
        elif isinstance(node, str):
            text, flagged = _sanitize_text(node, MAX_SCHEMA_STR_LEN)
            if flagged and text not in found and len(found) < MAX_FLAGGED_SCHEMA_TEXTS:
                found.append(text)

    visit(schema)
    return found


def _sanitize_text(value: Any, max_len: int) -> tuple[str, bool]:
    """Coerce to str, strip control chars, cap length; flag imperative/meta/cross-tool text.

    SHARED with the package-metadata path (P2-25) through `untrusted_text.neutralize` rather than
    duplicated: a plugin manifest and a `.var`'s meta.json are the SAME threat, and two copies of a
    security check is how one of them quietly stops matching the other.
    """
    return neutralize(value, max_len)


def _walk_schema(node: Any, budget: list[int] | None = None, depth: int = 0) -> tuple[Any, bool]:
    """Recursively sanitize every text field in a JSON Schema; cap node count + depth (anti-DoS)."""
    if budget is None:
        budget = [MAX_SCHEMA_NODES]
    if depth > MAX_SCHEMA_DEPTH:
        raise ManifestError("manifest schema is nested too deeply")
    budget[0] -= 1
    if budget[0] < 0:
        raise ManifestError("manifest schema has too many nodes")
    flagged = False
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, val in node.items():
            # KEY names are attacker-controlled and render into the catalog too, so sanitize + flag
            # them, not just values (review MAJOR-1). A well-known key (description/title) survives
            # sanitizing unchanged, so its special-casing below still matches.
            clean_key, key_flag = (
                _sanitize_text(key, MAX_SCHEMA_STR_LEN) if isinstance(key, str) else (key, False)
            )
            flagged = flagged or key_flag
            if clean_key in ("description", "title", "$comment") and isinstance(val, str):
                out[clean_key], f = _sanitize_text(val, MAX_SCHEMA_STR_LEN)
                flagged = flagged or f
            else:
                out[clean_key], f = _walk_schema(val, budget, depth + 1)
                flagged = flagged or f
        return out, flagged
    if isinstance(node, list):
        items: list[Any] = []
        for val in node:
            sanitized, f = _walk_schema(val, budget, depth + 1)
            items.append(sanitized)
            flagged = flagged or f
        return items, flagged
    if isinstance(node, str):
        clean, f = _sanitize_text(node, MAX_SCHEMA_STR_LEN)
        return clean, f
    return node, False


def _as_bool(raw: Any) -> bool:
    # SimpleJSON bools arrive as quoted strings; accept True or "true" only, never Python bool().
    return raw is True or (isinstance(raw, str) and raw.strip().lower() == "true")


def _byte_len(raw: Any) -> int:
    try:
        return len(json.dumps(raw).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        # RecursionError: a pathologically deep manifest can't even be serialized -> reject it.
        raise ManifestError(f"manifest is not serializable ({type(exc).__name__})") from exc
