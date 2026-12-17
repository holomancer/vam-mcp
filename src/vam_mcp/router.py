# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""HubRouter -- route an MCP tool call to the correct GATED CoreDispatcher path (P1-17 integration).

The MCP server's ``call_tool`` handler is a flat ``(name, arguments)`` entry point, but each tool
must reach the right safety-composed path in :class:`~vam_mcp.core_tools.CoreDispatcher`:

* ``vam_core_get_param`` / ``vam_core_set_param`` -> ``dispatch`` (audio chokepoint + deny-first
  policy + serial queue);
* ``vam_core_describe_atom`` -> ``describe_atom`` (mandatory narrowing + bounded paging);
* an irreversible op (``vam_core_load_scene`` / ``vam_core_remove_atom``) -> the two-call
  ``preview_irreversible``, and its ``<name>_commit`` twin -> ``commit_irreversible``;
* anything else (a namespaced plugin/adapter tool) -> the generic ``invoke`` (trust opt-in +
  flooring + audio-gating);
* the always-present meta-tools (``vam_list_capabilities`` / ``vam_list_tools`` / ``vam_health`` /
  ``vam_invoke``) -> the pure discovery helpers (``vam_invoke`` forwards to ``invoke``).

Every gated path returns a typed ``VamResponse``; a denial is raised as :class:`HubToolError` so the
MCP layer surfaces it as a tool error (never a silent ok). ``principal`` is the authenticated
session identity (P1-07) and keys commit tokens and the lease; ``client_id`` keys queue fairness.
Pure routing -- unit-testable against the mock transport with zero VaM. ASCII-only.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import logging
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import jsonschema
from jsonschema import Draft202012Validator

from vam_mcp import hub_gate, hub_resources, vpb_load_stats
from vam_mcp.auth import WIRE_PROTOCOL
from vam_mcp.client import HEAP_KEYS
from vam_mcp.content_index import ALL_KINDS, ContentLibrary
from vam_mcp.core_tools import (
    CORE_PROVIDER_ID,
    CORE_TOOLS,
    IRREVERSIBLE_OPS,
    LOOK_FRAMING_ARGS,
    SAVE_LOOK_TOOL,
    STATE_CHANGING_READS,
    CoreDispatcher,
    CoreToolError,
    core_tool_definitions,
    unpublished_refusal,
)
from vam_mcp.errors import D011Category, _is_true, labelled
from vam_mcp.hub_install import ReadOpener
from vam_mcp.lease import (
    LeaseError,
    LeaseLockTimeout,
    LeaseUnreadable,
    Requester,
    lease_path,
    parse_iso,
    read_doc,
    read_doc_strict,
)
from vam_mcp.lease_gate import (
    LEASE_HELD,
    LEFT_BEFORE_CALL,
    LEFT_DURING_ACQUIRE,
    NO_IDENTITY,
    LeaseGate,
    LeaseHeld,
    NoLeaseIdentity,
    SessionLeft,
)
from vam_mcp.link_diagnosis import LinkDiagnosis
from vam_mcp.meta_tools import filter_tools, health, list_capabilities
from vam_mcp.models import PermissionClass, ProviderKind, ToolDefinition, namespace_prefix
from vam_mcp.plugin_trust import PluginTrust, PluginTrustError
from vam_mcp.plugin_update import apply_quietly
from vam_mcp.registry import ProviderRegistry
from vam_mcp.scene_load import SceneLoadTracker
from vam_mcp.tools import merges as _merges
from vam_mcp.tools import records as _records
from vam_mcp.tools import two_call_effects as _two_call_effects
from vam_mcp.transport import TransportError, VamResponse, VamTimeout, VamUnavailable
from vam_mcp.untrusted_text import (
    Scanned,
    attach,
    escaped,
    scan,
    scan_batch_read,
    scan_error,
)
from vam_mcp.vam_benchmark import BENCHMARK_WAIT_DEFAULT_S, find_result, parse_result
from vam_mcp.vam_benchmark import NAMES as BENCHMARK_NAMES
from vam_mcp.vam_benchmark import UNITS as BENCHMARK_UNITS
from vam_mcp.vam_logs import DEFAULT_LINES as LOGS_DEFAULT_LINES
from vam_mcp.vam_logs import MAX_LINES as LOGS_MAX_LINES
from vam_mcp.vam_logs import OUTPUT_BUDGET_CHARS as LOGS_BUDGET_CHARS
from vam_mcp.vam_logs import default_local_low, read_logs
from vam_mcp.vam_memory import MemoryOps, filetime_to_epoch, real_memory_ops
from vam_mcp.vam_memory import reading as memory_reading
from vam_mcp.vam_memory import sample as memory_sample
from vam_mcp.vam_monitor import VamMonitor, validate_limits
from vam_mcp.vam_process import (
    ProcessOps,
    VamProcessError,
    close_vam,
    launch_vam,
    prefs_hash,
    recorded_desktop_launch,
    same_start,
    vam_status,
)
from vam_mcp.vam_process import real_ops as real_process_ops
from vam_mcp.vr_status import VrOps, failed_block, no_streamer, real_vr_ops, vr_block

_COMMIT_SUFFIX = "_commit"

#: P7-05: below this many simulated seconds per real second, waits need saying.
SLOW_SIM_SPEED = 0.9
#: A runtime report older than this (two missed 5 s heartbeats and change) is history.
RUNTIME_STALE_AFTER_S = 12.0
#: How often the VR wait looks for a fresh runtime report (perf request G, review I-2).
VR_HEARTBEAT_POLL_S = 0.1


def _runtime_view(transport: object) -> dict[str, Any]:
    """How fast VaM is running, from the bridge's last heartbeat -- or why that is unknown."""
    status = getattr(transport, "runtime_status", None)
    if not isinstance(status, dict):
        return {
            "available": False,
            "reason": (
                "no runtime status from the bridge: VaM is not connected, or the bridge has "
                "not finished its first one-second measurement."
            ),
        }
    # Review of P7-05: OLD numbers must never read as CURRENT. Heartbeats pause while the link is
    # busy (an agent working), and a stalled main thread stops producing measurements at all.
    if status.get("mainThreadStalled"):
        return {
            "available": True,
            "stale": True,
            "reason": (
                f"VaM's main thread has produced no measurement for "
                f"{status.get('measuredAgoSec', 0):.1f}s -- it is loading or stalled."
            ),
        }
    age = status.get("ageSeconds")
    if isinstance(age, (int, float)) and age > RUNTIME_STALE_AFTER_S:
        last = {k: v for k, v in status.items() if k != "ageSeconds"}
        return {
            "available": True,
            "stale": True,
            "reason": (
                f"the last runtime report is {age:.0f}s old (the bridge reports between calls, "
                "so a busy link sends none); 'last' is history, not the current rate."
            ),
            "last": last,
            "ageSeconds": age,
        }
    view: dict[str, Any] = {"available": True} | status
    speed = status.get("physicsSpeed")
    if isinstance(speed, float) and speed < SLOW_SIM_SPEED:
        focused = status.get("focused")
        focus = "focus unknown" if focused is None else ("focused" if focused else "NOT focused")
        view["warning"] = (
            f"SLOW SIM: physics runs at {round(speed * 100)}% of real time "
            f"({status.get('fps', 0):.0f} fps, {focus}), so settling takes "
            f"~{1 / max(speed, 0.01):.1f}x longer on the wall clock. Use clock:'sim' on "
            "vam_core_watch."
        )
    return view


#: P7-04: said in vam_health. A client caches the tool list it fetched at connect; one that
#: connected before a hub restart, or before the hub declared tools.listChanged, never sees newer
#: tools.
STALE_CATALOGUE_REMEDY = (
    "Your client caches the tool list (and each tool's schema) it fetched when it connected. If a "
    "tool you expect (see docs/TOOLS.md) is not in it, or its arguments look out of date: "
    "vam_list_tools lists the LIVE catalogue, vam_list_tools{name} returns one tool's live input "
    "schema, and vam_invoke{name, arguments} calls it by name. Reconnecting the vam MCP server "
    "refreshes the client's list."
)
DESCRIBE_TOOL = "vam_core_describe_atom"
LIST_ATOMS_TOOL = "vam_core_list_atoms"
CAMERA_TOOL = "vam_core_camera"
#: Pre-launch spec section 3: the camera while the user is in VR; the client's prompt is consent.
CAMERA_VR_TOOL = "vam_core_camera_vr"
#: Pre-launch spec section 3: the user takes VaM for themselves; lapses after a few hours.
HUMAN_LEASE_TOOL = "vam_lease_human"
LIGHT_RIG_TOOL = "vam_core_add_light_rig"
#: G-034: hub-composed; a revert is the recorded change's own tool through the dispatcher.
UNDO_TOOL = "vam_core_undo"
#: Task 13 item 2: hub-handled (the hub copies the file, then sends the bridge op).
AUDIO_IMPORT_TOOL = "vam_core_audio_import"
#: D-045: ONE call (was a two-call irreversible pair); the hub runs it, there is no wire op.
INSTALL_TOOL = "vam_core_install_package"
BATCH_READ_TOOL = "vam_core_batch_read"


def _batch_members(ops: Any) -> list[str]:
    """The tool each batch op is scanned by: its own name, or the member its `mode` resolves to
    (a merged tool), which is the name its direct call is scanned by. An op that does not resolve
    keeps its name; dispatch has already refused a malformed batch before any result exists."""
    members: list[str] = []
    for op in ops if isinstance(ops, list) else []:
        name = str(op.get("tool", "")) if isinstance(op, Mapping) else ""
        args = op.get("arguments") if isinstance(op, Mapping) else None
        if name in _merges.MERGES and isinstance(args, Mapping):
            try:
                resolved = _merges.resolve(name, args)
            except _merges.ModeError:
                resolved = None
            if resolved is not None:
                name = resolved.member
        members.append(name)
    return members


#: The call being routed, as (the tool the agent called, how a refusal names it). Set at the one
#: door, `route_scanned`, and read where a refusal is named (`_labelled_error`), below which a
#: merged call is known only by its member. A context variable, not an argument: vam_invoke
#: re-enters the door for its target, and each entry's value ends with it.
_CALLED: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar(
    "vam_mcp_called", default=None
)


def called_as(name: str, arguments: Mapping[str, Any]) -> tuple[str, str]:
    """(the tool called, how its errors are labelled): a merged tool -- core or VPB -- with the
    mode asked, any other tool by its name (D-073)."""
    from vam_mcp import vpb_adapter

    mode = arguments.get("mode")
    if isinstance(mode, str):
        merge = _merges.MERGES.get(name)
        vpb_modes = (
            vpb_adapter.MODES.get(name.removeprefix("vam_adapter_vpb_"), {})
            if name in vpb_adapter.merged_names()
            else {}
        )
        if (merge is not None and mode in merge.modes) or mode in vpb_modes:
            return name, f"{name} (mode {mode!r})"
    return name, name


def _labelled_error(exc: HubToolError | CoreToolError, dispatched: str) -> Exception:
    """`exc` named as the agent called the tool, keeping its category, details and type."""
    called = _CALLED.get()
    if called is None or getattr(exc, "named", False):
        return exc
    # A commit's refusals are the irreversible op's own, written under the preview's name.
    dispatched = dispatched.removesuffix(_COMMIT_SUFFIX)
    text = labelled(str(exc), called[0], called[1], dispatched)
    if isinstance(exc, HubToolError):
        new = HubToolError(text, exc.category, exc.details)
        new.named = True
        return new
    out = type(exc)(text)
    out.named = True
    return out


def _scanned_error(tool: str, exc: HubToolError) -> HubToolError:
    """A refusal, scanned (pre-launch spec 3b): its message cleaned and marked when it echoes
    hidden or instruction-like text, and its details -- often the bridge's or a plugin's own reply
    -- scanned as that tool's result. Marked scanned, so a vam_invoke wrapping it adds nothing."""
    text, flagged = scan_error(str(exc))
    rows: list[dict[str, Any]] = []
    details = exc.details
    if details is not None:
        found = scan(tool, details)
        details = found.content
        rows = [
            {**r, "path": f"details.{r['path']}" if r["path"] else "details"}
            for r in found.untrusted
        ]
    if flagged:
        rows.insert(
            0,
            {
                "path": "error",
                "source": "the refusal's message",
                "flagged": True,
                "escaped": escaped(str(exc)),
            },
        )
    if rows:
        if isinstance(details, dict):
            # The scan above moved any `untrusted` the source wrote aside: this field is the hub's.
            details = {**details, "untrusted": rows}
        else:
            details = (
                {"value": details, "untrusted": rows}
                if details is not None
                else {"untrusted": rows}
            )
    out = HubToolError(text, exc.category, details)
    out.scanned = True
    return out


class HubToolError(RuntimeError):
    """A routed tool call was denied/failed; the MCP layer maps it to a tool error. ``category`` is
    the D-011 reason when the failure came from a guardrail."""

    def __init__(self, message: str, category: str | None = None, details: Any = None) -> None:
        super().__init__(message)
        self.category = category
        #: The failing op's own content, when it had any. Rendered alongside the message so an
        #: error that names a field actually carries it.
        self.details = details
        #: Set once the external-text scan has cleaned this refusal (spec 3b).
        self.scanned = False
        #: Set once it starts with the name the agent called (D-073), so nothing names it twice.
        self.named = False


def lease_file_error(name: str, exc: LeaseUnreadable | LeaseLockTimeout) -> HubToolError:
    """G-045 / D-064: a lease FILE that stayed unreadable past the retry window, or whose lock
    another writer kept past the lock timeout. `lease_held` because it means what that category
    means everywhere it is known -- the lease stopped this call before VaM, retry -- and the
    evidence says it was the file (`readable: false`) or its lock (`locked: true`), not a holder."""
    evidence: dict[str, Any] = {"retriable": True, "reason": str(exc), "holder": None}
    if isinstance(exc, LeaseUnreadable):
        evidence["readable"] = False
    else:
        evidence["locked"] = True
    return HubToolError(f"{name}: {exc}", LEASE_HELD, evidence)


#: P1-14 (b): the lease-release stop of a motion driver is best effort, and says so when it fails.
log = logging.getLogger(__name__)


#: Phase 5 E-1: ops after which the loaded plugins may differ, so discovery re-sweeps.
PLUGIN_CHANGING_TOOLS: frozenset[str] = frozenset(
    {"vam_core_add_plugin", "vam_core_remove_plugin", "vam_core_reload_plugin"}
)
#: Tools that exist so a client can gate ONE decision by their name -- changing the user's sound,
#: reaching the internet to install, approving a third-party plugin. vam_invoke refuses them, or
#: allowing vam_invoke would silently allow them too (PM-3 review I-1; pre-launch spec section 3).
CLIENT_GATED_TOOLS: frozenset[str] = frozenset(
    {
        "vam_core_audio_output",
        "vam_core_install_package",
        "vam_trust_plugin",
        "vam_core_camera_vr",
        "vam_lease_human",
        # Refusal audit phase 2b (#14): a web page in a VaM browser (the address is in the prompt).
        "vam_core_browser",
        # Update-channel spec 7.3: installing a vam-mcp release (the version is in the prompt).
        "vam_mcp_update",
        # D-080 (owner, 2026-12-03): VPB's irreversible tag edits -- delete a tag or a tag
        # category, merge tags -- "a specific permission that defaults to always ask" (the names
        # are in the prompt). A first-party ADAPTER tool, published only while VPB is bound; the
        # gate is its name either way.
        "vam_adapter_vpb_tag_delete",
    }
)

#: Tools that widen what an agent may do, or move the user: even the "development" permission
#: profile asks before these (review of the plugin approval tools, 2026-11-15).
GRANT_TOOLS: frozenset[str] = frozenset(
    {
        "vam_trust_plugin",
        "vam_core_camera_vr",
        "vam_lease_human",
        "vam_core_browser",
        # It replaces the software that runs in VaM: every profile asks.
        "vam_mcp_update",
    }
)

