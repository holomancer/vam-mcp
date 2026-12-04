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
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import vam_mcp
from vam_mcp import plugin_update, updater
from vam_mcp.auth import WIRE_PROTOCOL
from vam_mcp.bundle import command_line, find_bundle, replace_retrying
from vam_mcp.operator_config import (
    ENV_UPDATE_CHECK,
    OperatorConfigError,
    UpdateSettings,
    load_update_settings,
)
from vam_mcp.updater import (
    Fetch,
    NoRelease,
    RateLimited,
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
    """What the last automatic check found. All zero / empty: never checked."""

    checked_at: float = 0.0
    retry_at: float = 0.0
    etag: str = ""
    latest: str = ""
    #: name -> {"url", "size", "digest"}, as the release listed them.
    assets: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    failed: str = ""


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
    return {"url": url, "size": size, "digest": digest}


def read_state(path: Path) -> CheckState:
    """The remembered state; a missing or damaged file is a fresh start (``CheckState()``).

    Every field is checked, and `latest` and `etag` are gated again: the file sits in a folder the
    user can write, so it is read as untrusted as the network it came from.
    """
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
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
    )


def write_state(path: Path, state: CheckState) -> None:
    """Atomically: a unique temp file beside it, then a replace, so a reader (another hub) sees the
    old file or the new one, never half of one. On Windows the replace is refused while a reader
    holds the file open (another hub's `read_state`, `doctor`), so it is retried briefly (G-064)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(asdict(state), f, indent=2)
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
            name: {"url": a.url, "size": a.size, "digest": a.digest}
            for name, a in release.assets.items()
        },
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


def skip_reason(env: Mapping[str, str] | None = None) -> str:
    """Why the automatic check makes no request at all; "" when it runs."""
    if updater.RELEASE_SOURCE == "none":
        return "no public release source yet"
    try:
        settings = load_update_settings(env)
    except OperatorConfigError:
        return f"{ENV_UPDATE_CHECK} is not a recognised value"
    if not settings.check:
        return f"turned off by {settings.off_by}"
    if parse_version(vam_mcp.__version__) is None:
        return f"this VaM MCP's own version ({vam_mcp.__version__}) is not a release version"
    if install_kind() == "source":
        return "this is a source checkout"
    return ""


async def run_daily(
    env: Mapping[str, str] | None = None,
    *,
    fetch: Fetch | None = None,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
) -> None:
    """The hub's background task: check once a day, for as long as the hub runs.

    Nothing it does can reach the hub: every failure is logged and waited out, and the request
    runs in a worker thread, so a slow server holds up nothing. Cancelled with the hub.
    """
    reason = skip_reason(env)
    if reason:
        logger.info("automatic update check: off (%s)", reason)
        return
    real_fetch = fetch if fetch is not None else updater.release_fetch()
    path = state_path(env)
    repo = updater.RELEASE_SOURCE
    await sleep(FIRST_DELAY_S)
    while True:
        try:
            state = await asyncio.to_thread(check_once, path, real_fetch, clock(), repo=repo)
            wait = next_due(state) - clock()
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


def how_to_update(kind: str, *, hub_behind: bool, plugin_behind: bool) -> str:
    """What a person does to take the update, for this install. Hub-written text only."""
    if kind == "bundle":
        return (
            f"download the release zip from {RELEASES_PAGE} and extract it into your VaM folder, "
            "then restart VaM and your AI app"
        )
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
            steps.append(
                "update the VaM MCP package the way you installed it (uvx: uvx vam-mcp@latest; "
                "pip: pip install -U vam-mcp), then restart your AI app"
            )
    if plugin_behind:
        steps.append(f"with VaM closed, run `{command_line('update', '--apply')}`, then start VaM")
    return "; ".join(steps)


def update_view(
    state: CheckState, *, hub: str, plugin: str | None, settings: UpdateSettings
) -> dict[str, Any] | None:
    """The `update` block for `vam_health`, or None when there is no news.

    No news: the check is off, has never answered, failed last time, or found nothing newer than
    both halves. Only a version that passes `parse_version` goes in, and hub-written text.
    """
    if not settings.check or state.failed:
        return None
    latest = plain_version(state.latest)
    if latest is None:
        return None
    hub_behind = is_newer(hub, latest) is True
    plugin_behind = plugin is not None and is_newer(plugin, latest) is True
    if not (hub_behind or plugin_behind):
        return None
    return {
        "latest": latest,
        "hub_behind": hub_behind,
        "plugin_behind": plugin_behind,
        "auto_update": settings.auto,
        "how": how_to_update(install_kind(), hub_behind=hub_behind, plugin_behind=plugin_behind),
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
) -> dict[str, Any]:
    """`versions` (always), `update` and `plugin_update` (None when there is no news) for
    `vam_health`.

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
    try:
        settings = load_update_settings(env)
    except OperatorConfigError:
        settings = UpdateSettings(check=False, auto=False, off_by=ENV_UPDATE_CHECK)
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
        "update": update_view(
            read_state(state_path(env)), hub=own, plugin=plugin, settings=settings
        ),
        "plugin_update": status,
    }


def update_news(
    env: Mapping[str, str] | None,
    *,
    vam_root: Path,
    hub: str | None = None,
    vam_starts: plugin_update.VamStarts | None = None,
) -> UpdateNews | None:
    """What VaM's message log should hear (update-channel spec 7.4.2), or None when nothing is
    behind. In order: an installed update VaM did not load ("failed"), one staged and waiting for
    VaM to close ("staged"), one installed while this VaM still runs the older build ("applied"),
    and a newer release found by the daily check ("available"). Files only, never the network.
    """
    status = plugin_update.update_status(vam_root, vam_starts=vam_starts)
    if status is not None:
        return UpdateNews(status["version"], status["state"])
    applied = plugin_update.applied_version(vam_root)
    running = plugin_update.running_version(vam_root)
    if applied is not None and running is not None and is_newer(running, applied) is True:
        return UpdateNews(applied, "applied")
    info = health_info(env, hub=hub, vam_root=vam_root, vam_starts=vam_starts)
    view = info["update"]
    if view is not None:
        return UpdateNews(view["latest"], "available")
    return None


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
