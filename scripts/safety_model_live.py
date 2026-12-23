# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Live check of the whole stack: a real MCP client drives a running VaM through the safety gates.

It covers the listed tools, a change confirmed by read-back and by screenshot, the refusals, the
hard stop, the queue, and the preset and install tools. The stack under test:

    MCP client  ->  build_gated_server  ->  HubRouter  ->  CoreDispatcher (audio check ->
    deny-first policy -> serial op-queue)  ->  VamClient  ->  TCP  ->  in-VaM plugin  ->  VaM

Nothing here is a mock: the transport is the real socket the plugin dials, and every assertion is
verify-by-effect (a read-back, a captured PNG's luminance, a refusal that never reached VaM).

Run: start this, then launch VaM; pass `--preset` with a look preset you have (required). Exits 0
only if every criterion passed. Stop the shared hub first (``python -m vam_mcp hub stop``): this
script serves the bridge port itself. The VaM folder is `VAM_MCP_VAM_ROOT`, else detected.

It changes the open scene, so save yours first: the Person keeps the preset's look, and the camera
stays where the check put it. The scene's UI atoms are turned off for the screenshot and back on at
the end; a run that stops on an error leaves them off.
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
from vam_mcp.configure import resolve_vam_root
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
from vam_mcp.tools.schema_parts import DESCRIBE_MAX_PAGE
from vam_mcp.transport import TransportError
from vam_mcp.trust import TrustStore

_FOUND = resolve_vam_root()
VAM_ROOT = str(_FOUND.root or "<no VaM folder>")
SHOT_DIR = os.path.join(VAM_ROOT, "Saves", "screenshots", "vam-mcp")
ATOM, STORABLE, PARAM = "CoreControl", "GlobalLighting", "masterIntensity"
#: The stored golden baseline, with the noise floor measured when it was captured.
GOLDEN_PATH = os.path.join(VAM_ROOT, "Saves", "vammcp_golden", "safety_model_live.json")
#: The composition THIS runner captures. A baseline carrying any other label is not its golden.
GOLDEN_LABEL = "safety-model-baseline"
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


#: Sampling grid, spread across the image whatever its size. A fixed BYTE stride would not do: at
#: some widths it lands on the same one or two columns of every row, and if those are black in the
#: scene, every image difference reads 0.0 however much the frame changed.
SAMPLE_COLUMNS = 64
SAMPLE_ROWS = 48


def _png_grey_samples(path: str, stride: int = 0) -> list[float]:
    """Decode a PNG to sparse greyscale samples (stdlib only: Pillow is not a dependency).

    Samples an evenly-spread ``SAMPLE_COLUMNS`` x ``SAMPLE_ROWS`` grid across the whole image, so
    the sample set covers the frame at any resolution. ``stride``, if given, is a column COUNT that
    can only raise ``SAMPLE_COLUMNS``, never lower it.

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


async def _run_acceptance(vam: object, ready_timeout: float, preset_path: str) -> None:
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
        # Path, NOT str: WriteScope does `vam_root / subdir`, so a str raises TypeError, which is
        # not a PathScopeError and would escape as a tool error.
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
                "vam_core_capture",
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
            # THE ATOM LIST COMES FIRST: the photobomb guard's advice has to be acted on BEFORE the
            # shot. The stock scene's `3PointLightSetup/*` controls and `PlayerNavigationPanel` do
            # draw in a capture, so they are turned off for it.
            atoms: list[dict[str, object]] | None = None
            atom_list = await client.call_tool("vam_core_list_atoms", {})
            if not atom_list.is_error:
                try:
                    atoms = json.loads(_text(atom_list)).get("items")
                except (ValueError, AttributeError):
                    atoms = None  # leave None: fail-closed beats guessing the shape

            # `on:false`, never `hidden` -- hidden is VaM's atom-LIST filter and does not stop an
            # atom drawing. Turned back on at the end. One that is already off stays off.
            suppressed: list[str] = []
            already_off = 0
            for atom in atoms or []:
                if str(atom.get("type")) not in PHOTOBOMB_ATOM_TYPES:
                    continue
                uid = str(atom.get("id") or "")
                if not uid:
                    continue
                if "on" in atom and not _is_true(atom["on"]):
                    already_off += 1
                    continue
                off = await client.call_tool("vam_core_set_atom_state", {"atom": uid, "on": False})
                if off.is_error:
                    _record("photobomber_suppress_failed", False, _text(off)[:200])
                else:
                    suppressed.append(uid)
            _record(
                "photobombers_suppressed",
                bool(suppressed) or already_off > 0,
                {"count": len(suppressed), "alreadyOff": already_off},
            )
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
            shot_call = await client.call_tool("vam_core_capture", {"mode": "view", "path": shot})
            # CHECK the call: a tool that failed must not be taken for "the file isn't there yet".
            if not _record(
                "screenshot_call_accepted", not shot_call.is_error, _text(shot_call)[:200]
            ):
                _result["error"] = "the screenshot tool call itself failed"
            for _ in range(30):  # the capture lands at end-of-frame
                await asyncio.sleep(1.0)
                if os.path.exists(shot) and os.path.getsize(shot) > 0:
                    break
            samples = _png_grey_samples(shot)

            # A capture's pixels mean nothing until its FRAMING is established. Ask the camera to
            # frame the subject (its report says how many key points are in shot) and pass the atom
            # list, so an AnimationPattern panel or a floating UI canvas is not scored as a change
            # in the subject.
            framing: dict[str, object] | None = None
            person = next(
                (a for a in (atoms or []) if str(a.get("type")) == "Person"),
                None,
            )
            if person is not None:
                # `subjects` keeps the Person's own colliders from counting as occluders.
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

            # Compare against a STORED baseline whose tolerance is DERIVED from the noise floor
            # measured when it was taken. A golden is only a golden for its own composition:
            # comparing against another shot's baseline gives false alarms, so a mismatched label is
            # CANNOT-GRADE, never a comparison.
            baseline = load_baseline(GOLDEN_PATH)
            usable = baseline is not None and baseline.matches(label=GOLDEN_LABEL, scene=SCENE_REL)
            tolerance = (
                derive_golden_tolerance(baseline.floor_diffs) if usable and baseline else None
            )
            golden = baseline.samples if (usable and baseline and tolerance is not None) else None
            # CANNOT-GRADE IS NOT FAILED. With no baseline for this composition the golden clause
            # cannot be graded, and nothing is wrong. A baseline of ANOTHER composition is a stale
            # file where this script reads, so it fails and somebody moves it.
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

            # 6. A root-of-trust write is refused through the MCP surface.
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

            # 7. describe_atom with no filter lists the atom's storables by name, never their
            # params: a Person has thousands. The largest page, so that STORABLE is on it.
            unfiltered = await client.call_tool(
                "vam_core_describe_atom", {"atom": ATOM, "limit": DESCRIBE_MAX_PAGE}
            )
            items: list[object] = []
            if not unfiltered.is_error:
                items = json.loads(_text(unfiltered)).get("items") or []
            _record(
                "describe_atom_without_a_filter_lists_the_storables",
                STORABLE in items and all(isinstance(i, str) for i in items),
                {"count": len(items), "error": _text(unfiltered)[:200] if not items else ""},
            )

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

            # 10. `vam_core_apply_preset` through the published hub path: the argument check, the
            # queue and the path rules between a client and the op, which a call straight to the
            # bridge would skip.
            _record("apply_preset_is_published", "vam_core_apply_preset" in names, None)

            # A PERSON, not ATOM. The rest of this runner drives CoreControl, which has no
            # `AppearancePresets` -- preset storables are per-atom, and asserting a Person storable
            # on CoreControl would fail for a reason that has nothing to do with the hub path.
            atoms_body = json.loads(_text(await client.call_tool("vam_core_list_atoms", {})))
            # Not named `person`: that is the camera framing's dict above, and this is an id.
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

            # A path outside VaM's folder must be refused AT THE HUB. The wrapper below COUNTS what
            # reaches VaM, so "refused before the bridge is asked" is observed, not inferred from
            # the wording of an error.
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

            # And a legitimate path still passes, or the check above would show only that the tool
            # refuses everything. A preset sits under Custom/, outside the writable scope, so this
            # also shows that reading from there is allowed.
            good = await client.call_tool(
                "vam_core_apply_preset",
                {"atom": preset_atom, "path": preset_path},
            )
            _record(
                "apply_preset_a_Custom_path_is_ACCEPTED_through_the_hub",
                not good.is_error,
                {"path": preset_path, "error": _text(good)[:200]},
            )

            # 11. The install tool through the published surface: a real MCP client sees it LISTED,
            # and it refuses a file that is no package or archive. A local file needs no network and
            # the refusal comes before anything is written, so this can never download or install.
            install_listed = {t.name for t in (await client.list_tools()).tools}
            _record(
                "install_package_is_PUBLISHED_as_ONE_call",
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
                # This script's own path: a local file that is no package or archive.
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
                and "is not a zip archive" in _text(comm)
                and "refresh_packages" not in inst_reached,
                {
                    "installError": _text(comm)[:200],
                    "reachedVaM": inst_reached,
                    "means": (
                        "a file that is no archive is refused before anything is written; "
                        "refresh_packages "
                        "is the only VaM call a successful install makes, so its absence is the "
                        "observable that nothing was installed"
                    ),
                },
            )

            # 12. Turn the scene's own UI atoms back on: the script turned them off for the
            # photobomb guard, and leaving them off would hand the user a scene missing its
            # controls. Each restore is independent, so one failure cannot strand the rest.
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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8760)
    ap.add_argument("--ready-timeout", type=float, default=240.0)
    ap.add_argument(
        "--preset",
        required=True,
        help="a look preset to apply to the scene's Person, relative to the VaM folder "
        "(Custom/Atom/Person/Appearance/Preset_<name>.vap)",
    )
    args = ap.parse_args(argv)
    if _FOUND.root is None:
        ap.error(f"{_FOUND.reason}. Set VAM_MCP_VAM_ROOT to the VaM folder.")
    # VaM ignores a missing preset without an error, so a wrong name would pass and apply nothing.
    if not (Path(VAM_ROOT) / args.preset).is_file():
        ap.error(f"no such preset under {VAM_ROOT}: {args.preset}")
    return args


async def main() -> int:
    args = parse_args()

    done = asyncio.Event()
    handled = {"v": False}

    async def handler(vam: object) -> None:
        if handled["v"]:
            return
        handled["v"] = True
        print("[safety] VaM connected; running the checks...", flush=True)
        try:
            await _run_acceptance(vam, args.ready_timeout, args.preset)
        except Exception as exc:  # noqa: BLE001 - report, never crash the listener
            _result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            done.set()

    # Imported HERE, not at module scope: `tests/test_png_sampler.py` imports this file as
    # `scripts.safety_model_live` for the PNG sampler, and there a bare `live_link` does not
    # resolve. mypy reaches this file only through that test, hence the ignore.
    from live_link import serve_vam_authenticated  # type: ignore[import-not-found]

    server = await serve_vam_authenticated(handler, port=args.port)
    print(f"[safety] hub listening on 127.0.0.1:{args.port}; launch VaM now.", flush=True)
    try:
        await asyncio.wait_for(done.wait(), args.ready_timeout + 180.0)
    except TimeoutError:
        _result["error"] = "timed out waiting for VaM"
    finally:
        server.close()
        await server.wait_closed()

    print("=== SAFETY MODEL ACCEPTANCE ===", flush=True)
    print(json.dumps(_result, indent=2, default=str), flush=True)
    return 0 if _result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