#: Update-channel spec 7.3: check for, install or roll back a vam-mcp release (`update_apply`).
UPDATE_TOOL = "vam_mcp_update"

#: G-031 (D-079): search and read the VaM Hub website (`hub_resources`). Never touches VaM.
HUB_RESOURCES_TOOL = hub_resources.TOOL

#: Pre-launch spec section 3: approving a plugin by asking the agent. Neither touches VaM, so
#: neither waits on another session's lease.
PLUGIN_LIST_TOOL = "vam_trust_list"
PLUGIN_TRUST_TOOL = "vam_trust_plugin"

#: The irreversible ops (committed via `<op>_commit`) that replace the scene and its plugins.
PLUGIN_CHANGING_COMMITS: frozenset[str] = frozenset({"vam_core_load_scene", "vam_core_restore"})


@dataclass(frozen=True)
class _Caller:
    """Whose call this is, read when it ENTERS the router, before anything is awaited (D5): the
    session the lease acts as (None: no binding), and how many times that session's lease had been
    released by then. The session may leave while the call runs; its run and its undo entry are
    still its own, and a release meanwhile means the release hook fired before the run had an
    owner."""

    owner: str | None
    releases: int


@dataclass
class HubRouter:
    """Routes ``(principal, client_id, name, arguments)`` to the right gated dispatcher path."""

    dispatcher: CoreDispatcher
    registry: ProviderRegistry
    #: P4-14: called with the current connected state to explain a DOWN link. Injected because the
    #: answer is filesystem evidence about the VaM install, which the router has no business knowing
    #: : about; unset means `vam_health` reports the old bare `vam_connected: false` (the transport-
    #: only
    #: tests), so wiring it is the app's job and its absence degrades rather than breaks.
    link_diagnosis: Callable[[bool], LinkDiagnosis] | None = None
    #: P6-09: the VaM lease (docs/lease/SPEC.md). None = no enforcement at all (tests, and any
    #: router built without one); a gate whose file location is unknown enforces nothing but SAYS
    #: so in `vam_health`.
    lease: LeaseGate | None = None
    #: Update-channel spec 7.4.1: `{versions, update}` for `vam_health`, read from files only
    #: (`update_check.health_info`, wired by the runtime). None: `versions` carries the hub's own
    #: version and the protocol, and there is no `update` (tests, and any router built without one).
    update_info: Callable[[], Mapping[str, Any]] | None = None
    #: 1.2 (Task 5, controller ruling 2): is a restart into another attach protocol waiting for
    #: every AI app to disconnect (`shared_hub.RESTART_DETACHED`)? Set by the shared hub's daemon,
    #: which owns that restart, and read by the runtime's `update_info`. None: no daemon (tests,
    #: an in-process hub), so nothing is pending.
    restart_pending: Callable[[], bool] | None = None
    #: G8 of the 1.2.0 live run (D-098): has the shared hub taken a restart request it has not
    #: carried out yet (it restarts into the switched version once idle)? Set by the daemon, read
    #: by the runtime's `update_info` for `update.how`. None: no daemon, so none was asked.
    restart_asked: Callable[[], bool] | None = None
    #: Update-channel spec 7.3: runs `vam_mcp_update` with (arguments, the calling session's lease
    #: requester or None), in a worker thread. Wired by the runtime (`update_apply.hub_runner`:
    #: this hub's bundle and VaM install). None (tests, a router built without one) refuses it.
    update_runner: Callable[[Mapping[str, Any], Requester | None], Mapping[str, Any]] | None = None
    #: G-031 (D-079): reads hub.virtamate.com for `vam_hub_resources` (the consent read opener).
    #: Wired by the runtime; None (tests, the wire probes, any router built without one) refuses
    #: the tool, so nothing but the running hub ever reaches the network.
    hub_reader: ReadOpener | None = None
    #: Built on first use and reused: a cold scan of a large library takes about a minute,
    #: so rebuilding it per call would make discovery unusable.
    #: P1-9: process effects for `vam_process` (None = the real ones). Injected by tests.
    process_ops: ProcessOps | None = None
    #: Spec 2026-11-20: hub-side memory effects for `vam_process memory` and the monitor (None =
    #: the real, Windows ones). Injected by tests.
    memory_ops: MemoryOps | None = None
    #: Perf request G: SteamVR / Virtual Desktop reads for the `vr` block (None = the real ones).
    #: Injected by tests, so a test never reads this PC's SteamVR files.
    vr_ops: VrOps | None = None
    #: How long the wait of a VR launch holds, after ready, for a heartbeat carrying `xr`: the
    #: bridge's heartbeat interval (5 s idle) plus a measurement window and a margin.
    vr_heartbeat_wait_s: float = 8.0
    #: The launch-time monitor (one per hub). Built by `attach_monitor` -- the shared hub passes
    #: its idle HOLD so a running monitor keeps the hub up; built on first use otherwise.
    monitor: VamMonitor | None = None
    #: The TEMP folder Unity writes its crash folders under; None = the user's own (tempfile).
    temp_dir: Path | None = None
    #: G-084: the LocalLow folder Unity writes a player log under; None = the user's own. Injected
    #: by tests, so a test never reads this PC's real player log.
    local_low_dir: Path | None = None
    #: The shared hub's idle HOLD factory: a running monitor (review M6) and an in-flight scene
    #: load (spec 2026-11-20 scene-load-progress) each keep the hub up with it. None = nothing to
    #: hold (tests, a stdio hub).
    hub_hold: Callable[[], Callable[[], None]] | None = None
    #: How long `vam_process status` waits for the bridge's `last_load` while a load is in flight:
    #: VaM may be paging, and a status read must answer regardless.
    load_bridge_timeout_s: float = 2.0
    #: How often `vam_process wait` asks the bridge's `last_load` while it waits on a tracked load
    #: (final review I3): a reply lost without a link drop, or a coroutine that failed after
    #: replying, would otherwise keep the hub "loading" until its listening budget ran out.
    load_reconcile_s: float = 5.0
    #: How often `wait` reads a benchmark launch's log for its result line (seconds).
    benchmark_poll_s: float = 1.0
    #: The wall clock for memory readings and the monitor (epoch seconds). Injected by the probe
    #: hub, so a recorded reading's uptime does not change between runs.
    wall_clock: Callable[[], float] = time.time
    #: Phase 5 E-1: re-sweep for plugin manifests after an op that changes which plugins are
    #: loaded. Wired by the runtime to `PluginDiscovery.sweep`; None (tests) does nothing.
    after_plugins_changed: Callable[[], Awaitable[Any]] | None = None
    #: Pre-launch spec section 3: lists, approves and revokes third-party plugins. Wired by
    #: build_hub; None (a router built without a trust store) refuses both tools.
    plugin_trust: PluginTrust | None = None
    _content_library: ContentLibrary | None = field(default=None, repr=False)
    #: P1-14 (b): the Claude session (or principal) whose `vam_core_motion start` is running, if
    #: any.
    _motion_owner: str | None = field(default=None, repr=False)
    #: Spec 2026-11-20 frame-stats: the session whose `vam_core_frames start` is collecting; its
    #: lease release ends the run, as motion's does (builder-check ruling).
    _frames_owner: str | None = field(default=None, repr=False)
    #: G-045 M1: the loop calls arrive on, so a lease release made in a worker thread can still
    #: schedule the driver stops it owes (`_on_lease_released`). Set by every routed call.
    _loop: asyncio.AbstractEventLoop | None = field(default=None, repr=False)
    #: Fire-and-forget tasks (a cancelled close's give-back), kept referenced until they finish.
    _background: set[asyncio.Future[Any]] = field(default_factory=set, repr=False)

    def __post_init__(self) -> None:
        if self.lease is not None:
            self.lease.on_release = self._on_lease_released
        # Spec 2026-11-20 scene-load-progress (G-029): every load_scene/restore is recorded, and
        # one that outlives its wait detaches into this tracker instead of timing out.
        if self.dispatcher.scene_load is None:
            self.dispatcher.scene_load = SceneLoadTracker(
                now=lambda: self.wall_clock(),
                hold=self._hold_hub,
                end_reading=self._load_end_reading,
            )

    def _hold_hub(self) -> Callable[[], None]:
        return (self.hub_hold or (lambda: lambda: None))()

    def _load_end_reading(self) -> dict[str, Any] | None:
        """One project-A reading of VaM and the system (its OS peaks included), for a scene
        load's end and its progress, or None when the reading fails. Blocking: call it in a
        worker thread."""
        memory = self.memory_ops if self.memory_ops is not None else real_memory_ops()
        try:
            ops = self.process_ops if self.process_ops is not None else real_process_ops()
            return memory_reading(ops.vam_pids(), memory, started=ops.started, now=self.wall_clock)
        except Exception:  # noqa: BLE001 - a reading must never break the load's record
            log.exception("scene load: the memory reading failed")
            return None

    async def _load_view(self) -> dict[str, Any] | None:
        """`vam_process status`'s `load` block (spec 2026-11-20 scene-load-progress): the
        tracker's record; while loading, one memory reading and the bridge's own flags; for a
        `lost` load, the bridge's record of it when VaM still has one."""
        tracker = self.dispatcher.scene_load
        if tracker is None or tracker.view() is None:
            return None
        bridge: dict[str, Any] | str | None = None
        if tracker.in_flight() is not None:
            bridge = await self._bridge_last_load()
            await self._reconcile_load(bridge)
        load = self._with_second_opinion(tracker.view())
        reasons: dict[str, str] = dict(load.pop("reasons", {}) or {})
        if load["state"] == "loading":
            reading = await asyncio.to_thread(self._load_end_reading)
            if reading is not None:
                load["memory"] = reading
            else:
                reasons["memory"] = "no memory reading is available on this hub (Windows only)"
        if load["state"] in ("loading", "lost"):
            if bridge is None:
                bridge = await self._bridge_last_load()
            if isinstance(bridge, str):
                reasons["bridge"] = bridge
            elif load["state"] == "loading":
                load["bridge"] = {
                    "isLoading": _is_true(bridge.get("isLoading")),
                    "loadsCompleted": _int_or_none(bridge.get("loadsCompleted")),
                }
                # Which part of the load the bridge is in (commit/uidSettle/verify/recovery):
                # validation of B could not tell a hung recovery from a slow commit.
                record = bridge.get("lastLoad")
                if (
                    isinstance(record, dict)
                    and record.get("loadId") == load["loadId"]
                    and record.get("phase")
                ):
                    load["bridge"]["phase"] = record["phase"]
            else:
                record = bridge.get("lastLoad")
                if isinstance(record, dict) and record.get("loadId") == load["loadId"]:
                    load["bridgeRecord"] = record
                else:
                    reasons["bridgeRecord"] = "VaM's bridge has no record of this load"
        if load["state"] == "lost":
            note = await asyncio.to_thread(
                self._watchdog_stop_during, tracker.started_utc(), tracker.lost_utc()
            )
            if note is not None:
                load["reason"] = f"{note} ({load.get('reason', '')})"
        if reasons:
            load["reasons"] = reasons
        return load

    #: How long after a load was lost a watchdog stop still counts as its cause (the stop is
    #: written as the link drops; review M4b: a kill minutes later is not the load's cause).
    WATCHDOG_LOSS_WINDOW_S = 30.0

    def _watchdog_stop_during(self, started: datetime | None, lost: datetime | None) -> str | None:
        """Validation of B: a load the watchdog ended read only as a connection reset, while
        lastRun said `stoppedBy: watchdog`. Named when lastRun's stop falls between the load's
        start and shortly after it was lost."""
        if started is None or self.lease is None or self.lease.path is None:
            return None
        try:
            last = read_doc(self.lease.path).get("lastRun")
        except Exception:  # noqa: BLE001 - the view answers without it
            return None
        if not isinstance(last, dict) or last.get("stoppedBy") != "watchdog":
            return None
        closed = parse_iso(last.get("closedUtc"))  # review M4a: tolerant, zone-aware
        if closed is None or closed < started:  # parse_iso: zone-aware, or None
            return None
        if lost is not None and (closed - lost).total_seconds() > self.WATCHDOG_LOSS_WINDOW_S:
            return None
        why = last.get("reason") or "a memory limit"
        return f"the watchdog stopped VaM during the load: {why}"

    async def _reconcile_load(self, bridge: dict[str, Any] | str) -> None:
        """End the tracked load from the bridge's own record when the bridge already ended it
        (final review I3). The record is the bridge's; only a matching loadId counts."""
        tracker = self.dispatcher.scene_load
        load_id = tracker.in_flight() if tracker is not None else None
        if tracker is None or load_id is None or not isinstance(bridge, dict):
            return
        record = bridge.get("lastLoad")
        if not isinstance(record, dict) or record.get("loadId") != load_id:
            return
        if record.get("state") == "done":
            await tracker.finish_with_reading(record.get("result"), load_id=load_id)
        elif record.get("state") == "failed":
            tracker.fail(
                str(record.get("category") or "internal"),
                str(record.get("error") or ""),
                load_id=load_id,
            )

    def _with_second_opinion(self, view: dict[str, Any] | None) -> dict[str, Any]:
        """A done view names VPB's own end point only when that tool is published (review M8)."""
        from vam_mcp import vpb_adapter

        load = dict(view or {})
        if "settleS" in load and self.registry.get_tool(vpb_adapter.LOAD_STATS_TOOL) is not None:
            load["secondOpinion"] = vpb_adapter.LOAD_STATS_TOOL
        return load

    async def _wait_for_load(self, limit: float) -> None:
        """Wait on the tracked load, asking the bridge every `load_reconcile_s` (I3)."""
        tracker = self.dispatcher.scene_load
        assert tracker is not None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + limit
        while tracker.in_flight() is not None:
            left = deadline - loop.time()
            if left <= 0:
                return
            if await tracker.wait_done(min(left, self.load_reconcile_s)):
                return
            await self._reconcile_load(await self._bridge_last_load())

    async def _bridge_last_load(self) -> dict[str, Any] | str:
        """The bridge's `last_load` (a READ, sent outside the lane: a status read must answer while
        a load runs), or why it could not be read."""
        transport = self.dispatcher.transport
        if not transport.connected:
            return "VaM is not connected"
        try:
            res = await transport.call("last_load", {}, timeout=self.load_bridge_timeout_s)
        except Exception:  # noqa: BLE001 - VaM may be paging; the status still answers
            return (
                f"VaM did not answer within {self.load_bridge_timeout_s:g} s (it may be paging, "
                "or the link dropped)"
            )
        if not res.ok or not isinstance(res.content, dict):
            return f"VaM's bridge could not report it ({res.error or 'no record'})"
        return res.content

    def _session_key(self, principal: str) -> str | None:
        """The session id the LEASE acts as for `principal`, or None when it has no binding (its
        session's last connection closed: D5). G-046 (3): the release hook fires with that id, so
        a motion or frames owner keyed by the bare principal was never matched. Read it BEFORE a
        call's awaits: after them the principal may have left."""
        if self.lease is not None:
            return self.lease.identity_of(principal)
        return principal

    def _on_lease_released(self, session: str) -> None:
        """Review finding 1: a driver must not outlive the lease of the session that started
        it -- another session can take VaM the moment it is released. The stop says
        `lease-released`, which the bridge never restores (the body may be someone else's now).
        Scheduled, not awaited: the release paths are synchronous. A frames run (spec 2026-11-20
        frame-stats) ends the same way: its segment hooks sit in another plugin's callbacks and
        must not outlive their owner.

        G-045: lease file work runs in worker threads (a read can wait out a replace window), so a
        release can fire this off the loop. The owners are loop state that other calls change
        meanwhile, so then the WHOLE hook is handed to the hub's loop (recorded as calls arrive),
        never read-then-cleared from the worker."""
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            hub_loop = self._loop
            if hub_loop is not None and not hub_loop.is_closed():
                with contextlib.suppress(RuntimeError):  # closed meanwhile: nothing left to stop
                    hub_loop.call_soon_threadsafe(self._on_lease_released, session)
                    return
            loop = None  # no loop (a test, or the hub is gone): clear the owners, nothing to stop
        stops: list[str] = []
        if self._motion_owner is not None and self._motion_owner == session:
            self._motion_owner = None
            stops.append("motion")
        if self._frames_owner is not None and self._frames_owner == session:
            self._frames_owner = None
            stops.append("frames")
        if loop is None:
            return
        for op in stops:
            loop.create_task(self._stop_for_lease(op))

    def _caller_of(self, principal: str) -> _Caller:
        """`principal`'s `_Caller`, as it is now. Read it before a call's first await."""
        owner = self._session_key(principal)
        releases = (
            self.lease.releases_of(owner) if self.lease is not None and owner is not None else 0
        )
        return _Caller(owner, releases)

    def _stop_if_released_meanwhile(self, caller: _Caller) -> None:
        """D5: a run whose session's lease was RELEASED while its start ran (its last proxy left,
        or another of its proxies released it). The release hook fired then, before the run had
        an owner to stop, so it is fired again now that it has one -- even if the session has
        reattached since: its lease went, and another session may hold VaM. Not on the hub's own
        close (G-022) or with another proxy still carrying the session: neither releases."""
        owner = caller.owner
        if (
            self.lease is not None
            and owner is not None
            and self.lease.releases_of(owner) != caller.releases
        ):
            self._on_lease_released(owner)

    async def _stop_for_lease(self, op: str) -> None:
        try:
            await self.dispatcher.transport.call(
                op, {"mode": "stop", "reason": "lease-released"}, timeout=5.0
            )
        except Exception as exc:  # noqa: BLE001 -- best effort; each run's own cap still bounds it
            log.warning("VaM MCP: could not stop %s on lease release: %s", op, exc)

    def _check_registry_tool(self, name: str, arguments: Mapping[str, Any]) -> None:
        """Schema-check a first-party REGISTRY tool (the hub surface has its own P0-11 check)."""
        if name in _hub_tool_names():
            return
        tool = self.registry.get_tool(name)
        if tool is not None:
            check_registry_arguments(tool, arguments)

    def is_tool_visible(self, tool: ToolDefinition) -> bool:
        """Whether a tool may appear in the published catalog at all.

        A third-party tool is HIDDEN until its plugin is opted in. This is not cosmetic: a
        manifest's ``title``/``description`` is attacker-controlled text, and publishing it puts
        that text directly into the agent's context. Listing an un-opted-in plugin would therefore
        hand any plugin an injection surface that needs NO human approval -- which is exactly what
        ``manifest.parse_manifest`` already quarantines imperative text for. Off-by-default has to
        mean invisible, not merely uncallable, or the opt-in gates the call while the description
        has already been read.

        (It also makes the shipped author docs true: ``examples/README.md`` has always said a tool
        appears "once a human has opted your package in", while the code listed it immediately.)
        """
        if tool.kind is not ProviderKind.PLUGIN:
            return True  # first-party is always visible
        trust = self.dispatcher.trust
        if trust is None:
            return False  # no trust store configured => nothing third-party is trusted
        hash_fn = self.dispatcher.provider_content_hash
        content_hash = hash_fn(tool.provider_id) if hash_fn is not None else ""
        # Phase 5 E-2: a grant names the provider's SUBJECT (its package), so one grant covers
        # every host of it; the hash binds the declared tools, not the version (D-082).
        return trust.is_opted_in(self.registry.subject_of(tool.provider_id), content_hash)

    def visible_tools(self) -> list[ToolDefinition]:
        return [t for t in self.registry.list_tools() if self.is_tool_visible(t)]

    def published_tools(self) -> list[ToolDefinition]:
        """EXACTLY what ``tools/list`` publishes: the always-present hub surface + opted-in
        registry tools. The one source for tools/list, vam_list_tools and vam_health's counts --
        live finding F1: the core tools live in hub_tool_definitions, NOT the registry, so a
        registry-only listing read 0 tools on a real hub."""
        always = hub_tool_definitions()
        names = {d.name for d in always}
        return [*always, *(self._titled(t) for t in self.visible_tools() if t.name not in names)]

    def _titled(self, tool: ToolDefinition) -> ToolDefinition:
        """A plugin's tool, titled after the plugin ("EchoTools: Echo"; owner, 2026-12-11), so a
        client's settings and prompts say which plugin it belongs to. Only what is PUBLISHED: the
        registry keeps the plugin's own title, which is what its grant hash covers."""
        name = self.registry.name_of(tool.provider_id) if tool.kind is ProviderKind.PLUGIN else ""
        if not name:
            return tool
        local = tool.name.removeprefix(namespace_prefix(tool.kind, tool.provider_id))
        return replace(tool, title=f"{name}: {tool.title or local}")

    async def route(
        self,
        principal: str,
        client_id: str,
        name: str,
        arguments: dict[str, Any],
    ) -> Any:
        """Dispatch a call; return its content, SCANNED (pre-launch spec 3b), or raise
        :class:`HubToolError` on a denial. A dict result carries its provenance in `untrusted`."""
        return attach(await self.route_scanned(principal, client_id, name, arguments))

    async def route_scanned(
        self,
        principal: str,
        client_id: str,
        name: str,
        arguments: dict[str, Any],
    ) -> Scanned:
        """`route`, with the provenance rows kept apart: the MCP layer carries them beside a
        non-dict result (get_param's bare value) in the structured content.

        THE ONE SCAN POINT. Every path reaches a tool through here -- the MCP server, vam_invoke
        re-entering for its target, the wire-fixture probes -- so every external text a tool
        returns is scanned by that tool's row in untrusted_text.TOOL_TEXT, and so is a refusal's
        message (bridge exceptions echo external names)."""
        # Task 10 (spec 6b): a MERGED tool resolves here, to the member its `mode` names, so every
        # name-keyed rule below (and the scan) sees the member. A member's own name is refused.
        # Every refusal in this block is scanned too: it can echo the caller's name or arguments.
        try:
            self._refuse_unbound_vpb(name)
            self._refuse_unpublished(name)
            self._refuse_untrusted(name)
            if name == "vam_invoke":
                self._check_invoke_target(arguments)
            # No check against the merged schema here: it is the looser UNION of the modes'; the
            # member's own schema checks the resolved call in _route_raw (_hub_validators).
            resolved = _merges.resolve(name, arguments)
        except _merges.ModeError as exc:
            bad_mode = HubToolError(str(exc), D011Category.BAD_REQUEST.value)
            raise _scanned_error(name, bad_mode) from exc
        except HubToolError as exc:
            raise _scanned_error(name, exc) from exc
        # D-073: every refusal below names the tool as the agent called it (`_unwrap`, and
        # `_route_scanned_resolved` for the hub's own), whatever record it dispatched to.
        entered = _CALLED.set(called_as(name, arguments))
        try:
            if resolved is not None:
                return await self._route_scanned_resolved(
                    principal, client_id, resolved.member, resolved.arguments
                )
            return await self._route_scanned_resolved(principal, client_id, name, arguments)
        finally:
            _CALLED.reset(entered)

    def _refuse_unpublished(self, name: str) -> None:
        """SECURITY (pre-release cleanup A, D1). A name the hub does not publish is NOT FOUND,
        before the lease is considered. A merged tool's MEMBERS are such names: each is a core
        record the dispatcher would run, so this is what keeps an agent from calling one past the
        client's permission for the merged tool (D-048).

        The REGISTRY, not `published_tools()`: a plugin tool the user has not approved is hidden,
        and must still get its trust denial. And here, not in `_needs_lease`: that is asked about
        the member a merged call RESOLVED to, so it must stay fail-closed for every such name.
        """
        if name not in _hub_tool_names() and self.registry.get_tool(name) is None:
            raise HubToolError(unpublished_refusal(name), D011Category.NOT_FOUND.value)

    def _refuse_untrusted(self, name: str) -> None:
        """SECURITY (G-060). A plugin tool the user has not approved gets its trust denial before
        the lease: `_needs_lease` fails closed for it, so with another session holding the lease
        the caller was told lease_held (and retried), and with it free the call took it."""
        if name in _hub_tool_names():
            return
        denied = self.dispatcher.trust_denial(name)
        if denied is not None:
            # Before the door, so named here, as the door names every other refusal (D-073). A
            # plugin tool is never merged: no mode to label.
            self._unwrap(denied, name, called_as(name, {}))

    def _check_invoke_target(self, arguments: Mapping[str, Any]) -> None:
        """Everything vam_invoke can refuse about its TARGET without VaM, before the lease: a call
        that cannot run must not take the lease or queue for it (D1, D2). vam_invoke's OWN malformed
        arguments are left to its schema, in `_route_raw`, also before the lease."""
        target = arguments.get("name")
        if not isinstance(target, str):
            return
        # Whatever `arguments` is: what may never run must not depend on the rest being well formed.
        self._refuse_invoke_target(target)
        inner = arguments.get("arguments", {})
        if isinstance(inner, Mapping):
            self._check_target_arguments(target, inner)

    def _refuse_invoke_target(self, target: str) -> None:
        """SECURITY. The names vam_invoke never runs, whatever the arguments. Asked twice: before
        the lease (`_check_invoke_target`), and again in the branch that executes, so that no path
        into that branch can run one."""
        # PM-3 review I-1 (D-048): a tool that exists so a CLIENT can gate one decision by its
        # NAME (Claude Code gates by name only) is not reachable by another name, or a deny on
        # it would be walked around through vam_invoke. First: its arguments never matter -- nor
        # whether it is bound right now (D-080's VPB delete): a gated name is never invoked.
        if target in CLIENT_GATED_TOOLS:
            raise HubToolError(
                f"vam_invoke: {target} must be called directly, by its own name, so your MCP "
                "client's permission setting for it applies (D-048). If your client's tool "
                "list lacks it, reconnect the vam server to refresh the list.",
                D011Category.PERMISSION_DENIED.value,
            )
        if target == "vam_invoke":
            raise HubToolError(f"no such tool: {target!r}", D011Category.NOT_FOUND.value)
        self._refuse_unbound_vpb(target)
        self._refuse_unpublished(target)
        self._refuse_untrusted(target)

    def _check_target_arguments(self, target: str, arguments: Mapping[str, Any]) -> None:
        """A vam_invoke target's arguments against its own schema (a merged tool's: its mode, and
        that mode's member's), refused as the direct call refuses them. A third-party plugin's
        schema is never compiled as declared (`check_registry_arguments`)."""
        try:
            resolved = _merges.resolve(target, arguments)
        except _merges.ModeError as exc:
            raise HubToolError(str(exc), D011Category.BAD_REQUEST.value) from exc
        if resolved is None:
            error = hub_argument_error(target, arguments)
        else:
            error = hub_argument_error(resolved.member, resolved.arguments)
            if error is not None:
                # Checked as the member, named as the agent called it (D-073).
                error = labelled(error, *called_as(target, arguments), resolved.member)
        if error is not None:
            raise HubToolError(error, D011Category.BAD_REQUEST.value)
        self._check_registry_tool(target, arguments)

    def _refuse_unbound_vpb(self, name: str) -> None:
        """A merged VPB tool called while VPB is not bound is NOT FOUND, before the lease: as an
        unknown name it would count as a write and queue for, or take, the lease (review of Task
        10 step 10, I-2)."""
        from vam_mcp import vpb_adapter

        if name in vpb_adapter.merged_names() and self.registry.get_tool(name) is None:
            raise HubToolError(vpb_adapter.unbound_refusal(name), D011Category.NOT_FOUND.value)

    async def _route_scanned_resolved(
        self,
        principal: str,
        client_id: str,
        name: str,
        arguments: dict[str, Any],
    ) -> Scanned:
        """`route_scanned` once a merged tool has been resolved to its member."""
        try:
            try:
                content = await self._route_raw(principal, client_id, name, arguments)
            except (LeaseUnreadable, LeaseLockTimeout) as exc:
                # G-045 / D-064: the gate's acquire, the lease tools and a wait all read the lease;
                # one that stayed unreadable (or locked) refuses here, retriably, nothing sent.
                raise lease_file_error(name, exc) from exc
            except CoreToolError as exc:
                raise _labelled_error(exc, name) from exc
        except HubToolError as exc:
            if getattr(exc, "scanned", False):
                raise  # vam_invoke: already scanned (and named) as the tool it invoked
            labelled_exc = _labelled_error(exc, name)
            assert isinstance(labelled_exc, HubToolError)
            raise _scanned_error(name, labelled_exc) from exc
        if isinstance(content, Scanned):
            return content  # vam_invoke: scanned as the tool it invoked
        if name == BATCH_READ_TOOL:
            # Final security review I2: each member's content meets ITS tool's row.
            return scan_batch_read(content, _batch_members(arguments.get("ops")))
        return scan(name, content)

    async def _route_raw(
        self,
        principal: str,
        client_id: str,
        name: str,
        arguments: dict[str, Any],
    ) -> Any:
        """Dispatch a call; return its raw content, or raise :class:`HubToolError` on a denial."""
        self._loop = asyncio.get_running_loop()
        # D5: whose call this is, fixed BEFORE anything is awaited. The session may leave while the
        # call runs; its run, its undo entry and a lease it took are still its own.
        caller = self._caller_of(principal)
        owner = caller.owner
        # P0-11: schema-check every first-party call HERE, the chokepoint a direct call and a
        # vam_invoke (which re-enters route for hub tools) both pass through.
        _check_hub_arguments(name, arguments)
        self._check_registry_tool(name, arguments)
        if name == PLUGIN_TRUST_TOOL and arguments.get("mode") == "clear_quarantine":
            return await self._clear_quarantine(name)
        if name in (PLUGIN_LIST_TOOL, PLUGIN_TRUST_TOOL):
            return self._plugin_trust_tool(name, arguments)
        if name == UPDATE_TOOL:
            # Before the lease gate: the plugin swap takes the lease itself, only while VaM is
            # closed, and a check or an apply never waits on another session's lease.
            return await self._update_tool(principal, arguments)
        if name == HUMAN_LEASE_TOOL:
            # Before the lease gate: the user outranks every agent, so this never waits on one.
            if self.lease is None:
                raise HubToolError(f"{name}: this hub has no lease to set")
            hours = arguments.get("hours")
            try:
                # Every lease call that reads the file runs in a worker thread: a read that waits
                # out the replace window must not stall every session on this loop (G-045 M1).
                return await asyncio.to_thread(
                    self.lease.set_human,
                    str(arguments.get("state")) == "on",
                    label=str(arguments.get("label", "")),
                    hours=float(hours) if hours is not None else None,
                )
            except ValueError as exc:
                raise HubToolError(str(exc), category="bad_request") from exc
        if name == HUB_RESOURCES_TOOL:
            # G-031 (D-079): the Hub website, never VaM. Before the lease gate on purpose: it
            # reads neither VaM nor the lease file (not even the heartbeat other reads refresh).
            scope = self.dispatcher.write_scope
            gate = await hub_gate.refusal(
                self.dispatcher.transport,
                scope.vam_root if scope is not None else None,
                hub_gate.READ_HUB,
            )
            if gate is not None:  # D-086: VaM's own "Enable Hub" switch is off
                raise HubToolError(gate, D011Category.PRECONDITION_FAILED.value)
            return await asyncio.to_thread(self._hub_resources_tool, arguments)
        if name == "vam_process" and arguments.get("mode") == "logs":
            # G-084 (D-077): log FILES, for the VaM that is closed or crashed. Before the lease
            # gate on purpose: it reads neither VaM nor the lease file (not even a heartbeat).
            return await asyncio.to_thread(self._logs_tool, arguments)
        if self.lease is not None:
            if name == "vam_lease":
                try:
                    return await self._lease_tool(self.lease, principal, arguments)
                except ValueError as exc:
                    raise HubToolError(str(exc)) from exc
            # P6-09: the lease is checked BEFORE anything reaches VaM, and a call that does not
            # need it still refreshes the holder's heartbeat (SPEC: every op, reads included).
            if self._needs_lease(name, arguments):
                one_shot = name == "vam_process" and str(arguments.get("mode", "status")) == "close"
                # The identity the acquire acts as, fixed on entry (`owner`): the give-back names
                # the same one even if this principal unbinds while the call runs (re-review M4).
                session = owner
                try:
                    taken = await self._require_lease(
                        self.lease, principal, session, one_shot=one_shot
                    )
                except LeaseHeld as exc:
                    raise HubToolError(str(exc), LEASE_HELD, exc.evidence) from exc
                except (SessionLeft, NoLeaseIdentity) as exc:
                    raise HubToolError(str(exc), D011Category.PRECONDITION_FAILED.value) from exc
                if taken and one_shot:
                    # A close is one-shot: afterwards there is no VaM left to protect, so a lease
                    # it took implicitly goes back when the call ends, done or refused (peer
                    # finding 2026-11-20). One the session held before is kept.
                    try:
                        return await self._process_tool_async(principal, arguments)
                    finally:
                        await asyncio.to_thread(self.lease.give_back, principal, session)
            else:
                await asyncio.to_thread(self.lease.touch, principal)
        if name == "vam_process":
            if str(arguments.get("mode", "status")) == "wait":
                return await self._wait_for_vam(principal, client_id, arguments)
            if str(arguments.get("mode", "status")) == "memory":
                return await self._memory_tool(arguments)
            return await self._process_tool_async(principal, arguments)
        # --- always-present meta-tools (read-only discovery + the generic invoke) ---
        if name == "vam_list_capabilities":
            kw = _opt_str(arguments.get("keyword"))
            return [
                asdict(c) | {"kind": c.kind.value}
                for c in list_capabilities(self.registry, keyword=kw)
            ]
        if name == "vam_list_tools":
            # The SAME list tools/list publishes (an un-opted-in plugin is invisible here too).
            published = self.published_tools()
            if "name" in arguments:
                # ONE tool, exactly. Keyed on PRESENCE, not truthiness: a blank name used to fall
                # back to the full listing. Any name that is not a published tool's (blank,
                # non-string, hidden) is refused by the match below; filters alongside a name
                # would silently change what was asked, so they are refused too.
                one = arguments["name"]
                if "provider" in arguments or "keyword" in arguments:
                    raise HubToolError(
                        "vam_list_tools: 'name' looks up ONE tool; drop 'provider'/'keyword'"
                    )
                match = [t for t in published if t.name == one]
                if not match:
                    raise HubToolError(unpublished_refusal(one))
                return [_tool_info_dict(match[0]) | {"input_schema": match[0].input_schema}]
            return [
                _tool_info_dict(t)
                for t in filter_tools(
                    published,
                    provider=_opt_str(arguments.get("provider")),
                    keyword=_opt_str(arguments.get("keyword")),
                )
            ]
        if name == "vam_health":
            connected = self.dispatcher.transport.connected
            h = health(
                self.registry,
                self.dispatcher.transport,
                # Only diagnosed when DOWN: there is nothing to explain about a working link, and
                # the
                # checks read the filesystem.
                diagnosis=(
                    self.link_diagnosis(connected)
                    if self.link_diagnosis is not None and not connected
                    else None
                ),
            )
            out = asdict(h) | {"capability_level": h.capability_level.value}
            # P7-04: the hub cannot see a client's cached tool list, so it always says how many
            # tools are live and how to reach one the client's list lacks. Counted from what is
            # PUBLISHED (F1): the registry alone holds no core tools and does hold hidden ones.
            n_published = len(self.published_tools())
            out["tool_count"] = n_published
            out["catalogue"] = {
                "published": n_published,
                "if_a_tool_is_missing": STALE_CATALOGUE_REMEDY,
            }
            out["runtime"] = _runtime_view(self.dispatcher.transport)
            tracker = self.dispatcher.scene_load
            if tracker is not None and tracker.in_flight() is not None:
                out["load"] = tracker.summary()
            if self.lease is not None:
                out["lease"] = await asyncio.to_thread(self.lease.status, principal)
            # Update-channel spec 7.4.1: `versions` always, `update` only when something is
            # behind. Two file reads in a worker thread; never the network.
            if self.update_info is not None:
                info = await asyncio.to_thread(self.update_info)
                out["versions"] = dict(info["versions"])
                if info.get("update"):
                    out["update"] = dict(info["update"])
                # A staged plugin update, or one VaM started without loading (with the rollback).
                if info.get("plugin_update"):
                    out["plugin_update"] = dict(info["plugin_update"])
                # 1.2 spec A7: what auto-update did and why, while it is on or has done anything
                # (`auto_update.health_view`). Beside `update`, whose `auto_update` boolean stays.
                if info.get("auto_update"):
                    out["auto_update"] = dict(info["auto_update"])
            else:
                import vam_mcp

                out["versions"] = {
                    "hub": vam_mcp.__version__,
                    "plugin_installed": None,
                    "plugin_running": None,
                    "protocol": WIRE_PROTOCOL,
                }
            return out
        # --- content discovery: HEADLESS, and deliberately so ---
        # These read .var archives on disk, never the bridge, so an agent can search the library
        # and plan a scene with VaM CLOSED. They also see content VaM has not registered, which is
        # the point: unregistered content is exactly what mount_package exists to reach, so an
        # in-VaM enumeration would be blind to the very items that need finding.
        # A scan walks the library on disk, so it runs in a worker thread: the shared hub keeps
        # serving every other session meanwhile (review, Task 7).
        if name == "vam_find_content":
            return await asyncio.to_thread(self._find_content, arguments)
        if name == "vam_describe_package":
            return await asyncio.to_thread(self._describe_package, arguments)
        if name == "vam_invoke":
            target = arguments.get("name")
            if not isinstance(target, str) or not target.strip():
                raise HubToolError("vam_invoke requires a 'name' string argument")
            self._refuse_invoke_target(target)
            inner = arguments.get("arguments", {})
            inner = dict(inner) if isinstance(inner, dict) else {}
            # A published HUB tool goes down the exact path a direct call takes (live batch finding
            # B2: the bespoke hub tools -- camera, light rig, batch_read -- were "no such tool"
            # here, because the dispatcher's invoke knows only CORE_TOOLS and the registry). This
            # is the path a STALE client depends on, so it must reach everything published.
            if target in _hub_tool_names():  # never vam_invoke itself: refused just above
                return await self.route_scanned(principal, client_id, target, inner)
            self._check_registry_tool(target, inner)
            # Scanned as the TARGET (a third-party plugin's tool, an adapter's): vam_invoke's own
            # row does not rescan, so its result must arrive already scanned.
            return scan(
                target,
                self._unwrap(
                    await self._invoke_registry_tool(principal, client_id, target, inner),
                    target,
                    called_as(target, inner),
                ),
            )

        # --- gated dispatcher paths ---
        return self._unwrap(
            await self._dispatch(principal, client_id, name, arguments, caller=caller), name
        )

    def _desktop_launch_recorded(self) -> bool:
        """Refusal audit phase 6a (#55): is the running VaM the one vam_process launched with
        -vrmode None? Asked by the camera tools only when VaM's own VR probe gives no answer."""
        scope = self.dispatcher.write_scope
        if scope is None:
            return False
        lease_file = (
            self.lease.path
            if self.lease is not None and self.lease.path
            else lease_path(scope.vam_root)
        )
        ops = self.process_ops if self.process_ops is not None else real_process_ops()
        try:
            return recorded_desktop_launch(lease_file, ops)
        except LeaseUnreadable:
            raise  # still no evidence, but the camera says why (G-045 review n6)
        except Exception:  # noqa: BLE001 - any other failure is no evidence
            return False

    def _temp_dir(self) -> Path:
        return self.temp_dir if self.temp_dir is not None else Path(tempfile.gettempdir())

    def _monitor(self) -> VamMonitor:
        """The hub's monitor, built on first use when the shared hub did not attach one -- with
        the hub's hold when it has one (review M6)."""
        if self.monitor is None:
            self.attach_monitor(self.hub_hold or (lambda: lambda: None), resume=False)
        if self.monitor is None:
            raise HubToolError(
                "vam_process: the monitor needs a known VaM install",
                "precondition_failed",
            )
        return self.monitor

    def attach_monitor(
        self, hold: Callable[[], Callable[[], None]], *, resume: bool = True
    ) -> VamMonitor | None:
        """Build the launch-time monitor with the shared hub's idle HOLD, and resume it from the
        lease (a hub that restarted mid-run). None when no VaM install is known. A monitor already
        attached is cancelled first (review M6)."""
        self.hub_hold = hold
        if self.monitor is not None:
            self.monitor.cancel()
            self.monitor = None
        scope = self.dispatcher.write_scope
        if scope is None:
            return None
        lease_file = (
            self.lease.path
            if self.lease is not None and self.lease.path
            else lease_path(scope.vam_root)
        )
        self.monitor = VamMonitor(
            vam_root=scope.vam_root,
            lease_file=lease_file,
            memory=self.memory_ops if self.memory_ops is not None else real_memory_ops(),
            process=self.process_ops if self.process_ops is not None else real_process_ops(),
            now=self.wall_clock,
            sleep=asyncio.sleep,
            hold=hold,
            temp_dir=self._temp_dir(),
        )
        if resume:
            try:
                self.monitor.resume()
            except Exception:  # noqa: BLE001 - an unreadable lease must not stop the hub starting
                log.exception("could not resume the VaM monitor from the lease")
        return self.monitor

    async def detach_monitor(self) -> None:
        if self.monitor is not None:
            await self.monitor.stop()

    def _monitor_of_record(
        self, lease_file: Path
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The monitor's (summary, detail), only when it is OF the run the lease records."""
        if self.monitor is None:
            return None, None
        record = read_doc(lease_file).get("vam")
        if not isinstance(record, Mapping):
            return None, None
        pid, started = record.get("pid"), record.get("started")
        return self.monitor.summary_for(pid, started), self.monitor.detail_for(pid, started)

    async def _memory_tool(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """`vam_process {mode: "memory"}` (spec 2026-11-20): read through the OS, hub-side, so it
        works while VaM is hung; never queued on the VaM lane, never the lease."""
        ops = self.process_ops if self.process_ops is not None else real_process_ops()
        memory = self.memory_ops if self.memory_ops is not None else real_memory_ops()
        out = await self._memory_figures(ops, memory, arguments)
        unity, why = _unity_figures(self.dispatcher.transport)
        if unity is not None:
            out["unity"] = unity
        else:
            out.setdefault("unreadable", []).append("unity")
            out.setdefault("reasons", {})["unity"] = why
        return out

    async def _memory_figures(
        self, ops: ProcessOps, memory: MemoryOps, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            if arguments.get("seconds") is None:
                # Off the event loop (review I4): a process snapshot and the OS counters can stall
                # under exactly the memory pressure this reads.
                return await asyncio.to_thread(
                    lambda: memory_reading(
                        ops.vam_pids(), memory, started=ops.started, now=self.wall_clock
                    )
                )
            return await memory_sample(
                ops.vam_pids,
                memory,
                started=ops.started,
                now=self.wall_clock,
                sleep=asyncio.sleep,
                seconds=float(arguments["seconds"]),
                hz=float(arguments.get("hz", 1.0)),
            )
        except ValueError as exc:
            raise HubToolError(f"vam_process memory: {exc}", "bad_request") from exc
        except (VamProcessError, RuntimeError, OSError) as exc:
            raise HubToolError(f"vam_process memory: {exc}", "precondition_failed") from exc

    def _logs_tool(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """`vam_process {mode: "logs"}` (G-084, D-077): the last run's log files, read-only, from
        the VaM root the hub was configured with -- never from an argument."""
        scope = self.dispatcher.write_scope
        if scope is None:
            raise HubToolError(
                "vam_process logs: no VaM install is known to this hub, so it cannot tell where "
                "VaM's log files are (set VAM_MCP_VAM_ROOT)",
                "precondition_failed",
            )
        local_low = self.local_low_dir if self.local_low_dir is not None else default_local_low()
        try:
            return read_logs(
                scope.vam_root, local_low, limit=arguments.get("limit", LOGS_DEFAULT_LINES)
            )
        except ValueError as exc:
            raise HubToolError(f"vam_process logs: {exc}", "bad_request") from exc

    async def _process_tool_async(
        self, principal: str, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Launch and close run in a worker thread (review I4: lease locks, taskkill, kill-confirm
        sleeps and log copies must not freeze every session). The monitor is made sure of BEFORE a
        launch (review M7) and resumed on the event loop after it."""
        mode = str(arguments.get("mode", "status"))
        wants_monitor = mode == "launch" and arguments.get("monitor") is not None
        if wants_monitor:
            self._monitor()  # refuses (precondition_failed) BEFORE VaM starts
        out = await asyncio.to_thread(self._process_tool, principal, arguments)
        if mode == "launch" and self.dispatcher.scene_load is not None:
            self.dispatcher.scene_load.forget()  # a new VaM: the previous one's load is not its
        if mode == "close" and self.dispatcher.scene_load is not None:
            # Perf validation of d60e35bb: a closed VaM's load went on showing in status with
            # nothing saying it belonged to a VaM that is gone. The load goes with its VaM. Every
            # close that RETURNS leaves no VaM of this session's behind -- closed: None is a VaM
            # that had already exited (its crash is in lastRun); a refused close raises before
            # this line and keeps the load.
            self.dispatcher.scene_load.forget()
        if mode == "status":
            load = await self._load_view()
            if load is not None:
                out["load"] = load
        if wants_monitor and isinstance(out.get("monitor"), dict):
            try:
                monitor = self._monitor()
                # The read off the loop (G-045 M1); resume itself must run on it (it makes a task).
                doc = await asyncio.to_thread(read_doc_strict, monitor.lease_file)
                out["monitor"]["active"] = monitor.resume(fresh=True, doc=doc)
            except Exception as exc:  # noqa: BLE001 - VaM is running: say so, never an error
                out["monitor"]["active"] = False
                out["monitor"]["reason"] = f"the monitor could not start: {exc}"
        return out

    def _process_tool(self, principal: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """`vam_process` (P1-9, D-040): the CLI's launch/close/status, as one tool.

        The SAME functions `vam-mcp vam ...` calls, so their rules hold unchanged: no second
        instance, close only what this session launched, never under another session's lease.
        The VaM root comes from the configured write scope -- never from an argument.
        """
        mode = str(arguments.get("mode", "status"))
        scope = self.dispatcher.write_scope
        if scope is None:
            raise HubToolError(
                "vam_process: no VaM install is known to this hub (set VAM_MCP_VAM_ROOT)",
                "precondition_failed",
            )
        root = scope.vam_root
        lease_file = (
            self.lease.path if self.lease is not None and self.lease.path else lease_path(root)
        )
        ops = self.process_ops if self.process_ops is not None else real_process_ops()
        try:
            if mode == "status":
                status = vam_status(lease_file, ops)
                # Review M3: only the monitor OF the run the lease records; a past run's figures are
                # in lastRun, never shown as the current VaM's.
                record = status.get("vam") or {}
                if self.monitor is not None and self.monitor.current_run() == (
                    record.get("pid"),
                    record.get("started"),
                ):
                    status["monitor"] = _monitor_view(self.monitor.state())
                status["vr"] = self._vr_block()
                return status
            gate = self.lease
            who = gate.requester_of(principal) if gate is not None else None
            session = who.session if who is not None else None
            if gate is None or who is None or not session:
                raise HubToolError(
                    f"vam_process {mode}: this session has no identity, so its launch could not "
                    "be recorded or matched by a later close",
                    "precondition_failed",
                )
            if mode == "launch":
                if arguments.get("benchmark") and (arguments.get("path") or arguments.get("vr")):
                    raise HubToolError(
                        "vam_process launch: 'benchmark' goes alone -- no 'path' (the benchmark IS "
                        "the scene) and no 'vr' (its .bat runs desktop mode)",
                        D011Category.BAD_REQUEST.value,
                    )
                scene = arguments.get("path")
                monitor = arguments.get("monitor")
                limits: dict[str, float] | None = None
                if monitor is not None:
                    if not isinstance(monitor, Mapping):
                        raise HubToolError("vam_process launch: 'monitor' must be an object")
                    try:
                        limits = validate_limits(monitor)
                    except ValueError as exc:
                        raise HubToolError(f"vam_process launch: {exc}", "bad_request") from exc
                # Perf request G, builder ruling 1: VaM starts SteamVR itself seconds after the
                # spawn, so a VR launch reports a PRE-FLIGHT block taken before it; `wait` has the
                # real one. It warns, it never refuses.
                wants_vr = arguments.get("vr") is True
                preflight = self._vr_block(preflight=True) if wants_vr else None
                # Update-channel spec 7.2: the last moment a staged plugin update can go in before
                # this VaM loads the old one. Same rule as always (VaM closed, under the lease);
                # it never stops the launch.
                update = apply_quietly(
                    root, lease_file=lease_file, requester=who, ops=ops, alive=gate.alive
                )
                # G-019: the conversation and claude pid, so a replaced process can close it.
                launched = launch_vam(
                    root,
                    lease_file,
                    session,
                    ops,
                    scene=scene or None,
                    alive=gate.alive,
                    conversation=who.conversation,
                    launcher_pid=who.pid,
                    vr=arguments.get("vr") is True,
                    monitor=limits,
                    benchmark=arguments.get("benchmark"),
                )
                if update is not None and update.state == "applied":
                    launched["plugin_update"] = {"version": update.version, "state": "applied"}
                if limits is not None:
                    # Resumed by _process_tool_async on the event loop once this returns.
                    launched["monitor"] = {"limits": limits, "recordOnly": not limits}
                if preflight is not None:
                    launched["vr"] = preflight
                    if no_streamer(preflight):
                        launched["warnings"] = [
                            "No VR streamer is running: Virtual Desktop's Streamer is not "
                            "running and no SteamVR session holds a headset, so VaM's VR view "
                            "has nowhere to go. VaM was launched anyway."
                        ]
                # Task eval 2026-11-13 (T16): VaM takes a minute or more to load; say what's next.
                return {
                    **launched,
                    "next": (
                        "call vam_process {mode: 'wait'} for the benchmark's result line, then "
                        "close it (VaM keeps running after a benchmark)"
                        if arguments.get("benchmark")
                        else "call vam_process {mode: 'wait'} until VaM's scene is ready"
                    ),
                }
            summary, detail = self._monitor_of_record(lease_file)
            return close_vam(
                root,
                lease_file,
                session,
                ops,
                alive=gate.alive,
                conversation=who.conversation,
                force=arguments.get("force") is True,
                expect=_close_expectation(arguments),
                keep_logs_label=_keep_logs_label(arguments),
                monitor_summary=summary,
                monitor_detail=detail,
                temp_dir=self._temp_dir(),
            )
        except (LeaseUnreadable, LeaseLockTimeout) as exc:  # G-045: retriable, unlike the rest
            raise lease_file_error(f"vam_process {mode}", exc) from exc
        except (VamProcessError, LeaseError, OSError) as exc:
            raise HubToolError(f"vam_process {mode}: {exc}", "precondition_failed") from exc

    def _vr_block(self, *, preflight: bool = False) -> dict[str, Any]:
        """`vam_process`'s `vr` block (perf request G). Never raises."""
        try:
            ops = self.vr_ops if self.vr_ops is not None else real_vr_ops()
            return vr_block(ops, vam=_vr_vam_view(self.dispatcher.transport), preflight=preflight)
        except Exception as exc:  # noqa: BLE001 - VR status never fails the call it rides on
            return failed_block(exc, preflight=preflight)

    async def _vr_block_after_ready(self) -> dict[str, Any]:
        """The VR wait's block, once a runtime report NEWER than the ready moment arrived (review
        I-2): the bridge heartbeats only after its link has been idle a while, and the wait's own
        polling kept it busy, so the report standing at "ready" is old or stalled. Nothing is
        dispatched here, so the link goes idle and the next heartbeat carries `xr`."""
        loop = asyncio.get_running_loop()
        ready_at = loop.time()
        transport = self.dispatcher.transport
        while True:
            elapsed = loop.time() - ready_at
            status = getattr(transport, "runtime_status", None)
            age = status.get("ageSeconds") if isinstance(status, Mapping) else None
            fresh = isinstance(age, int | float) and age <= elapsed
            if fresh and _vr_vam_view(transport).get("known"):
                break
            if elapsed >= self.vr_heartbeat_wait_s:
                break
            await asyncio.sleep(VR_HEARTBEAT_POLL_S)
        block = await asyncio.to_thread(self._vr_block)
        vam = block.get("vam")
        if isinstance(vam, dict) and not vam.get("known"):
            vam["reason"] = (
                f"{vam.get('reason', 'unknown')}; no fresh heartbeat within "
                f"{self.vr_heartbeat_wait_s:g}s of ready -- vam_process {{mode: 'status'}} shows "
                "it once one arrives"
            )
        return block

    def _recorded_vr_launch(self) -> bool:
        """True when the lease records a VaM launched with `-vrmode OpenVR`. RAISES
        `LeaseUnreadable` when the lease stayed unreadable (G-045): the caller says "unknown"."""
        scope = self.dispatcher.write_scope
        if scope is None:
            return False
        lease_file = (
            self.lease.path
            if self.lease is not None and self.lease.path
            else lease_path(scope.vam_root)
        )
        try:
            record = read_doc(lease_file).get("vam")
        except LeaseUnreadable:
            raise
        except Exception:  # noqa: BLE001 - any other failure: not a known VR launch
            return False
        return isinstance(record, dict) and record.get("vrmode") == "OpenVR"

    def _recorded_benchmark(self) -> dict[str, Any] | None:
        """The lease's record when it is a benchmark launch of a VaM (spec 2026-11-20
        vam-benchmarks); None otherwise (an ordinary wait is unchanged). RAISES `LeaseUnreadable`
        when the lease stayed unreadable (G-045): an ordinary wait in place of a benchmark's would
        be a wrong answer, so the wait refuses, retriably."""
        scope = self.dispatcher.write_scope
        if scope is None:
            return None
        lease_file = (
            self.lease.path
            if self.lease is not None and self.lease.path
            else lease_path(scope.vam_root)
        )
        try:
            record = read_doc(lease_file).get("vam")
        except LeaseUnreadable:
            raise
        except Exception:  # noqa: BLE001 - any other failure: no benchmark to wait on
            return None
        if not isinstance(record, dict) or not record.get("benchmark"):
            return None
        if type(record.get("pid")) is not int:
            return None
        return dict(record)

    async def _wait_for_benchmark(self, record: Mapping[str, Any], limit: float) -> dict[str, Any]:
        """Wait for THIS launch's `Benchmark complete.` line in its -logFile, not for the bridge.
        A READ: it writes nothing (the result reaches lastRun through close, which parses the log
        itself). Spec 2026-11-20 vam-benchmarks, with the builder-check rulings."""
        log = Path(str(record.get("log") or ""))
        pid = int(record["pid"])
        started = record.get("started")
        launch_epoch = filetime_to_epoch(started) if type(started) is int and started > 0 else None
        ops = self.process_ops if self.process_ops is not None else real_process_ops()
        loop = asyncio.get_running_loop()
        start = loop.time()
        polls_without = 0
        while True:
            line = await asyncio.to_thread(find_result, log, launch_epoch)
            if line is not None:
                break
            alive = await asyncio.to_thread(
                lambda: (
                    ops.is_vam(pid) and (started is None or same_start(ops.started(pid), started))
                )
            )
            if not alive:
                # Final review M2: the line may have landed just as VaM exited -- one more look.
                line = await asyncio.to_thread(find_result, log, launch_epoch)
                if line is not None:
                    break
                raise HubToolError(
                    f"vam_process wait: VaM (pid {pid}) is gone and wrote no benchmark result to "
                    f"{log}. Keep its log with vam_process {{mode: 'close', keepLogs: <label>}}.",
                    D011Category.PRECONDITION_FAILED.value,
                )
            polls_without += 1
            if loop.time() - start >= limit:
                raise HubToolError(
                    f"vam_process wait: no result yet from {record['benchmark']} after {limit:g}s "
                    f"(VaM keeps running it, or it never started; a cold first run after idle "
                    f"takes about 3x longer); watching {log}. Wait again.",
                    D011Category.TIMEOUT.value,
                )
            await asyncio.sleep(self.benchmark_poll_s)
        found_at = self.wall_clock()
        parsed = parse_result(line)
        out: dict[str, Any] = {
            "benchmark": record["benchmark"],
            **parsed,
            "raw": line,
            "units": BENCHMARK_UNITS,  # final review I3: said plainly where the figures are
        }
        if launch_epoch is not None:
            out["secondsAfterLaunch"] = round(found_at - launch_epoch, 3)
            out["uptimeS"] = out["secondsAfterLaunch"]  # PerfMon's timer resolution decays with it
        else:
            missing = "the launch's start time was not recorded, so no time since launch is known"
            out.setdefault("reasons", {})["secondsAfterLaunch"] = missing
            out["reasons"]["uptimeS"] = missing
        if polls_without > 0:
            out["precisionS"] = self.benchmark_poll_s
        else:
            out["upperBound"] = True
            out["note"] = (
                "the line was already written when wait first looked, so secondsAfterLaunch is an "
                "upper bound; call wait right after launch for a time to the poll interval"
            )
        scope = self.dispatcher.write_scope
        assert scope is not None  # _recorded_benchmark needs it
        now_hash, why = await asyncio.to_thread(prefs_hash, scope.vam_root)
        before = record.get("prefsSha256")
        if now_hash is None or not isinstance(before, str):
            out["prefsChanged"] = None
            out.setdefault("reasons", {})["prefsChanged"] = why or record.get(
                "prefsReason", "prefs.json was not hashed at launch"
            )
        else:
            out["prefsChanged"] = now_hash != before
        reading = await asyncio.to_thread(self._vam_reading, pid)
        if reading is not None:
            out["memoryAtResult"] = reading
        else:
            out.setdefault("reasons", {})["memoryAtResult"] = "no memory reading on this hub"
        out["log"] = str(log)
        return out

    def _vam_reading(self, pid: int) -> dict[str, Any] | None:
        """One project-A reading of `pid` and the system (blocking: call it in a thread)."""
        memory = self.memory_ops if self.memory_ops is not None else real_memory_ops()
        ops = self.process_ops if self.process_ops is not None else real_process_ops()
        try:
            return memory_reading([pid], memory, started=ops.started, now=self.wall_clock)
        except Exception:  # noqa: BLE001 - a reading never breaks the result
            log.exception("benchmark: the memory reading failed")
            return None

    async def _wait_for_vam(
        self, principal: str, client_id: str, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        """`vam_process {mode: 'wait'}` (task eval 2026-11-13, T16): block until the bridge is
        connected AND VaM reports its scene ready, or the timeout passes. A READ: it changes
        nothing, so it needs no lease (READ_MODES)."""
        # Spec 2026-11-20 scene-load-progress: a load this hub is tracking is waited on ITSELF, not
        # by polling a VaM that is busy loading; its outcome comes back with the answer. Decided
        # BEFORE anything is awaited (G-062): a load that ends during the lease read below is still
        # this wait's, or its outcome was dropped.
        tracker = self.dispatcher.scene_load
        waited_load = tracker is not None and (
            tracker.in_flight() is not None or tracker.undelivered() is not None
        )
        record = await asyncio.to_thread(self._recorded_benchmark)  # file IO: off the loop (M5)
        default = BENCHMARK_WAIT_DEFAULT_S if record is not None else VAM_WAIT_DEFAULT_S
        try:
            limit = float(arguments.get("timeout", default))
        except (TypeError, ValueError):
            raise HubToolError("vam_process wait: 'timeout' must be a number of seconds") from None
        limit = max(0.0, min(limit, VAM_WAIT_MAX_S))
        # A scene load the caller committed (even into a benchmark-launched VaM) is what this wait
        # owes them; only with none tracked does a benchmark launch wait on its result line.
        if record is not None and not waited_load:
            return await self._wait_for_benchmark(record, limit)
        loop = asyncio.get_running_loop()
        start = loop.time()
        seen = "not connected"
        if tracker is not None and tracker.in_flight() is not None:
            load_id = tracker.in_flight()
            await self._wait_for_load(limit)
            if tracker.in_flight() is not None:
                raise HubToolError(
                    f"vam_process wait: the scene load {load_id} was still running after "
                    f"{limit:g}s. Wait again; vam_process {{mode: 'status'}} shows its progress.",
                    D011Category.TIMEOUT.value,
                )
        while True:
            transport = self.dispatcher.transport
            if transport.connected:
                res = await self.dispatcher.dispatch(principal, client_id, "vam_core_get_state", {})
                body = res.content if res.ok and isinstance(res.content, dict) else {}
                ready = str(body.get("ready", "")).lower() == "true"
                loading = str(body.get("loading", "")).lower() == "true"
                if ready and not loading:
                    done: dict[str, Any] = {
                        "ready": True,
                        "waitedS": round(loop.time() - start, 1),
                        "scene": body.get("scene", ""),
                    }
                    if waited_load and tracker is not None:
                        # Final review I1: a detached load's outcome is owed to the next wait,
                        # even one that comes after it finished; delivered once.
                        view = tracker.view()
                        if view is not None:  # review M6: forgotten by a launch meanwhile
                            done["load"] = self._with_second_opinion(view)
                            tracker.mark_delivered(str(view["loadId"]))
                    try:
                        vr_launch = await asyncio.to_thread(self._recorded_vr_launch)
                    except LeaseUnreadable as exc:
                        # G-045: VaM IS ready; whether it was launched in VR is unknown, and
                        # said so rather than shown as "not VR" by a missing block.
                        vr_launch = False
                        done.setdefault("reasons", {})["vr"] = f"unknown: {exc}"
                    if vr_launch:
                        # Perf request G, builder ruling 1: the REAL block, for the session VaM
                        # started, with Unity's own XR state from the heartbeat.
                        done["vr"] = await self._vr_block_after_ready()
                    return done
                seen = "connected, still loading" if res.ok else f"connected, {res.error}"
            else:
                seen = "not connected"
            if loop.time() - start >= limit:
                raise HubToolError(
                    f"vam_process wait: VaM was not ready after {limit:g}s (last seen: {seen}). "
                    "A cold start can take several minutes; wait again, or check vam_health.",
                    D011Category.TIMEOUT.value,
                )
            await asyncio.sleep(VAM_WAIT_POLL_S)

    def _plugin_trust_tool(self, name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """`vam_trust_list` / `vam_trust_plugin`: the client's prompt is the human decision."""
        if self.plugin_trust is None:
            raise HubToolError(f"{name}: this hub has no plugin trust store")
        if name == PLUGIN_LIST_TOOL:
            return self.plugin_trust.listing()
        mode = str(arguments.get("mode", ""))
        print_ = str(arguments.get("fingerprint", ""))
        try:
            if mode in ("approve", "revoke") and not print_:
                raise PluginTrustError(f"{mode} needs the fingerprint vam_trust_list showed")
            if mode == "approve":
                return self.plugin_trust.approve(
                    print_, acknowledge_flagged=arguments.get("acknowledgeFlagged") is True
                )
            if mode == "revoke":
                return self.plugin_trust.revoke(print_)
            raise PluginTrustError(f"mode must be approve or revoke, not {mode!r}")
        except PluginTrustError as exc:
            raise HubToolError(f"{name}: {exc}", category="bad_request") from exc

    async def _update_tool(self, principal: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """`vam_mcp_update`: the client's prompt is the human decision, so `apply` names the
        version it installs, and nothing reaches this tool by another name (vam_invoke and
        `vam-mcp call` refuse it). The plugin swap takes the lease as the calling session."""
        from vam_mcp.update_apply import NotLatest, ProtocolMismatch, UpdateBusy
        from vam_mcp.updater import RateLimited, UpdateError

        if arguments.get("mode") == "apply" and not arguments.get("version"):
            raise HubToolError(
                f"{UPDATE_TOOL}: apply needs 'version', the release to install as check reported "
                "it, so your client's prompt shows what is installed",
                D011Category.BAD_REQUEST.value,
            )
        if self.update_runner is None:
            raise HubToolError(
                f"{UPDATE_TOOL}: this hub was started without an update route",
                D011Category.PRECONDITION_FAILED.value,
            )
        requester = self.lease.requester_of(principal) if self.lease is not None else None
        try:
            return dict(await asyncio.to_thread(self.update_runner, dict(arguments), requester))
        except UpdateBusy as exc:
            raise HubToolError(str(exc), D011Category.QUEUE_FULL.value) from exc
        except RateLimited as exc:
            raise HubToolError(str(exc), D011Category.RATE_LIMITED.value) from exc
        except (NotLatest, ProtocolMismatch) as exc:
            # ProtocolMismatch (spec F2): the hub must be updated first; the reason says how.
            raise HubToolError(str(exc), D011Category.PRECONDITION_FAILED.value) from exc
        except UpdateError as exc:
            raise HubToolError(str(exc), D011Category.PROVIDER_ERROR.value) from exc

    async def _clear_quarantine(self, name: str) -> dict[str, Any]:
        """Refusal audit phase 6c (#8): clear every plugin the bridge quarantined for blocking
        VaM's main thread -- what a VaM restart did, minus the restart. The client asks first
        (vam_trust_plugin is gated by its name, and vam_invoke refuses it)."""
        try:
            reply = await self.dispatcher.transport.call("plugin_unquarantine", {}, timeout=5.0)
        except VamUnavailable as exc:
            raise HubToolError(f"{name}: {exc}", "vam_not_connected") from exc
        except (VamTimeout, TransportError) as exc:
            raise HubToolError(f"{name}: {exc}", "indeterminate") from exc
        if not reply.ok:
            raise HubToolError(f"{name}: clear_quarantine failed: {reply.error}", "provider_error")
        out = dict(reply.content) if isinstance(reply.content, dict) else {}
        # Review of 6c, I3: the stall also withdrew each plugin and its approval, so its tools come
        # back only after the user re-approves it, and after the next plugin sweep.
        out["next"] = (
            "a cleared plugin's tools return once the user re-approves it (vam_trust_list, then "
            "vam_trust_plugin approve) and after the next plugin sweep"
        )
        return out

    async def _lease_tool(
        self, gate: LeaseGate, principal: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """`vam_lease`, with acquire's optional WAIT: poll until granted or `wait_s` runs out.

        Async so a waiting session never blocks the hub's other sessions -- each poll's file work
        runs in a worker thread, since a read can wait out the replace window (G-045 M1); capped so
        one call cannot hold an MCP request open indefinitely (an agent that needs longer simply
        asks again -- its place in the queue is kept).
        """
        wait = arguments.get("wait_s")
        if arguments.get("mode") != "acquire" or not isinstance(wait, int | float) or wait <= 0:
            return await asyncio.to_thread(gate.tool, principal, arguments)
        deadline = time.monotonic() + min(float(wait), LEASE_MAX_WAIT_S)
        while True:
            try:
                result = await asyncio.to_thread(gate.tool, principal, arguments)
            except (LeaseUnreadable, LeaseLockTimeout):
                # G-045: a file unreadable for a whole retry window (or a lock kept past its
                # timeout) is waited through like a holder; still so at the deadline, the
                # refusal goes back (retriable).
                if time.monotonic() >= deadline:
                    raise
            else:
                if result.get("granted") or time.monotonic() >= deadline:
                    return result
                if result.get("advice") in (LEFT_BEFORE_CALL, LEFT_DURING_ACQUIRE, NO_IDENTITY):
                    return result  # no session to wait for: it left, or it never had one
            await asyncio.sleep(LEASE_POLL_S)

    async def _require_lease(
        self, gate: LeaseGate, principal: str, session: str | None, *, one_shot: bool
    ) -> bool:
        """The gate's implicit acquire, in a worker thread (G-045 M1). The thread cannot be
        cancelled, so a call cancelled while it runs (the user's Esc) still ends up holding what
        it took. A ONE-SHOT call (a close) gives a lease it took back when it ends, done, refused
        or cancelled -- so a cancel during the acquire hands that give-back to the acquire's own
        completion (G-045 second review: the 2026-11-20 "close kept the lease" finding)."""
        acquiring = asyncio.ensure_future(asyncio.to_thread(gate.require, principal))
        try:
            return await asyncio.shield(acquiring)
        except asyncio.CancelledError:
            if one_shot:

                def give_back(done: asyncio.Future[bool]) -> None:
                    if done.cancelled() or done.exception() is not None or not done.result():
                        return  # nothing was taken
                    task = asyncio.ensure_future(
                        asyncio.to_thread(gate.give_back, principal, session)
                    )
                    self._background.add(task)
                    task.add_done_callback(self._background.discard)

                acquiring.add_done_callback(give_back)
            raise

    def _needs_lease(self, name: str, arguments: Mapping[str, Any]) -> bool:
        """Anything not READ-class needs the lease; an UNKNOWN tool counts as mutating.

        Fail closed: a tool this router cannot classify is assumed to change VaM.

        Freezing the scene is NOT exempt (D-051): it is a creator's tool, stopping physics while
        changes are made, and it changes VaM's state like any write. `vam_invoke` takes its
        TARGET's class -- the same rule D-005 applies to its permission, so a read through invoke
        is still a read.
        """
        if name in READ_MODES:
            # P1-9 vam_process status, P1-5 storable_json get, P1-14 motion status: reads.
            if is_read_call(name, arguments):
                return False
            # A motion STOP is a SAFETY action: any session that sees a body being driven by
            # another session's motion run can stop it. It cannot be used to MOVE the body -- a
            # stop from anyone but the run's starter never restores (see _dispatch).
            return not (
                name in ("vam_core_motion", "vam_core_frames") and arguments.get("mode") == "stop"
            )
        if name in STATE_CHANGING_READS:
            return True
        if name == "vam_invoke":
            # A target that cannot run (a member's own name, arguments its schema refuses) is
            # refused in `route_scanned` before this is asked. It is still classed like any other:
            # nothing is answered False because something else is expected to refuse it.
            target = arguments.get("name")
            inner = arguments.get("arguments")
            # `!= "vam_invoke"` is a backstop: vam_invoke naming itself is refused before this too
            # (`_refuse_invoke_target`). Here it fails closed, never classed by what it carries.
            if isinstance(target, str) and target != "vam_invoke":
                # The target's OWN arguments: with none, a per-mode read through invoke (motion
                # status, storable_json get) was classified as its fail-closed write.
                return self._needs_lease(target, inner if isinstance(inner, Mapping) else {})
            return True
        if name in _merges.MERGES:
            # Reached through vam_invoke (a direct call is resolved before this): classify the
            # MEMBER the mode names -- a read mode needs no lease, a write mode does (review of
            # step 3, I-2).
            try:
                resolved = _merges.resolve(name, arguments)
            except _merges.ModeError:
                return True  # fail closed; the call itself is refused as a bad request
            if resolved is not None:
                return self._needs_lease(resolved.member, resolved.arguments)
        # The PUBLISHED list (F1): one source of truth, the hub's own definition winning a name.
        known = {t.name: t.permission for t in self.published_tools()}
        if name in known:
            return known[name] is not PermissionClass.READ
        # A merged tool's member is not published (Task 10): its own declared class decides
        # (tests pin it equal to the class its merged tool is published with).
        spec = CORE_TOOLS.get(name) if _merges.member_of(name) else None
        return spec is None or spec.declared is not PermissionClass.READ

    def _library(self) -> ContentLibrary:
        """The installed library, built once per router and reused.

        The VaM root comes from the configured write scope -- NEVER from a tool argument -- so no
        caller can aim the scanner at an arbitrary directory. Without a configured scope there is
        no root to read, and discovery refuses rather than guessing at a default install path.
        """
        scope = self.dispatcher.write_scope
        if scope is None:
            raise HubToolError(
                "content discovery needs a configured VaM root (no write scope is set)"
            )
        if self._content_library is None:
            root = str(scope.vam_root)
            self._content_library = ContentLibrary(
                vam_root=root,
                # Under the writable scope, beside the bridge's own files.
                cache_path=str(Path(root) / "Saves" / "vam_mcp" / "content_index.json"),
            )
        return self._content_library

    def _hub_resources_tool(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """`vam_hub_resources` (G-031, D-079): one read of the Hub, in a worker thread."""
        if self.hub_reader is None:
            raise HubToolError(
                f"{HUB_RESOURCES_TOOL}: this hub was started without a Hub reader",
                D011Category.PRECONDITION_FAILED.value,
            )
        try:
            return hub_resources.read(arguments, self.hub_reader)
        except hub_resources.HubReadError as exc:
            raise HubToolError(str(exc), exc.category) from exc

    def _find_content(self, arguments: dict[str, Any]) -> dict[str, Any]:
        library = self._library()
        try:
            index = library.ensure(refresh=bool(arguments.get("refresh")))
        except OSError as exc:
            raise HubToolError(f"could not scan the VaM content folders: {exc}") from exc
        limit = int(arguments.get("limit") or 25)
        offset = int(arguments.get("offset") or 0)
        items, total = index.find(
            kind=_opt_str(arguments.get("kind")) or "",
            match=_opt_str(arguments.get("keyword")) or "",
            gender=_opt_str(arguments.get("gender")) or "",
            creator=_opt_str(arguments.get("creator")) or "",
            addressable_only=bool(arguments.get("addressableOnly")),
            limit=limit,
            offset=offset,
        )
        rows: list[dict[str, Any]] = []
        for item in items:
            pkg = index.packages.get(item.package)
            row = item.as_dict()
            # The bit that decides whether a wear works or silently drops. Reported per HIT rather
            # than per package so a caller never has to make a second call to find it out.
            row["needsMount"] = pkg is not None and not pkg.addressable
            rows.append(row)
        return {
            # `total` is the count BEFORE paging, so a full page is distinguishable from a
            # truncated one -- otherwise "narrow your search" and "that is everything" look alike.
            "total": total,
            "returned": len(rows),
            "offset": offset,
            "items": rows,
            "packagesIndexed": len(index.packages),
            "unreadablePackages": list(index.unreadable),
        }

    def _describe_package(self, arguments: dict[str, Any]) -> dict[str, Any]:
        library = self._library()
        index = library.ensure(loose=False)  # packages only: no loose-scene walk (review M6)
        wanted = _opt_str(arguments.get("package")) or ""
        info = index.resolve_package(wanted)
        if info is None:
            raise HubToolError(
                f"no installed package matches {wanted!r}. Use vam_find_content to search by "
                "name, or check the spelling of the Creator.Package prefix."
            )
        kind = _opt_str(arguments.get("kind")) or ""
        items = [i for i in info.items if not kind or i.kind == kind]
        # PAGED, not just truncated. A morph pack holds thousands of items, and a hard cut at 200
        # with no offset would make the rest of a large package permanently unreachable.
        limit = int(arguments.get("limit") or 50)
        offset = int(arguments.get("offset") or 0)
        page = items[offset : offset + limit]
        return {
            "package": info.uid,
            "creator": info.creator,
            "version": info.version,
            "license": info.license,
            "description": info.description,
            # PROVENANCE, so an agent reading this knows the three fields above were written by
            # whoever built the package and that they read like an instruction. The text is still
            # returned -- this is a label on untrusted data, not a filter (P2-25).
            "metaTextFlagged": info.text_flagged,
            "dependencies": list(info.dependencies),
            "needsMount": not info.addressable,
            "counts": info.counts(),
            "items": [i.as_dict() for i in page],
            "totalItems": len(items),
            "returned": len(page),
            "offset": offset,
            # WHY it is not addressable, which decides what the caller should do about it: a
            # relocated package just needs mounting, but one the user DISABLED in the VaM UI is a
            # deliberate choice: mount/wear use it only with enable:true, shown in the client's
            # prompt (refusal audit 6b). This flag is from the last library scan.
            "disabledByUser": info.disabled_by_marker,
            "error": info.error,
        }

    async def _dispatch(
        self,
        principal: str,
        client_id: str,
        name: str,
        arguments: dict[str, Any],
        *,
        caller: _Caller,
    ) -> VamResponse:
        """`caller`: as `_route_raw` read it before anything was awaited (D5). Required, so no
        caller can read the owner late by leaving it out."""
        owner = caller.owner
        if (
            name == "vam_core_motion"
            and arguments.get("mode") == "stop"
            and (owner is None or owner != self._motion_owner)
        ):
            # Review of the deferred-minors batch (I1): a stop RESTORES the start state, which is
            # a positional write. From anyone but the session that started the run -- including
            # when no starter is known, or the caller has no session left (D5) -- it is sent with
            # the bridge's no-restore reason, the same one the lease-release stop uses: the body
            # stays where it is, in whoever's scene.
            self._motion_owner = None
            stopped = await self.dispatcher.transport.call(
                "motion", {"mode": "stop", "reason": "lease-released"}, timeout=5.0
            )
            if stopped.ok:
                # Refusal audit phase 6b (S9): say the start pose was NOT put back, and why.
                content = dict(stopped.content) if isinstance(stopped.content, dict) else {}
                if str(content.get("noDriver", "")).lower() == "true":
                    content["restoreNote"] = "no motion was running"
                else:
                    content["restored"] = False
                    content["restoreNote"] = (
                        "stopped where it was: only the session the hub recorded as starting the "
                        "run puts the start pose back (this scene may be another session's now; "
                        "after a hub restart no starter is known)"
                    )
                stopped = VamResponse(ok=True, content=content)
            return stopped
        if name == SAVE_LOOK_TOOL and arguments.get("frame") is True:
            return await self.dispatcher.save_look_framed(
                principal, client_id, arguments, desktop_launch=self._desktop_launch_recorded
            )
        if name == SAVE_LOOK_TOOL:
            # G-033 part 2: the framing's companions shape a framing; without one they would be
            # dropped, and the caller would believe the room was ignored.
            companions = sorted(k for k in LOOK_FRAMING_ARGS if k in arguments)
            if companions:
                return VamResponse(
                    ok=False,
                    category=D011Category.BAD_REQUEST.value,
                    error=f"{name}: {companions} shape the framed thumbnail; pass frame:true, or "
                    "drop them",
                )
            # frame:false is the plain save: the key is the hub's, never the bridge's.
            arguments = {k: v for k, v in arguments.items() if k != "frame"}
        if name in CORE_TOOLS:
            # G-034: the change goes on the CALLER'S SESSION's undo stack (the lease's Claude
            # session id, shared by that session's proxies).
            response = await self.dispatcher.dispatch(
                principal, client_id, name, arguments, undo_owner=owner
            )
            if name == "vam_core_motion" and response.ok:
                mode = arguments.get("mode")
                if mode == "start":
                    self._motion_owner = owner
                    # Wired HERE, not only in __post_init__: production attaches the gate AFTER the
                    # router is built (runtime.attach_coordination), so a construction-time hook
                    # never existed live (found 2026-11-12). Idempotent.
                    if self.lease is not None:
                        self.lease.on_release = self._on_lease_released
                    self._stop_if_released_meanwhile(caller)
                elif mode == "stop":
                    self._motion_owner = None
            if name == "vam_core_frames" and response.ok:
                if arguments.get("mode") == "start":
                    self._frames_owner = owner
                    if self.lease is not None:
                        self.lease.on_release = self._on_lease_released
                    self._stop_if_released_meanwhile(caller)
                elif arguments.get("mode") == "stop":
                    self._frames_owner = None
            if name in PLUGIN_CHANGING_TOOLS and response.ok:
                await self._plugins_changed()
            return response
        if name == DESCRIBE_TOOL:
            return await self.dispatcher.describe_atom(principal, client_id, arguments)
        if name == LIST_ATOMS_TOOL:
            return await self.dispatcher.list_atoms(principal, client_id, arguments)
        if name == CAMERA_TOOL:
            return await self.dispatcher.camera(
                principal,
                client_id,
                arguments,
                tool=CAMERA_TOOL,
                desktop_launch=self._desktop_launch_recorded,
            )
        if name == CAMERA_VR_TOOL:
            return await self.dispatcher.camera(
                principal,
                client_id,
                arguments,
                vr_viewpoint=True,
                tool=CAMERA_VR_TOOL,
                desktop_launch=self._desktop_launch_recorded,
            )
        if name == LIGHT_RIG_TOOL:
            return await self.dispatcher.add_light_rig(principal, client_id, arguments)
        if name == UNDO_TOOL:
            # G-034: the CALLER'S SESSION's stack -- the same owner its changes were recorded under.
            if owner is None:
                # No session identity, so no stack is its to read or change. Final fix wave, M2:
                # the reason says which -- its session left (D5), or it never had one (D4).
                left = self.lease is not None and self.lease.has_left(principal)
                why = (
                    "its session's last connection to the hub closed"
                    if left
                    else "this connection was never bound to a session"
                )
                raise HubToolError(
                    f"{UNDO_TOOL}: this connection has no session identity ({why}), so it has "
                    "no undo stack; nothing was changed",
                    D011Category.PRECONDITION_FAILED.value,
                )
            return await self.dispatcher.undo(principal, client_id, owner, arguments)
        if name == AUDIO_IMPORT_TOOL:
            return await self.dispatcher.audio_import(principal, client_id, arguments)
        if name == INSTALL_TOOL:
            installed = await self.dispatcher.install_hub_package(principal, client_id, arguments)
            if installed.ok and self._content_library is not None:
                # Review M8: the new .var is not in the cached index; the next search rescans.
                self._content_library.invalidate()
            return installed
        if name == BATCH_READ_TOOL:
            ops = arguments.get("ops")
            if not isinstance(ops, list) or not ops:
                raise HubToolError("vam_core_batch_read requires a non-empty 'ops' array")
            results = await self.dispatcher.dispatch_batch_read(
                principal, client_id, ops, check_arguments=hub_argument_error
            )
            # PER-OP RESULTS, never one aggregate. A frame where op 2 was denied and ops 1 and 3
            # succeeded has to be reportable as exactly that -- collapsing it into a single ok/error
            # would make the batch less honest than the individual calls it replaces.
            return VamResponse(
                ok=True,
                content={
                    "results": [
                        {
                            "tool": str(op.get("tool", "")) if isinstance(op, dict) else "",
                            "ok": r.ok,
                            "content": r.content,
                            "error": r.error,
                            "category": r.category,
                        }
                        for op, r in zip(ops, results, strict=False)
                    ],
                    "requested": len(ops),
                    "failed": sum(1 for r in results if not r.ok),
                },
            )
        if name in IRREVERSIBLE_OPS:
            return await self.dispatcher.preview_irreversible(principal, name, arguments)
        if name.endswith(_COMMIT_SUFFIX) and name[: -len(_COMMIT_SUFFIX)] in IRREVERSIBLE_OPS:
            args = dict(arguments)
            token = args.pop("commit_token", None)
            if not isinstance(token, str) or not token:
                raise HubToolError(f"{name} requires a 'commit_token' string argument")
            op = name[: -len(_COMMIT_SUFFIX)]
            committed = await self.dispatcher.commit_irreversible(
                principal, client_id, op, args, token, desktop_launch=self._desktop_launch_recorded
            )
            if op in PLUGIN_CHANGING_COMMITS and committed.ok:
                await self._plugins_changed()
            return committed
        return await self._invoke_registry_tool(principal, client_id, name, arguments)

    async def _invoke_registry_tool(
        self, principal: str, client_id: str, name: str, arguments: dict[str, Any]
    ) -> VamResponse:
        """A registry (plugin or adapter) tool, by a direct call or by `vam_invoke` alike (G-050:
        `vam_invoke` used to skip the hub-side adapter read and send its name to the bridge)."""
        from vam_mcp import vpb_adapter

        if name == vpb_adapter.LOAD_STATS_TOOL:
            # Spec 2026-11-20 scene-load-progress: a hub-side READ of VPB's log (file IO: a thread).
            content = await asyncio.to_thread(self._vpb_load_stats, arguments)
            return VamResponse(ok=True, content=content)
        # anything else = a namespaced plugin/adapter tool -> the generic GATED invoke
        return await self.dispatcher.invoke(principal, client_id, name, arguments)

    def _vpb_load_stats(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """`vam_adapter_vpb_load_stats`: VPB's newest log not older than this VaM's launch."""
        scope = self.dispatcher.write_scope
        if scope is None:
            raise HubToolError(
                f"{vpb_load_stats.LOGS_DIR[1]} load stats need a known VaM install",
                D011Category.PRECONDITION_FAILED.value,
            )
        since: float | None = None
        lease_file = (
            self.lease.path
            if self.lease is not None and self.lease.path
            else lease_path(scope.vam_root)
        )
        unknown: str | None = None
        try:  # an unreadable lease only widens the search -- and says so (G-045)
            started = read_doc(lease_file).get("vam", {}).get("started")
            if type(started) is int and started > 0:
                since = filetime_to_epoch(started)
        except LeaseUnreadable as exc:
            unknown = f"{exc}; so this VaM's launch time is unknown and the log may be older"
        except Exception:  # noqa: BLE001 - a malformed record: no launch time to filter on
            pass
        last = arguments.get("last", 1)
        path = arguments.get("path")
        out = vpb_load_stats.load_stats(
            scope.vam_root,
            since,
            last=int(last) if isinstance(last, int) else 1,
            path=str(path) if isinstance(path, str) and path else None,
        )
        if unknown is not None:
            out.setdefault("reasons", {})["since"] = unknown
        return out

    async def _plugins_changed(self) -> None:
        """Re-sweep after a plugin-changing op. A failure here never fails the op that succeeded."""
        hook = self.after_plugins_changed
        if hook is None:
            return
        try:
            await hook()
        except Exception:  # noqa: BLE001 - the op already succeeded; discovery catches up later
            log.exception("plugin re-sweep after a plugin-changing op failed")

    @staticmethod
    def _unwrap(resp: VamResponse, name: str, called: tuple[str, str] | None = None) -> Any:
        """A response's content, or its refusal raised. `called` names a vam_invoke TARGET that
        the door did not route (a plugin's or an adapter's tool): named here, as that tool. Every
        other refusal is named at the door, `_route_scanned_resolved` (D-073)."""
        if not resp.ok:
            # The op's diagnostic travels WITH the error. Raising the message alone is what made
            # "see availableTypes" a dead end (P3-17).
            error = HubToolError(resp.error or "failed", resp.category, details=resp.content)
            if called is not None:
                error = HubToolError(
                    labelled(str(error), called[0], called[1], name), resp.category, resp.content
                )
                error.named = True
            raise error
        return resp.content


def _opt_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _tool_info_dict(tool: Any) -> dict[str, Any]:
    return {
        "name": tool.name,
        "title": tool.title,
        "description": tool.description,
        "permission": tool.permission.value,
        "provider_id": tool.provider_id,
        "kind": tool.kind.value,
        "requires_polling": tool.requires_polling,
    }


# --- published tool-defs (the always-present hub surface the client lists) ------------------------

#: Tools whose `mode` decides whether a call only READS. ONE table, used by the lease gate and by
#: the "was it applied?" answer on a result that fails its schema (review of the deferred-minors
#: batch, M1: a motion status that failed typing claimed "the operation WAS applied").
READ_MODES: dict[str, tuple[frozenset[str], str]] = {
    # tool: (the modes that only read, the mode assumed when none is given)
    "vam_process": (frozenset({"status", "wait", "memory", "logs"}), "status"),
    "vam_core_storable_json": (frozenset({"get"}), ""),
    "vam_core_motion": (frozenset({"status"}), ""),
    "vam_core_frames": (frozenset({"status"}), ""),
    # G-034: list and discard touch only the caller's own stack in the hub, never VaM, so another
    # session's lease must not block them; revert (the default) writes and takes the lease.
    "vam_core_undo": (frozenset({"list", "discard"}), "revert"),
}


def _vr_vam_view(transport: object) -> dict[str, Any]:
    """VaM's own XR state for the `vr` block (perf-review ruling 1), or why it is unknown."""
    status = getattr(transport, "runtime_status", None)
    if not isinstance(status, Mapping):
        return {"known": False, "reason": "VaM is not connected (or its bridge has sent no report)"}
    if status.get("mainThreadStalled"):
        return {"known": False, "reason": "VaM's main thread is stalled (loading or hung)"}
    age = status.get("ageSeconds")
    fresh = isinstance(age, int | float) and age <= RUNTIME_STALE_AFTER_S
    if not fresh:
        return {"known": False, "reason": "the bridge's last runtime report is too old"}
    xr = status.get("xr")
    if not isinstance(xr, Mapping) or not xr:
        return {"known": False, "reason": "the bridge's last runtime report carries no XR state"}
    return {"known": True, **xr}


def _int_or_none(value: object) -> int | None:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _unity_figures(transport: object) -> tuple[dict[str, Any] | None, str]:
    """Unity's heap figures from the bridge's last runtime report -- only while it is FRESH (VaM
    answering); a hung or disconnected VaM gives none, and the OS readings stand alone. Returns the
    figures, or None and WHY (review M14)."""
    status = getattr(transport, "runtime_status", None)
    if not isinstance(status, Mapping):
        return None, "VaM is not connected (or its bridge has sent no runtime report yet)"
    if status.get("mainThreadStalled"):
        return None, "VaM's main thread is stalled (loading or hung): the OS figures stand alone"
    age = status.get("ageSeconds")
    if not isinstance(age, int | float) or age > RUNTIME_STALE_AFTER_S:
        return None, "the bridge's last runtime report is too old to be current"
    figures = {k: status[k] for k in HEAP_KEYS if isinstance(status.get(k), int)}
    if not figures:
        return None, "the bridge's last runtime report carries no heap figures (Unity gave none)"
    return {**figures, "ageS": float(age)}, ""


def _keep_logs_label(arguments: Mapping[str, Any]) -> str | None:
    raw = arguments.get("keepLogs")
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise HubToolError("vam_process close: 'keepLogs' must be a label (A-Za-z0-9_-, 1-40)")
    return raw


#: Curve points `status` shows (the full curve stays in the monitor; close/keepLogs keep it).
_STATUS_CURVE_TAIL = 20


def _monitor_view(state: Mapping[str, Any] | None) -> dict[str, Any]:
    view = {k: v for k, v in (state or {}).items() if k != "curve"}
    view["curveTail"] = list((state or {}).get("curve") or [])[-_STATUS_CURVE_TAIL:]
    return view


def is_read_call(name: str, arguments: Mapping[str, Any]) -> bool:
    """True when this call of a per-mode tool only reads (its mode is in READ_MODES)."""
    entry = READ_MODES.get(name)
    if entry is None:
        return False
    reads, default = entry
    return str(arguments.get("mode", default)) in reads


#: `vam_process wait`: poll interval, default and maximum wait (a cold start on a large library
#: has been measured at several minutes).
VAM_WAIT_POLL_S = 1.0
VAM_WAIT_DEFAULT_S = 300.0
VAM_WAIT_MAX_S = 600.0

#: A waiting `vam_lease acquire` polls at this interval, for at most this long per call.
LEASE_POLL_S = 0.25
LEASE_MAX_WAIT_S = 120.0


def _close_expectation(arguments: Mapping[str, Any]) -> tuple[int, int] | None:
    """`vam_process close`'s expected target: both expect_pid and expect_started, as integers,
    or neither (task eval follow-up, review I4)."""
    pid, started = arguments.get("expect_pid"), arguments.get("expect_started")
    if pid is None and started is None:
        return None
    # `type(...) is int`: a JSON true is an int to isinstance.
    if type(pid) is not int or type(started) is not int:
        raise HubToolError(
            "vam_process close: expect_pid and expect_started go together, as integers (from "
            "vam_process status: vam.pid and vam.started)",
            "bad_request",
        )
    return pid, started


_META_TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "vam_process": {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "enum": ["status", "launch", "wait", "close", "memory", "logs"],
            },
            "path": {
                "type": "string",
                "description": (
                    "launch only: a RELATIVE scene that exists, e.g. Saves/scene/X.json"
                ),
            },
            "timeout": {
                "type": "number",
                "minimum": 0,
                "maximum": 600,
                "description": "wait only: seconds to wait for VaM to be ready (default 300)",
            },
            "vr": {
                "type": "boolean",
                "description": "launch only: start VaM in VR (SteamVR) instead of desktop mode",
            },
            "benchmark": {
                "type": "string",
                "enum": list(BENCHMARK_NAMES),
                "description": (
                    "launch only: run one of VaM's built-in benchmarks (not with path or vr); "
                    "wait returns its result line"
                ),
            },
            "force": {
                "type": "boolean",
                "description": (
                    "close only: also close a VaM this session did not launch (the user's own), "
                    "when no other session holds or queues for VaM and only one VaM is running"
                ),
            },
            "expect_pid": {
                "type": "integer",
                "description": "close with force: only if the running VaM is this pid",
            },
            "expect_started": {
                "type": "integer",
                "description": (
                    "close with force, with expect_pid: and that process's start time (from "
                    "status), so a reused pid is never closed"
                ),
            },
            "seconds": {
                "type": "number",
                "minimum": 0,
                "maximum": 120,
                "description": (
                    "memory only: sample this long (readings in BYTES; peaks are the OS's own). "
                    "Omit for one reading. A whole load: launch with a monitor instead"
                ),
            },
            "hz": {
                "type": "number",
                "minimum": 0.25,
                "maximum": 4,
                "description": "memory with seconds: readings per second (default 1)",
            },
            "monitor": {
                "type": "object",
                "properties": {
                    "maxPrivateGiB": {"type": "number", "exclusiveMinimum": 0},
                    "minAvailableGiB": {"type": "number", "exclusiveMinimum": 0},
                },
                "additionalProperties": False,
                "description": (
                    "launch only: record this run's memory for status/close ({} records only). A "
                    "limit (GiB = 2^30) crossed on 3 readings in a row keeps the logs, then stops "
                    "this VaM; never under the user's own lease. responding never trips it"
                ),
            },
            "keepLogs": {
                "type": "string",
                "pattern": "^[A-Za-z0-9_-]{1,40}$",
                "description": (
                    "close only: COPY the run's logs (VaM -logFile, BepInEx, newest VPB, a Unity "
                    "crash folder) to Saves/vam_mcp/runs/<label>-<UTC>/ first; also after a crash"
                ),
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": LOGS_MAX_LINES,
                "description": (
                    f"logs only: most lines returned per file, newest kept (default "
                    f"{LOGS_DEFAULT_LINES}); crash markers are found in up to the last 1 MiB. "
                    f"All files share {LOGS_BUDGET_CHARS:,} characters: past it older files' lines "
                    "go first, the newest file's tail and crash markers last (truncated says what)"
                ),
            },
        },
        "required": ["mode"],
        "additionalProperties": False,
    },
    "vam_list_capabilities": {
        "type": "object",
        "properties": {"keyword": {"type": "string"}},
        "additionalProperties": False,
    },
    "vam_list_tools": {
        "type": "object",
        "properties": {
            "provider": {"type": "string"},
            "keyword": {"type": "string"},
            "name": {"type": "string", "description": "One tool: returns its live input schema."},
        },
        "additionalProperties": False,
    },
    "vam_health": {"type": "object", "properties": {}, "additionalProperties": False},
    "vam_find_content": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": list(ALL_KINDS)},
            "keyword": {"type": "string"},
            "gender": {"type": "string", "enum": ["female", "male"]},
            "creator": {"type": "string"},
            "addressableOnly": {"type": "boolean"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            "offset": {"type": "integer", "minimum": 0},
            "refresh": {"type": "boolean"},
        },
        "additionalProperties": False,
    },
    "vam_describe_package": {
        "type": "object",
        "properties": {
            "package": {"type": "string"},
            "kind": {"type": "string", "enum": list(ALL_KINDS)},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            "offset": {"type": "integer", "minimum": 0},
        },
        "required": ["package"],
        "additionalProperties": False,
    },
    HUB_RESOURCES_TOOL: hub_resources.SCHEMA,
    "vam_invoke": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "arguments": {"type": "object"}},
        "required": ["name"],
        "additionalProperties": False,
    },
    "vam_trust_list": {"type": "object", "properties": {}, "additionalProperties": False},
    "vam_lease_human": {
        "type": "object",
        "properties": {
            "state": {"type": "string", "enum": ["on", "off"]},
            "label": {
                "type": "string",
                "maxLength": 80,
                "description": "what the user is doing, shown to waiting agents",
            },
            "hours": {
                "type": "number",
                "minimum": 0.0167,
                "maximum": 24,
                "description": "on only: lapses on its own after this long (default 4)",
            },
        },
        "required": ["state"],
        "additionalProperties": False,
    },
    "vam_trust_plugin": {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "enum": ["approve", "revoke", "clear_quarantine"],
                "description": (
                    "clear_quarantine: let plugins that once froze VaM past the stall deadline be "
                    "called again (what a VaM restart does); the reply says how long each blocked"
                ),
            },
            "fingerprint": {
                "type": "string",
                "pattern": "^[0-9a-f]{16}$",
                "description": "approve and revoke: exactly as vam_trust_list showed it",
            },
            "acknowledgeFlagged": {
                "type": "boolean",
                "description": "approve only: required when the list showed flagged tools",
            },
        },
        "required": ["mode"],
        "additionalProperties": False,
    },
    "vam_lease": {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["status", "acquire", "release"]},
            "label": {"type": "string"},
            "wait_s": {"type": "number", "minimum": 0, "maximum": 120},
        },
        "additionalProperties": False,
    },
    UPDATE_TOOL: {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["check", "apply", "rollback"]},
            "version": {
                "type": "string",
                "pattern": "^[0-9]{1,6}(\\.[0-9]{1,6}){0,3}$",
                "description": (
                    "apply only, and required there: the release to install, exactly as check "
                    "reported it (the latest)"
                ),
            },
            "parts": {
                "type": "string",
                "enum": ["both", "hub", "plugin"],
                "description": "apply and rollback: the hub, VaM's plugin, or both (default)",
            },
        },
        "required": ["mode"],
        "additionalProperties": False,
    },
}


