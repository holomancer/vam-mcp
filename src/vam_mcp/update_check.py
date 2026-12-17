# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The hub's cached daily check for a new release (update-channel spec 7.1).

WHO CHECKS: the hub, and only the hub. The in-VaM plugin never goes online; the hub passes it, and
`vam_health`, only a version number that passed `updater.parse_version`.

WHEN: at most once a day per machine, remembered in `update-check.json` in the hub's state folder
(`checked_at`, `latest`, `etag`, the assets' names, sizes and digests). The first check is a minute
after the hub starts, never in the startup path, and runs in a worker thread with a 5-second
timeout, so a slow GitHub never holds up a tool call. A 304 (nothing changed since our ETag) keeps
what was known. A failure keeps what was known and waits a day; a rate limit waits for GitHub's
reset, but never more than a day. An unknown remote state is never "update available".

WHEN NOT: with `updater.RELEASE_SOURCE` "none" (it names this repo since D-075), with
`update_check` off, for a source checkout (an editable install from a folder with `.git`) and for
an own version that does not parse. Then not one request is made. A Claude Desktop extension is
editable too (uv installs it so), but it is no checkout: its check runs like a package's.

TWO HUBS, ONE STATE FOLDER (a second VaM install, or a hub for each port): a lock file beside the
state means one of them asks, and the other reads the answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import secrets
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import vam_mcp
from vam_mcp import plugin_update, updater
from vam_mcp.auth import WIRE_PROTOCOL
from vam_mcp.bundle import (
    Bundle,
    command_line,
    find_bundle,
    module_command_line,
    python_command_line,
    read_current,
    replace_retrying,
)
from vam_mcp.operator_config import (
    ENV_UPDATE_CHECK,
    UpdateSettings,
    live_update_settings,
)
from vam_mcp.updater import (
    Fetch,
    NoRelease,
    RateLimited,
    Release,
    ReleaseAsset,
    fetch_latest,
    is_newer,
    parse_version,
    plain_version,
    valid_etag,
)
from vam_mcp.wire import UpdateNews

logger = logging.getLogger(__name__)

STATE_NAME = "update-check.json"
LOCK_NAME = "update-check.lock"

#: At most one automatic check a day.
DAY_S = 86400.0
#: The first check waits this long after the hub starts: never in the startup path.
FIRST_DELAY_S = 60.0
#: A rate limit whose reset is already past still waits this long, so a skewed clock cannot turn
#: the check into a loop of requests.
MIN_RETRY_S = 300.0
#: A lock file older than this was left by a hub that died mid-check.
LOCK_STALE_S = 600.0
#: A `checked_at` up to this far ahead of `now` is the same clock, read a moment apart by two hubs
#: sharing one state folder (G-063); further ahead, the clock moved backwards.
CLOCK_SLACK_S = 300.0

#: What `failed` may say: hub-written words only, never the network's.
FAILED_RATE_LIMITED = "rate limited by GitHub"
FAILED_CHECK = "the check could not be completed"

#: Every notice says how to turn the check off (spec 7.1).
TURN_OFF = (
    f"set update_check = false in VaM MCP's config.toml, or {ENV_UPDATE_CHECK}=false in the "
    "environment your AI app starts VaM MCP with"
)
RELEASES_PAGE = f"https://github.com/{updater.DEFAULT_REPO}/releases"


@dataclass(frozen=True)
class CheckState:
    """What the last check found. All zero / empty: never checked."""

    checked_at: float = 0.0
    retry_at: float = 0.0
    etag: str = ""
    latest: str = ""
    #: name -> {"url", "size", "digest", "repo"}, as the release listed them. "repo" is the
    #: repository the asset's download is bound to (G-078), kept so auto-update can rebuild the
    #: release without asking GitHub again (1.2 spec A2, :func:`release_from_state`).
    assets: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    failed: str = ""
    #: D-093: this answer came from a check a person asked for (VaM's Check now,
    #: :func:`check_now`), not the daily one. `update_check` governs AUTOMATIC requests only, so
    #: such an answer is shown even while the switch is off (:func:`update_view`). Additive: the
    #: 1.0-1.1 reader takes the keys it knows and ignores this one.
    by_person: bool = False


def state_path(env: Mapping[str, str] | None = None) -> Path:
    from vam_mcp.shared_hub import state_dir

    return state_dir(env) / STATE_NAME


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _asset_entry(value: object) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    url, size, digest = value.get("url"), value.get("size"), value.get("digest")
    if not isinstance(url, str) or isinstance(size, bool) or not isinstance(size, int):
        return None
    if digest is not None and not isinstance(digest, str):
        return None
    # A file a 1.0-1.1 hub wrote names no repo: its assets came from the automatic check's
    # source, read now (not a default fixed at import). One that names a repo is gated like the
    # API answer's own (G-078): a tampered binding reads as a fresh start, never as a download
    # from somewhere else.
    repo = value.get("repo", updater.RELEASE_SOURCE)
    if "repo" in value and not updater.valid_repo(repo):
        return None
    return {"url": url, "size": size, "digest": digest, "repo": repo}


def read_state(path: Path) -> CheckState:
    """The remembered state; a missing or damaged file is a fresh start (``CheckState()``).

    Every field is checked, and `latest` and `etag` are gated again: the file sits in a folder the
    user can write, so it is read as untrusted as the network it came from.
    """
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # RecursionError: nesting past json's limit
        return CheckState()
    if not isinstance(doc, dict):
        return CheckState()
    checked_at, retry_at = _finite(doc.get("checked_at", 0)), _finite(doc.get("retry_at", 0))
    etag, latest, failed = doc.get("etag", ""), doc.get("latest", ""), doc.get("failed", "")
    raw_assets = doc.get("assets", {})
    if checked_at is None or retry_at is None or not isinstance(raw_assets, dict):
        return CheckState()
    if not all(isinstance(v, str) for v in (etag, latest, failed)):
        return CheckState()
    assets: dict[str, dict[str, Any]] = {}
    for name, value in raw_assets.items():
        entry = _asset_entry(value)
        if entry is None:
            return CheckState()
        assets[str(name)] = entry
    return CheckState(
        checked_at=checked_at,
        retry_at=retry_at,
        etag=etag if valid_etag(etag) else "",
        latest=plain_version(latest) or "",
        assets=assets,
        failed=failed if failed in (FAILED_RATE_LIMITED, FAILED_CHECK) else "",
        # Read leniently (D-093): anything but `true` is the daily check's, and a damaged mark
        # costs only the mark, never the release the file names.
        by_person=doc.get("by_person", False) is True,
    )


def write_state(path: Path, state: CheckState) -> None:
    """Atomically (:func:`write_json`)."""
    write_json(path, asdict(state))


def write_json(path: Path, doc: Any) -> None:
    """Atomically: a unique temp file beside it, then a replace, so a reader (another hub) sees the
    old file or the new one, never half of one. On Windows the replace is refused while a reader
    holds the file open (another hub's `read_state`, `doctor`), so it is retried briefly (G-064).
    Also `auto_update.write_state`'s writer."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(doc, f, indent=2)
        replace_retrying(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def next_due(state: CheckState) -> float:
    """When the next check is due, in epoch seconds."""
    if state.checked_at <= 0:
        return 0.0
    if state.retry_at > 0:
        return min(state.retry_at, state.checked_at + DAY_S)
    return state.checked_at + DAY_S


def due(state: CheckState, now: float) -> bool:
    """Is a check due at ``now``? A `checked_at` more than :data:`CLOCK_SLACK_S` in the future
    means the clock moved backwards: the check is due, rather than postponed until the clock
    catches up (Review Focus 3). Less than that is another hub's check, written a moment after
    this hub read its own clock (G-063): not due."""
    if state.checked_at > now + CLOCK_SLACK_S:
        return True
    return now >= next_due(state)


@contextlib.contextmanager
def _check_lock(path: Path) -> Iterator[bool]:
    """True when this process holds the check lock: created exclusively, so of two hubs on one
    state folder only one asks. A lock left by a hub that died mid-check is taken over once it
    is :data:`LOCK_STALE_S` old, by the file system's clock (the one its mtime is on)."""
    lock = path.with_name(LOCK_NAME)
    lock.parent.mkdir(parents=True, exist_ok=True)
    held = False
    for _ in range(2):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                seen = lock.stat()
            except OSError:
                continue
            age = time.time() - seen.st_mtime
            if age < LOCK_STALE_S and age > -LOCK_STALE_S:
                break
            _take_over_stale(lock, seen)
            continue
        os.close(fd)
        held = True
        break
    try:
        yield held
    finally:
        if held:
            with contextlib.suppress(OSError):
                lock.unlink()


def _take_over_stale(lock: Path, seen: os.stat_result) -> None:
    """Move a lock that ``seen`` showed stale out of the way (G-063). Renamed aside, never
    unlinked by name: two hubs can judge it stale together, and the second's unlink removed the
    lock the first had just created in its place, so both held it. The file renamed is checked to
    be the one judged stale (same file id and mtime); a lock created since is put back, where its
    holder removes it."""
    aside = lock.with_name(f"{lock.name}.stale-{secrets.token_hex(4)}")
    try:
        os.rename(lock, aside)
    except OSError:
        return  # gone already: another hub moved it first
    try:
        moved = aside.stat()
    except OSError:
        return
    if (moved.st_ino, moved.st_mtime_ns) != (seen.st_ino, seen.st_mtime_ns):
        with contextlib.suppress(OSError):
            os.rename(aside, lock)
        return
    with contextlib.suppress(OSError):
        aside.unlink()


def _ask(state: CheckState, fetch: Fetch, now: float, repo: str) -> CheckState:
    """One request, and what it means for the remembered state. Never raises."""
    try:
        release = fetch_latest(fetch, etag=state.etag, repo=repo)
    except NoRelease:
        return CheckState(checked_at=now)
    except RateLimited as exc:
        # G-065: the wait GitHub asked for, from OUR now, when the answer said it in a way no
        # clock skew bends; else its reset (on GitHub's clock), which the clamp below bounds.
        if exc.delay is not None:
            reset = now + exc.delay
        else:
            reset = exc.retry_at if exc.retry_at > 0 else now + DAY_S
        retry_at = min(max(reset, now + MIN_RETRY_S), now + DAY_S)
        return CheckState(
            checked_at=now,
            retry_at=retry_at,
            etag=state.etag,
            latest=state.latest,
            assets=state.assets,
            failed=FAILED_RATE_LIMITED,
        )
    except Exception:  # noqa: BLE001 - any failure: keep what was known, wait a day
        return CheckState(
            checked_at=now,
            etag=state.etag,
            latest=state.latest,
            assets=state.assets,
            failed=FAILED_CHECK,
        )
    if release is None:  # 304: unchanged since our ETag
        return CheckState(checked_at=now, etag=state.etag, latest=state.latest, assets=state.assets)
    return CheckState(
        checked_at=now,
        etag=release.etag,
        latest=release.version,
        assets={
            name: {"url": a.url, "size": a.size, "digest": a.digest, "repo": a.repo}
            for name, a in release.assets.items()
        },
    )


def release_from_state(state: CheckState) -> Release | None:
    """The release the daily check found, rebuilt from what it remembered, or None when it knows
    none (never checked, no public release, or every check so far failed). Auto-update applies
    this (1.2 spec A2): it never makes a GitHub request of its own, and each asset keeps the repo
    its download is bound to (G-078). Its files are still downloaded against their size and
    sha256 (`updater.download_verified`); an asset the release listed without a digest stays
    one that is never downloaded."""
    if not state.latest:
        return None
    return Release(
        version=state.latest,
        assets={
            name: ReleaseAsset(
                url=entry["url"],
                size=entry["size"],
                digest=entry["digest"],
                repo=entry.get("repo", updater.RELEASE_SOURCE),
            )
            for name, entry in state.assets.items()
        },
        etag=state.etag,
    )


def check_once(
    path: Path, fetch: Fetch, now: float, *, repo: str = updater.DEFAULT_REPO
) -> CheckState:
    """Check if one is due, remember the answer, and return the state. Makes at most one request;
    makes none when the check is not due or another hub is checking right now."""
    state = read_state(path)
    if not due(state, now):
        return state
    with _check_lock(path) as held:
        if not held:
            return state
        state = read_state(path)  # another hub may have finished while we waited for the lock
        if not due(state, now):
            return state
        new = _ask(state, fetch, now, repo)
        try:
            write_state(path, new)
        except OSError as exc:
            # G-064: still refused after the retry. The request was made, so its answer stays
            # this hub's (it waits for the next due time); the file still says due, so the next
            # hub start asks once more.
            logger.warning(
                "automatic update check: its answer could not be saved (%s)", type(exc).__name__
            )
        return new


def check_now(
    path: Path, fetch: Fetch, now: float, *, repo: str = updater.DEFAULT_REPO
) -> tuple[CheckState, bool] | None:
    """A check a person asked for (VaM's Check button, 1.2 spec B3): made even when the daily one
    is not due, and remembered like it, so health and VaM's news see the answer. Returns the
    state and whether a request was made. Never inside GitHub's rate-limit wait: while one runs,
    the state comes back as it was and no request is made (its `retry_at` is still ahead of
    ``now``). None, and no request, while another hub is checking. The caller bounds how often a
    person may ask (`update_controls.CHECK_FLOOR_S`)."""
    with _check_lock(path) as held:
        if not held:
            return None
        state = read_state(path)
        # A wait set more than a day ahead is a clock that moved backwards, as in `due`.
        if now < state.retry_at <= now + DAY_S + CLOCK_SLACK_S:
            return state, False
        # D-093: marked as a person's, so its answer shows while the daily check is off.
        new = replace(_ask(state, fetch, now, repo), by_person=True)
        try:
            write_state(path, new)
        except OSError as exc:
            # As in check_once (G-064): the answer is still this one's to report.
            logger.warning(
                "update check asked for in VaM: its answer could not be saved (%s)",
                type(exc).__name__,
            )
        return new, True


def editable_root() -> Path | None:
    """The folder vam-mcp is installed EDITABLE from, or None when it is not an editable install.
    Read from the installed distribution's `direct_url.json` (PEP 610).

    Editable is not the same as a developer's checkout: a Claude Desktop extension starts the hub
    with `uv run --directory <extension folder>`, and uv installs the project editable by default
    (review of PR 1). :func:`install_kind` looks at what the folder holds.
    """
    from importlib import metadata
    from urllib.parse import urlsplit
    from urllib.request import url2pathname

    try:
        text = metadata.distribution("vam-mcp").read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return None
    if not text:
        return None
    try:
        doc = json.loads(text)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    info, url = doc.get("dir_info"), doc.get("url")
    if not isinstance(info, dict) or info.get("editable") is not True or not isinstance(url, str):
        return None
    parts = urlsplit(url)
    if parts.scheme != "file":
        return None
    return Path(url2pathname(parts.path))


def _is_vam_mcp_extension(folder: Path) -> bool:
    """Does ``folder`` hold the `manifest.json` that `scripts/build_mcpb.py` writes into vam-mcp's
    Claude Desktop extension? Matched on what is specific to ours: an MCPB manifest (it has a
    `manifest_version`) named vam-mcp whose server starts our entry point."""
    try:
        doc = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict) or not isinstance(doc.get("manifest_version"), str):
        return False
    server = doc.get("server")
    return (
        doc.get("name") == "vam-mcp"
        and isinstance(server, dict)
        and server.get("entry_point") == "src/vam_mcp/__main__.py"
    )


