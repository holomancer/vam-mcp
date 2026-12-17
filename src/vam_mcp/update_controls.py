# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""1.2 spec B3: the hub's answer when a person presses Update, Check or an update switch in VaM.

The bridge shows those controls only to a hub that offered them (`updateControls` on the status
heartbeat, spec B2) and sends `update_requested`; `dispatch.translate_event` re-gates it, the client
hears it only from a connection it offered the controls to, and the link only from the attached
one. This module is what the hub then does, each answer one word of `wire.UPDATE_RESULTS` that the
bridge words itself:

* **check** looks for a release now (`update_check.check_now`): never twice within
  :data:`CHECK_FLOOR_S` of a press that asked, never inside GitHub's rate-limit wait, and the answer
  is remembered like the daily check's, so health and VaM's news see it.
* **apply** installs the latest release, both halves, through the hub's own `vam_mcp_update`
  runner (`update_apply.apply`, as the hub on the lease: `plugin_update.hub_requester`). A person
  pressing a button in their own VaM is the user acting directly: no MCP client gate applies, and
  the version is one they chose, so a rollback's record of it is dropped (``by_auto`` False, spec
  A4). "started" goes at once; the end state comes through `updateState`. One at a time, and in a
  worker thread, never on the event loop.
* **set** writes `config.toml` (`config_file.set_bool`) at the path the hub reads it from, unless a
  real environment variable sets that switch (`operator_config.env_overrides`: refused,
  "env_override"), at most once per switch every :data:`SET_FLOOR_S`. The next heartbeat carries
  the switches from the live read (spec A6).

While an apply runs, every other answer is reported as "started" again (D-093): the slot VaM
reads to keep Update disabled stays "started" until the apply's own end replaces it.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

from vam_mcp import plugin_update, updater
from vam_mcp.bundle import Bundle
from vam_mcp.lease import Requester
from vam_mcp.transport import UpdateRequested
from vam_mcp.update_apply import Left, left_to_do
from vam_mcp.updater import Fetch, plain_version

logger = logging.getLogger(__name__)

#: The least time between two checks a person asks for in VaM (1.2 spec B3), per hub, on top of
#: GitHub's own rate limit. A press inside it is "rate_limited" and makes no request.
CHECK_FLOOR_S = 300.0

#: `_plan`'s answer for a switched hub: ask for its restart again (`_ask_restart`). Never sent.
_RESTART = "restart"

#: The least time between two installs a person asks for in VaM, per hub (D-092): each one can
#: download both halves, so even a bridge that presses without stopping gets one a minute. A
#: press inside it is "rate_limited" and runs nothing.
APPLY_FLOOR_S = 60.0

#: The least time between two writes of one switch a person asks for in VaM, per hub (D-093):
#: each reads and rewrites config.toml, so a bridge that presses without stopping gets one a
#: switch every few seconds. A press inside it is "rate_limited" and writes nothing.
SET_FLOOR_S = 3.0

#: The hub's `vam_mcp_update` runner (`update_apply.hub_runner`): arguments, lease identity.
Runner = Callable[[Mapping[str, Any], Requester | None], Mapping[str, Any]]