#: Real descriptions for the meta-tools that need one. The generic "Hub meta-tool: X" is fine for
#: vam_health, but discovery IS the agent-facing contract -- it is the only way to turn "I want
#: heels" into an argument another tool will accept, so it has to say what it returns and that it
#: works with the game closed. Kept within budget_check.py's per-tool description budget.
_META_TOOL_DESCRIPTIONS: dict[str, str] = {
    # P1-9 (audit 02 I4; D-040): the T7 dead end ("VaM is closed") had no MCP route.
    "vam_process": (
        "Start, stop or check VaM. status: running, who launched it, monitor, lastRun, vr. "
        "launch: desktop or vr, scene 'path' or a built-in 'benchmark', a memory monitor (a limit "
        "stops VaM). wait: until ready, or the benchmark's result. close: only a VaM THIS session "
        "launched, never while another session holds or queues for it; keepLogs copies logs. "
        "memory: RAM via OS. logs: log files, even after a crash."
    ),
    "vam_lease_human": (
        "Take VaM for the user (on) so every agent session waits, or give it back (off). Use "
        "only when the user asks to drive VaM by hand. It lapses on its own after 'hours' "
        "(default 4); a repeat 'on' starts the time again."
    ),
    "vam_trust_list": (
        "List the third-party VaM plugins that publish tools: approved ones, and ones waiting "
        "for the user's approval. A waiting plugin is shown by package, script, version and a "
        "fingerprint, with its tools' names, titles and descriptions: the plugin's own text, "
        "scanned and flagged when it reads like instructions. One approved before also says "
        "what changed. Reads only."
    ),
    "vam_trust_plugin": (
        "Approve or revoke a third-party plugin by the fingerprint vam_trust_list showed. "
        "Approving lets its tools run (they can do anything VaM can), so do it only when the "
        "user asks for that plugin. An update that changes its declared tools needs approving "
        "again. "
        "clear_quarantine lets plugins that once froze VaM be offered again, as a restart "
        "would; re-approve them after."
    ),
    "vam_lease": (
        "Take or release the LEASE that stops sessions sharing one VaM trampling each other. "
        "Any call that changes VaM takes it implicitly when free, and is refused (lease_held, "
        "retriable, with your queue position) while another session holds it. Reads never need "
        "it. acquire (with a label saying why) before a batch, release when done; status shows "
        "who holds it."
    ),
    "vam_find_content": (
        "Search INSTALLED content (clothing, hair, morphs, looks, poses, scenes, plugins) for a "
        "'ref' to pass straight to vam_core_wear. START HERE: no other tool gives a package uid. "
        "Also loose Custom/ files and Saves/scene files (ref = what load_scene takes). "
        "Filter by kind/keyword/gender/creator, paged. 'needsMount': vam_core_wear mounts it "
        "for you (a slower call, not a step). Works with VaM closed."
    ),
    "vam_describe_package": (
        "Describe one installed package: creator, licence, description, dependencies, whether it "
        "needs mounting, and what content it holds (counts by kind, plus the items). Accepts a "
        "versionless name and resolves the highest installed version."
    ),
    HUB_RESOURCES_TOOL: (
        "Find and judge VaM Hub content, free and paid: search (one word works best; by "
        "kind/category; ranked by downloads or rating), then per resource its overview (the "
        "creator's description: rank on THIS, not titles), reviews, updates and detail "
        "(package, files, dependencies). Every reply has the Hub page url (images, videos). "
        "Reads only; needs VaM's Enable Hub on. Install: vam_core_install_package."
    ),
    # P0-3 (audit 01/02): these four read "Hub meta-tool: X", which told an agent nothing.
    "vam_health": (
        "CALL FIRST to see whether VaM is connected (and if not, the ONE cause and what to do), "
        "who holds the lease, live fps/physics speed, how many tools are published, the versions, "
        "and a waiting update when there is one. Reads only."
    ),
    "vam_list_tools": (
        "List the LIVE tool catalogue, filterable. With {name}: that one tool's current input "
        "schema -- use it when your client's cached list looks stale or a tool seems missing. "
        "Reads only."
    ),
    "vam_list_capabilities": (
        "See which providers are present (core, adapters, opted-in plugins) and what each offers, "
        "without dumping every tool. Reads only."
    ),
    "vam_invoke": (
        "Call a tool your client's cached list is missing, by name: {name, arguments} (see "
        "vam_list_tools). Same gates as a direct call. Not for the tools that exist so your "
        "client can ask about them (audio output, installs, plugin approval, the VR camera, the "
        "human lease, VaM MCP updates): call those directly."
    ),
    UPDATE_TOOL: (
        "Install, check for or roll back a VaM MCP release: the hub and VaM's plugin. check "
        "changes nothing. apply needs the version check reported; it downloads and verifies both "
        "halves before switching either, and the reply says what is left (close VaM, restart "
        "your AI app). rollback puts the previous back, offline. Only when the user asks."
    ),
}

