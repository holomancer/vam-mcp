# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""scripts/smoke_probe.py: what it accepts on the command line, and that it parses replies with
the harness's own function (so what it prints is what a smoke check reads)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("smoke_probe", ROOT / "scripts" / "smoke_probe.py")
assert _spec is not None and _spec.loader is not None
probe = importlib.util.module_from_spec(_spec)
sys.modules["smoke_probe"] = probe
_spec.loader.exec_module(probe)


def test_pairs_of_names_and_json_objects_are_read() -> None:
    assert probe.parse_args(["vam_lease", '{"mode": "status"}', "tools/list", "{}"]) == [
        ("vam_lease", {"mode": "status"}),
        ("tools/list", {}),
    ]


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["vam_lease"],
        ["vam_lease", "{not json"],
        ["vam_lease", "[1, 2]"],
        ["tools/list", '{"names": "vam_core_get_state"}'],
        ["tools/list", '{"names": [1]}'],
    ],
)
def test_a_bad_command_line_is_refused_with_a_reason(argv: list[str]) -> None:
    with pytest.raises(probe.UsageError):
        probe.parse_args(argv)
    assert probe.main(argv) == 2


def test_replies_are_parsed_by_the_harness_function() -> None:
    harness = probe._harness()
    res = SimpleNamespace(content=[SimpleNamespace(text="1.5")], is_error=False)
    assert harness.parse_result(res) == (False, 1.5)
    res = SimpleNamespace(content=[SimpleNamespace(text="no such tool")], is_error=True)
    assert harness.parse_result(res) == (True, "no such tool")
    assert harness.parse_result(SimpleNamespace(content=[], is_error=False)) == (False, "")


def test_the_probe_releases_only_a_lease_its_writes_TOOK() -> None:
    me = "claude:6296"
    free = {"holder": None, "you": me}
    mine = {"holder": {"session": me}, "you": me}
    assert probe.release_at_end(False, free, mine) is True
    assert probe.release_at_end(False, mine, mine) is False  # the session held it already
    assert probe.release_at_end(False, free, free) is False  # nothing was taken


@pytest.mark.parametrize(
    ("err", "before"),
    [
        (False, {"path": "x", "readable": False, "reasons": {"file": "could not be read"}}),
        (True, {"error": "boom"}),
        (False, "not json"),
    ],
    ids=["unreadable", "error", "not-an-object"],
)
def test_an_UNKNOWN_opening_status_never_releases(err: bool, before: object) -> None:
    # Review of G-046 (1): the same hole as live_smoke's. An unknown opening status has no holder,
    # which read as "free, so our writes took it" and dropped a hold the session already had.
    me = "claude:6296"
    assert probe.release_at_end(err, before, {"holder": {"session": me}, "you": me}) is False
