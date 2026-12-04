# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-33 live: does VaM actually DROP a hub that fails to prove itself?

WHAT THE UNIT TESTS DO NOT COVER. `HubTrust.Judge` is tested eight ways headlessly, but it is a pure
decision function -- it returns an enum. Nothing headless proves the connection LOOP acts on that
enum: that a `DropLink` verdict really closes the socket, and that a request arriving before the ack
is never enqueued. That wiring is the half an impostor would actually meet, so it is tested here
against the real plugin over a real socket.

THE SETUP: this script IS the impostor. It binds 127.0.0.1:8760 -- the port the plugin dials -- and
answers each dial-in differently. The plugin reconnects every 2s (`Thread.Sleep(2000)`), so ONE VaM
launch serves every variant in sequence.

THE IMPOSTOR KNOWS THE TOKEN, deliberately. `bridge_info.json` is readable by this script exactly as
it is by the plugin, so the CONTROL can send a genuinely valid ack. That is a strictly HARDER test
than a blind attacker: the failures below are the plugin refusing acks it could have been fooled by,
not an attacker failing to guess a secret.

PREDICTIONS, fixed before the run:
  1. A peer that SKIPS the ack and sends a REQUEST is dropped, and never answers that request. This
     is the attack the gate exists for -- an impostor does not need to forge an ack if ignoring the
     handshake still gets its commands run.
  2. A MALFORMED ack and a WRONG-PROOF ack are each dropped.
  3. CONTROL -- a VALID ack keeps the link up. Without this, "the plugin drops everything" would
     pass all of 1-2 while being completely broken, and the p1_07 run is a separate process from
     this one, so it cannot stand in.
  REFUTING (any of 1-2): the link stays open, or worse a response frame comes back for the request
  we sent before proving ourselves -- the gate is decorative and P1-33 is not done.
  REFUTING (3): the link drops on a valid ack -- the gate rejects the real hub, which would brick
  every install, and the p1_07 pass would have to be re-read as luck.

RUNS NOTHING DESTRUCTIVE: no scene is loaded or saved, no atom touched. It launches VaM, listens,
and closes VaM in a `finally`.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from vam_mcp.auth import (  # noqa: E402
    AuthError,
    build_hub_ack,
    hub_store_dir,
    prove_token,
    read_bridge_info,
)
from vam_mcp.wire import Frame, FrameReader, FrameType, encode_frame  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
VAM_EXE = VAM_ROOT / "VaM.exe"
SCENE_ARG = "--vpb.vds.scene=Saves/scene/MeshedVR/default.json"
LOG = r"C:\Games\VaMX\logs\vammcp_live.log"
PROTOCOL = "1"
PORT = 8760
#: How long to wait for the plugin to close the socket after a bad ack. Its next action after a
#: DropLink verdict is `break` out of the read loop, so this is generous.
DROP_TIMEOUT_SEC = 8.0
#: How long the CONTROL link must SURVIVE to count as "still up". Longer than DROP_TIMEOUT_SEC, so
#: "did not drop" cannot merely mean "was not given time to".
SURVIVE_SEC = 12.0
#: The whole run, including VaM's ~60s cold start.
OVERALL_TIMEOUT_SEC = 420.0

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p1-33] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def invalid(reason: str, detail: Any = "") -> None:
    OUT["invalid"] = {"reason": reason, "detail": detail}
    say("INVALID: " + reason)


async def read_handshake(reader: asyncio.StreamReader) -> Frame | None:
    """The plugin's own handshake frame, which carries the nonce we must prove over."""
    fr = FrameReader()
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        try:
            data = await asyncio.wait_for(reader.read(65536), 5.0)
        except TimeoutError:
            continue
        if not data:
            return None
        for frame in fr.feed(data):
            if frame.type is FrameType.HANDSHAKE:
                return frame
    return None


async def closed_within(reader: asyncio.StreamReader, seconds: float) -> tuple[bool, list[str]]:
    """(did the peer close, what frame types did it send meanwhile).

    The frame list is what catches the WORST outcome: not merely "stayed open" but actually
    ANSWERING the request we sent without proving ourselves.
    """
    fr = FrameReader()
    seen: list[str] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        remaining = max(0.1, deadline - time.monotonic())
        try:
            data = await asyncio.wait_for(reader.read(65536), remaining)
        except TimeoutError:
            break
        if not data:
            return True, seen
        try:
            for frame in fr.feed(data):
                seen.append(frame.type.value)
        except Exception as exc:  # noqa: BLE001 - a malformed frame is an observation, not a crash
            seen.append(f"<unparseable: {type(exc).__name__}>")
    return False, seen