class UpdateControls:
    """What one hub does for a press in VaM. ``report`` sends an answer (None clears it) on the
    status heartbeat, with the news and switches as they are then (`VamLink.set_update_result`).

    ``run_update``: the hub's `vam_mcp_update` runner (None: an apply fails). ``vam_root``: the
    VaM install whose plugin counts as behind. ``bundle``: the release bundle this hub runs from
    ("find": `bundle.find_bundle`). ``fetch``, ``clock`` (monotonic, the floors) and ``wall``
    (epoch, the check's state) are for tests. ``on_saved`` runs after a switch was written (the
    runtime wakes the auto-update pass)."""

    def __init__(
        self,
        env: Mapping[str, str],
        *,
        vam_root: Path | None,
        report: Callable[[str | None], None],
        run_update: Runner | None,
        fetch: Fetch | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        on_saved: Callable[[], None] | None = None,
        bundle: Bundle | None | Literal["find"] = "find",
        restart: Callable[[], bool] | None = None,
    ) -> None:
        self._env = env
        self._vam_root = vam_root
        self._report = report
        self._run_update = run_update
        self._fetch = fetch
        self._clock = clock
        self._wall = wall
        self._bundle = bundle
        self._restart = restart
        self._on_saved = on_saved
        self._last_check: float | None = None
        self._last_apply: float | None = None
        # Switch -> when a press last asked to set it (`SET_FLOOR_S`).
        self._last_set: dict[str, float] = {}
        # Release -> the answer its protocol refusal gave (spec F2), for this hub's lifetime.
        self._refused: dict[str, str] = {}
        self._applying = False
        # Where the presses answered "started" during the running apply want their answer (D-094,
        # Round 2): each is cleared when the apply ends, which only its own press answers.
        self._told_started: list[Callable[[str | None], None]] = []
        self._set_lock = threading.Lock()
        self._tasks: set[asyncio.Task[str | None]] = set()

    # --- what the heartbeat says ----------------------------------------------------------

    def switches(self) -> tuple[bool | None, bool]:
        """(auto_update, update_check) from the live read (spec A6). auto_update is the STORED
        value, not the one the check being off forces off (D-093): VaM words "on, but waits for
        the daily check" itself from the two, so a file that says on never shows off, and turning
        the check back on never starts installing unannounced.

        auto_update is None (not sent, so VaM draws no switch) for a hub that is not the release
        bundle (D-095): auto-update installs nothing there (D-089), and with it on by default VaM
        would otherwise tell every pip, uvx, source and extension user that new releases install
        by themselves."""
        from vam_mcp.operator_config import live_update_settings

        settings = live_update_settings(self._env, config_path=None)
        auto = settings.auto_stored if self._the_bundle() is not None else None
        return auto, settings.check

    # --- a press ---------------------------------------------------------------------------

    def request(self, event: UpdateRequested) -> None:
        """A press, from the link (on the event loop): answered in a task of its own, so the
        connection's pump never waits on a check or an apply."""
        task = asyncio.get_running_loop().create_task(self.respond(event))
        self._tasks.add(task)  # held, or the task can be collected mid-answer
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task[str | None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("answering a press in VaM failed", exc_info=task.exception())

    async def respond(self, event: UpdateRequested) -> str | None:
        """Answer one press, report the answer to where the press asked for it
        (``event.answer_to``, else ``report``), and return it."""
        report = event.answer_to if event.answer_to is not None else self._report
        result: str | None
        try:
            if event.mode == "check":
                result = await self._check()
            elif event.mode == "apply":
                result = await self._apply(report)
            elif event.mode == "set" and event.setting is not None and type(event.on) is bool:
                result = self._set_floor(event.setting) or await asyncio.to_thread(
                    self._set, event.setting, event.on
                )
            else:  # translate_event never makes one; a typed event built by hand might
                result = "failed"
        except Exception:  # noqa: BLE001 - a press must get an answer, whatever broke
            # The catch-all under the narrower ones: an apply's plan (the state file, `_left`)
            # ran outside them, and a press with no answer leaves VaM's Update disabled.
            logger.exception("answering the update press from VaM failed")
            result = "failed"
        if result == "saved" and self._on_saved is not None:
            self._on_saved()  # on the loop, not in the worker thread that wrote the file
        # D-093: while an apply runs, its "started" keeps the slot (VaM keeps Update disabled on
        # it); this press's effect, if any, is in the switches the same heartbeat carries.
        if self._applying:
            if report not in self._told_started:  # a bridge pressing on is remembered once
                self._told_started.append(report)
            report("started")
            return result
        report(result)
        # The apply that ended answered its own press just now: every other VaM it kept on
        # "started" is cleared, each where it asked (Round 2).
        told, self._told_started = self._told_started, []
        for other in told:
            if other != report:
                other(None)
        return result

    # --- check -----------------------------------------------------------------------------

    async def _check(self) -> str:
        now = self._clock()
        last = self._last_check
        if last is not None and now - last < CHECK_FLOOR_S:
            return "rate_limited"
        # Taken BEFORE the request, so a press while this one asks never reaches GitHub; given
        # back when no request was made after all ("busy", GitHub's own wait, no source).
        self._last_check = now
        try:
            result, asked = await asyncio.to_thread(self._check_now)
        except Exception:  # noqa: BLE001 - a press must get an answer, whatever broke
            # A request may have gone out before it raised: the floor stays taken.
            logger.exception("the update check asked for in VaM failed")
            return "failed"
        if not asked:
            self._last_check = last
        return result

    def _check_now(self) -> tuple[str, bool]:
        """The answer, and whether a request was made."""
        from vam_mcp.update_check import check_now, state_path

        if updater.RELEASE_SOURCE == "none":
            return "failed", False  # nowhere to ask
        fetch = self._fetch if self._fetch is not None else updater.release_fetch()
        now = self._wall()
        got = check_now(state_path(self._env), fetch, now, repo=updater.RELEASE_SOURCE)
        if got is None:
            return "busy", False  # another hub on this state folder is checking right now
        state, asked = got
        if state.retry_at > now:
            return "rate_limited", asked
        if state.failed:
            return "failed", asked
        return ("checked" if self._left(state.latest).behind else "up_to_date"), asked

    def _left(self, latest: str) -> Left:
        """What an apply of ``latest`` would still do here (`update_apply.left_to_do`, the one
        judgement the apply and VaM's news share)."""
        release = plain_version(latest)
        if release is None:
            return Left(
                hub=False, hub_stuck=False, plugin=False, switched=False, plugin_waiting=False
            )
        return left_to_do(self._the_bundle(), self._vam_root, release)

    def _the_bundle(self) -> Bundle | None:
        if self._bundle == "find":
            from vam_mcp.bundle import find_bundle

            return find_bundle()
        return self._bundle

    # --- apply -----------------------------------------------------------------------------

    async def _apply(self, report: Callable[[str | None], None]) -> str | None:
        if self._applying:
            return "busy"
        self._applying = True  # before any await: two presses in one tick start one apply
        try:
            version, answer = await asyncio.to_thread(self._plan)
            if version is None and answer != _RESTART:
                return answer  # nothing to download; None: `updateState` says where it stands
            refused = self._refused.get(version) if version is not None else None
            if refused is not None:
                return refused  # this release's protocol refusal, remembered: no download
            now = self._clock()
            last = self._last_apply
            if last is not None and now - last < APPLY_FLOOR_S:
                return "rate_limited"
            # A runner call or a restart request: even a hostile bridge gets one a minute.
            self._last_apply = now
            if version is None:
                return await asyncio.to_thread(self._ask_restart)
            report("started")
            result, keep_floor = await asyncio.to_thread(self._apply_now, version)
            if not keep_floor:
                self._last_apply = last  # nothing downloaded or asked: the floor is given back
            return result
        finally:
            self._applying = False

    def _plan(self) -> tuple[str | None, str | None]:
        """(the release to apply, None), or (None, the answer) when there is nothing to download:
        the hub switched to the release and restarts into it once idle ("started"; `updateState`
        "restarting"), the plugin half is staged or installed and waits only for VaM (None:
        `updateState` says so), the hub alone is behind and does not update itself
        ("hub_first"), or nothing is behind ("up_to_date"). Files only: no request (D-092)."""
        from vam_mcp.update_check import read_state, state_path

        latest = read_state(state_path(self._env)).latest
        left = self._left(latest)
        if left.hub or left.plugin:
            return plain_version(latest), None
        if left.hub_stuck:
            return None, "hub_first"
        if left.switched:
            # The hub restarts into it once idle; updateState "restarting" (D-092). The press
            # asks for that restart again (`_ask_restart`), so "started" is true.
            return None, _RESTART
        if left.plugin_waiting:
            return None, None
        return None, "up_to_date"

    def _ask_restart(self) -> str:
        """A switched hub: ask the shared hub to restart into what `current.json` names, as the
        apply does once it switched (`update_apply.press_restart`). "started" once a daemon
        answered; "failed", logged, when none did (or nothing can ask)."""
        restart = self._restart
        try:
            asked = restart is not None and bool(restart())
        except Exception:  # noqa: BLE001 - a press must get an answer, whatever broke
            logger.warning("the restart asked for in VaM could not be requested", exc_info=True)
            return "failed"
        if not asked:
            logger.warning(
                "the restart asked for in VaM: no shared hub answered, so the hub is not "
                "restarting; stop it and start your AI app again to move to the new version"
            )
            return "failed"
        return "started"

    def _apply_now(self, version: str) -> tuple[str | None, bool]:
        """The answer, and whether the press keeps the apply floor (False: the runner refused
        before downloading anything, and asked GitHub nothing it will ask again)."""
        from vam_mcp.update_apply import NotLatest, ProtocolMismatch, UpdateBusy

        run = self._run_update
        if run is None:
            return "failed", False
        try:
            out = run(
                {"mode": "apply", "version": version, "parts": "both"},
                plugin_update.hub_requester(),
            )
        except UpdateBusy:
            return "busy", False  # the update lock is held: nothing was asked or downloaded
        except ProtocolMismatch as exc:
            # Found by downloading the release's package (a hub outside the bundle): remembered
            # for this release, so a press again answers without downloading it again.
            logger.warning("the update asked for in VaM was refused: %s", exc)
            self._refused[version] = exc.result
            return exc.result, True
        except NotLatest:
            # A newer release than the panel showed: install nothing the person did not see.
            # The saved check is refreshed, so the next heartbeat names it, and they press again.
            try:
                word, asked = self._refresh_check()
            except Exception:  # noqa: BLE001 - a press must get an answer, whatever broke
                logger.exception("the check after a newer release was found failed")
                return "failed", True
            # Given back only when the refresh asked: the saved release is then the new one.
            # One that asked nothing (GitHub's wait, another hub checking) left it stale.
            return word, not asked
        except updater.RateLimited:
            return "rate_limited", True
        except updater.UpdateError as exc:
            logger.warning("the update asked for in VaM did not go through: %s", exc)
            return "failed", True
        except Exception:  # noqa: BLE001 - a press must get an answer, whatever broke
            logger.exception("the update asked for in VaM failed")
            return "failed", True
        return _outcome(out), True

    def _refresh_check(self) -> tuple[str, bool]:
        """The saved check refreshed after a newer release was found: the answer, and whether a
        request was made."""
        from vam_mcp.update_check import check_now, state_path

        fetch = self._fetch if self._fetch is not None else updater.release_fetch()
        now = self._wall()
        got = check_now(state_path(self._env), fetch, now, repo=updater.RELEASE_SOURCE)
        if got is None:
            return "busy", False  # another hub is checking, and saves what it finds
        state, asked = got
        if state.retry_at > now:
            return "rate_limited", asked
        return ("failed" if state.failed else "checked"), asked

    # --- set -------------------------------------------------------------------------------

    def _set_floor(self, setting: str) -> str | None:
        """The answer "rate_limited" inside :data:`SET_FLOOR_S` of the last press that asked for
        this switch (that press's time stays); else None, and the floor starts now. On the loop."""
        now = self._clock()
        last = self._last_set.get(setting)
        if last is not None and now - last < SET_FLOOR_S:
            return "rate_limited"
        self._last_set[setting] = now
        return None

    def _set(self, setting: str, on: bool) -> str:
        # One at a time: each set reads the file and writes it whole, so two presses on
        # different switches at once would otherwise lose the first one's change.
        with self._set_lock:
            return self._set_held(setting, on)

    def _set_held(self, setting: str, on: bool) -> str:
        from vam_mcp.config_file import ConfigFileError, config_path, set_bool
        from vam_mcp.operator_config import env_overrides

        if env_overrides(self._env, setting):
            return "env_override"
        path = config_path(self._env)  # where `live_update_settings` reads it
        try:
            set_bool(path, setting, on)
        except ConfigFileError as exc:
            # Its text names the file and the setting, never a value.
            logger.warning("a switch set in VaM was not saved: %s", exc)
            return "failed"
        except OSError as exc:
            logger.warning(
                "a switch set in VaM was not saved: %s could not be written (%s)",
                path,
                type(exc).__name__,
            )
            return "failed"
        logger.info("VaM set %s to %s in %s", setting, "true" if on else "false", path)
        return "saved"


def _outcome(out: Mapping[str, Any]) -> str | None:
    """The answer for what the runner did (`update_apply.apply`'s reply). The hub half
    `not_applied` (behind, and this hub does not update itself): "hub_first", whatever the plugin
    half did, since only the person can update this hub (D-092). Nothing applied or staged: both
    halves were already at that version, "up_to_date". Otherwise None: `updateState` says it."""
    hub = out.get("hub")
    if isinstance(hub, Mapping) and hub.get("state") == "not_applied":
        return "hub_first"
    if not out.get("applied") and not out.get("staged"):
        return "up_to_date"
    return None
