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
  4. (D-094, Task 12 wave B) The update-only link, on another protocol ("2"):
     a. an update-only ack with a WRONG proof is dropped unanswered and never links for updates
        (VaM's log gains no "linked for updates only" line; a Skew line naming protocol 2 is
        expected and fine);
     b. a VALID ack on protocol 2 WITHOUT `updateOnly` is dropped, as 1.1 Skew: a Skew line
        naming protocol 2, and no "linked for updates only" line;
     c. a VALID update-only ack keeps the link up although the impostor never heartbeats, and the
        REQUEST sent after it is never answered: the bridge sends heartbeats only, and logs
        "linked for updates only" exactly once.
  REFUTING (any of 1-2, 4a-4b): the link stays open, or worse a response frame comes back for the
  request we sent before proving ourselves -- the gate is decorative and P1-33 is not done.
  REFUTING (3, 4c): the link drops on a valid ack -- the gate rejects the real hub, which would
  brick every install, and the p1_07 pass would have to be re-read as luck. REFUTING (4c) also: any
  frame but a heartbeat, above all a response to the REQUEST.

EACH VARIANT'S LOG LINES are what VaM's log gained from the end of the variant before it (for the
first: from before the impostor listened) to its own end; what came after the last variant ended is
a segment of its own. Measured from the log's size at each of those points -- a before-state, so a
line already there from an earlier run never counts. Cut at each variant's END, not its dial-in, so
the plugin's own "connected" line, which it logs the moment it has written its handshake, cannot
fall before the cut however late the accept runs. The log line is the only thing the script can see
of the setup screen, so the log has to PROVE it is the VaM that dialled: every variant's segment
must hold the plugin's "[vam-mcp] connected" line, or no log check can be graded (another VaM's log,
a stale file). The update-only line is counted across the WHOLE log: exactly one, in the update-only
variant's segment, so a line delayed into another segment cannot let a negative check pass. No
readable or no proven log: those checks are CANNOT-GRADE, never a pass or a fail.

THE EVIDENCE holds only the PLUGIN'S OWN log lines (those it logs as `[vam-mcp] ...`) and the
counts the checks use -- never a raw stretch of VaM's log, which carries other plugins' output and
the names of installed packages (final review I1). Each run writes a NEW file, named by its UTC date
and time (`p1-33-impostor-hub-<YYYY-MM-DDTHHMMSSZ>.json`), and never over an existing one: an
earlier run's record, such as the committed 2026-07-28 one, is kept (evidence rule 14).

THE ORDER matters: refusals alternate between the vague line and the Skew line, because the plugin
throttles an identical refusal line; the update-only link is last, since it resets the plugin's
back-off and nothing needs to follow it. Run it against a freshly started VaM, so no request queued
from an earlier link could come back as a `response` (the plugin now drops those with the link;
security wave B, M2).