#: Meta-tools whose permission CLASS is not READ. Listed so the catalogue, `vam_list_tools`
#: and the derived hints say what they are; each is routed before the lease gate.
_META_TOOL_PERMISSIONS: dict[str, PermissionClass] = {
    "vam_trust_plugin": PermissionClass.DESTRUCTIVE,
    "vam_lease_human": PermissionClass.DESTRUCTIVE,
    UPDATE_TOOL: PermissionClass.DESTRUCTIVE,
}

#: P0-3: what each irreversible op DESTROYS, stated identically on its preview and its
#: commit so an agent knows exactly what it is confirming. Keyed by wire op; built from
#: the two-call records (tools/scene.py, atoms.py), where each op's spec and effect are
#: declared together.
_IRREVERSIBLE_EFFECTS: dict[str, str] = _two_call_effects()


def _core_def(name: str, title: str, description: str, schema: dict[str, Any]) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        title=title,
        description=description,
        input_schema=schema,
        permission=PermissionClass.DESTRUCTIVE,
        provider_id=CORE_PROVIDER_ID,
        kind=ProviderKind.CORE,
    )


@functools.cache
def _hub_validators() -> dict[str, Draft202012Validator]:
    """One compiled validator per always-present hub tool (fixed for the process: built from code),
    and one per merged tool's MEMBER: a merged tool's schema is the union of its modes', so the
    member's own schema is what checks a resolved call's arguments.

    FIRST-PARTY ONLY. A plugin's schema comes from an untrusted manifest, and compiling it would
    hand a stranger's `pattern` regexes to the hub's event loop; plugin calls keep the ABI checks.
    """
    found = _records()
    members = {m: found[m].definition for m in _merges.member_names()}
    defs = [*hub_tool_definitions(), *members.values()]
    return {d.name: Draft202012Validator(d.input_schema) for d in defs}


