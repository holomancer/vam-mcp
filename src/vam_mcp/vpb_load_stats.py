# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""VPB's own per-load timings, read from its log: `vam_adapter_vpb_load_stats` (an opt-in READ).

Spec: docs/superpowers/specs/2026-11-20-scene-load-progress-design.md (the performance session's
review rulings: which line means what, checked against the real logs and VPB 0.32.688's source).

VPB writes, per scene load, into `BepInEx/VPB/logs/VPB-<UTC>-<guid>.log`:

- `[VPB.Perf] scene load started ... save=<scene>`        -- where a load begins (the grouping key)
- `SCENE_LOAD_INTERNAL LoadInternal | <scene> | <n>ms`    -> `internalMs`
- `SCENE_LOAD_TOTAL <endReason> | <scene> | <n>ms`        -> `total` (VPB's own end point)
- `SCENE_LOAD_LIFECYCLE <endReason> | <scene> | k:v ...`  -> `lifecycle`
- `SCENE_LOAD_PHASES <endReason> | <scene> | k:v ...`     -> `endDetection` (NOT the phase timings)
- `SCENE_LOAD_SETTLE <endReason> | <scene> | k:v ...`     -> `settle`
- `[VB] SCENELOAD STATS <scene> | k:v ... | group k:v`     -> `stats`
- `[VB] PERF interval=scene_end <category> k=v ...`       -> `perf[<category>]`
- `[VPB.Perf] SCENE_LOAD_PROFILE total=.. | phases=..`    -> `phases` (only with ProfileScenePhases)

Lines are recognised by their TAG, never their column (the prefix varies). A value keeps its text,
plus a number and unit where it parses; anything else stays as written, never guessed. Core never
reads this log: this module is the VPB adapter's.

ASCII-only.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

#: The absence reason, naming the setting as the user sees it in VPB.cfg (0.32.688).
PROFILE_REASON = (
    "VPB writes SCENE_LOAD_PROFILE only when [SceneLoad] ProfileScenePhases is on in "
    "BepInEx\\config\\VPB.cfg"
)
#: Raw lines kept per load.
RAW_CAP = 20
LOGS_DIR = ("BepInEx", "VPB", "logs")

_AT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z")
_START = re.compile(r"\[VPB\.Perf\] scene load started\b.*?\bsave=(?P<scene>\S.*?)\s*$")
_TAG = re.compile(
    r"(?P<tag>SCENE_LOAD_TOTAL|SCENE_LOAD_LIFECYCLE|SCENE_LOAD_PHASES|SCENE_LOAD_SETTLE"
    r"|SCENE_LOAD_INTERNAL|\[VB\] SCENELOAD STATS|\[VB\] PERF interval=scene_end"
    r"|\[VPB\.Perf\] SCENE_LOAD_PROFILE)\b"
)
_NUM = re.compile(
    r"^(?P<sign>[+-]{0,2})(?P<n>\d+(?:\.\d+)?)(?P<unit>[A-Za-z%]*)"
    r"(?:\((?P<dsign>[+-]{0,2})(?P<dn>\d+(?:\.\d+)?)(?P<dunit>[A-Za-z%]*)\))?$"
)
#: tag -> (the section it fills, does its line name the scene and end reason before the values)
_KV_SECTIONS = {
    "SCENE_LOAD_LIFECYCLE": "lifecycle",
    "SCENE_LOAD_PHASES": "endDetection",
    "SCENE_LOAD_SETTLE": "settle",
}
_SECTIONS = ("total", "lifecycle", "endDetection", "settle", "stats")
#: tag -> the key its line fills (a load already holding it is a different load).
_SECTION_OF = {
    "SCENE_LOAD_TOTAL": "total",
    "SCENE_LOAD_INTERNAL": "internalMs",
    "SCENE_LOAD_LIFECYCLE": "lifecycle",
    "SCENE_LOAD_PHASES": "endDetection",
    "SCENE_LOAD_SETTLE": "settle",
    "[VB] SCENELOAD STATS": "stats",
}
_SECTION_TAG = {
    "total": "SCENE_LOAD_TOTAL",
    "lifecycle": "SCENE_LOAD_LIFECYCLE",
    "endDetection": "SCENE_LOAD_PHASES",
    "settle": "SCENE_LOAD_SETTLE",
    "stats": "SCENELOAD STATS",
}


def _number(text: str) -> int | float:
    return int(text) if text.isdigit() else float(text)


def _signed(sign: str, text: str) -> int | float:
    value = _number(text)
    return -value if "-" in sign else value


def value_of(text: str) -> Any:
    """`36.88s` -> {text, value, unit}; `2.49GB(+860.01MB)` adds a delta; else the text as is."""
    m = _NUM.match(text)
    if m is None:
        return text
    out: dict[str, Any] = {"text": text, "value": _signed(m["sign"], m["n"])}
    if m["unit"]:
        out["unit"] = m["unit"]
    if m["dn"] is not None:
        delta: dict[str, Any] = {"value": _signed(m["dsign"], m["dn"])}
        if m["dunit"]:
            delta["unit"] = m["dunit"]
        out["delta"] = delta
    return out


#: A field's own keys, which a parenthetical never overwrites (review M7): it becomes a note.
_OWN_KEYS = frozenset({"text", "value", "unit", "delta", "from", "to", "percent", "note"})
_RANGE = re.compile(r"(?P<a>-?\d+)->(?P<b>-?\d+)")
_PERCENT = re.compile(r"(?P<n>-?\d+(?:\.\d+)?)%")


def _field(val: str) -> Any:
    """A field's value: `4->47` -> {text, from, to}; otherwise :func:`value_of`."""
    m = _RANGE.fullmatch(val)
    if m is not None:
        return {"text": val, "from": int(m["a"]), "to": int(m["b"])}
    return value_of(val)


def _annotate(value: Any, inner: str) -> dict[str, Any]:
    """Attach a parenthetical to the field before it: `(23.6%)` -> percent, `(last:47)` -> last,
    anything else -> note (found live 2026-11-20: they were cut off into `unparsed`)."""
    target: dict[str, Any] = value if isinstance(value, dict) else {"text": value}
    pct = _PERCENT.fullmatch(inner)
    key, sep, val = inner.partition(":")
    if pct is not None:
        target["percent"] = _number(pct["n"])
    elif sep and key and val and key not in _OWN_KEYS:
        target[key] = _number(val) if re.fullmatch(r"-?\d+(?:\.\d+)?", val) else val
    else:
        target["note"] = inner
    return target


def _kv(segments: list[str]) -> dict[str, Any]:
    """`k:v` tokens (a segment led by a bare word groups its keys: `framems avg:..`); a
    `(...)` token qualifies the field before it."""
    out: dict[str, Any] = {}
    unparsed: list[str] = []
    for segment in segments:
        tokens = segment.split()
        group = ""
        if tokens and ":" not in tokens[0] and not tokens[0].startswith("("):
            group = tokens.pop(0) + "."
        last_key: str | None = None
        for token in tokens:
            if token.startswith("(") and token.endswith(")") and len(token) > 2:
                if last_key is None:
                    unparsed.append(token)
                else:
                    out[last_key] = _annotate(out[last_key], token[1:-1])
                continue
            key, sep, val = token.partition(":")
            if not sep or not key or token.startswith("("):
                unparsed.append(token)
                last_key = None
                continue
            last_key = group + key
            out[last_key] = _field(val)
    if unparsed:
        out["unparsed"] = unparsed
    return out


def _ms(text: str) -> float | None:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)ms", text.strip())
    return float(m.group(1)) if m else None


def _hooks(text: str) -> dict[str, dict[str, int | float]]:
    out: dict[str, dict[str, int | float]] = {}
    for token in text.split():
        m = re.fullmatch(r"(?P<name>[^=]+)=(?P<ms>\d+(?:\.\d+)?)ms/(?P<calls>\d+)", token)
        if m:
            out[m["name"]] = {"ms": _number(m["ms"]), "calls": int(m["calls"])}
    return out


def _profile(body: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for segment in body.split(" | "):
        name, _, rest = segment.strip().partition("=")
        if name == "total":
            ms = _ms(rest)
            if ms is not None:
                out["totalMs"] = _number(rest[:-2])
        elif name == "phases":
            phases = []
            for item in rest.split(", "):
                label, _, timing = item.rpartition("=")
                m = re.fullmatch(r"(?P<ms>\d+(?:\.\d+)?)ms(?:/x(?P<n>\d+))?", timing)
                if label and m:
                    phases.append(
                        {"name": label, "ms": _number(m["ms"]), "enters": int(m["n"] or 1)}
                    )
            out["phases"] = phases
        elif name in ("vpbHooks", "unity"):
            out[name] = _hooks(rest)
        elif name == "slowFrames":
            frames = []
            for item in rest.split(", "):
                m = re.fullmatch(r"(?P<ms>\d+(?:\.\d+)?)ms@(?P<phase>.+)", item.strip())
                if m:
                    frames.append({"ms": _number(m["ms"]), "phase": m["phase"]})
            out["slowFrames"] = frames
    return out


def _perf(body: str) -> tuple[str, dict[str, Any]] | None:
    tokens = body.split()
    if not tokens:
        return None
    figures: dict[str, Any] = {}
    for token in tokens[1:]:
        key, sep, val = token.partition("=")
        if sep:
            try:
                number = _number(val)
            except ValueError:
                figures[key] = val
                continue
            # Final review M5: NaN/Infinity parse as floats but are not JSON; keep the text.
            figures[key] = number if math.isfinite(number) else val
    return tokens[0], figures


def parse(text: str) -> list[dict[str, Any]]:
    """Every scene load in a VPB log, in log order (see the module docstring)."""
    loads: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def new_load(scene: str, at: str | None) -> dict[str, Any]:
        load: dict[str, Any] = {"at": at, "scene": scene, "raw": []}
        loads.append(load)
        return load

    for line in text.splitlines():
        at_match = _AT.search(line)
        at = at_match.group(0) if at_match else None
        start = _START.search(line)
        if start is not None:
            current = new_load(start["scene"], at)
            current["raw"].append(line)
            continue
        tag = _TAG.search(line)
        if tag is None:
            continue
        name = tag["tag"]
        body = line[tag.end() :]
        segments = [s.strip() for s in body.split(" | ")]
        scene: str | None = None
        if name in ("SCENE_LOAD_TOTAL", "SCENE_LOAD_INTERNAL", *_KV_SECTIONS):
            scene = segments[1] if len(segments) > 1 else None
        elif name == "[VB] SCENELOAD STATS":
            scene = segments[0] or None
        if scene is not None:
            # Final review M6: the newest load of THIS scene still missing this section takes the
            # line (another scene's line in between no longer splits it); none -> a new load
            # (its start line is not in this log, or this is the same scene loaded again).
            section = _SECTION_OF.get(name, name)
            target = next(
                (ld for ld in reversed(loads) if ld["scene"] == scene and section not in ld), None
            )
            current = target if target is not None else new_load(scene, at)
        if current is None:
            continue  # a scene-less line before any load: nothing to attach it to
        if len(current["raw"]) < RAW_CAP:
            current["raw"].append(line)
        if name == "SCENE_LOAD_TOTAL":
            ms = _ms(segments[2]) if len(segments) > 2 else None
            current["total"] = {"endReason": segments[0], "ms": ms}
        elif name == "SCENE_LOAD_INTERNAL":
            current["internalMs"] = _ms(segments[2]) if len(segments) > 2 else None
        elif name in _KV_SECTIONS:
            current[_KV_SECTIONS[name]] = {"endReason": segments[0], **_kv(segments[2:])}
        elif name == "[VB] SCENELOAD STATS":
            current["stats"] = _kv(segments[1:])
        elif name.startswith("[VB] PERF interval="):  # the tag regex admits only scene_end
            perf = _perf(body)
            if perf is not None:
                current.setdefault("perf", {})[perf[0]] = perf[1]
        elif name == "[VPB.Perf] SCENE_LOAD_PROFILE":
            current["phases"] = _profile(body)
    for load in loads:
        _finish(load)
    return loads


def _finish(load: dict[str, Any]) -> None:
    total = load.get("total") or {}
    stats_dur = (load.get("stats") or {}).get("dur")
    if isinstance(total.get("ms"), float):
        load["durS"] = round(total["ms"] / 1000.0, 5)
    elif isinstance(stats_dur, dict):
        load["durS"] = stats_dur["value"]
    reasons: dict[str, str] = {}
    if "phases" not in load:
        reasons["phases"] = PROFILE_REASON
    for section in _SECTIONS:
        if section not in load:
            reasons[section] = f"VPB wrote no {_SECTION_TAG[section]} line for this load here"
    if "perf" not in load:
        reasons["perf"] = "VPB wrote no [VB] PERF interval=scene_end line for this load here"
    if reasons:
        load["reasons"] = reasons


def newest_log(vam_root: Path, since_epoch: float | None) -> Path | None:
    """VPB's newest log, not older than `since_epoch` (this VaM's launch) when that is known."""
    folder = vam_root.joinpath(*LOGS_DIR)
    if not folder.is_dir():
        return None
    best: tuple[float, Path] | None = None
    for path in folder.glob("VPB-*.log"):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if since_epoch is not None and mtime < since_epoch:
            continue
        if best is None or mtime > best[0]:
            best = (mtime, path)
    return best[1] if best else None


def _norm(path: str) -> str:
    return path.replace("\\", "/").lower().lstrip("/")


def load_stats(
    vam_root: Path, since_epoch: float | None, *, last: int, path: str | None
) -> dict[str, Any]:
    """The tool's result: the last `last` loads (optionally only `path`'s) of VPB's newest log."""
    log = newest_log(vam_root, since_epoch)
    if log is None:
        where = "/".join(LOGS_DIR)
        return {
            "loads": [],
            "reasons": {"log": f"no VPB log under {where} for this VaM run (is VPB installed?)"},
        }
    loads = parse(log.read_text(encoding="utf-8", errors="replace"))
    if path:
        want = _norm(path)
        loads = [ld for ld in loads if (s := _norm(ld["scene"])) == want or s.endswith("/" + want)]
    out: dict[str, Any] = {
        "log": log.relative_to(vam_root).as_posix(),
        "loads": loads[-max(1, last) :] if loads else [],
    }
    if not loads:
        out["reasons"] = {"loads": "no scene load in VPB's log matches (yet)"}
    return out