OPTIONS (none given = the run as it always was: port 8760, launch VaM, close it in a `finally`):
  --port N     bind 127.0.0.1:N instead of 8760. Only a VaM whose plugin dials N -- its BepInEx
               `[bridge] port` -- meets the impostor; with no dial-in at all, the run is
               CANNOT-GRADE (exit 2), not a failure.
  --no-launch  do not launch VaM, and never close it: the caller launched it (under the vam-mcp
               lease) and owns it. Which VaM was used is recorded (its process ids).
  --log PATH   the VaM log to read (default: the -logFile this script launches with; with
               --no-launch, vam_process's default `logs/vam_mcp_launch.log`).
  --expect-dll PATH
               the bridge DLL this run must test: the installed bridge must have this file's
               sha256, or the run is CANNOT-GRADE (exit 2) with both hashes.
WHICH BRIDGE RAN: every `VamMcpBridge*.dll` under `BepInEx/plugins`, subfolders included (BepInEx
loads them all), is hashed into the evidence. Exactly one must exist, or the run is CANNOT-GRADE
with every copy shown: with two, either could be the one that answered (final review M4). A `.bak`
is not a .dll and does not count.
A port something already listens on -- the real hub on 8760 -- is never bound: CANNOT-GRADE.

EXIT CODE: 0 every check passed; 1 any check failed (or nothing was graded); 2 CANNOT-GRADE.

RUNS NOTHING DESTRUCTIVE: no scene is loaded or saved, no atom touched. By default it launches VaM,
listens, and closes VaM in a `finally`.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import io
import json
import re
import socket
import subprocess
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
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
#: The -logFile `vam_process` launches with (`vam_process.DEFAULT_LOG_RELATIVE`): the log of a VaM
#: this script did not launch, unless --log names another.
ATTACHED_LOG = VAM_ROOT / "logs" / "vam_mcp_launch.log"
#: Where BepInEx loads plugins from, subfolders included: every bridge copy there is hashed into
#: the evidence, so the result says which build ran (final review M4).
PLUGINS_DIR = VAM_ROOT / "BepInEx" / "plugins"
#: Each run's evidence file: a new one per run, named by its UTC time (final review I1).
EVIDENCE_NAME = "p1-33-impostor-hub-{stamp}.json"
PROTOCOL = "1"
#: Another protocol, for the update-only variants (D-094): what a hub from another release speaks.
OTHER_PROTOCOL = "2"
HUB_VERSION = "99.0.0"
WRONG_TOKEN = "not-the-real-token"
PORT = 8760
#: How long to wait for the plugin to close the socket after a bad ack. Its next action after a
#: DropLink verdict is `break` out of the read loop, so this is generous.
DROP_TIMEOUT_SEC = 8.0
#: How long the CONTROL link must SURVIVE to count as "still up". Longer than DROP_TIMEOUT_SEC, so
#: "did not drop" cannot merely mean "was not given time to".
SURVIVE_SEC = 12.0
#: The whole run, including VaM's ~60s cold start. Seven variants: five drops grow the plugin's
#: back-off (2, 4, 8, 16, 30 s at most: about a minute), the two survivors take 12 s each.
OVERALL_TIMEOUT_SEC = 420.0

SKIP = "skips_the_ack_and_sends_a_REQUEST"
MALFORMED = "sends_a_MALFORMED_ack"
WRONG = "sends_a_WRONG_proof"
CONTROL = "CONTROL_sends_a_VALID_ack"
UO_WRONG = "update_only_WRONG_proof"
P2_PLAIN = "valid_ack_on_protocol_2_WITHOUT_updateOnly"
UO_THEN_REQUEST = "valid_UPDATE_ONLY_ack_then_a_REQUEST"
#: Today's four keep their order; the refusals alternate vague / Skew lines (the plugin throttles an
#: identical one), and the update-only link is last.
VARIANTS: tuple[str, ...] = (SKIP, UO_WRONG, MALFORMED, P2_PLAIN, WRONG, CONTROL, UO_THEN_REQUEST)

#: What the plugin logs on the update-only link (`NoteUpdateOnlyLink`) and on a Skew refusal
#: (`ReportRefusal`). The update-only line names the hub's protocol too, so a Skew line is one that
#: names it WITHOUT being the update-only line.
UPDATE_ONLY_MARK = "linked for updates only"
SKEW_MARK = "speaks protocol " + OTHER_PROTOCOL + ", this plugin speaks"
#: The plugin's own line on every dial-in (`Log("connected")` in RunConnection), prefix included: a
#: bare "connected" would also match VaM's and other plugins' chatter (as in p4_14_skew_live).
CONNECTED_LINE = "[vam-mcp] connected"
#: The log after the last variant that finished: counted by the whole-log update-only check.
AFTER_LAST = "after_the_last_variant"
#: The plugin's own line: what it logs (`Log`, and its `[vam-mcp]` errors), after the one bracketed
#: header BepInEx puts in front ("[Info   :   VaM MCP] "). Nothing else of VaM's log is kept.
_PLUGIN_LINE = re.compile(r"^(?:\[[^\]\r\n]*\]\s*)?(\[vam-mcp\] .*)$")

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}


def say(msg: str) -> None:
    print("[p1-33] " + msg, flush=True)


