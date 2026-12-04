# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Every mutation sweep must still PROBE something: each anchor matches exactly once.

A sweep (sweeps/*.json, run by scripts/mutate.py) replaces a `find` with a `replace` and expects
the tests to fail. When the code under it is refactored, the `find` stops matching and the mutant
silently probes nothing -- the guard it was written for loses its check without a word.
2026-11-15: 28 of 1070 anchors had rotted this way, across 18 sweeps (some on security guards).
This runs offline in milliseconds, so CI catches rot the day it happens.

Matching once is NECESSARY, NOT SUFFICIENT: an anchor can DRIFT onto look-alike code after a
refactor and still match once (found the same day in ui-session-panel, where a refusal's anchor
had landed on an unrelated block). So each mutation also records `within` -- the function,
method or class it was written for (scripts/sweep_context.py) -- and the anchor must still land
under it. A refactor that moves the code fails here; re-run that sweep, then update `within`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import sweep_context

ROOT = Path(__file__).resolve().parents[1]
SWEEPS = sorted((ROOT / "sweeps").glob("*.json"))


def _mutations() -> list[tuple[str, str, str, str]]:
    out = []
    for sweep in SWEEPS:
        spec = json.loads(sweep.read_text(encoding="utf-8"))
        for m in spec.get("mutations", []):
            out.append((sweep.name, m["name"], m["file"], m["find"]))
    return out


def _withins() -> list[tuple[str, str, str, str, str | None]]:
    out = []
    for sweep in SWEEPS:
        spec = json.loads(sweep.read_text(encoding="utf-8"))
        for m in spec.get("mutations", []):
            out.append((sweep.name, m["name"], m["file"], m["find"], m.get("within")))
    return out


def test_there_are_sweeps_to_check() -> None:
    assert len(SWEEPS) > 50 and len(_mutations()) > 500


@pytest.mark.parametrize(("sweep", "name", "file", "find"), _mutations(), ids=lambda v: str(v)[:60])
def test_every_sweep_anchor_matches_exactly_once(
    sweep: str, name: str, file: str, find: str
) -> None:
    target = ROOT / file
    assert target.is_file(), f"{sweep}: '{name}' targets a missing file {file}"
    count = target.read_text(encoding="utf-8").count(find)
    assert count == 1, f"{sweep}: '{name}' anchor matches {count}x in {file} (must be exactly 1)"


@pytest.mark.parametrize(
    ("sweep", "name", "file", "find", "within"), _withins(), ids=lambda v: str(v)[:60]
)
def test_every_sweep_anchor_lands_WITHIN_the_code_it_was_written_for(
    sweep: str, name: str, file: str, find: str, within: str | None
) -> None:
    assert within, (
        f"{sweep}: '{name}' records no `within` (python scripts/sweep_context.py --write)"
    )
    target = ROOT / file
    text = target.read_text(encoding="utf-8")
    if text.count(find) != 1:
        pytest.skip("the exactly-once test reports this anchor")
    landed = sweep_context.enclosing(target, text.index(find))
    assert landed == within, (
        f"{sweep}: '{name}' now lands in {landed!r}, not {within!r} -- the code moved; re-run the "
        "sweep, and update `within` once it still kills"
    )