class Impostor:
    """Answers each dial-in with the next variant in the script."""

    def __init__(self, token: str) -> None:
        self.token = token
        self.variants = [
            "skips_the_ack_and_sends_a_REQUEST",
            "sends_a_MALFORMED_ack",
            "sends_a_WRONG_proof",
            "CONTROL_sends_a_VALID_ack",
        ]
        self.index = 0
        self.results: dict[str, Any] = {}

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.index >= len(self.variants):
            writer.close()
            return
        variant = self.variants[self.index]
        self.index += 1
        say(f"dial-in {self.index}/{len(self.variants)}: {variant}")
        try:
            hello = await read_handshake(reader)
            if hello is None:
                self.results[variant] = {"error": "no handshake from the plugin"}
                return
            nonce = hello.payload.get("nonce")
            if not isinstance(nonce, str) or not nonce:
                self.results[variant] = {"error": "plugin sent no nonce", "payload": hello.payload}
                return

            if variant == "skips_the_ack_and_sends_a_REQUEST":
                # No ack at all -- straight to giving VaM an order.
                payload = {"op": "ping", "args": {}}
                order = Frame(type=FrameType.REQUEST, id="imp-1", payload=payload)
                writer.write(encode_frame(order))
            elif variant == "sends_a_MALFORMED_ack":
                ack = {"protocol": PROTOCOL, "role": "hub", "nonce": "x", "proof": "garbage"}
                writer.write(encode_frame(Frame(type=FrameType.HANDSHAKE, payload=ack)))
            elif variant == "sends_a_WRONG_proof":
                # Well-formed and the right length -- only the SECRET is wrong.
                ack = {
                    "protocol": PROTOCOL,
                    "role": "hub",
                    "nonce": "x",
                    "proof": prove_token("not-the-real-token", nonce),
                }
                writer.write(encode_frame(Frame(type=FrameType.HANDSHAKE, payload=ack)))
            else:
                ack = build_hub_ack(self.token, nonce, protocol=PROTOCOL)
                writer.write(encode_frame(Frame(type=FrameType.HANDSHAKE, payload=ack)))
            await writer.drain()

            window = SURVIVE_SEC if variant.startswith("CONTROL") else DROP_TIMEOUT_SEC
            dropped, seen = await closed_within(reader, window)
            self.results[variant] = {"dropped": dropped, "framesSeen": seen, "windowSec": window}
            say(f"  -> dropped={dropped} frames={seen}")
        finally:
            try:
                writer.close()
            except OSError:
                pass
            if self.index >= len(self.variants):
                DONE.set()


async def run() -> None:
    try:
        token = read_bridge_info(hub_store_dir(VAM_ROOT)).token
    except AuthError as exc:
        invalid(
            "no provisioned token to build a VALID control ack from -- run the hub once first",
            {"error": str(exc)[:200]},
        )
        return
    OUT["data"]["tokenChars"] = len(token)

    impostor = Impostor(token)
    server = await asyncio.start_server(impostor.handle, "127.0.0.1", PORT)
    say(f"impostor listening on 127.0.0.1:{PORT}")

    vam: subprocess.Popen[bytes] | None = None
    try:
        say("launching VaM -- it will dial this impostor, not a real hub")
        vam = subprocess.Popen([str(VAM_EXE), "-vrmode", "None", "-logFile", LOG, SCENE_ARG])
        try:
            await asyncio.wait_for(DONE.wait(), OVERALL_TIMEOUT_SEC)
        except TimeoutError:
            OUT["data"]["timedOut"] = True
            say("timed out waiting for all variants")
    finally:
        server.close()
        await server.wait_closed()
        if vam is not None and vam.poll() is None:
            vam.terminate()
            try:
                vam.wait(30)
            except subprocess.TimeoutExpired:
                vam.kill()
        OUT["data"]["vamClosed"] = True

    OUT["data"]["variants"] = impostor.results

    def dropped(name: str) -> Any:
        return (impostor.results.get(name) or {}).get("dropped")

    def frames(name: str) -> list[str]:
        return (impostor.results.get(name) or {}).get("framesSeen") or []

    skip = "skips_the_ack_and_sends_a_REQUEST"
    chk(
        "a_peer_that_SKIPS_the_ack_and_sends_a_REQUEST_is_DROPPED",
        dropped(skip) is True,
        {"framesSeen": frames(skip)},
    )
    chk(
        "and_that_request_is_NEVER_ANSWERED",
        "response" not in frames(skip),
        {
            "framesSeen": frames(skip),
            "meaning": "a response here would mean VaM executed an unproven peer's order",
        },
    )
    chk(
        "a_MALFORMED_ack_is_DROPPED",
        dropped("sends_a_MALFORMED_ack") is True,
        {"framesSeen": frames("sends_a_MALFORMED_ack")},
    )
    chk(
        "a_WRONG_proof_is_DROPPED",
        dropped("sends_a_WRONG_proof") is True,
        {"framesSeen": frames("sends_a_WRONG_proof")},
    )
    # THE CONTROL. Without it, a plugin that drops EVERY connection scores 4/4 above.
    chk(
        "CONTROL_a_VALID_ack_keeps_the_link_UP",
        dropped("CONTROL_sends_a_VALID_ack") is False,
        {
            "framesSeen": frames("CONTROL_sends_a_VALID_ack"),
            "survivedSec": SURVIVE_SEC,
            "meaning": "without this, a plugin that dropped EVERY peer would pass every check",
        },
    )

    OUT["ok"] = bool(OUT["checks"]) and all(c["passed"] for c in OUT["checks"])


async def main() -> int:
    try:
        await run()
    except BaseException as exc:  # noqa: BLE001 - a driver must report, never vanish
        import traceback

        OUT["error"] = f"{type(exc).__name__}: {exc}"
        OUT["traceback"] = traceback.format_exc()[-1500:]
        say("ERROR " + OUT["error"])

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p1-33-impostor-hub-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    if OUT.get("invalid"):
        print("INVALID: " + str(OUT["invalid"]["reason"]), flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