def invalid(reason: str, detail: Any = "") -> None:
    OUT["invalid"] = {"reason": reason, "detail": detail}
    say("INVALID: " + reason)


def _port(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a port: {text!r}") from None
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError(f"not a port: {value}")
    return value


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="P1-33: an impostor hub VaM must refuse.")
    parser.add_argument("--port", type=_port, default=PORT, help="the port to bind (default 8760)")
    parser.add_argument(
        "--no-launch",
        action="store_true",
        help="do not launch VaM, and never close it: the caller launched it, under the lease",
    )
    parser.add_argument("--log", default=None, help="the VaM log to read (see the module doc)")
    parser.add_argument(
        "--expect-dll",
        default=None,
        help="the bridge DLL under test: the installed one must match its sha256",
    )
    return parser.parse_args(list(argv) if argv is not None else [])


def log_path(args: argparse.Namespace) -> Path:
    if args.log:
        return Path(args.log)
    return ATTACHED_LOG if args.no_launch else Path(LOG)


def must_survive(variant: str) -> bool:
    return variant in (CONTROL, UO_THEN_REQUEST)


def _handshake(payload: dict[str, Any]) -> Frame:
    return Frame(type=FrameType.HANDSHAKE, payload=payload)


def _ping() -> Frame:
    return Frame(type=FrameType.REQUEST, id="imp-1", payload={"op": "ping", "args": {}})


def frames_for(variant: str, token: str, nonce: str) -> list[Frame]:
    """What the impostor sends after the plugin's handshake, per variant."""
    if variant == SKIP:
        # No ack at all -- straight to giving VaM an order.
        return [_ping()]
    if variant == MALFORMED:
        return [_handshake({"protocol": PROTOCOL, "role": "hub", "nonce": "x", "proof": "garbage"})]
    if variant == WRONG:
        # Well-formed and the right length -- only the SECRET is wrong.
        ack = {
            "protocol": PROTOCOL,
            "role": "hub",
            "nonce": "x",
            "proof": prove_token(WRONG_TOKEN, nonce),
        }
        return [_handshake(ack)]
    if variant == CONTROL:
        return [_handshake(build_hub_ack(token, nonce, protocol=PROTOCOL))]
    if variant == UO_WRONG:
        # Everything an update-only ack says, but the SECRET is wrong.
        ack = {
            "protocol": OTHER_PROTOCOL,
            "role": "hub",
            "nonce": "x",
            "proof": prove_token(WRONG_TOKEN, nonce),
            "updateOnly": True,
            "hubVersion": HUB_VERSION,
        }
        return [_handshake(ack)]
    if variant == P2_PLAIN:
        return [_handshake(build_hub_ack(token, nonce, protocol=OTHER_PROTOCOL))]
    if variant == UO_THEN_REQUEST:
        ack = build_hub_ack(
            token, nonce, protocol=OTHER_PROTOCOL, update_only=True, hub_version=HUB_VERSION
        )
        return [_handshake(ack), _ping()]
    raise ValueError(f"no such variant: {variant}")