#: Compiled validators for FIRST-PARTY registry tools (adapters), keyed by name and rebuilt when the
#: published schema object changes (a re-registered provider).
_registry_validators: dict[str, tuple[int, Draft202012Validator]] = {}
#: The same for PLUGIN tools, over the rebuilt schema; None = not checkable, left to the plugin.
#: Keyed on the declared schema OBJECT, held here: the validator holds only the rebuilt copy, so an
#: id() alone could be reused by a reloaded plugin's new schema (review of the minors fix).
_plugin_validators: dict[str, tuple[object, Draft202012Validator | None]] = {}


def check_registry_arguments(tool: ToolDefinition, arguments: Mapping[str, Any]) -> None:
    """Review of P2-1 (finding 2): SDK 1.x checked EVERY tools/call against its inputSchema; 2.x
    checks nothing, and P0-11 covered only the fixed hub surface -- so a first-party ADAPTER tool
    (the VPB tag tools, two of which write) took a wrong type or an unknown key to the wire.

    A third-party PLUGIN tool's schema is untrusted manifest text, so it is never compiled as
    declared (a stranger's `pattern` regex on the event loop, D-041): it is rebuilt from the
    regex-free allow-list first (`plugin_schema.checkable_input_schema`, D-088 amendment).
    """
    if tool.kind is ProviderKind.PLUGIN:
        _check_plugin_arguments(tool, arguments)
        return
    from vam_mcp import vpb_adapter

    try:
        # A merged VPB tool (Task 10 step 10): its mode and that mode's OWN schema, so a refusal
        # names the mode. The published schema is the looser union of the modes'.
        if vpb_adapter.resolve(tool.name, arguments) is not None:
            return
    except vpb_adapter.ModeError as exc:
        raise HubToolError(str(exc), category="bad_request") from exc
    cached = _registry_validators.get(tool.name)
    if cached is None or cached[0] != id(tool.input_schema):
        cached = (
            id(tool.input_schema),
            Draft202012Validator(tool.input_schema or {"type": "object"}),
        )
        _registry_validators[tool.name] = cached
    error = jsonschema.exceptions.best_match(cached[1].iter_errors(dict(arguments)))
    if error is None:
        return
    where = ".".join(str(p) for p in error.absolute_path) or "(arguments)"
    raise HubToolError(f"{tool.name}: {where}: {error.message}", category="bad_request")