def _fixed_skip() -> str:
    """Why the automatic check makes no request for as long as this hub runs; "" when it may."""
    if updater.RELEASE_SOURCE == "none":
        return "no public release source yet"
    if parse_version(vam_mcp.__version__) is None:
        return f"this VaM MCP's own version ({vam_mcp.__version__}) is not a release version"
    if install_kind() == "source":
        return "this is a source checkout"
    return ""


def _setting_skip(env: Mapping[str, str] | None) -> str:
    """Why the switch keeps the check off right now; "" when it is on. Read LIVE (1.2 spec A6,
    `operator_config.live_update_settings`): a value the environment sets wins, and one from
    `config.toml` is read from the file again, so an edit there takes effect without a restart."""
    from vam_mcp.operator_config import _is_word, live_update_settings

    source: Mapping[str, str] = dict(os.environ) if env is None else env
    settings = live_update_settings(source, config_path=None)
    if settings.check:
        return ""
    if settings.off_by in source and not _is_word(source[settings.off_by]):
        return f"{settings.off_by} is not a recognised value"
    return f"turned off by {settings.off_by}"


def skip_reason(env: Mapping[str, str] | None = None) -> str:
    """Why the automatic check makes no request at all; "" when it runs."""
    return _fixed_skip() or _setting_skip(env)