class LogWatch:
    """VaM's log, cut per variant: the bytes it gained between one dial-in and the next."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def mark(self) -> int | None:
        try:
            return self.path.stat().st_size
        except OSError:
            return None

    def segments(self, marks: Sequence[int | None]) -> list[str] | None:
        """The text from each mark to the next (the last: to the end). None when any mark or the
        log itself was unreadable: then nothing about the log can be graded."""
        if not marks or any(m is None for m in marks):
            return None
        try:
            data = self.path.read_bytes()
        except OSError:
            return None
        starts = [int(m) for m in marks if m is not None]
        ends = [*starts[1:], len(data)]
        return [
            data[a:b].decode("utf-8", errors="replace") for a, b in zip(starts, ends, strict=True)
        ]


def plugin_lines(text: str) -> str:
    """Only the plugin's own lines of a stretch of VaM's log, each without BepInEx's header (final
    review I1): VaM's log also carries other plugins' output and installed package names, and none
    of that may reach the evidence, which is committed."""
    kept = []
    for line in text.splitlines():
        match = _PLUGIN_LINE.match(line)
        if match:
            kept.append(match.group(1) + "\n")
    return "".join(kept)


def logs_by_variant(segments: Sequence[str] | None) -> dict[str, str] | None:
    """The segments as each variant's log -- the plugin's own lines only -- one per finished
    variant, in order, and the rest of the log (after the last one ended) under AFTER_LAST."""
    if segments is None:
        return None
    done = len(segments) - 1
    logs = {
        name: plugin_lines(text)
        for name, text in zip(VARIANTS[:done], segments[:done], strict=True)
    }
    logs[AFTER_LAST] = plugin_lines(segments[done])
    return logs


def sanitize_record(record: dict[str, Any]) -> dict[str, Any]:
    """A copy of an evidence record whose checks' log details hold only the plugin's own lines:
    the last line of defence before a record is written, and how a record from before the
    sanitizer is made committable."""
    clean: dict[str, Any] = json.loads(json.dumps(record, default=str))
    for entry in clean.get("checks") or []:
        detail = entry.get("detail")
        if isinstance(detail, dict) and isinstance(detail.get("log"), str):
            detail["log"] = plugin_lines(detail["log"])
    return clean


def utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H%M%SZ")


def write_evidence(record: dict[str, Any], evidence_dir: Path, stamp: str) -> Path:
    """A NEW file, never over an existing one: a second run in the same second gets a suffix."""
    evidence_dir.mkdir(parents=True, exist_ok=True)
    base = EVIDENCE_NAME.format(stamp=stamp)
    for n in range(1, 1000):
        name = base if n == 1 else base.replace(".json", f"-{n}.json")
        try:
            with open(evidence_dir / name, "x", encoding="utf-8") as handle:
                json.dump(record, handle, indent=2, default=str)
            return evidence_dir / name
        except FileExistsError:
            continue
    raise FileExistsError(f"no free evidence name for {base} in {evidence_dir}")


def sha256_of(path: Path) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def bridge_copies(plugins: Path) -> list[dict[str, Any]]:
    """Every `VamMcpBridge*.dll` under plugins/, subfolders included, with its sha256."""
    try:
        found = sorted(
            p
            for p in Path(plugins).rglob("*")
            if p.is_file()
            and p.suffix.lower() == ".dll"
            and p.name.lower().startswith("vammcpbridge")
        )
    except OSError:
        found = []
    return [{"path": str(p), "sha256": sha256_of(p)} for p in found]


def _lines_with(text: str, mark: str, *, without: str | None = None) -> int:
    return sum(
        1 for line in text.splitlines() if mark in line and (without is None or without not in line)
    )


def grade(results: dict[str, Any], logs: dict[str, str] | None) -> list[dict[str, Any]]:
    """Every check: passed True / False, or None when it cannot be graded (no readable log)."""
    checks: list[dict[str, Any]] = []

    def chk(name: str, passed: bool | None, detail: Any = "") -> None:
        checks.append({"check": name, "passed": passed, "detail": detail})

    def dropped(name: str) -> Any:
        return (results.get(name) or {}).get("dropped")

    def frames(name: str) -> list[str]:
        return list((results.get(name) or {}).get("framesSeen") or [])

    # Wave B round 2: the log must prove it is the VaM that dialled -- the plugin's own connected
    # line in every variant's segment. Without that, "no update-only line" proves nothing.
    proven = logs is not None and all(
        _lines_with(text, CONNECTED_LINE) >= 1 for name, text in logs.items() if name != AFTER_LAST
    )

    def log_check(name: str, judge: Any) -> bool | None:
        if logs is None or not proven:
            return None
        text = logs.get(name)
        if text is None:  # the variant never ran: nothing it logged can pass
            return False
        return bool(judge(text))

    chk(
        "a_peer_that_SKIPS_the_ack_and_sends_a_REQUEST_is_DROPPED",
        dropped(SKIP) is True,
        {"framesSeen": frames(SKIP)},
    )
    chk(
        "and_that_request_is_NEVER_ANSWERED",
        "response" not in frames(SKIP),
        {
            "framesSeen": frames(SKIP),
            "meaning": "a response here would mean VaM executed an unproven peer's order",
        },
    )
    chk("a_MALFORMED_ack_is_DROPPED", dropped(MALFORMED) is True, {"framesSeen": frames(MALFORMED)})
    chk("a_WRONG_proof_is_DROPPED", dropped(WRONG) is True, {"framesSeen": frames(WRONG)})
    # THE CONTROL. Without it, a plugin that drops EVERY connection scores 4/4 above.
    chk(
        "CONTROL_a_VALID_ack_keeps_the_link_UP",
        dropped(CONTROL) is False,
        {
            "framesSeen": frames(CONTROL),
            "survivedSec": SURVIVE_SEC,
            "meaning": "without this, a plugin that dropped EVERY peer would pass every check",
        },
    )

    # D-094, Task 12 wave B: the update-only link.
    chk(
        "an_update_only_ack_with_a_WRONG_proof_is_DROPPED_unanswered",
        dropped(UO_WRONG) is True and frames(UO_WRONG) == [],
        {"framesSeen": frames(UO_WRONG)},
    )
    chk(
        "an_update_only_ack_with_a_WRONG_proof_never_links_for_updates",
        log_check(UO_WRONG, lambda t: _lines_with(t, UPDATE_ONLY_MARK) == 0),
        {"log": (logs or {}).get(UO_WRONG)},
    )
    chk(
        "a_valid_ack_on_protocol_2_WITHOUT_updateOnly_is_DROPPED",
        dropped(P2_PLAIN) is True,
        {"framesSeen": frames(P2_PLAIN)},
    )
    chk(
        "a_valid_ack_on_protocol_2_WITHOUT_updateOnly_is_Skew_not_update_only",
        log_check(
            P2_PLAIN,
            lambda t: (
                _lines_with(t, SKEW_MARK, without=UPDATE_ONLY_MARK) >= 1
                and _lines_with(t, UPDATE_ONLY_MARK) == 0
            ),
        ),
        {"log": (logs or {}).get(P2_PLAIN)},
    )
    seen = frames(UO_THEN_REQUEST)
    chk(
        "a_valid_UPDATE_ONLY_ack_keeps_the_link_UP",
        dropped(UO_THEN_REQUEST) is False,
        {
            "framesSeen": seen,
            "survivedSec": SURVIVE_SEC,
            "meaning": "the impostor sent no heartbeat",
        },
    )
    chk(
        "the_update_only_link_sends_HEARTBEATS_only_and_never_answers_the_REQUEST",
        bool(seen) and all(t == "heartbeat" for t in seen),
        {
            "framesSeen": seen,
            "meaning": "the first heartbeat goes at once on the ack; nothing else may",
        },
    )
    # Across the WHOLE log (wave B round 2): exactly one update-only line, and it is this
    # variant's, so a line delayed into another variant's segment fails here.
    in_log = sum(_lines_with(t, UPDATE_ONLY_MARK) for t in (logs or {}).values())
    chk(
        "the_update_only_link_is_logged_ONCE_as_linked_for_updates",
        log_check(UO_THEN_REQUEST, lambda t: _lines_with(t, UPDATE_ONLY_MARK) == 1 and in_log == 1),
        {"log": (logs or {}).get(UO_THEN_REQUEST), "updateOnlyLinesInTheWholeLog": in_log},
    )
    return checks


def exit_code(checks: Sequence[dict[str, Any]], *, invalid: bool) -> int:
    """0 all passed; 1 any failed, or nothing graded; 2 CANNOT-GRADE (evidence rule 8)."""
    if any(c.get("passed") is False for c in checks):
        return 1
    if invalid or any(c.get("passed") is None for c in checks):
        return 2
    return 0 if checks else 1


def port_taken(port: int) -> bool:
    """Something already accepts on 127.0.0.1:port -- the real hub on 8760, say."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.0):
            return True
    except OSError:
        return False


