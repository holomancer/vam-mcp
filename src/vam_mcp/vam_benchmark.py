# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""VaM's nine built-in benchmarks: the names, and the one result line each writes.

Spec: docs/superpowers/specs/2026-11-20-vam-benchmarks-design.md (request 3 of the performance
session; its review and the builder check folded in).

VaM ships `<Name> Benchmark.bat` files: `VaM.exe -benchmark <Name> -vrmode None`. A run writes ONE
line to the -logFile, about a minute after launch, and VaM keeps running:

    Benchmark complete. Avg. tot time: 2.74 Avg. physics time: 0.98 ... Avg. FPS: 306.40
    TargetFramerate: 300

The time figures are MILLISECONDS PER FRAME (PerfMon's averages, IL: GlobalStopwatch). `fps` is the
mean of per-frame FPS (1000 / frameDeltaMs), NOT 1000 / totTime: totTime is PerfMon's main-thread
preRender + render time (IL: _totalTime = _preRenderTime + _renderTime), not the frame time, so on a
GPU-bound scene fps is far below 1000 / totTime (performance session, HairSim 2026-11-20). The timer
goes through float32, so its resolution decays with VaM's uptime (fine ~1 min after launch, ~0.4
ms after an hour). PerfMon writes the same line in ordinary sessions too, so a
line counts only for a launch the hub started with `-benchmark` and a log no older than that
launch.

ASCII-only.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

#: The nine, exactly as the shipped .bat files name them.
NAMES: tuple[str, ...] = (
    "BenchmarkBaseline",
    "BenchmarkCPU",
    "BenchmarkCPUHighPhysics",
    "BenchmarkClothSim",
    "BenchmarkCrypt",
    "BenchmarkGPU",
    "BenchmarkHair",
    "BenchmarkHairRender",
    "BenchmarkHairSim",
)
#: The line's `Avg. <label>:` labels -> the result's keys (ms per frame, or fps).
FIELD_NAMES: dict[str, str] = {
    "tot time": "totTimeMs",
    "physics time": "physicsTimeMs",
    "physics time (only fixedUpdate frames)": "physicsTimeFixedUpdateMs",
    "internal physics time": "internalPhysicsTimeMs",
    "internal physics time (only fixedUpdate frames)": "internalPhysicsTimeFixedUpdateMs",
    "scripts time": "scriptsTimeMs",
    "render time": "renderTimeMs",
    "wait time": "waitTimeMs",
    "FPS": "fps",
}
PREFIX = "Benchmark complete."
#: `vam_process wait`'s default for a benchmark launch: the slowest of the nine on this PC
#: (BenchmarkClothSim, 146.3 s to its line; docs/evidence/vam-benchmarks-grounding-2026-11-20.jsonl)
#: doubled and rounded up to 30 s. A test pins it to that evidence.
BENCHMARK_WAIT_DEFAULT_S = 300.0
_FIELD = re.compile(r"Avg\. (?P<label>[^:]+?): (?P<value>\S+)")
_TARGET = re.compile(r"TargetFramerate: (?P<value>\S+)")
#: The only values taken as numbers (final review I1): a comma decimal (another locale), an
#: exponent, Infinity/NaN or a fractional target framerate is NAMED with its raw token, never
#: truncated into a wrong figure.
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_INT = re.compile(r"\d+")
#: The units, said plainly wherever a result is returned (spec rulings).
UNITS = (
    "time figures are milliseconds per frame (PerfMon's averages); totTime is PerfMon's "
    "main-thread preRender + render time, not the frame time: on a GPU-bound scene fps is far "
    "below 1000/totTimeMs; fps is the mean of per-frame FPS; the timer's resolution decays "
    'with VaM\'s uptime (uptimeS); the two "(only fixedUpdate frames)" fields and '
    "TargetFramerate come from the CPU Performance Patch's build of Assembly-CSharp and are "
    "absent on stock VaM, so their absence (named in reasons) is expected, not a parse failure"
)


def _key(label: str) -> str:
    """An unknown label -> camelCase, + `Ms` only when it ends in "time" (a time per frame): kept,
    never dropped or guessed (final review M6)."""
    if label in FIELD_NAMES:
        return FIELD_NAMES[label]
    words = re.findall(r"[A-Za-z0-9]+", label)
    key = words[0].lower() + "".join(w[:1].upper() + w[1:] for w in words[1:]) if words else "x"
    return key + "Ms" if words and words[-1].lower() == "time" else key


def parse_result(line: str) -> dict[str, Any]:
    """`{result: {...}, reasons?: {...}}`: every figure the line carries as a plain number; a value
    that is not one, or a known field the line lacks, is named in `reasons`, never filled in."""
    result: dict[str, Any] = {}
    reasons: dict[str, str] = {}
    for m in _FIELD.finditer(line):
        label, raw = m["label"], m["value"]
        key = _key(label)
        if label not in FIELD_NAMES and (key in result or key in FIELD_NAMES.values()):
            key = label  # an unknown label never overwrites a known field: it keeps its own text
        if _NUMBER.fullmatch(raw):
            result[key] = float(raw)
        else:
            reasons[key] = f"unparsed value {raw!r} (not a plain number; not guessed)"
    target = _TARGET.search(line)
    if target and _INT.fullmatch(target["value"]):
        result["targetFramerate"] = int(target["value"])
    elif target:
        reasons["targetFramerate"] = (
            f"unparsed value {target['value']!r} (not a whole number; not guessed)"
        )
    for key in [*FIELD_NAMES.values(), "targetFramerate"]:
        if key not in result and key not in reasons:
            reasons[key] = "the result line did not carry it"
    out: dict[str, Any] = {"result": result}
    if reasons:
        out["reasons"] = reasons
    return out


def find_result(log: Path, since_epoch: float | None) -> str | None:
    """The first `Benchmark complete.` line in `log`, or None: no log, a log older than the launch
    (`since_epoch`, the previous session's), or no line yet."""
    try:
        if since_epoch is not None and log.stat().st_mtime < since_epoch:
            return None
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith(PREFIX):
            return line.strip()
    return None