async def run_daily(
    env: Mapping[str, str] | None = None,
    *,
    fetch: Fetch | None = None,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    on_answer: Callable[[], None] | None = None,
) -> None:
    """The hub's background task: check once a day, for as long as the hub runs.

    Nothing it does can reach the hub: every failure is logged and waited out, and the request
    runs in a worker thread, so a slow server holds up nothing. Cancelled with the hub.

    The switch is read again before every check (1.2 spec A6): turned off in `config.toml`, the
    next check is not made, and while it is off it is looked at again every
    :data:`FIRST_DELAY_S`, so turning it back on needs no restart either. ``on_answer`` runs after
    each check (the auto-update pass, which acts on what it cached).
    """
    reason = _fixed_skip()
    if reason:
        logger.info("automatic update check: off (%s)", reason)
        return
    real_fetch = fetch if fetch is not None else updater.release_fetch()
    path = state_path(env)
    repo = updater.RELEASE_SOURCE
    await sleep(FIRST_DELAY_S)
    said = ""
    while True:
        try:
            off = _setting_skip(env)
            if off:
                if off != said:
                    logger.info("automatic update check: off (%s)", off)
                said, wait = off, FIRST_DELAY_S
            else:
                said = ""
                state = await asyncio.to_thread(check_once, path, real_fetch, clock(), repo=repo)
                wait = next_due(state) - clock()
                if on_answer is not None:
                    on_answer()
        except Exception:  # noqa: BLE001 - the check is optional; the hub is not
            logger.warning("automatic update check failed; trying again tomorrow", exc_info=True)
            wait = DAY_S
        await sleep(min(max(wait, FIRST_DELAY_S), DAY_S))


