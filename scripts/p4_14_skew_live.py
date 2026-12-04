# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-14 state 3 live: what does VaM SAY when the hub refuses to link?

WHY THIS RUN EXISTS. State 3 was written up as "the ack gate makes a skewed hub indistinguishable
from an impostor, so the plugin logs 'hub did not prove itself' forever". Reading the hub's accept
path said otherwise -- `net._accept_handshake` verifies the plugin's handshake FIRST and, on
"protocol mismatch", raises and CLOSES without sending a frame -- which would mean real skew never
reaches the ack and produces no ack-related message at all. That is a claim about two components'
behaviour over a socket, so it is measured here rather than argued.

PHASE A -- REAL SKEW, using the REAL hub. `serve_vam` with a verifier whose `expected_protocol` is
"2" while the token stays freshly provisioned, so the ONLY reason for the rejection is the version.
This is a future hub meeting today's plugin, not an emulation of one.
PHASE B -- AN ACK THAT PARSES AND DIFFERS, using a fake hub (the `p1_33_impostor_hub` pattern): the
one case where a version can be named honestly, and the branch the skew message is written for.
PHASE C -- CONTROL, the real hub at the matching protocol. Without it, "the plugin refuses
everything" would score full marks on A and B while being completely broken.

PREDICTIONS, fixed before the run:
  A. VaM's log gains the "took our handshake and closed the link -- it refused us" line, naming BOTH
     a version and a token mismatch, because from the plugin's side those two are the same event.
     It does NOT gain a protocol-specific line, and (the state-3 premise being wrong) it does NOT
     gain "hub did not prove itself" either.
  A2. Successive refused dial-ins arrive FURTHER APART, because a refused handshake no longer counts
     as a connection worth resetting the backoff for.
  B. VaM's log gains "speaks wire protocol 2 ... update vam-mcp".
  C. The link comes up and a ping is answered.
  REFUTING: A produces the old vague line (the premise was right and this run is the wrong shape);
  or C fails (the diagnosis was bought by breaking the good path).

DESTRUCTIVE: nothing. No scene is saved, no atom touched; `ping` is the only op sent. VaM is closed
in a `finally`.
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

from vam_mcp.runtime import PROTOCOL_VERSION  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))

from live_link import VAM_ROOT_FOR_LINK  # noqa: E402

from vam_mcp.auth import HandshakeVerifier, prove_token, provision  # noqa: E402
from vam_mcp.net import serve_vam  # noqa: E402
from vam_mcp.wire import Frame, FrameReader, FrameType, encode_frame  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")
VAM_EXE = VAM_ROOT / "VaM.exe"
SCENE_ARG = "--vpb.vds.scene=Saves/scene/MeshedVR/default.json"
LOG = VAM_ROOT / "logs" / "vammcp_live.log"
CAPTURE_SCRIPT = ROOT.parent / "vam-scene-builder" / "scripts" / "capture-window.ps1"
SHOT = EVIDENCE / "p4-14-state3-indicator.png"
PORT = 8760
#: Derived, not hard-coded: the argument rename moved the protocol to 2, and a pinned "1"/"2"
#: would have run the skew phase as a MATCH and the control phase as a skew.
OURS = PROTOCOL_VERSION
THEIRS = str(int(PROTOCOL_VERSION) + 1)

#: Refused dial-ins to watch in phase A. Three gaps is enough to see 2s -> 4s -> 8s growth.
SKEW_DIALINS = 4
#: Phase A's own budget. With the backoff growing, four dial-ins take ~30s once VaM is up.
PHASE_A_SEC = 180.0
PHASE_B_SEC = 90.0
PHASE_C_SEC = 120.0
#: VaM's cold start.
BOOT_SEC = 240.0

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}


