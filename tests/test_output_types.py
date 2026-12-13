# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-1 (c): the bridge's SimpleJSON sends every primitive as a QUOTED STRING ("true", "0.7"); the
hub turns a value into a real JSON number or boolean ONLY where the tool's outputSchema declares
that type. Anything undeclared is left exactly as sent: a uid or string param that happens to
read "10" or "true" must not change type. A declared field that will not parse is LEFT as the
string, so the hub's own schema check refuses it loudly rather than inventing a value.
"""

from __future__ import annotations

from typing import Any

from vam_mcp.output_types import coerce

NUM: dict[str, Any] = {"type": "number"}
INT: dict[str, Any] = {"type": "integer"}
BOOL: dict[str, Any] = {"type": "boolean"}


def obj(**props: Any) -> dict[str, Any]:
    return {"type": "object", "properties": props}


def test_declared_numbers_and_booleans_become_real_json_types() -> None:
    schema = obj(min=NUM, samples=INT, stable=BOOL, focused=BOOL)
    out = coerce({"min": "0.7", "samples": "40", "stable": "true", "focused": "False"}, schema)
    assert out == {"min": 0.7, "samples": 40, "stable": True, "focused": False}
    assert isinstance(out["samples"], int) and not isinstance(out["samples"], bool)


def test_undeclared_fields_are_left_exactly_as_sent() -> None:
    schema = obj(min=NUM)
    out = coerce({"min": "1", "atom": "10", "label": "true", "extra": {"x": "2"}}, schema)
    assert out == {"min": 1.0, "atom": "10", "label": "true", "extra": {"x": "2"}}


def test_a_map_of_counts_follows_additional_properties() -> None:
    # VPB's per-category counts: keys are the user's category names, values are counts.
    schema = {
        "type": "object",
        "properties": {"total": {"type": "integer"}},
        "additionalProperties": {"type": "integer"},
    }
    out = coerce({"total": "3", "Scenes": "2", "Looks": "1"}, schema)
    assert out == {"total": 3, "Scenes": 2, "Looks": 1}
    # Without a properties block, every key follows additionalProperties.
    only = {"type": "object", "additionalProperties": {"type": "integer"}}
    assert coerce({"Scenes": "2"}, only) == {"Scenes": 2}


def test_a_declared_string_field_is_never_coerced() -> None:
    out = coerce(
        {"uid": "123", "flag": "true"}, obj(uid={"type": "string"}, flag={"type": "string"})
    )
    assert out == {"uid": "123", "flag": "true"}


def test_nested_objects_and_arrays_follow_their_schemas() -> None:
    schema = obj(
        achieved=obj(x=NUM, y=NUM, z=NUM),
        reversals={"type": "array", "items": obj(depth=NUM, kind={"type": "string"})},
    )
    out = coerce(
        {
            "achieved": {"x": "1", "y": "-0.5", "z": "2E-05"},
            "reversals": [
                {"depth": "0.07", "kind": "deepest"},
                {"depth": "0.03", "kind": "shallowest"},
            ],
        },
        schema,
    )
    assert out["achieved"] == {"x": 1.0, "y": -0.5, "z": 2e-05}
    assert out["reversals"] == [
        {"depth": 0.07, "kind": "deepest"},
        {"depth": 0.03, "kind": "shallowest"},
    ]


def test_a_value_that_will_not_parse_is_left_as_sent_never_invented() -> None:
    # "NaN" is what the bridge's FloatNode emits for a non-finite float; JSON cannot carry NaN, and
    # inventing 0 would be the clean-looking-wrong-number failure. Left as the string, the SDK's
    # outputSchema check refuses the result loudly.
    schema = obj(a=NUM, b=NUM, c=BOOL, d=INT)
    out = coerce({"a": "NaN", "b": "Infinity", "c": "yes", "d": "1.5"}, schema)
    assert out == {"a": "NaN", "b": "Infinity", "c": "yes", "d": "1.5"}


def test_a_decimal_comma_number_is_read_as_a_number() -> None:
    # VaM's SimpleJSON formats AsFloat with the CURRENT culture (P0-10 reports it): on a
    # decimal-comma machine "0,85" arrives. One comma and no dot is unambiguous; "1,234.5" is not
    # and stays a string.
    out = coerce({"a": "0,85", "b": "1,234.5", "c": "1,2,3"}, obj(a=NUM, b=NUM, c=NUM))
    assert out == {"a": 0.85, "b": "1,234.5", "c": "1,2,3"}


def test_already_typed_values_pass_through_and_bools_are_not_numbers() -> None:
    out = coerce({"a": 0.5, "b": True, "c": 3, "d": True}, obj(a=NUM, b=BOOL, c=INT, d=NUM))
    assert out == {"a": 0.5, "b": True, "c": 3, "d": True}


def test_a_union_that_allows_a_STRING_leaves_a_quoted_value_alone() -> None:
    # Reversed after review (deferred minor of P1-1 c): "number first" retyped a genuine string
    # "2" in a number|string field. A string is valid there, so retyping it is a guess -- the
    # module's own rule. A union WITHOUT string still types (see test_typed_output).
    out = coerce(
        {"v": "2", "w": "abc"},
        obj(v={"type": ["number", "string"]}, w={"type": ["number", "string"]}),
    )
    assert out == {"v": "2", "w": "abc"}


def test_the_input_is_not_mutated() -> None:
    value = {"a": "1", "n": {"b": "true"}}
    coerce(value, obj(a=NUM, n=obj(b=BOOL)))
    assert value == {"a": "1", "n": {"b": "true"}}


def test_no_schema_means_no_change() -> None:
    value = {"a": "1"}
    assert coerce(value, None) == {"a": "1"}
    assert coerce(value, {"type": "object"}) == {"a": "1"}


def test_a_unicode_minus_sign_is_a_minus() -> None:
    # Review of P1-1 (c): some CLDR-based culture tables format negatives with U+2212, which float()
    # rejects -- every negative coordinate would fail its schema.
    out = coerce({"a": "\u22120.5", "b": "\u22122"}, obj(a=NUM, b=INT))
    assert out == {"a": -0.5, "b": -2}