# -- what the hub says about it ------------------------------------------------------------------


def install_kind() -> str:
    """How this vam-mcp was installed:

    * "bundle": the release zip's own Python, in `<VaM>/vam-mcp/python/` with `boot.py` and
      `app/` beside it (:func:`vam_mcp.bundle.find_bundle`);
    * "source": editable from a folder that holds `.git` (a developer's checkout; no automatic
      check is made for it);
    * "mcpb": editable from vam-mcp's Claude Desktop extension folder (its `manifest.json`);
    * "package": anything else, including an editable install from any other folder.
    """
    if find_bundle() is not None:
        return "bundle"
    root = editable_root()
    if root is not None:
        if (root / ".git").exists():  # a worktree's `.git` is a file
            return "source"
        if _is_vam_mcp_extension(root):
            return "mcpb"
    return "package"


#: The first plugin version whose setup screen has the Updates section and its Update now button
#: (1.2 spec B2; CHANGELOG 1.2.0: "shows only when both halves are 1.2.0 or newer"). An older
#: plugin, or none, has no Update now to press.
UPDATE_NOW_SINCE = "1.2.0"

#: Update now, where a person finds it: the bridge's own words (`UpdateText.WhereTheButtonIs`,
#: VaM's message-log line for a new release), so the two surfaces name the same button the same
#: way (G11 of the 1.2.0 live run).
UPDATE_NOW_ROUTE = (
    "press Update now in VaM MCP's setup screen (F1, then Open setup screen under VaM MCP)"
)
#: The agent's route, as VaM's message-log line names it.
ASK_THE_AGENT_ROUTE = "ask your AI app to update VaM MCP (its vam_mcp_update tool)"