def say(msg: str) -> None:
    print("[p4-14s3] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def invalid(reason: str, detail: Any = "") -> None:
    OUT["invalid"] = {"reason": reason, "detail": detail}
    say("INVALID: " + reason)


def read_log() -> str:
    """VaM's log, read with sharing -- VaM holds it open for writing while it runs."""
    try:
        with open(LOG, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError as exc:
        return f"<unreadable: {exc}>"


#: The plugin's own connected line, prefix included. Counting a bare "connected" would also match
#: VaM's and other plugins' chatter, which would make the pacing measurement meaningless.
CONNECTED_LINE = "[vam-mcp] connected"


async def phase_a_real_skew() -> dict[str, Any]:
    """The REAL hub, one protocol version ahead. It will reject and close, saying nothing."""
    info = provision(VAM_ROOT_FOR_LINK, host="127.0.0.1", port=PORT, protocol=OURS)
    # The token is the CURRENT one, so it cannot be the reason for the refusal. Only the protocol is
    # wrong -- which is the whole point of the isolation.
    verifier = HandshakeVerifier(expected_token=info.token, expected_protocol=THEIRS)

    async def handler(client: Any) -> None:  # pragma: no cover - must never run: we reject first
        say("  skew-hub: UNEXPECTED accepted handler -- the hub did NOT reject the skewed plugin")
        OUT["data"]["skewHubAcceptedUs"] = True

    # `serve_vam` rejects inside its own accept path -- the handler above is exactly what must never
    # run -- so dial-ins are counted from the PLUGIN's side of the socket, in VaM's log.
    server = await serve_vam(
        handler, host="127.0.0.1", port=PORT, verifier=verifier, protocol=THEIRS
    )
    before = read_log().count(CONNECTED_LINE)
    deadline = time.monotonic() + PHASE_A_SEC
    seen = before
    stamps: list[float] = []
    while time.monotonic() < deadline and len(stamps) < SKEW_DIALINS:
        await asyncio.sleep(0.5)
        now_count = read_log().count(CONNECTED_LINE)
        while now_count > seen:
            seen += 1
            stamps.append(time.monotonic())
            say(f"  skew-hub: VaM reported 'connected' {len(stamps)}/{SKEW_DIALINS}")
    server.close()
    await server.wait_closed()
    gaps = [round(b - a, 2) for a, b in zip(stamps, stamps[1:], strict=False)]
    return {"connects": len(stamps), "gapsSec": gaps, "tokenChars": len(info.token)}


async def phase_b_skewed_ack(token: str) -> dict[str, Any]:
    """A fake hub that ANSWERS, with a well-formed ack whose protocol differs from ours."""
    served = asyncio.Event()
    result: dict[str, Any] = {"answered": False}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if result["answered"]:
            writer.close()
            return
        result["answered"] = True
        try:
            fr = FrameReader()
            nonce = None
            deadline = time.monotonic() + 20.0
            while nonce is None and time.monotonic() < deadline:
                try:
                    data = await asyncio.wait_for(reader.read(65536), 5.0)
                except TimeoutError:
                    continue
                if not data:
                    break
                for frame in fr.feed(data):
                    if frame.type is FrameType.HANDSHAKE:
                        nonce = frame.payload.get("nonce")
            if not isinstance(nonce, str):
                result["error"] = "no handshake/nonce from the plugin"
                return
            ack = {
                "protocol": THEIRS,  # THE POINT: parses, and differs
                "role": "hub",
                "nonce": "a-fake-hub-nonce",
                # Right shape, wrong secret. The skew branch runs on the REJECT path, so this ack is
                # refused either way -- the message is what is under test, not the trust decision.
                "proof": prove_token("not-the-real-token", nonce),
            }
            writer.write(encode_frame(Frame(type=FrameType.HANDSHAKE, payload=ack)))
            await writer.drain()
            # Give the plugin time to judge, log and drop.
            await asyncio.sleep(5.0)
            result["nonceChars"] = len(nonce)
        finally:
            try:
                writer.close()
            except OSError:
                pass
            served.set()

    del token  # the fake hub deliberately does NOT use the real token
    server = await asyncio.start_server(handle, "127.0.0.1", PORT)
    try:
        await asyncio.wait_for(served.wait(), PHASE_B_SEC)
    except TimeoutError:
        result["timedOut"] = True
    finally:
        server.close()
        await server.wait_closed()
    return result


async def phase_c_control() -> dict[str, Any]:
    """The real hub, matching protocol: the link must come up and answer an op."""
    info = provision(VAM_ROOT_FOR_LINK, host="127.0.0.1", port=PORT, protocol=OURS)
    verifier = HandshakeVerifier(expected_token=info.token, expected_protocol=OURS)
    linked = asyncio.Event()
    result: dict[str, Any] = {"linked": False, "pingOk": False}

    async def handler(client: Any) -> None:
        result["linked"] = True
        try:
            reply = await asyncio.wait_for(client.call("ping", {}), 60.0)
            result["pingOk"] = bool(reply)
            result["ping"] = {k: reply.get(k) for k in ("ok", "ready") if isinstance(reply, dict)}
        except Exception as exc:  # noqa: BLE001 - an observation, not a crash
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            linked.set()

    server = await serve_vam(handler, host="127.0.0.1", port=PORT, verifier=verifier, protocol=OURS)
    try:
        await asyncio.wait_for(linked.wait(), PHASE_C_SEC)
    except TimeoutError:
        result["timedOut"] = True
    finally:
        server.close()
        await server.wait_closed()
    return result


def capture_indicator() -> dict[str, Any]:
    """The in-game label, photographed. Evidence, not a gate: an OS window capture can come back
    black, and a black frame proves nothing either way."""
    if not CAPTURE_SCRIPT.exists():
        return {"captured": False, "why": "capture-window.ps1 not found"}
    try:
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(
            [
                "powershell",
                "-File",
                str(CAPTURE_SCRIPT),
                "-OutPath",
                str(SHOT),
                "-ProcName",
                "VaM",
            ],
            capture_output=True,
            timeout=90,
        )
        return {
            "captured": SHOT.exists(),
            "exit": proc.returncode,
            "path": str(SHOT) if SHOT.exists() else None,
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"captured": False, "why": f"{type(exc).__name__}: {exc}"}


async def wait_for_boot(vam: subprocess.Popen[bytes]) -> bool:
    """VaM writes plenty before the plugin's first dial; wait for the plugin to say something."""
    deadline = time.monotonic() + BOOT_SEC
    while time.monotonic() < deadline:
        if vam.poll() is not None:
            return False
        text = read_log()
        if "connected" in text or "connection error" in text:
            return True
        await asyncio.sleep(2.0)
    return False


async def run() -> None:
    vam: subprocess.Popen[bytes] | None = None
    # Bound before the try: the checks below read them, and an exception mid-run must reach main's
    # reporter rather than turn into a NameError that hides the real failure.
    log_after_a = ""
    log_after_b = ""
    a: dict[str, Any] = {}
    try:
        say("phase A: real hub at protocol " + THEIRS + " (skew), launching VaM")
        info = provision(VAM_ROOT_FOR_LINK, host="127.0.0.1", port=PORT, protocol=OURS)
        OUT["data"]["tokenChars"] = len(info.token)
        vam = subprocess.Popen([str(VAM_EXE), "-vrmode", "None", "-logFile", str(LOG), SCENE_ARG])
        # The listener has to be up before VaM dials, so phase A starts its server first.
        booted_task = asyncio.ensure_future(wait_for_boot(vam))
        a = await phase_a_real_skew()
        OUT["data"]["phaseA"] = a
        booted = await booted_task
        OUT["data"]["booted"] = booted
        log_after_a = read_log()

        say("phase A: capturing the in-game indicator")
        OUT["data"]["shot"] = capture_indicator()

        say("phase B: fake hub answering with an ack at protocol " + THEIRS)
        OUT["data"]["phaseB"] = await phase_b_skewed_ack(info.token)
        log_after_b = read_log()

        say("phase C: CONTROL -- real hub at protocol " + OURS)
        OUT["data"]["phaseC"] = await phase_c_control()
    finally:
        if vam is not None and vam.poll() is None:
            vam.terminate()
            try:
                vam.wait(30)
            except subprocess.TimeoutExpired:
                vam.kill()
        OUT["data"]["vamClosed"] = True

    hangup = "took our handshake and closed the link"
    skew = "speaks wire protocol " + THEIRS
    vague = "did not prove itself"

    chk(
        "REAL_SKEW_makes_VaM_say_the_hub_REFUSED_us",
        hangup in log_after_a,
        {
            "line": next((ln.strip() for ln in log_after_a.splitlines() if hangup in ln), None),
            "meaning": "before this, real skew produced NO VaM-side line at all",
        },
    )
    chk(
        "and_it_names_BOTH_a_version_and_a_token_mismatch",
        "different versions" in log_after_a and "tokens" in log_after_a,
        {"why": "from the plugin's side those two rejections are the same event"},
    )
    chk(
        "REAL_SKEW_does_NOT_produce_a_protocol_specific_line",
        skew not in log_after_a,
        {
            "meaning": "the state-3 premise was that skew reaches the ack; the hub's accept path "
            "rejects first, so it does not",
        },
    )
    gaps = a.get("gapsSec") or []
    chk(
        "successive_REFUSED_dial_ins_arrive_FURTHER_APART",
        len(gaps) >= 2 and gaps[-1] > gaps[0],
        {
            "gapsSec": gaps,
            "meaning": "a refused handshake no longer resets the backoff to 2s",
        },
    )
    chk(
        "an_ACK_that_PARSES_and_DIFFERS_names_BOTH_versions",
        skew in log_after_b and "update vam-mcp" in log_after_b,
        {
            "line": next((ln.strip() for ln in log_after_b.splitlines() if skew in ln), None),
        },
    )
    chk(
        "the_VAGUE_line_is_reserved_for_a_peer_that_gave_us_no_version",
        vague not in log_after_b,
        {
            "meaning": "a skewed ack gets the specific line INSTEAD of the opaque one; "
            "p1_33_impostor_hub covers the peers that must still get the opaque one",
        },
    )
    # THE CONTROL. Without it every check above passes on a plugin that refuses everything.
    control = OUT["data"].get("phaseC") or {}
    chk(
        "CONTROL_the_real_hub_at_the_matching_protocol_STILL_LINKS",
        bool(control.get("linked")),
        control,
    )
    chk(
        "CONTROL_and_answers_an_op",
        bool(control.get("pingOk")),
        {"meaning": "linked-but-mute would mean the gate broke the good path"},
    )

    OUT["ok"] = bool(OUT["checks"]) and all(c["passed"] for c in OUT["checks"])


async def main() -> int:
    try:
        await run()
    except BaseException as exc:  # noqa: BLE001 - a driver must report, never vanish
        import traceback

        OUT["error"] = f"{type(exc).__name__}: {exc}"
        OUT["traceback"] = traceback.format_exc()[-2000:]
        say("ERROR " + OUT["error"])

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p4-14-state3-2026-07-30.json"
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