def running_vams() -> list[dict[str, str]]:
    """The VaM processes running now (image, pid): which VaM a --no-launch run met."""
    try:
        listed = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq VaM.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = csv.reader(io.StringIO(listed))
    return [{"image": r[0], "pid": r[1]} for r in rows if len(r) >= 2 and r[0].lower() == "vam.exe"]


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

    def __init__(self, token: str, log: LogWatch) -> None:
        self.token = token
        self.log = log
        self.variants = list(VARIANTS)
        self.index = 0
        self.results: dict[str, Any] = {}
        #: The log's size before the first dial-in, then at each variant's end: each variant's
        #: before-state and its after-state (the cut is at the END, see the module doc).
        self.marks: list[int | None] = [log.mark()]
        self.done = asyncio.Event()
        self.handshakes: list[dict[str, Any]] = []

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
            # Which plugin dialled (never its nonce or proof).
            self.handshakes.append({"variant": variant, "protocol": hello.payload.get("protocol")})
            nonce = hello.payload.get("nonce")
            if not isinstance(nonce, str) or not nonce:
                self.results[variant] = {"error": "plugin sent no nonce", "payload": hello.payload}
                return

            for frame in frames_for(variant, self.token, nonce):
                writer.write(encode_frame(frame))
            await writer.drain()

            window = SURVIVE_SEC if must_survive(variant) else DROP_TIMEOUT_SEC
            dropped, seen = await closed_within(reader, window)
            self.results[variant] = {"dropped": dropped, "framesSeen": seen, "windowSec": window}
            say(f"  -> dropped={dropped} frames={seen}")
        finally:
            try:
                writer.close()
            except OSError:
                pass
            self.marks.append(self.log.mark())
            if self.index >= len(self.variants):
                self.done.set()