def has_update_now(plugin: str | None) -> bool:
    """Does VaM's setup screen have Update now for the installed plugin ``plugin`` (its plain
    version; None: none, or unreadable)? Only from :data:`UPDATE_NOW_SINCE`."""
    return plugin is not None and is_newer(plugin, UPDATE_NOW_SINCE) is False


def apply_command(kind: str) -> str | None:
    """The terminal route for install ``kind``, as a person types it, or None where there is none
    (review round 1 of the 1.2.0 wording, I1: name a command only where that install can run it).

    `vam-mcp` is on PATH for none of these for certain (the extension puts none there, and
    `pip install --user` often leaves it off, docs/DEVELOPMENT.md), so each names its own:

    * "bundle": the release zip's Python and boot.py by their real paths (`bundle.command_line`;
      this kind is only ever "bundle" when :func:`find_bundle` found the bundle);
    * "source": the checkout's own environment's Python, `-m vam_mcp`
      (`bundle.module_command_line`);
    * "package" (pip, or anything else): that environment's Python, `-m vam_mcp`, as for a
      checkout. Never a uvx or PyPI form: VaM MCP is not on PyPI (review round 3, I1);
    * "mcpb": none. Claude Desktop runs the extension in an environment of its own, with no
      command a person runs; Update now and the agent's tool remain.
    """
    if kind == "bundle":
        return f"`{command_line('update', '--apply')}`"
    if kind == "mcpb":
        return None
    return f"`{module_command_line('update', '--apply')}`"


def update_routes(kind: str, *, plugin: str | None) -> str:
    """The easy ways to install the waiting release on this install, in this order: Update now in
    VaM (only where ``plugin`` has it), asking the agent, and the terminal command this install
    can run (:func:`apply_command`). ONE wording for `vam_health`'s `update.how` and `vam-mcp
    doctor`'s fix (G11 of the 1.2.0 live run; evidence rule 11), and the same routes as VaM's
    message-log line. ``plugin``: the plugin VaM runs when that is known, else the installed one
    (whose setup screen would have the button). Hub-written text only."""
    routes = [UPDATE_NOW_ROUTE] if has_update_now(plugin) else []
    routes.append(ASK_THE_AGENT_ROUTE)
    command = apply_command(kind)
    if command is not None:
        routes.append(f"with VaM closed run {command}")
    if len(routes) == 1:
        return routes[0]
    return ", ".join(routes[:-1]) + f", or {routes[-1]}"


def how_to_update(
    kind: str, *, hub_behind: bool, plugin_behind: bool, plugin: str | None = None
) -> str:
    """What a person does to take the update, for this install. Hub-written text only.

    The release zip updates both halves through :func:`update_routes`. Any other install updates
    the hub the way it was installed, then the plugin through the same routes (the plugin half
    still installs there; Update now refuses it while the hub is behind, so the hub goes first).
    ``plugin``: the plain version of the plugin whose setup screen a person would press Update now
    in (VaM's running one when known, else the installed one), which says whether it exists."""
    if kind == "bundle":
        return update_routes(kind, plugin=plugin)
    steps = []
    if hub_behind:
        if kind == "mcpb":
            # README, Claude Desktop: quit it (and any other session using vam-mcp) first, because
            # the shared hub runs from the extension's folder while it is up.
            steps.append(
                "quit Claude Desktop and any other session using VaM MCP, then install the new "
                f"VaM MCP .mcpb from {RELEASES_PAGE} by dragging it onto Claude Desktop's "
                "Settings > Desktop app > Extensions"
            )
        elif kind == "source":
            steps.append(
                "pull the latest source and reinstall it (git pull, then pip install -e .)"
            )
        else:
            # Review round 3, I1: VaM MCP is not on PyPI (docs/DEVELOPMENT.md, RELEASING.md), and
            # a release ships no wheel asset, only the zips, the DLL and GitHub's Source code
            # archives: so the hub half is a reinstall from the new release's source.
            steps.append(
                "reinstall VaM MCP from the new release's source the way you installed this one "
                f"(its Source code archive on {RELEASES_PAGE}, or git pull in your checkout; with "
                f"pip: `{python_command_line('-m pip install <that folder>')}`), then restart your "
                "AI app"
            )
    if plugin_behind:
        routes = f"update VaM's plugin: {update_routes(kind, plugin=plugin)}"
        steps.append(f"then {routes}" if steps else routes)
    return "; ".join(steps)


