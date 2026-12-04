# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Test-suite guards. These exist because of damage, not theory.

THE INCIDENT (2026-07-31, P4-15). Self-provisioning was added so the hub writes the link token into
the VaM plugin's config on startup, removing the last step that needed a terminal. It defaults ON,
because a general user never opens one. The test suite then ran the startup path with its own
ephemeral port -- and the code did exactly what it was built to do: it found the developer's REAL
VaM install and wrote `port = 0` into `C:/Games/VaMX/BepInEx/config/vam.mcp.bridge.cfg`.

That is a unit test reaching out and breaking a real machine. It was caught only because the harness
happened to report the file as modified, which is luck, not a control.

So there are now TWO independent guards, because either alone is a single point of failure:
  * HERE -- every test runs with self-provisioning OFF, so no test can touch a game folder even if
    it exercises the real startup path;
  * in `configure.self_provision` -- a non-positive port is refused outright, since a port of 0 is
    never a real setup and would tell the plugin to dial nothing.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from tests import hub_cleanup
from tests.real_install_guard import (
    guard_link_files,
    guard_plugin_files,
    real_install_link_files,
    real_install_roots,
)
from vam_mcp.operator_config import ENV_SELF_PROVISION


@pytest.fixture(autouse=True)
def _never_provision_into_a_real_vam_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AUTOUSE and unconditional: a test must never write into somebody's game install.

    `monkeypatch` restores the previous value automatically, so a test that deliberately exercises
    the enabled path can still set it explicitly and will not leak that setting to its neighbours.
    """
    monkeypatch.setenv(ENV_SELF_PROVISION, "false")


#: The host names a test may resolve: this machine's own. Everything a test asks lives here.
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0", "", None})


@pytest.fixture(autouse=True)
def network_tripwire(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """AUTOUSE (D-075): `updater.RELEASE_SOURCE` names the real repo now, so a test hub that took
    itself for a release install would ask GitHub. Only the source-checkout rule stands between
    them, and this makes any slip a failure rather than a request.

    Resolving a name that is not this machine's is refused (a `socket.gaierror`, so the code under
    test takes its ordinary failure path), the name is RECORDED, and the test fails at teardown
    when the record is not empty. A raise alone was not enough (review I2): the daily check turns
    every exception into `FAILED_CHECK`, and the test passed. The list is yielded, so a test that
    reaches out on purpose can assert it and clear it. A test's own subprocesses are not covered
    (their hubs run from this checkout, which makes no automatic request)."""
    import socket

    real = socket.getaddrinfo
    blocked: list[str] = []

    def local_only(host: object, *args: object, **kwargs: object) -> object:
        name = host.decode() if isinstance(host, bytes) else host
        if name not in _LOCAL_HOSTS and name != socket.gethostname():
            blocked.append(str(name))
            raise socket.gaierror(f"the test suite reaches no other host (asked for {name!r})")
        return real(host, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket, "getaddrinfo", local_only)
    yield blocked
    if blocked:
        pytest.fail(f"this test tried to reach another host: {sorted(set(blocked))}")


@pytest.fixture(autouse=True)
def _no_test_leaves_a_hub_daemon_running() -> Iterator[None]:
    """AUTOUSE: every hub a test registered with `hub_cleanup.track` is stopped -- see that module
    for the incident (immortal daemons left behind by a mutation sweep)."""
    yield
    hub_cleanup.stop_all()


@pytest.fixture(autouse=True)
def _no_test_can_reach_the_real_trust_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """AUTOUSE PREVENTION (Phase 5 E-2; review I6). The production hub defaults its trust file into
    the user's state dir, so a test running a hub could read -- or WRITE -- the user's real grants.

    A tripwire that restored the bytes afterwards was tried first and was itself unsafe: the user's
    live hub daemon writes those files during a test run, so the "restore" put STALE bytes back and
    could undo a real revocation. So no test ever resolves to them at all: the process env points at
    a per-test dir, and `state_dir` is wrapped so an env DICT that does not name a state dir (the
    usual shape of a test's `env={...}`) lands there too.
    """
    from vam_mcp import shared_hub
    from vam_mcp.trust_persistence import ENV_TRUST_FILE

    isolated = tmp_path_factory.mktemp("vam-mcp-state")
    monkeypatch.setenv(shared_hub.ENV_STATE_DIR, str(isolated))
    monkeypatch.delenv(ENV_TRUST_FILE, raising=False)
    real_state_dir = shared_hub.state_dir

    def isolated_state_dir(env: Mapping[str, str] | None = None) -> Path:
        source = os.environ if env is None else env
        if (source.get(shared_hub.ENV_STATE_DIR) or "").strip():
            return real_state_dir(env)
        return isolated

    monkeypatch.setattr(shared_hub, "state_dir", isolated_state_dir)


@pytest.fixture(autouse=True)
def _no_test_looks_at_the_real_private_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """AUTOUSE PREVENTION (D-071): every install looks up where vam-mcp's private files are, and
    two of those places come from LOCALAPPDATA and APPDATA. Isolated at the guard's own seam: those
    two variables mean something to the programs tests start, so they are not changed here."""
    from vam_mcp import private_files

    folder = tmp_path_factory.mktemp("vam-mcp-user")
    isolated = {"LOCALAPPDATA": str(folder / "local"), "APPDATA": str(folder / "roaming")}
    monkeypatch.setattr(private_files, "_env", lambda: {**os.environ, **isolated})


@pytest.fixture(autouse=True)
def _no_test_writes_a_real_installs_link_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """AUTOUSE PREVENTION: a test's write to a real install's link files raises.

    THE SECOND INCIDENT (2026-10-09). The self-provision guard above was defeated by a test helper
    that copied the environment WITHOUT every VAM_MCP_* variable -- the guard included -- so test
    hubs self-provisioned into the developer's real VaM and wrote a TEST PORT (65148) into
    `vam.mcp.bridge.cfg`. One guard that a helper can strip is a single point of failure.

    THE THIRD (2026-11-18). The guard that followed SNAPSHOTTED the files and wrote them back after
    each test. The user's live hub rewrites `claude_mcp/bridge_info.json` whenever it starts, and
    the restore put the old token back over it, locking VaM out of that hub. So no bytes are ever
    put back: the two writers refuse a real install's files in this process
    (tests/real_install_guard.py).
    """
    guard_link_files(monkeypatch, real_install_link_files())


@pytest.fixture(autouse=True)
def _no_test_changes_a_real_installs_plugin(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """AUTOUSE PREVENTION (update channel): the hub installs a staged plugin update by itself, at
    start and every minute, into the install it resolves. A test hub that resolved this PC's real
    VaM must never stage, swap or remove a file there, nor take or release the lease beside it,
    so the update's writer and its lease seams refuse it. The hub's hook swallows that refusal
    (review M3), so every hit is recorded and fails the test here, after it ran."""
    hits = guard_plugin_files(monkeypatch, real_install_roots())
    yield
    assert not hits, f"a test reached a REAL VaM install through the plugin update: {hits}"