def _check_plugin_arguments(tool: ToolDefinition, arguments: Mapping[str, Any]) -> None:
    cached = _plugin_validators.get(tool.name)
    if cached is None or cached[0] is not tool.input_schema:
        from vam_mcp.plugin_schema import checkable_input_schema

        schema = checkable_input_schema(tool.input_schema or {"type": "object"})
        cached = (tool.input_schema, Draft202012Validator(schema) if schema else None)
        _plugin_validators[tool.name] = cached
    if cached[1] is None:
        return
    error = jsonschema.exceptions.best_match(cached[1].iter_errors(dict(arguments)))
    if error is None:
        return
    where = ".".join(str(p) for p in error.absolute_path) or "(arguments)"
    raise HubToolError(f"{tool.name}: {where}: {error.message}", category="bad_request")


def _check_hub_arguments(name: str, arguments: Mapping[str, Any]) -> None:
    """P0-11 (audit 08): refuse a call whose arguments break the tool's published schema.

    The MCP SDK checked types on a direct `tools/call` only, and SDK 2.x drops even that; the
    hub's `validate_args` checks presence and non-empty strings, not types or enums. So a wrong
    type travelled to the bridge. Refused before the lease or VaM is touched, as `bad_request`.
    """
    error = hub_argument_error(name, arguments)
    if error is not None:
        raise HubToolError(error, category="bad_request")