def _plugin_step() -> str:
    """A person's step for the plugin half alone."""
    return f"with VaM closed, run `{command_line('update', '--apply')}`, then start VaM"


#: G8 of the 1.2.0 live run (D-098): `update.how` for a release the person rolled back from, before
#: the steps that would still install it.
ROLLED_BACK_HOW = (
    "{version} is the version you rolled back from, so auto-update leaves it alone; you can still "
    "install it: {how}"
)


def update_view(
    state: CheckState,
    *,
    hub: str,
    plugin: str | None,
    settings: UpdateSettings,
    running: str | None = None,
) -> dict[str, Any] | None:
    """The `update` block for `vam_health`, or None when there is no news.

    No news: the check is off and its last answer was the daily one's, it has never answered,
    failed last time, or found nothing newer than both halves. A check a person asked for shows
    what it found even while the switch is off (D-093: the switch governs automatic requests
    only). Only a version that passes `parse_version` goes in, and hub-written text.

    ``plugin`` is the installed plugin, which says whether that half is behind; ``running`` the one
    VaM has loaded, when known (`versions.plugin_running`): Update now is in ITS setup screen, so a
    1.2.0 DLL installed under a VaM still running 1.1 has none yet (review round 1, M2).
    """
    if not (settings.check or state.by_person) or state.failed:
        return None
    latest = plain_version(state.latest)
    if latest is None:
        return None
    hub_behind = is_newer(hub, latest) is True
    plugin_behind = plugin is not None and is_newer(plugin, latest) is True
    if not (hub_behind or plugin_behind):
        return None
    kind = install_kind()
    return {
        "latest": latest,
        "hub_behind": hub_behind,
        "plugin_behind": plugin_behind,
        # Will this release install itself? Only in the release bundle (D-089): elsewhere false,
        # though the switch is on by default (D-095); the `auto_update` block says why.
        "auto_update": settings.auto and kind == "bundle",
        "how": how_to_update(
            kind,
            hub_behind=hub_behind,
            plugin_behind=plugin_behind,
            plugin=plugin if running is None else running,
        ),
        "turn_off": TURN_OFF,
    }


def installed_plugin(vam_root: Path | None) -> str | None:
    """The installed plugin's version in its plain form; None when there is none, or it cannot
    be read, or it is not a plain version. Never raises: health must not break over it."""
    if vam_root is None:
        return None
    try:
        raw = updater.installed_plugin_version(vam_root)
    except Exception:  # noqa: BLE001 - "cannot tell" is the answer
        return None
    return plain_version(raw) if raw is not None else None


def health_info(
    env: Mapping[str, str] | None = None,
    *,
    hub: str | None = None,
    vam_root: Path | Literal["resolve"] | None = "resolve",
    vam_starts: plugin_update.VamStarts | None = None,
    attached: Callable[[], bool] | None = None,
    restart_pending: Callable[[], bool] | None = None,
    clock: Callable[[], float] = time.time,
    restart_asked: Callable[[], bool] | None = None,
    bundle: Bundle | None | Literal["find"] = "find",
) -> dict[str, Any]:
    """`versions` (always), `update`, `plugin_update` and `auto_update` (None when there is no
    news) for `vam_health`. The update settings are read live (D-090), as the auto-update pass
    reads them; `auto_update` is `auto_update.health_view` (1.2 spec A7, D-089), with
    ``restart_pending`` saying whether the shared hub's restart waits for AI apps (D-091).
    ``restart_asked`` (the shared hub took a restart request it has not carried out yet) and
    ``bundle`` (the release bundle this hub runs from; "find": `bundle.find_bundle`) say what a
    switched hub's restart waits for in `update.how` (G8 of the 1.2.0 live run, D-098).

    Reads files and nothing else: the remembered state, the installed DLL, the bridge's loaded
    marker and the plugin update's records -- plus the process table only to tell whether an
    installed update failed to load, and whether a VaM from this install runs (G-069:
    `plugin_running` is the marker's version only then, or while ``attached`` says the bridge is
    linked). Never the network, so health never waits for it. ``vam_root`` defaults to the install
    the hub resolves; ``vam_starts`` to the real process table.
    """
    own = vam_mcp.__version__ if hub is None else hub
    if vam_root == "resolve":
        from vam_mcp.configure import resolve_vam_root

        root: Path | None = resolve_vam_root(env).root
    else:
        root = vam_root if isinstance(vam_root, Path) else None
    plugin = installed_plugin(root)
    # LIVE (1.2 spec A6, D-090): what the auto-update pass reads, so
    # health says what it will do. Never raises; a broken config.toml reads as off, and is named.
    source: Mapping[str, str] = dict(os.environ) if env is None else env
    settings = live_update_settings(source, config_path=None)
    running = (
        plugin_update.running_now(
            root, attached=attached is not None and attached(), vam_starts=vam_starts
        )
        if root is not None
        else None
    )
    try:
        status = (
            plugin_update.update_status(root, vam_starts=vam_starts) if root is not None else None
        )
    except Exception:  # noqa: BLE001 - health must not break over it
        status = None
    return {
        "versions": {
            "hub": own,
            "plugin_installed": plugin,
            "plugin_running": running,
            "protocol": WIRE_PROTOCOL,
        },
        "update": _update_block(
            source,
            settings,
            hub=own,
            plugin=plugin,
            running=running,
            root=root,
            bundle=bundle,
            pending=restart_pending is not None and restart_pending(),
            asked=restart_asked is not None and restart_asked(),
        ),
        "plugin_update": status,
        "auto_update": auto_update_block(
            source, settings, now=clock(), restart_pending=restart_pending
        ),
    }