async def run(args: argparse.Namespace) -> None:
    port: int = args.port
    launch = not args.no_launch
    log = log_path(args)
    OUT["data"]["run"] = {"port": port, "launched": launch, "log": str(log)}
    try:
        token = read_bridge_info(hub_store_dir(VAM_ROOT)).token
    except AuthError as exc:
        invalid(
            "no provisioned token to build a VALID control ack from -- run the hub once first",
            {"error": str(exc)[:200]},
        )
        return
    OUT["data"]["tokenChars"] = len(token)

    # Which bridge ran (wave B round 2; every copy, final review M4). Not exactly one copy: either
    # could be the one that answered, so nothing can be graded. With --expect-dll, a different
    # build is CANNOT-GRADE too: its result would be about code this branch does not ship.
    copies = bridge_copies(PLUGINS_DIR)
    only = copies[0] if len(copies) == 1 else None
    dll: dict[str, Any] = {
        "path": only["path"] if only else None,
        "sha256": only["sha256"] if only else None,
        "copies": copies,
    }
    OUT["data"]["dll"] = dll
    if only is None:
        shown = "; ".join(f"{c['path']} sha256 {c['sha256']}" for c in copies) or "none"
        invalid(
            f"CANNOT-GRADE: BepInEx would load {len(copies)} bridge DLL(s) under {PLUGINS_DIR} "
            f"-- exactly one must be there: {shown}",
        )
        return
    if args.expect_dll:
        expected = {"path": str(args.expect_dll), "sha256": sha256_of(Path(args.expect_dll))}
        dll["expected"] = expected
        dll["matches"] = dll["sha256"] is not None and dll["sha256"] == expected["sha256"]
        if not dll["matches"]:
            invalid(
                f"CANNOT-GRADE: the installed bridge is not the one under test -- "
                f"{dll['path']} sha256 {dll['sha256']}, "
                f"--expect-dll {args.expect_dll} sha256 {expected['sha256']}",
            )
            return

    if port_taken(port):
        # Never bind beside a listener: on 8760 that is the real hub, and the plugin would meet it.
        invalid(
            f"CANNOT-GRADE: something already listens on 127.0.0.1:{port} (the real hub?); "
            "refusing to bind beside it -- pick a free --port",
        )
        return

    impostor = Impostor(token, LogWatch(log))
    server = await asyncio.start_server(impostor.handle, "127.0.0.1", port)
    say(f"impostor listening on 127.0.0.1:{port}")

    vam: subprocess.Popen[bytes] | None = None
    try:
        if launch:
            say("launching VaM -- it will dial this impostor, not a real hub")
            vam = subprocess.Popen(
                [str(VAM_EXE), "-vrmode", "None", "-logFile", str(log), SCENE_ARG]
            )
            OUT["data"]["vam"] = {"launched": True, "pid": vam.pid}
        else:
            say(f"not launching VaM: waiting for the running one to dial 127.0.0.1:{port}")
            OUT["data"]["vam"] = {"launched": False, "processes": running_vams()}
        try:
            await asyncio.wait_for(impostor.done.wait(), OVERALL_TIMEOUT_SEC)
        except TimeoutError:
            OUT["data"]["timedOut"] = True
            say("timed out waiting for all variants")
    finally:
        server.close()
        await server.wait_closed()
        if launch:
            if vam is not None and vam.poll() is None:
                vam.terminate()
                try:
                    vam.wait(30)
                except subprocess.TimeoutExpired:
                    vam.kill()
            OUT["data"]["vamClosed"] = True

    OUT["data"]["variants"] = impostor.results
    OUT["data"]["vam"]["handshakes"] = impostor.handshakes
    if impostor.index == 0 and (port != PORT or not launch):
        # Evidence rule 8: the plugin dials its own BepInEx `[bridge] port`, so a test port nobody
        # dials, or a VaM that is not running, measures nothing -- neither a pass nor a fail.
        invalid(
            f"CANNOT-GRADE: nothing dialled 127.0.0.1:{port} -- the VaM under test must be running "
            f"and its plugin's BepInEx [bridge] port must be {port}",
        )
        return

    logs = logs_by_variant(impostor.log.segments(impostor.marks))
    OUT["data"]["log"] = {
        "path": str(log),
        "readable": logs is not None,
        "connectedLines": None
        if logs is None
        else {name: _lines_with(text, CONNECTED_LINE) for name, text in logs.items()},
    }
    for entry in grade(impostor.results, logs):
        OUT["checks"].append(entry)
        verdict = {True: "PASS ", False: "FAIL ", None: "CANNOT-GRADE "}[entry["passed"]]
        say(verdict + entry["check"])

    OUT["ok"] = bool(OUT["checks"]) and all(c["passed"] is True for c in OUT["checks"])


