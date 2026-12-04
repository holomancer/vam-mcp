# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-6: `vam-mcp doctor` -- one command that says what is wrong with a setup and what to do.

Every check is read-only: doctor never writes a token, a config or a file, never starts or stops
anything. Each failing check carries a FIX line; the exit code is 1 when anything fails, so a script
or a bug report can rely on it. `--json` is the same checks as data, for an issue. It reuses the
hub's own resolvers and the link diagnosis's actions, so doctor cannot disagree with `vam_health`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import doctor
from vam_mcp.configure import MIN_PLUGIN_DLL_BYTES, VAM_ROOT_MARKERS
from vam_mcp.doctor import Check, HubProbe, Probes, exit_code, render, run_checks


def _vam(
    root: Path, *, bepinex: bool = True, plugin: int | None = 64 * 1024, token: str = ""
) -> Path:
    root.mkdir(parents=True)
    (root / "VaM.exe").write_bytes(b"")
    (root / "VaM_Data").mkdir()
    assert set(VAM_ROOT_MARKERS) == {"VaM.exe", "VaM_Data"}
    if bepinex:
        (root / "BepInEx" / "core").mkdir(parents=True)
        (root / "BepInEx" / "core" / "BepInEx.dll").write_bytes(b"x")
        (root / "BepInEx" / "plugins").mkdir()
        (root / "BepInEx" / "config").mkdir()
    if plugin is not None:
        (root / "BepInEx" / "plugins" / "VamMcpBridge.dll").write_bytes(b"MZ" + b"x" * (plugin - 2))
    if token:
        (root / "BepInEx" / "config" / "vam.mcp.bridge.cfg").write_text(
            f"[bridge]\ntoken = {token}\nport = 8760\n", encoding="utf-8"
        )
    return root


def _probes(
    hub: tuple[str, str] = ("absent", ""), vam: list[int] | None = None, fingerprint: str = ""
) -> Probes:
    probe = HubProbe(hub[0], hub[1], fingerprint)
    return Probes(hub=lambda env: probe, vam_running=lambda: vam if vam is not None else [])


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The default trust file lives in the hub's state dir; never read the real one from a test.
    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))


def _env(root: Path, tmp_path: Path, **extra: str) -> dict[str, str]:
    return {"VAM_MCP_VAM_ROOT": str(root), "VAM_MCP_STATE_DIR": str(tmp_path / "state"), **extra}


def _by_name(checks: list[Check]) -> dict[str, Check]:
    return {c.name: c for c in checks}


def test_a_healthy_setup_passes(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="abc")
    checks = run_checks({"VAM_MCP_VAM_ROOT": str(root)}, probes=_probes(("running", "pid 7")))
    got = _by_name(checks)
    assert got["VaM folder"].status == "ok" and str(root) in got["VaM folder"].detail
    assert got["BepInEx"].status == "ok"
    assert got["plugin"].status == "ok"
    assert got["link token"].status == "ok"
    assert got["shared hub"].status == "ok"
    assert exit_code(checks) == 0


def test_the_version_is_always_reported(tmp_path: Path) -> None:
    from vam_mcp import __version__

    checks = run_checks({"VAM_MCP_VAM_ROOT": str(tmp_path)}, probes=_probes())
    assert __version__ in _by_name(checks)["vam-mcp"].detail


def test_no_vam_folder_fails_with_a_fix(tmp_path: Path) -> None:
    checks = run_checks({"VAM_MCP_VAM_ROOT": str(tmp_path)}, probes=_probes())
    got = _by_name(checks)
    assert got["VaM folder"].status == "fail" and got["VaM folder"].fix
    assert "BepInEx" not in got  # nothing to inspect under a folder that is not VaM
    assert exit_code(checks) == 1