def _update_block(
    source: Mapping[str, str],
    settings: UpdateSettings,
    *,
    hub: str,
    plugin: str | None,
    running: str | None,
    root: Path | None,
    bundle: Bundle | None | Literal["find"],
    pending: bool,
    asked: bool,
) -> dict[str, Any] | None:
    """`vam_health`'s `update` block: :func:`update_view`, then :func:`_with_what_waits`. ONE
    builder for health and `vam-mcp doctor` (:func:`waiting_update`)."""
    view = update_view(
        read_state(state_path(source)), hub=hub, plugin=plugin, settings=settings, running=running
    )
    return _with_what_waits(view, source, root, bundle, pending=pending, asked=asked)


@dataclass(frozen=True)
class WaitingUpdate:
    """A release newer than what runs here, as `vam-mcp doctor` reports it (G11 of the 1.2.0 live
    run): health's ``update`` block, and the two versions it was judged against (``hub``: this
    process's own; ``plugin``: the installed plugin's, None when none is known)."""

    update: Mapping[str, Any]
    hub: str
    plugin: str | None


def waiting_update(
    env: Mapping[str, str],
    *,
    vam_root: Path | None,
    vam_starts: plugin_update.VamStarts | None = None,
) -> WaitingUpdate | None:
    """The release waiting for THIS process's install, or None when there is no news: the same
    builder as `vam_health`'s `update` block (:func:`_update_block`, evidence rule 11), read with
    the settings live as health reads them. A process other than the hub knows of no restart
    the hub was asked for, so a switched hub's `how` reads as one a person restarts. It is not
    attached to VaM either, so the plugin VaM runs is known only while a VaM from this install
    runs (``vam_starts``: the process table by default). Files and the process table only; never
    raises (doctor must not break over it).

    The version and the install kind are THIS process's own (D-100): a pip `vam-mcp doctor` run
    beside a release-zip hub judges and advises for the pip install."""
    try:
        hub = vam_mcp.__version__
        plugin = installed_plugin(vam_root)
        settings = live_update_settings(env, config_path=None)
        running = (
            plugin_update.running_now(vam_root, attached=False, vam_starts=vam_starts)
            if vam_root is not None
            else None
        )
        block = _update_block(
            env,
            settings,
            hub=hub,
            plugin=plugin,
            running=running,
            root=vam_root,
            bundle="find",
            pending=False,
            asked=False,
        )
    except Exception:  # noqa: BLE001 - "no news" rather than a broken report
        logger.debug("the waiting update could not be read", exc_info=True)
        return None
    return None if block is None else WaitingUpdate(block, hub, plugin)