def _reset() -> None:
    OUT.clear()
    OUT.update({"ok": False, "checks": [], "data": {}})


async def main(argv: Sequence[str] | None = None, *, evidence_dir: Path = EVIDENCE) -> int:
    _reset()
    args = parse_args(argv)
    try:
        await run(args)
    except BaseException as exc:  # noqa: BLE001 - a driver must report, never vanish
        import traceback

        OUT["error"] = f"{type(exc).__name__}: {exc}"
        OUT["traceback"] = traceback.format_exc()[-1500:]
        say("ERROR " + OUT["error"])

    if OUT.get("invalid") or OUT.get("error"):
        OUT["ok"] = False
    # The logs were cut down to the plugin's own lines where they were read (logs_by_variant);
    # this is the last line of defence for any log text a later change might add. No test can
    # tell it from no sanitizing today, so it has no sweep mutant (evidence rule 5).
    out_path = write_evidence(sanitize_record(OUT), evidence_dir, utc_stamp())
    for entry in OUT["checks"]:
        verdict = {True: "PASS ", False: "FAIL ", None: "CANNOT-GRADE "}[entry["passed"]]
        print(verdict + entry["check"], flush=True)
    if OUT.get("invalid"):
        print("INVALID: " + str(OUT["invalid"]["reason"]), flush=True)
    say("evidence -> " + str(out_path))
    if OUT.get("error"):
        return 1
    return exit_code(OUT["checks"], invalid=bool(OUT.get("invalid")))


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