def test_missing_BepInEx_fails_with_the_link_diagnosis_action(tmp_path: Path) -> None:
    from vam_mcp.link_diagnosis import LinkCause, action_for

    root = _vam(tmp_path / "VaM", bepinex=False, plugin=None)
    got = _by_name(run_checks({"VAM_MCP_VAM_ROOT": str(root)}, probes=_probes()))
    assert got["BepInEx"].status == "fail"
    assert got["BepInEx"].fix == action_for(LinkCause.NO_BEPINEX)


def test_a_missing_or_truncated_plugin_fails(tmp_path: Path) -> None:
    missing = _vam(tmp_path / "A", plugin=None)
    assert (
        _by_name(run_checks({"VAM_MCP_VAM_ROOT": str(missing)}, probes=_probes()))["plugin"].status
        == "fail"
    )
    tiny = _vam(tmp_path / "B", plugin=MIN_PLUGIN_DLL_BYTES - 1)
    got = _by_name(run_checks({"VAM_MCP_VAM_ROOT": str(tiny)}, probes=_probes()))["plugin"]
    assert got.status == "fail" and "small" in got.detail


def test_no_token_is_a_warning_when_the_hub_will_provision_one(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM")
    got = _by_name(run_checks({"VAM_MCP_VAM_ROOT": str(root)}, probes=_probes()))["link token"]
    assert got.status == "warn"
    off = {"VAM_MCP_VAM_ROOT": str(root), "VAM_MCP_SELF_PROVISION": "false"}
    assert _by_name(run_checks(off, probes=_probes()))["link token"].status == "fail"


def test_a_token_mismatch_fails_and_never_prints_either_token(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="plugin-secret")
    env = {"VAM_MCP_VAM_ROOT": str(root), "VAM_MCP_TOKEN": "hub-secret"}
    checks = run_checks(env, probes=_probes())
    assert _by_name(checks)["link token"].status == "fail"
    text = render(checks) + json.dumps([c.as_dict() for c in checks])
    assert "plugin-secret" not in text and "hub-secret" not in text


def test_a_malformed_setting_fails_because_the_hub_would_not_start(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    for bad in ({"VAM_MCP_PORT": "eighty"}, {"VAM_MCP_SELF_PROVISION": "maybe"}):
        got = _by_name(run_checks({"VAM_MCP_VAM_ROOT": str(root), **bad}, probes=_probes()))
        assert got["settings"].status == "fail", bad
        assert next(iter(bad)) in got["settings"].detail


def test_a_corrupt_trust_file_fails(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    trust = tmp_path / "trust.json"
    trust.write_text("{not json", encoding="utf-8")
    env = {"VAM_MCP_VAM_ROOT": str(root), "VAM_MCP_TRUST_FILE": str(trust)}
    assert _by_name(run_checks(env, probes=_probes()))["settings"].status == "fail"


def test_the_hub_states(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    env = {"VAM_MCP_VAM_ROOT": str(root)}
    absent = _by_name(run_checks(env, probes=_probes(("absent", ""))))["shared hub"]
    assert absent.status == "info"  # normal: the first MCP session starts it
    blocked = _by_name(run_checks(env, probes=_probes(("blocked", "port 8760 is held by x.exe"))))
    assert blocked["shared hub"].status == "fail" and "x.exe" in blocked["shared hub"].detail


def test_whether_VaM_is_running_is_reported(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    env = {"VAM_MCP_VAM_ROOT": str(root)}
    assert "4242" in _by_name(run_checks(env, probes=_probes(vam=[4242])))["VaM"].detail
    unknown = Probes(hub=lambda env: HubProbe("absent"), vam_running=lambda: None)
    assert _by_name(run_checks(env, probes=unknown))["VaM"].status == "info"


def test_the_lease_holder_is_reported(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    (root / "claude_coord").mkdir()
    (root / "claude_coord" / "vam_lease.json").write_text(
        json.dumps({"version": 1, "holder": {"session": "claude:1", "label": "eval"}}),
        encoding="utf-8",
    )
    got = _by_name(run_checks({"VAM_MCP_VAM_ROOT": str(root)}, probes=_probes()))["lease"]
    assert "claude:1" in got.detail


def test_a_lease_read_that_meets_a_replace_is_retried_not_warned_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # G-045 / D-064: doctor reads the lease through lease.py's reader, so a read that meets a
    # writer's os.replace (PermissionError on Windows for a millisecond) is not a "could not read".
    from tests.lease_reads import unreadable_here

    root = _vam(tmp_path / "VaM", token="t")
    (root / "claude_coord").mkdir()
    path = root / "claude_coord" / "vam_lease.json"
    path.write_text(
        json.dumps({"version": 1, "holder": {"session": "claude:1", "label": "eval"}}),
        encoding="utf-8",
    )
    met = unreadable_here(monkeypatch, path, reads=2)
    got = _by_name(run_checks({"VAM_MCP_VAM_ROOT": str(root)}, probes=_probes()))["lease"]
    assert len(met) == 2
    assert got.status == "info" and "claude:1" in got.detail


def test_a_lease_that_stays_unreadable_or_corrupt_is_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.lease_reads import unreadable_here
    from vam_mcp import lease

    monkeypatch.setattr(lease, "READ_TIMEOUT_S", 0.05)
    root = _vam(tmp_path / "VaM", token="t")
    (root / "claude_coord").mkdir()
    path = root / "claude_coord" / "vam_lease.json"
    path.write_text("{not json", encoding="utf-8")
    corrupt = _by_name(run_checks({"VAM_MCP_VAM_ROOT": str(root)}, probes=_probes()))["lease"]
    assert corrupt.status == "warn" and "could not" in corrupt.detail
    path.write_text(json.dumps({"version": 1}), encoding="utf-8")
    unreadable_here(monkeypatch, path, reads=1_000_000)
    held = _by_name(run_checks({"VAM_MCP_VAM_ROOT": str(root)}, probes=_probes()))["lease"]
    assert held.status == "warn" and "could not be read" in held.detail


def test_doctor_writes_nothing(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM")
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    run_checks({"VAM_MCP_VAM_ROOT": str(root)}, probes=_probes())
    after = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    assert before == after


def test_render_shows_each_fix_under_its_failure() -> None:
    text = render([Check("plugin", "fail", "missing", "copy the DLL"), Check("x", "ok", "fine")])
    lines = text.splitlines()
    i = next(n for n, line in enumerate(lines) if "[FAIL] plugin" in line)
    assert "copy the DLL" in lines[i + 1]


def test_the_cli_prints_and_exits_with_the_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from vam_mcp.cli import run_cli

    root = _vam(tmp_path / "VaM", plugin=None, token="t")
    monkeypatch.setattr(doctor, "default_probes", lambda: _probes())
    assert run_cli(["doctor"], env={"VAM_MCP_VAM_ROOT": str(root)}) == 1
    assert "[FAIL] plugin" in capsys.readouterr().out
    assert run_cli(["doctor", "--json"], env={"VAM_MCP_VAM_ROOT": str(root)}) == 1
    data: dict[str, Any] = json.loads(capsys.readouterr().out)
    assert data["ok"] is False and any(c["name"] == "plugin" for c in data["checks"])


# --- the review of the first cut (2C / 4I / minors) ---------------------------------------------


def test_a_malformed_port_does_not_crash_the_real_hub_probe(tmp_path: Path) -> None:
    # Review C1: the settings check caught it, then the hub probe re-parsed it unguarded.
    root = _vam(tmp_path / "VaM", token="t")
    probes = Probes(hub=doctor._hub_probe, vam_running=lambda: [])
    got = _by_name(run_checks(_env(root, tmp_path, VAM_MCP_PORT="eighty"), probes=probes))
    assert got["settings"].status == "fail"
    assert got["shared hub"].status == "info" and "VAM_MCP_PORT" in got["shared hub"].detail


def test_a_port_out_of_range_is_a_bad_setting(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    got = _by_name(run_checks(_env(root, tmp_path, VAM_MCP_PORT="70000"), probes=_probes()))
    assert got["settings"].status == "fail" and "70000" in got["settings"].detail


@pytest.mark.parametrize(
    "bad", [{"VAM_MCP_HUB_LINGER": "soon"}, {"VAM_MCP_SELF_PROVISION": "perhaps"}]
)
def test_the_other_hub_settings_are_checked(tmp_path: Path, bad: dict[str, str]) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    got = _by_name(run_checks(_env(root, tmp_path, **bad), probes=_probes()))["settings"]
    assert got.status == "fail" and next(iter(bad)) in got.detail


def test_a_corrupt_DEFAULT_trust_file_fails(tmp_path: Path) -> None:
    # Review C2: with no VAM_MCP_TRUST_FILE the hub still loads <state dir>/trust.json.
    root = _vam(tmp_path / "VaM", token="t")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "trust.json").write_text("{not json", encoding="utf-8")
    assert _by_name(run_checks(_env(root, tmp_path), probes=_probes()))["settings"].status == "fail"


def _provision(root: Path, token: str) -> None:
    from vam_mcp.auth import BridgeInfo, write_bridge_info
    from vam_mcp.paths import hub_store_dir

    write_bridge_info(
        hub_store_dir(root), BridgeInfo(host="127.0.0.1", port=8760, token=token, protocol="1")
    )


def test_the_token_the_plugin_PREFERS_is_the_one_checked(tmp_path: Path) -> None:
    # Review I1: the plugin reads the hub-provisioned bridge_info.json before its config.
    root = _vam(tmp_path / "VaM", token="cfg-token")
    _provision(root, "provisioned-token")
    good = _by_name(
        run_checks(_env(root, tmp_path, VAM_MCP_TOKEN="provisioned-token"), probes=_probes())
    )["link token"]
    assert good.status == "ok" and "bridge_info" in good.detail
    bad = _by_name(run_checks(_env(root, tmp_path, VAM_MCP_TOKEN="cfg-token"), probes=_probes()))[
        "link token"
    ]
    assert bad.status == "fail"


def test_a_hub_started_with_other_settings_is_flagged(tmp_path: Path) -> None:
    # Review I2: the hub runs with the MCP client's environment, not this terminal's.
    from vam_mcp.shared_hub import config_fingerprint

    root = _vam(tmp_path / "VaM", token="t")
    env = _env(root, tmp_path)
    same = run_checks(
        env, probes=_probes(("running", "pid 7"), fingerprint=config_fingerprint(env))
    )
    assert "hub settings" not in _by_name(same)
    other = run_checks(env, probes=_probes(("running", "pid 7"), fingerprint="0123abcd"))
    assert _by_name(other)["hub settings"].status == "warn"


def test_our_own_silent_hub_is_never_called_a_foreign_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review I4: a slow or starting hub failed the attach, then port_owner named its own pid.
    from vam_mcp import shared_hub
    from vam_mcp.shared_hub import HubState, PortOwner

    state = HubState(
        pid=555,
        vam_port=8760,
        client_port=1,
        token="t",
        started=0.0,
        fingerprint="",
        version="0.0.1",
        attach=1,
    )
    monkeypatch.setattr(shared_hub, "read_state", lambda path: state)
    monkeypatch.setattr(shared_hub, "ping_hub", lambda st, **k: "no answer")
    monkeypatch.setattr(shared_hub, "port_owner", lambda port: PortOwner(555, "python.exe"))
    assert doctor._hub_probe({}).state == "silent"
    monkeypatch.setattr(shared_hub, "port_owner", lambda port: PortOwner(999, "other.exe"))
    assert doctor._hub_probe({}).state == "blocked"


def test_the_hub_probe_pings_and_never_attaches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review I3: an attach opens a session, logs it and restarts the hub's idle timer.
    from vam_mcp import shared_hub
    from vam_mcp.shared_hub import HubState

    state = HubState(
        pid=5,
        vam_port=8760,
        client_port=1,
        token="t",
        started=0.0,
        fingerprint="f",
        version="0.0.1",
        attach=1,
    )
    monkeypatch.setattr(shared_hub, "read_state", lambda path: state)
    monkeypatch.setattr(shared_hub, "ping_hub", lambda st, **k: "alive")
    monkeypatch.setattr(shared_hub, "port_owner", lambda port: None)

    def no_attach(*a: Any, **k: Any) -> Any:
        raise AssertionError("doctor attached to the hub")

    monkeypatch.setattr(shared_hub, "try_attach", no_attach)
    probe = doctor._hub_probe({})
    assert probe.state == "running" and probe.fingerprint == "f"


def test_a_stale_lease_claim_reads_as_free_and_odd_shapes_do_not_leak(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    (root / "claude_coord").mkdir()
    lease = root / "claude_coord" / "vam_lease.json"
    lease.write_text(
        json.dumps({"holder": {"session": "claude:1", "pid": 999999999, "heartbeat_utc": "x"}}),
        encoding="utf-8",
    )
    got = _by_name(run_checks(_env(root, tmp_path), probes=_probes()))["lease"]
    assert got.detail.startswith("free") and "claude:1" in got.detail
    lease.write_text(
        json.dumps({"holder": {"session": {"x": 1}, "label": ["a"]}}), encoding="utf-8"
    )
    odd = _by_name(run_checks(_env(root, tmp_path), probes=_probes()))["lease"].detail
    assert "{" not in odd and "[" not in odd


def test_a_DLL_that_is_not_an_assembly_fails(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    dll = root / "BepInEx" / "plugins" / "VamMcpBridge.dll"
    dll.write_bytes(b"<html>" + b"x" * MIN_PLUGIN_DLL_BYTES)  # a saved error page
    got = _by_name(run_checks(_env(root, tmp_path), probes=_probes()))["plugin"]
    assert got.status == "fail" and "not a .NET assembly" in got.detail


def test_an_unlistable_process_table_says_so(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    probes = Probes(
        hub=lambda env: HubProbe("absent"), vam_running=lambda: None, vam_reason="could not list"
    )
    assert (
        _by_name(run_checks(_env(root, tmp_path), probes=probes))["VaM"].detail == "could not list"
    )


def test_a_silent_hub_is_a_warning_with_a_retry_not_a_failure(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    checks = run_checks(_env(root, tmp_path), probes=_probes(("silent", "pid 5 did not answer")))
    got = _by_name(checks)["shared hub"]
    assert got.status == "warn" and "again" in got.fix
    assert exit_code(checks) == 0


def test_the_doctor_reads_the_plugins_token_exactly_as_the_link_diagnosis_does(
    tmp_path: Path,
) -> None:
    # Review of the Task 13 follow-up: doctor had its own read (through read_bridge_info, which
    # demands host/port/protocol), so a bridge_info.json holding only a token read as "config" here
    # and "provisioned" there. The plugin reads only the token. One reader now.
    from vam_mcp.doctor import _plugin_token

    info = tmp_path / "claude_mcp" / "bridge_info.json"
    info.parent.mkdir(parents=True)
    info.write_text('{"token": "only-a-token"}', encoding="utf-8")
    token, where = _plugin_token(tmp_path)
    assert token == "only-a-token" and "bridge_info.json" in where
    info.write_text('{"token": null}', encoding="utf-8")
    token, _ = _plugin_token(tmp_path)
    assert token is None  # not the string "None"


def test_a_leftover_setting_nothing_reads_is_a_warning_naming_it_but_never_its_value(
    tmp_path: Path,
) -> None:
    """Pre-release cleanup A, Task 5: someone who still sets a retired variable such as
    VAM_MCP_BLOCK_AUDIO_OUTPUT believes it does something. The doctor is where they look."""
    root = _vam(tmp_path / "VaM", token="t")
    env = {
        "VAM_MCP_VAM_ROOT": str(root),
        "VAM_MCP_BLOCK_AUDIO_OUTPUT": "secret-value-1",
        "VAM_MCP_TYPO_SETTING": "secret-value-2",
        "VAM_MCP_ALLOW_HUB_INSTALL": "",  # blank counts as unset, as everywhere else
    }
    checks = run_checks(env, probes=_probes())
    got = _by_name(checks)
    check = got["unknown settings"]
    assert check.status == "warn"
    assert "VAM_MCP_BLOCK_AUDIO_OUTPUT" in check.detail and "VAM_MCP_TYPO_SETTING" in check.detail
    assert "VAM_MCP_ALLOW_HUB_INSTALL" not in check.detail
    assert check.fix
    text = render(checks) + json.dumps([c.as_dict() for c in checks])
    assert "secret-value" not in text
    assert exit_code(checks) == 0  # a warning, never a failure


def test_known_settings_alone_leave_the_unknown_settings_check_ok(tmp_path: Path) -> None:
    root = _vam(tmp_path / "VaM", token="t")
    env = _env(root, tmp_path, VAM_MCP_PORT="8760")
    check = _by_name(run_checks(env, probes=_probes()))["unknown settings"]
    assert check.status == "ok"


def test_doctor_names_the_settings_and_makes_no_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Update-channel spec 7.1: doctor shows the settings and makes no internet request.
    import socket
    import urllib.request

    real = socket.create_connection

    def loopback_only(address: Any, *a: Any, **k: Any) -> Any:
        assert address[0] in ("127.0.0.1", "localhost", "::1"), address
        return real(address, *a, **k)

    def no_http(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("doctor made an HTTP request")

    monkeypatch.setattr(socket, "create_connection", loopback_only)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", no_http)
    root = _vam(tmp_path / "VaM", token="abc")

    on = _by_name(run_checks(_env(root, tmp_path), probes=_probes()))["updates"]
    assert on.status == "info"
    assert "automatic check on" in on.detail and "auto_update off" in on.detail

    off = _by_name(
        run_checks(
            _env(root, tmp_path, VAM_MCP_UPDATE_CHECK="false", VAM_MCP_AUTO_UPDATE="true"),
            probes=_probes(),
        )
    )["updates"]
    assert "off (VAM_MCP_UPDATE_CHECK)" in off.detail and "auto_update off" in off.detail


def test_a_bad_update_setting_is_a_warning_naming_it(tmp_path: Path) -> None:
    # The hub still starts (the automatic check is then off), so it is a warning, not a failure.
    root = _vam(tmp_path / "VaM", token="abc")
    checks = run_checks(_env(root, tmp_path, VAM_MCP_AUTO_UPDATE="maybe"), probes=_probes())
    got = _by_name(checks)["updates"]
    assert got.status == "warn" and "VAM_MCP_AUTO_UPDATE" in got.detail and "maybe" in got.detail
    assert _by_name(checks)["settings"].status == "ok"


def test_doctor_shows_the_cached_check_and_why_none_is_made(tmp_path: Path) -> None:
    # Update-channel spec 7.1 / 7.4.5: the cached result, read from the file, never fetched.
    from vam_mcp.update_check import CheckState, state_path, write_state

    root = _vam(tmp_path / "VaM", token="abc")
    env = _env(root, tmp_path)
    write_state(state_path(env), CheckState(checked_at=1_800_000_000.0, latest="2.0.0"))
    got = _by_name(run_checks(env, probes=_probes()))["updates"]
    assert "last check: latest release 2.0.0" in got.detail
    # A source checkout makes no automatic check (D-075: the source names this repo now), and
    # doctor says why.
    assert "none is made: this is a source checkout" in got.detail
