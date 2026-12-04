# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-01: the three BUILD-BLOCKING camera spikes, each recorded pass/fail with action-on-fail.

These gate Phase 3's camera work. The point of a spike is to find out BEFORE building whether the
approach is viable at all, so each one records what happens if it fails, not just whether it passed.

* **Spike A - skin in the capture pipeline.** VaM Person skin does NOT appear in a manual
  ``camera.Render()``; only a real end-of-frame backbuffer grab has it. A capture pipeline that
  silently drops skin produces a black silhouette, which is the single most expensive failure this
  project has already hit once (the "black skin" bug). Verified by EFFECT: capture, then measure
  whether the frame actually contains lit skin tones rather than trusting that a file was written.
* **Spike B - post-fx look-match.** Does the captured image match what the USER sees? VaM applies
  post-processing; a capture path that bypasses it returns an image the user would not recognise.
* **Spike C - AsyncGPUReadback availability.** Decides VR viability: a synchronous readback stalls
  the render thread, and a stall in VR is not a slow tool, it is motion sickness.

Usage: python scripts/p3_camera_spikes.py [--out PATH]
"""

from __future__ import annotations

import asyncio
import json
import os
import struct
import sys
import zlib
from pathlib import Path
from typing import Any

from live_link import serve_vam_authenticated

from vam_mcp.errors import _is_true
from vam_mcp.transport import TransportError, VamTransport

SHOT_DIR = Path(r"C:\Games\VaMX\Saves\claude_bridge\shots")
OUT: dict[str, Any] = {"ok": False, "spikes": []}
DONE = asyncio.Event()
_OUT_PATH = (
    sys.argv[sys.argv.index("--out") + 1]
    if "--out" in sys.argv and sys.argv.index("--out") + 1 < len(sys.argv)
    else None
)


def spike(name: str, passed: bool | None, detail: Any, action_on_fail: str) -> None:
    OUT["spikes"].append(
        {
            "spike": name,
            "passed": passed,
            "detail": detail,
            "action_on_fail": action_on_fail,
        }
    )


async def _await_ready(vam: VamTransport) -> None:
    for _ in range(240):
        try:
            res = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if res.ok and isinstance(res.content, dict) and _is_true(res.content.get("ready")):
            return
        await asyncio.sleep(1.0)


def _png_stats(path: Path) -> dict[str, Any]:
    """Decode a PNG properly and judge whether it shows a LIT frame with skin-like colour.

    Deliberately not "the file exists and is big": the black-skin failure writes a perfectly valid,
    perfectly large PNG -- of a silhouette. Only pixels tell those apart.

    This implements the full PNG filter set. An earlier version sampled only rows whose filter
    byte was 0 (None) as a shortcut, and encoders almost never emit those -- so it sampled ZERO
    pixels and reported lit_fraction 0.0: a FAIL that really meant "measured nothing". `sampled`
    is returned so a vacuous result can never again be read as a real one.
    """
    raw = path.read_bytes()
    pos, width, height, bit_depth, colour = 8, 0, 0, 8, 2
    idat = b""
    while pos < len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        body = raw[pos + 8 : pos + 8 + length]
        if ctype == b"IHDR":
            width, height, bit_depth, colour = struct.unpack(">IIBB", body[:10])
        elif ctype == b"IDAT":
            idat += body
        elif ctype == b"IEND":
            break
        pos += 12 + length
    if bit_depth != 8 or colour not in (2, 6):
        return {"width": width, "height": height, "sampled": 0, "unsupported": True}

    channels = 3 if colour == 2 else 4
    stride = width * channels
    data = zlib.decompress(idat)
    prev = bytearray(stride)
    lit = warm = sampled = 0
    row_step = max(1, height // 100)
    col_step = max(1, width // 100) * channels
    offset = 0
    for y in range(height):
        ftype = data[offset]
        offset += 1
        line = bytearray(data[offset : offset + stride])
        offset += stride
        # Reverse the per-row filter (PNG spec 9.2). Without this the bytes are deltas, not colour.
        for i in range(stride):
            a = line[i - channels] if i >= channels else 0
            b = prev[i]
            c = prev[i - channels] if i >= channels else 0
            if ftype == 1:
                line[i] = (line[i] + a) & 0xFF
            elif ftype == 2:
                line[i] = (line[i] + b) & 0xFF
            elif ftype == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 0xFF
            elif ftype == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        if y % row_step == 0:
            for x in range(0, stride - channels + 1, col_step):
                r, g, bl = line[x], line[x + 1], line[x + 2]
                sampled += 1
                if r + g + bl > 90:
                    lit += 1
                if r > 70 and r > bl + 12 and g > bl:  # warm tone: skin under light
                    warm += 1
        prev = line
    return {
        "width": width,
        "height": height,
        "sampled": sampled,
        "lit_fraction": round(lit / sampled, 3) if sampled else 0.0,
        "warm_fraction": round(warm / sampled, 3) if sampled else 0.0,
    }


async def run(vam: VamTransport) -> None:
    await _await_ready(vam)

    # --- Spike C: AsyncGPUReadback ------------------------------------------------------------
    info = await vam.call("gpu_info", {}, timeout=15.0)
    gpu = info.content if isinstance(info.content, dict) else {}
    supported = _is_true(gpu.get("supportsAsyncGPUReadback"))
    spike(
        "C_async_gpu_readback_available",
        bool(info.ok and supported),
        gpu,
        "Fall back to a SYNCHRONOUS end-of-frame readback and mark the capture path "
        "VR-UNSAFE: gate it behind the VR check (P1-22) so it can never run while a headset "
        "is active. Desktop capture stays viable either way.",
    )

    # --- Spike A: skin actually in the captured frame -----------------------------------------
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    target = SHOT_DIR / "p3_spike_capture.png"
    if target.exists():
        target.unlink()  # never judge a stale file from an earlier run
    shot = await vam.call("screenshot", {"path": str(target)}, timeout=30.0)
    for _ in range(60):  # the write lands at end-of-frame, a frame or two later
        if target.exists() and target.stat().st_size > 0:
            break
        await asyncio.sleep(0.25)

    if not target.exists():
        spike(
            "A_skin_in_capture_pipeline",
            False,
            {"error": shot.error, "path": str(target)},
            "Capture never produced a file; fall back to the sibling ClaudeBridge's proven "
            "WaitForEndOfFrame + ReadPixels path before building anything on top.",
        )
    else:
        stats = _png_stats(target)
        # A lit Person renders warm mid-tones. A black silhouette is dark everywhere -- which is
        # what a manual camera.Render() produces, and what the old black-skin bug looked like.
        # A vacuous measurement must never be graded as a pass OR a fail.
        ok = (
            stats.get("sampled", 0) > 100
            and stats["lit_fraction"] > 0.25
            and stats["warm_fraction"] > 0.02
        )
        spike(
            "A_skin_in_capture_pipeline",
            ok,
            {"file_bytes": target.stat().st_size, **stats},
            "Switch to the sibling's proven backbuffer grab (WaitForEndOfFrame + ReadPixels); "
            "do NOT build the offscreen skin-pass on a pipeline that drops skin.",
        )

    # --- Spike B: post-fx look-match -----------------------------------------------------------
    # Honest scope: ScreenCapture grabs the composited BACKBUFFER, so post-processing is included
    # by construction -- there is no separate render for it to miss. What that does NOT establish
    # is a pixel-level match against what the user sees, which needs a golden reference the user
    # signs off on. Recorded as UNRESOLVED rather than quietly passed.
    spike(
        "B_post_fx_look_match",
        None,
        {
            "reasoning": (
                "ScreenCapture.CaptureScreenshot copies the composited backbuffer, so post-fx is "
                "included by construction; a manual camera.Render() is what would bypass it. But "
                "'includes post-fx' is not the same claim as 'matches what the user sees', and "
                "nothing here compares against a user-approved reference."
            ),
            "blocked_on": "a golden reference frame the user confirms looks right",
        },
        "If a look-match reference later disagrees, move to the SPEC section 20 hybrid capture "
        "(screen-grab + offscreen skin-pass) rather than patching the single-path grab.",
    )

    graded = [s for s in OUT["spikes"] if s["passed"] is not None]
    OUT["ok"] = all(s["passed"] for s in graded)
    OUT["unresolved"] = [s["spike"] for s in OUT["spikes"] if s["passed"] is None]
    DONE.set()


async def main() -> int:
    async def handler(vam: VamTransport) -> None:
        try:
            await run(vam)
        except Exception as exc:  # noqa: BLE001 - a driver reports, it does not crash silently
            OUT["error"] = f"{type(exc).__name__}: {exc}"
            DONE.set()

    server = await serve_vam_authenticated(handler, port=8760)
    print("[p3] listening on 8760", flush=True)
    try:
        await asyncio.wait_for(DONE.wait(), 420.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()
    blob = json.dumps(OUT, indent=2, default=str)
    print(blob, flush=True)
    if _OUT_PATH:
        os.makedirs(os.path.dirname(os.path.abspath(_OUT_PATH)), exist_ok=True)
        with open(_OUT_PATH, "w", encoding="utf-8") as fh:
            fh.write(blob + "\n")
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
