# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""PHASE 1 EXIT acceptance: an external MCP client drives real VaM through the armed safety model.

The Phase-1 exit criterion, executed end to end with nothing mocked:

    an external MCP client drives the full generic surface of a running VaM **through the armed
    safety model**; a distinctive change confirmed by **screenshot + read-back**; hard-stop +
    health + queue all live.

The full stack under test:

    MCP client  ->  build_gated_server  ->  HubRouter  ->  CoreDispatcher (audio chokepoint ->
    deny-first policy -> serial op-queue)  ->  VamClient  ->  TCP  ->  in-VaM plugin  ->  VaM

Nothing here is a mock: the transport is the real socket the plugin dials, and every assertion is
verify-by-effect (a read-back, a captured PNG's luminance, a refusal that never reached VaM).

Run: start this, then launch VaM. Exits 0 only if every criterion passed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import struct
import sys
import zlib
from pathlib import Path

from mcp.types import TextContent

from vam_mcp.acceptance import (
    DEFAULT_GOLDEN_TOLERANCE,
    PHOTOBOMB_ATOM_TYPES,
    gate_failed,
    golden_capture_gate,
)
from vam_mcp.commit_token import CommitTokenStore
from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.errors import _is_true
from vam_mcp.golden import derive_golden_tolerance, load_baseline
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter
from vam_mcp.server import CAPABILITIES_URI, build_gated_server
from vam_mcp.stop import StopController
from vam_mcp.testing.mcp_connect import connect
from vam_mcp.transport import TransportError
from vam_mcp.trust import TrustStore

VAM_ROOT = r"C:\Games\VaMX"
SHOT_DIR = os.path.join(VAM_ROOT, "Saves", "claude_mcp_shots")
ATOM, STORABLE, PARAM = "CoreControl", "GlobalLighting", "masterIntensity"
#: P3-38. A real preset on this install, in the STANDARD location -- Custom/, which is outside the
#: writable scope and is exactly why ContentScope exists rather than reusing WriteScope.
PRESET_PATH = "Custom/Atom/Person/Appearance/Preset_Rumi.vap"
#: Stored golden baseline + the noise floor measured when it was captured (P3-33).
GOLDEN_PATH = os.path.join(VAM_ROOT, "Saves", "vammcp_golden", "safety_model_live.json")
#: The composition THIS runner captures. A baseline carrying any other label is not its golden.
GOLDEN_LABEL = "phase1-exit"
SCENE_REL = "Saves/scene/MeshedVR/default.json"

_result: dict[str, object] = {"ok": False, "criteria": []}


def _record(name: str, passed: bool, detail: object = "") -> bool:
    criteria = _result["criteria"]
    assert isinstance(criteria, list)
    criteria.append({"criterion": name, "passed": passed, "detail": detail})
    return passed


def _text(res: object) -> str:
    block = res.content[0]  # type: ignore[attr-defined]
    return block.text if isinstance(block, TextContent) else ""


#: Sampling grid. Resolution-INDEPENDENT on purpose: the previous version stepped by a fixed
#: BYTE stride (997 * 3 channels = 2991B), which on a 1280-wide frame lands on exactly two columns
#: -- pixel 0 and pixel 997 -- and on the SAME two columns of every frame at that width. Measured
#: 2026-07-28: both columns were legitimately black in the default scene, so 1600 samples all read
#: 0.0 and three consecutive image diffs came back as exactly 0.0 across a change that had visibly
#: altered the frame (Pillow, an independent decoder, put the whole-image mean at 2.26 -> 4.32).
#: The decode was never wrong; the SAMPLE SET was degenerate.
SAMPLE_COLUMNS = 64
SAMPLE_ROWS = 48


def _png_grey_samples(path: str, stride: int = 0) -> list[float]:
    """Decode a PNG to sparse greyscale samples (stdlib only -- no Pillow on CI or here).

    Samples an evenly-spread ``SAMPLE_COLUMNS`` x ``SAMPLE_ROWS`` grid across the whole image, so
    the sample set covers the frame at any resolution. ``stride``, if given, overrides the column
    count in PIXELS (not bytes) -- kept only so a caller can ask for a coarser grid.

    Handles the truecolour 8-bit form Unity writes. Returns [] if the file cannot be decoded, which
    the black-frame guard treats as a failure (never as evidence of a good render).
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return []
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return []
    pos, width, height, depth, colour, idat = 8, 0, 0, 0, 0, bytearray()
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        ctype = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        if ctype == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", body[:10])
        elif ctype == b"IDAT":
            idat += body
        elif ctype == b"IEND":
            break
        pos += 12 + length
    if depth != 8 or colour not in (2, 6) or not idat:
        return []
    channels = 3 if colour == 2 else 4
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return []
    stride_bytes = width * channels
    prev = bytearray(stride_bytes)
    out: list[float] = []
    off = 0
    # Column offsets in BYTES, spread evenly across the row; row subsampling is applied while still
    # un-filtering every row, because PNG filters are sequential and skipping a row's un-filter
    # would corrupt every row after it.
    columns = max(1, stride, SAMPLE_COLUMNS) if stride else SAMPLE_COLUMNS
    col_offsets = [((width * i) // columns) * channels for i in range(min(columns, width))]
    row_step = max(1, height // SAMPLE_ROWS)
    for y in range(height):
        if off >= len(raw):
            break
        filt = raw[off]
        line = bytearray(raw[off + 1 : off + 1 + stride_bytes])
        off += 1 + stride_bytes
        for i in range(len(line)):  # un-filter (PNG filter types 0-4)
            a = line[i - channels] if i >= channels else 0
            b = prev[i]
            c = prev[i - channels] if i >= channels else 0
            if filt == 1:
                line[i] = (line[i] + a) & 0xFF
            elif filt == 2:
                line[i] = (line[i] + b) & 0xFF
            elif filt == 3:
                line[i] = (line[i] + (a + b) // 2) & 0xFF
            elif filt == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        prev = line
        if y % row_step:
            continue
        for x in col_offsets:
            if x + 2 >= len(line):
                break
            r, g, b2 = line[x], line[x + 1], line[x + 2]
            out.append(0.299 * r + 0.587 * g + 0.114 * b2)
    return out


async def _wait_ready(client: object, timeout: float) -> str:
    """Poll ping until the plugin reports a COMMITTED scene (a load freeze may time a ping out)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        try:
            resp = await client.call("ping", {}, timeout=15.0)  # type: ignore[attr-defined]
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if resp.ok and isinstance(resp.content, dict) and _is_true(resp.content.get("ready")):
            return str(resp.content.get("scene", ""))
        await asyncio.sleep(1.0)
    return ""


async def _run_acceptance(vam: object, ready_timeout: float) -> None:
    scene = await _wait_ready(vam, ready_timeout)
    if not _record("vam_ready", bool(scene), scene):
        _result["error"] = "VaM never reported a committed scene"
        return
    await asyncio.sleep(3.0)

    os.makedirs(SHOT_DIR, exist_ok=True)
    stop = StopController()
    queue = SerialOpQueue(stop=stop)
    queue.start()
    policy = PolicyEngine()
    registry = ProviderRegistry()

    async def scene_hash() -> str:
        return scene

    dispatcher = CoreDispatcher(
        transport=vam,  # type: ignore[arg-type]
        queue=queue,
        policy=policy,
        now=asyncio.get_running_loop().time,
        registry=registry,
        trust=TrustStore(),
        provider_content_hash=lambda _p: "live",
        commit_tokens=CommitTokenStore(),
        scene_hash=scene_hash,
        # Path, NOT str: WriteScope does `vam_root / subdir`, so a str raises TypeError (which is
        # not a PathScopeError, so it escapes as a tool error). A `# type: ignore` here once masked
        # exactly that bug -- mypy was right.
        write_scope=WriteScope(vam_root=Path(VAM_ROOT)),
    )
    router = HubRouter(dispatcher, registry)
    server = build_gated_server(router)

    try:
        async with connect(server) as client:
            # 1. An external MCP client sees the full generic surface.
            listed = await client.list_tools()
            names = {t.name for t in listed.tools}
            need = {
                "vam_core_get_param",
                "vam_core_set_param",
                "vam_core_describe_atom",
                "vam_core_screenshot",
                "vam_core_load_scene",
                "vam_health",
            }
            _record("mcp_client_lists_surface", need <= names, sorted(names))

            # 2. HEALTH is live and truthful.
            health = json.loads(_text(await client.call_tool("vam_health", {})))
            _record(
                "health_live",
                bool(health.get("vam_connected")) and health.get("capability_level") == "core",
                health,
            )

            # 3. DISCOVERY resource (capability map) reads through the same path.
            cap = await client.read_resource(CAPABILITIES_URI)
            _record("capability_resource", "tools" in cap.contents[0].text, None)  # type: ignore[union-attr]

            # 4. A DISTINCTIVE change, confirmed by READ-BACK through the gated stack.
            before = float(
                _text(
                    await client.call_tool(
                        "vam_core_get_param",
                        {"atom": ATOM, "storable": STORABLE, "param": PARAM},
                    )
                )
            )
            distinctive = 1.85 if abs(before - 1.85) > 0.01 else 0.35
            await client.call_tool(
                "vam_core_set_param",
                {"atom": ATOM, "storable": STORABLE, "param": PARAM, "value": distinctive},
            )
            after = float(
                _text(
                    await client.call_tool(
                        "vam_core_get_param",
                        {"atom": ATOM, "storable": STORABLE, "param": PARAM},
                    )
                )
            )
            _record(
                "distinctive_change_readback",
                abs(after - distinctive) < 0.01,
                {"before": before, "set": distinctive, "read_back": after},
            )

            # 5. SCREENSHOT confirms the change by EFFECT (and must not be a black frame).
            # THE ATOM LIST COMES FIRST, because the photobomb guard's advice has to be acted on
            # BEFORE the shot, not explained after it. The live run named `3PointLightSetup/*` and
            # `PlayerNavigationPanel` -- a TRUE positive, since this runner never hid them.
            atoms: list[dict[str, object]] | None = None
            atom_list = await client.call_tool("vam_core_list_atoms", {})
            if not atom_list.is_error:
                try:
                    atoms = json.loads(_text(atom_list)).get("items")
                except (ValueError, AttributeError):
                    atoms = None  # leave None: fail-closed beats guessing the shape

            # `on:false`, never `hidden` -- hidden is VaM's atom-LIST filter and does not stop an
            # atom drawing. Restored below, so the runner leaves the scene as it found it.
            suppressed: list[str] = []
            for atom in atoms or []:
                if str(atom.get("type")) not in PHOTOBOMB_ATOM_TYPES:
                    continue
                uid = str(atom.get("id") or "")
                if not uid:
                    continue
                off = await client.call_tool("vam_core_set_atom_state", {"atom": uid, "on": False})
                if off.is_error:
                    _record("photobomber_suppress_failed", False, _text(off)[:200])
                else:
                    suppressed.append(uid)
            _record("photobombers_suppressed", bool(suppressed), {"count": len(suppressed)})
            if suppressed:
                # Re-read: the guard scores the list it is GIVEN, so a stale list would let it
                # clear atoms that are still on.
                relisted = await client.call_tool("vam_core_list_atoms", {})
                if not relisted.is_error:
                    try:
                        atoms = json.loads(_text(relisted)).get("items")
                    except (ValueError, AttributeError):
                        pass

            shot = os.path.join(SHOT_DIR, "safety_model_live.png")
            if os.path.exists(shot):
                os.remove(shot)
            shot_call = await client.call_tool("vam_core_screenshot", {"path": shot})
            # CHECK the call: an errored tool must never be mistaken for "the file just isn't there
            # yet" (that silence hid a real bug once).
            if not _record(
                "screenshot_call_accepted", not shot_call.is_error, _text(shot_call)[:200]
            ):
                _result["error"] = "the screenshot tool call itself failed"
            for _ in range(30):  # the capture lands at end-of-frame
                await asyncio.sleep(1.0)
                if os.path.exists(shot) and os.path.getsize(shot) > 0:
                    break
            samples = _png_grey_samples(shot)

            # P1-30: a capture's pixels mean nothing until its FRAMING is established. Ask the
            # camera to frame the subject (its report says how many key points are actually in
            # shot) and list the atoms (so a pink AnimationPattern panel or a floating UI canvas
            # cannot photobomb the frame and be scored as a change in the subject).
            framing: dict[str, object] | None = None
            person = next(
                (a for a in (atoms or []) if str(a.get("type")) == "Person"),
                None,
            )
            if person is not None:
                # THE CAMERA CALL WAS BROKEN HERE TOO, and silently: `atom` is not in
                # `_CAMERA_SCHEMA` and the schema is `additionalProperties: False`, so the HUB
                # REJECTED this call outright -- every run left `framing` None and the framing guard
                # fired on a shot nobody had framed. `lookAt` was also absent (defaulting to the
                # world origin) and `subjects` omitted, which makes the Person its own occluder.
                head = person.get("headPosition") or person.get("position")
                framed = await client.call_tool(
                    "vam_core_camera",
                    {
                        "mode": "frame",
                        "lookAt": head,
                        "subjects": [person.get("id")],
                        "keyPoints": [p for p in (head,) if p],
                        "margin": 2.2,
                        "auto_reset": False,
                    },
                )
                _record(
                    "camera_frame_accepted",
                    not framed.is_error,
                    _text(framed)[:200],
                )
                if not framed.is_error:
                    try:
                        framing = json.loads(_text(framed))
                    except ValueError:
                        framing = None

            # P3-33: compare against a STORED baseline whose tolerance is DERIVED from the noise
            # floor measured when it was taken. Until now `golden_capture_gate` was always called
            # with golden=None, so its golden branch had never executed in any run -- policy with no
            # caller, the defect this repo keeps producing.
            # A GOLDEN IS ONLY A GOLDEN FOR ITS OWN COMPOSITION. Found live: this very path held a
            # baseline labelled `frozen-head-closeup`, written by a different driver's shot, and it
            # was being loaded as this run's golden without anyone checking. The store recorded the
            # label from the start; nothing validated it. Comparing against another shot's baseline
            # is a false-alarm generator, so a mismatch is CANNOT-GRADE, never a comparison.
            baseline = load_baseline(GOLDEN_PATH)
            usable = baseline is not None and baseline.matches(label=GOLDEN_LABEL, scene=SCENE_REL)
            tolerance = (
                derive_golden_tolerance(baseline.floor_diffs) if usable and baseline else None
            )
            golden = baseline.samples if (usable and baseline and tolerance is not None) else None
            # CANNOT-GRADE IS NOT FAILED. No baseline for this composition means the golden clause
            # cannot be graded -- nothing is wrong, and the Phase-1 exit criterion does not include
            # a golden diff (that is P3-02's, closed separately). A baseline that EXISTS but is of
            # another composition is different: that is a stale artifact sitting where this runner
            # reads, and it SHOULD fail so somebody moves it.
            _record(
                "golden_baseline_matches_this_composition",
                baseline is None or usable,
                {
                    "path": GOLDEN_PATH,
                    "band": tolerance,
                    "floorMax": baseline.floor_max if baseline else None,
                    "storedLabel": baseline.label if baseline else None,
                    "expectedLabel": GOLDEN_LABEL,
                    "note": (
                        (
                            "the stored baseline is of a DIFFERENT composition "
                            f"({baseline.label!r} != {GOLDEN_LABEL!r}) -- CANNOT-GRADE, and "
                            "comparing anyway would be a false alarm"
                        )
                        if (baseline is not None and not usable)
                        else (
                            "no usable baseline for this composition -- CANNOT-GRADE for the "
                            "golden clause, not a failure of the capture"
                        )
                    )
                    if golden is None
                    else "band derived from the floor stored with the baseline",
                },
            )
            guards = golden_capture_gate(
                samples,
                framing=framing,
                atoms=atoms,
                golden=golden,
                tolerance=tolerance if tolerance is not None else DEFAULT_GOLDEN_TOLERANCE,
            )
            for guard in guards:
                _record(
                    "capture_" + guard.reason.split()[0].lower().strip(",:"),
                    guard.passed,
                    {"file": shot, "samples": len(samples), "reason": guard.reason},
                )
            _record(
                "acceptance_gate",
                not gate_failed(guards),
                "; ".join(g.reason for g in guards if not g.passed) or "all capture guards passed",
            )

            # 6. THE ARMED SAFETY MODEL: a root-of-trust write is refused through the MCP surface.
            denied = await client.call_tool(
                "vam_core_set_param",
                {
                    "atom": ATOM,
                    "storable": "AtomControl",
                    "param": "enablePlugins",
                    "value": True,
                },
            )
            _record("root_of_trust_refused", bool(denied.is_error), None)

            # 7. Un-narrowed introspection is refused (bounded discovery, not a 10k dump).
            unbounded = await client.call_tool("vam_core_describe_atom", {"atom": ATOM})
            _record("unnarrowed_describe_refused", bool(unbounded.is_error), None)

            # 8. HARD-STOP is live: a human stop refuses further ops through the whole stack.
            stop.human_stop()
            stopped = await client.call_tool(
                "vam_core_get_param", {"atom": ATOM, "storable": STORABLE, "param": PARAM}
            )
            _record("hard_stop_live", bool(stopped.is_error), None)
            stop.human_clear()

            # 9. The QUEUE still serves after the stop clears, and we RESTORE the scene value.
            restored = await client.call_tool(
                "vam_core_set_param",
                {"atom": ATOM, "storable": STORABLE, "param": PARAM, "value": before},
            )
            _record("queue_recovers_after_stop", not restored.is_error, None)

            # 9b. P3-38: `vam_core_apply_preset` THROUGH THE PUBLISHED HUB PATH.
            #
            # P3-05 proved the mechanism against the BRIDGE. Everything between an agent and that
            # op -- validate_args, the SLOW-class queue submit, ContentScope, and the P3-19 package
            # deny reading package_arg -- was unit-proven only, and the last time part of this task
            # shipped without a live pass through the exact path it claimed, it was wrong.
            _record("apply_preset_is_published", "vam_core_apply_preset" in names, None)

            # A PERSON, not ATOM. The rest of this runner drives CoreControl, which has no
            # `AppearancePresets` -- preset storables are per-atom, and asserting a Person storable
            # on CoreControl would fail for a reason that has nothing to do with the hub path.
            atoms_body = json.loads(_text(await client.call_tool("vam_core_list_atoms", {})))
            # A DISTINCT NAME:  is already bound above (a dict, for the camera framing),
            # and reusing it here would silently change its type mid-function.
            preset_atom = next(
                (
                    str(a.get("id"))
                    for a in (atoms_body.get("items") or [])
                    if str(a.get("type")) == "Person"
                ),
                "",
            )
            if not preset_atom:
                _record("CANNOT_GRADE_no_Person_for_the_apply_preset_checks", False, None)
                preset_atom = ATOM  # keep going; the checks below will report honestly

            # DISCOVERY: no `path` at all. This also proves the tool is callable with only `atom`,
            # which is the shape validate_args has to allow.
            disc = await client.call_tool("vam_core_apply_preset", {"atom": preset_atom})
            storables: list[str] = []
            if not disc.is_error:
                body = json.loads(_text(disc))
                storables = [str(s) for s in (body.get("presetStorables") or [])]
            _record(
                "apply_preset_discovery_through_the_hub",
                not disc.is_error and "AppearancePresets" in storables,
                {"presetStorables": storables[:8]},
            )

            # THE ESCAPE, AND THE OBSERVABLE THAT MATTERS. A driver could never stage this: it talks
            # to the bridge directly and so never passes through ContentScope. The wrapper below
            # COUNTS what actually reaches VaM, so "denied at the hub BEFORE the bridge is asked" is
            # observed rather than inferred from an error message that merely looks hub-shaped.
            reached: list[str] = []
            original_call = vam.call  # type: ignore[attr-defined]

            async def _counting(tool: str, args: object, timeout: float | None = None) -> object:
                reached.append(tool)
                return await original_call(tool, args, timeout=timeout)

            vam.call = _counting  # type: ignore[attr-defined]
            try:
                escape = await client.call_tool(
                    "vam_core_apply_preset",
                    {"atom": preset_atom, "path": "C:/Users/someone/.ssh/id_rsa"},
                )
            finally:
                vam.call = original_call  # type: ignore[attr-defined]
            _record(
                "apply_preset_escape_denied_BEFORE_the_bridge_is_asked",
                bool(escape.is_error) and "apply_preset" not in reached,
                {"reachedVaM": reached, "error": _text(escape)[:200]},
            )

            # AND THE LEGITIMATE PATH STILL PASSES, or the check above would prove only that the
            # tool refuses everything.
            good = await client.call_tool(
                "vam_core_apply_preset",
                {"atom": preset_atom, "path": PRESET_PATH},
            )
            _record(
                "apply_preset_a_Custom_path_is_ACCEPTED_through_the_hub",
                not good.is_error,
                {"path": PRESET_PATH, "error": _text(good)[:200]},
            )

            # 9b. P2-21 THE INSTALL TOOL, THROUGH THE PUBLISHED SURFACE. Two things a headless test
            # cannot show: that the tool is really LISTED to a real MCP client, and that it refuses
            # through the whole live stack. The refusal here is the SCENE SCOPE one (D-048 removed
            # the operator switch): the package named is one the scene does NOT reference, so the
            # tool refuses before any network access. That is why this check can never download
            # anything, and why it is safe to run here.
            install_listed = {t.name for t in (await client.list_tools()).tools}
            _record(
                "install_package_is_PUBLISHED_as_ONE_call",  # D-045
                "vam_core_install_package" in install_listed
                and "vam_core_install_package_commit" not in install_listed,
                {"present": sorted(n for n in install_listed if "install" in n)},
            )
            inst_reached: list[str] = []
            original_call2 = vam.call  # type: ignore[attr-defined]

            async def _counting_install(
                tool: str, args: object, timeout: float | None = None
            ) -> object:
                inst_reached.append(tool)
                return await original_call2(tool, args, timeout=timeout)

            vam.call = _counting_install  # type: ignore[attr-defined]
            try:
                # ONE call (D-045). A local file that is not a .var package is refused before
                # anything is written or fetched, leaving VaM untouched. (The scene-reference rule
                # this used to probe was removed by pre-launch spec section 4.)
                comm = await client.call_tool(
                    "vam_core_install_package",
                    {"file": str(Path(__file__).resolve())},
                )
            finally:
                vam.call = original_call2  # type: ignore[attr-defined]
            _record(
                "install_package_is_refused_and_NOTHING_reached_VaM",
                # Refused by the local-file checks (no network, no write), not by anything.
                bool(comm.is_error)
                and ".var" in _text(comm)
                and "refresh_packages" not in inst_reached,
                {
                    "installError": _text(comm)[:200],
                    "reachedVaM": inst_reached,
                    "means": (
                        "a file that is not a .var is refused before anything is written; "
                        "refresh_packages "
                        "is the only VaM call a successful install makes, so its absence is the "
                        "observable that nothing was installed"
                    ),
                },
            )

            # 10. LEAVE THE SCENE AS WE FOUND IT. The runner turned the scene's own UI atoms off to
            # satisfy the photobomb guard; leaving them off would hand the user a scene missing its
            # controls. Each restore is independent so one failure cannot strand the rest.
            back = 0
            for uid in suppressed:
                if not (
                    await client.call_tool("vam_core_set_atom_state", {"atom": uid, "on": True})
                ).is_error:
                    back += 1
            _record(
                "photobombers_restored",
                back == len(suppressed),
                {"restored": back, "suppressed": len(suppressed)},
            )
    finally:
        await queue.aclose()

    criteria = _result["criteria"]
    assert isinstance(criteria, list)
    _result["ok"] = all(c["passed"] for c in criteria)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8760)
    ap.add_argument("--ready-timeout", type=float, default=240.0)
    args = ap.parse_args()

    done = asyncio.Event()
    handled = {"v": False}

    async def handler(vam: object) -> None:
        if handled["v"]:
            return
        handled["v"] = True
        print("[phase1] VaM connected; running the exit acceptance...", flush=True)
        try:
            await _run_acceptance(vam, args.ready_timeout)
        except Exception as exc:  # noqa: BLE001 - report, never crash the listener
            _result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            done.set()

    # Imported HERE, not at module scope: `tests/test_png_sampler.py` imports this file as
    # `scripts.safety_model_live` (the project's own convention, not a sys.path hack) purely for the
    # PNG sampler, and in that context a bare `live_link` does not resolve. A lazy import keeps the
    # test able to reach the sampler without dragging in the live transport.
    # The ignore is narrow and deliberate: mypy only reaches this file THROUGH that test (its
    # `files` are src+tests), and in that namespace a sibling-script import is unresolvable to it
    # while being correct at runtime, which pytest exercises.
    from live_link import serve_vam_authenticated  # type: ignore[import-not-found]

    server = await serve_vam_authenticated(handler, port=args.port)
    print(f"[phase1] hub listening on 127.0.0.1:{args.port}; launch VaM now.", flush=True)
    try:
        await asyncio.wait_for(done.wait(), args.ready_timeout + 180.0)
    except TimeoutError:
        _result["error"] = "timed out waiting for VaM"
    finally:
        server.close()
        await server.wait_closed()

    print("=== PHASE 1 EXIT ACCEPTANCE ===", flush=True)
    print(json.dumps(_result, indent=2, default=str), flush=True)
    return 0 if _result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