def hub_argument_error(name: str, arguments: Mapping[str, Any]) -> str | None:
    """The P0-11 refusal text for a first-party hub tool's arguments, or None when they fit: the
    direct call's in `_route_raw`, a vam_invoke target's (`_check_target_arguments`), and each
    batch_read op's, against ITS tool's own schema (G-047)."""
    validator = _hub_validators().get(name)
    if validator is None:
        return None
    error = jsonschema.exceptions.best_match(validator.iter_errors(dict(arguments)))
    if error is None:
        return None
    where = ".".join(str(p) for p in error.absolute_path) or "(arguments)"
    return f"{name}: {where}: {error.message}"


@functools.cache
def _hub_tool_names() -> frozenset[str]:
    """The always-present hub surface's names (fixed for the process: built from code)."""
    return frozenset(d.name for d in hub_tool_definitions())


def _meta_title(name: str) -> str:
    """``vam_mcp_update`` -> "VaM MCP Update": the product as people read it (D-084), where
    ``str.title()`` gave "Vam Mcp Update"."""
    words = name.split("_")
    return " ".join({"vam": "VaM", "mcp": "MCP"}.get(word, word.capitalize()) for word in words)


def hub_tool_definitions() -> list[ToolDefinition]:
    """The always-present published tool surface: core get/set/describe + the two-call irreversible
    preview/commit pairs + the meta-tools. Plugin/adapter tools come from the registry on top."""
    defs = list(core_tool_definitions())  # get/set/describe_atom
    for name, spec in IRREVERSIBLE_OPS.items():
        # P3-39: EVERY argument, required and optional, with its real type. This used to build from
        # `spec.required` alone, so an optional argument was unpassable through
        # `additionalProperties: False` -- the gate and expressiveness in direct conflict.
        # `required` still lists only the required ones; the optional ones are merely permitted.
        req_props = {
            k: dict(spec.arg_schema.get(k, {"type": "string"}))
            for k in (*spec.required, *spec.optional)
        }
        defs.append(
            _core_def(
                name,
                f"Preview {spec.wire_tool}",
                f"PREVIEW, changes nothing: {_IRREVERSIBLE_EFFECTS[spec.wire_tool]}. Returns a "
                f"commit_token for {name}{_COMMIT_SUFFIX} (single use; refused if the scene "
                "changes first).",
                {
                    "type": "object",
                    "properties": req_props,
                    "required": list(spec.required),
                    "additionalProperties": False,
                },
            )
        )
        defs.append(
            _core_def(
                name + _COMMIT_SUFFIX,
                f"Commit {spec.wire_tool}",
                f"COMMIT with the commit_token from {name}: "
                f"{_IRREVERSIBLE_EFFECTS[spec.wire_tool]}. Name the target again; options you "
                "leave out are the preview's (state autoCheckpoint:false or merge:true).",
                {
                    "type": "object",
                    "properties": {**req_props, "commit_token": {"type": "string"}},
                    "required": [*spec.required, "commit_token"],
                    "additionalProperties": False,
                },
            )
        )
    for meta_name, schema in _META_TOOL_SCHEMAS.items():
        defs.append(
            ToolDefinition(
                name=meta_name,
                title=_meta_title(meta_name),
                description=_META_TOOL_DESCRIPTIONS[meta_name],
                input_schema=schema,
                permission=_META_TOOL_PERMISSIONS.get(meta_name, PermissionClass.READ),
                provider_id=CORE_PROVIDER_ID,
                kind=ProviderKind.CORE,
            )
        )
    return defs