def _with_what_waits(
    view: dict[str, Any] | None,
    env: Mapping[str, str],
    root: Path | None,
    bundle: Bundle | None | Literal["find"],
    *,
    pending: bool,
    asked: bool,
) -> dict[str, Any] | None:
    """G8 of the 1.2.0 live run (D-098): `update` as it stands after a rollback or a switch. The
    same keys and types; only `auto_update` and `how` can differ from :func:`update_view`'s.

    - A hub switched to the release (`update_apply.left_to_do`'s ``switched``) waits only for its
      restart, so `how` says what that restart waits for (`update_apply.hub_restart_step`:
      ``pending``, the shared hub waits for the AI apps; ``asked``, it restarts once idle;
      neither, a person restarts it), then the plugin's step if that half is still to download.
    - A release the person rolled back from (auto-update's record, its pending note included) is
      one auto-update never installs: `auto_update` reads false, and `how` says why before the
      steps that still install it.

    Only a plain version and hub-written text go in. Never raises: a read that fails leaves the
    view as :func:`update_view` built it."""
    if view is None:
        return None
    from vam_mcp import auto_update
    from vam_mcp.update_apply import hub_restart_step, left_to_do

    latest: str = view["latest"]
    out = dict(view)
    try:
        where = find_bundle() if bundle == "find" else bundle
        left = left_to_do(where, root, latest)
        if left.switched and where is not None:
            steps = [hub_restart_step(read_current(where) or latest, asked=asked, pending=pending)]
            if left.plugin:
                steps.append(_plugin_step())
            out["how"] = "; ".join(steps)
    except Exception:  # noqa: BLE001 - health must not break over it
        logger.debug("update: what the switch waits for could not be read", exc_info=True)
    try:
        rolled_back = latest in auto_update.read_state(auto_update.state_path(env)).rolled_back_from
    except Exception:  # noqa: BLE001 - health must not break over it
        logger.debug("update: auto-update's record could not be read", exc_info=True)
        rolled_back = False
    if rolled_back:
        out["auto_update"] = False
        out["how"] = ROLLED_BACK_HOW.format(version=latest, how=out["how"])
    return out


def auto_update_block(
    env: Mapping[str, str],
    settings: UpdateSettings,
    *,
    now: float,
    restart_pending: Callable[[], bool] | None,
) -> dict[str, Any] | None:
    """`auto_update.health_view` for this install; None when there is nothing to say. ONE
    builder for `vam_health` and `vam-mcp doctor`, so the two never disagree (the review of Task
    5). Never raises: health must not break over it."""
    from vam_mcp import auto_update
    from vam_mcp.config_file import config_path

    try:
        return auto_update.health_view(
            settings,
            auto_update.read_state(auto_update.state_path(env)),
            kind=install_kind() if settings.auto else "",
            now=now,
            config_file=config_path(env) if settings.file_error else None,
            restart_pending=restart_pending is not None and restart_pending(),
            release=release_from_state(read_state(state_path(env))) if settings.auto else None,
        )
    except Exception:  # noqa: BLE001 - "nothing to say" rather than a broken health call
        logger.debug("the auto_update block could not be built", exc_info=True)
        return None


def update_news(
    env: Mapping[str, str] | None,
    *,
    vam_root: Path,
    hub: str | None = None,
    vam_starts: plugin_update.VamStarts | None = None,
    bundle: Bundle | None | Literal["find"] = "find",
) -> UpdateNews | None:
    """What VaM's message log should hear (update-channel spec 7.4.2), or None when nothing is
    behind. In order: an installed update VaM did not load ("failed"), one staged and waiting for
    VaM to close ("staged"), one installed while this VaM still runs the older build ("applied"),
    a hub that switched to a release and waits only to restart into it ("restarting", D-092), and
    a newer release found by the daily check ("available"). Files only, never the network.
    ``bundle``: the release bundle this hub runs from ("find": `bundle.find_bundle`).

    "available" for a version the person rolled back from (auto-update's own record,
    `auto_update.read_state`, its pending note included) is marked ``rolled_back`` (D-093): VaM
    then does not open its update panel for it by itself, and its setup screen still offers it."""
    status = plugin_update.update_status(vam_root, vam_starts=vam_starts)
    if status is not None:
        return UpdateNews(status["version"], status["state"])
    applied = plugin_update.installed_not_loaded(vam_root)
    if applied is not None:
        return UpdateNews(applied, "applied")
    info = health_info(env, hub=hub, vam_root=vam_root, vam_starts=vam_starts, bundle=bundle)
    view = info["update"]
    if view is None:
        return None
    from vam_mcp.update_apply import left_to_do

    where = find_bundle() if bundle == "find" else bundle
    left = left_to_do(where, vam_root, view["latest"])
    if left.switched and not left.plugin:
        # Nothing to install: the hub restarts into what current.json names once it is idle.
        assert where is not None  # switched is only ever judged for a bundle
        return UpdateNews(read_current(where) or view["latest"], "restarting")
    from vam_mcp import auto_update

    left_by_rollback = auto_update.read_state(auto_update.state_path(env)).rolled_back_from
    return UpdateNews(view["latest"], "available", rolled_back=view["latest"] in left_by_rollback)


def state_summary(state: CheckState) -> str:
    """One line for `doctor` and `vam-mcp update`: what the last automatic check found."""
    if state.checked_at <= 0:
        return "never checked"
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(state.checked_at))
    if state.failed:
        return f"{state.failed} ({when})"
    if not state.latest:
        return f"no public release yet ({when})"
    return f"latest release {state.latest} ({when})"
