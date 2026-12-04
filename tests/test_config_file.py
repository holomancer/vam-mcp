# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-6 / D-049: one config file, instead of environment variables only.

`config.toml` in the hub's state directory (or `VAM_MCP_CONFIG`) supplies the same settings as
the `VAM_MCP_*` variables, keyed without the prefix (`vam_root` = `VAM_MCP_VAM_ROOT`). A real
environment variable wins; a blank one or a host placeholder (`${user_config.x}`, what a Claude
Desktop extension passes for an unset setting) counts as unset, so the file still applies. It is
merged into the process environment ONCE at start, so every loader -- and the hub daemon the
process spawns -- sees the same values. Operator input fails LOUDLY: an unknown key, a wrong type
or bad TOML is an error naming it, never a silently ignored line. `state_dir` cannot be set there,
because the file lives in it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vam_mcp import config_file as cf


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_default_path_is_beside_the_hubs_state(tmp_path: Path) -> None:
    env = {"VAM_MCP_STATE_DIR": str(tmp_path)}
    assert cf.config_path(env) == tmp_path / "config.toml"
    assert (
        cf.config_path({**env, "VAM_MCP_CONFIG": str(tmp_path / "x.toml")}) == tmp_path / "x.toml"
    )


def test_an_absent_file_is_no_settings(tmp_path: Path) -> None:
    assert cf.load_config(tmp_path / "config.toml") == {}


def test_a_real_environment_variable_wins(tmp_path: Path) -> None:
    env = {"VAM_MCP_PORT": "9000"}
    assert cf.merge({"VAM_MCP_PORT": "8761", "VAM_MCP_VAM_ROOT": "C:/VaM"}, env) == {
        "VAM_MCP_VAM_ROOT": "C:/VaM"
    }


@pytest.mark.parametrize("blank", ["", "  ", "${user_config.vam_root}"])
def test_a_blank_or_placeholder_variable_does_not_hide_the_file(blank: str) -> None:
    # A Claude Desktop extension passes "" or the literal placeholder for a setting left blank.
    env = {"VAM_MCP_VAM_ROOT": blank}
    assert cf.merge({"VAM_MCP_VAM_ROOT": "C:/VaM"}, env) == {"VAM_MCP_VAM_ROOT": "C:/VaM"}


def test_apply_writes_the_merge_into_the_environment(tmp_path: Path) -> None:
    _write(tmp_path, 'vam_root = "C:/VaM"\nport = 8761\n')
    env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_PORT": "9000"}
    applied = cf.apply_config_file(env)
    assert applied == tmp_path / "config.toml"
    assert env["VAM_MCP_VAM_ROOT"] == "C:/VaM" and env["VAM_MCP_PORT"] == "9000"


def test_the_entry_point_refuses_to_start_on_a_bad_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from vam_mcp import runtime

    _write(tmp_path, "vam_rot = 'x'\n")
    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path))
    monkeypatch.setattr("vam_mcp.shared_hub.run_proxy", lambda: pytest.fail("started anyway"))
    assert runtime.main([]) == 2
    assert "vam_rot" in capsys.readouterr().err


def test_doctor_still_runs_with_a_bad_file_and_reports_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from vam_mcp import doctor, runtime
    from vam_mcp.doctor import HubProbe, Probes

    _write(tmp_path, "vam_rot = 'x'\n")
    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("VAM_MCP_VAM_ROOT", str(tmp_path))
    probes = Probes(hub=lambda env: HubProbe("absent"), vam_running=lambda: [])
    monkeypatch.setattr(doctor, "default_probes", lambda: probes)
    assert runtime.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "[FAIL] config file" in out and "vam_rot" in out


def test_doctor_names_the_file_it_used(tmp_path: Path) -> None:
    from vam_mcp.doctor import HubProbe, Probes, run_checks

    _write(tmp_path, "port = 8761\n")
    env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_VAM_ROOT": str(tmp_path)}
    probes = Probes(hub=lambda env: HubProbe("absent"), vam_running=lambda: [])
    got = {c.name: c for c in run_checks(env, probes=probes)}["config file"]
    assert got.status == "ok" and "config.toml" in got.detail and "1 setting" in got.detail


# --- review of the first cut (0C / 6I / 7M) ------------------------------------------------------


def test_a_file_that_is_not_UTF8_is_a_config_error(tmp_path: Path) -> None:
    # Review I1: a cp1252 file escaped as UnicodeDecodeError, crashing even `doctor`.
    path = tmp_path / "config.toml"
    path.write_bytes("vam_root = 'C:/Sp\u00e9cial'\n".encode("cp1252"))
    with pytest.raises(cf.ConfigFileError, match="UTF-8"):
        cf.load_config(path)


def test_a_UTF8_BOM_is_accepted(tmp_path: Path) -> None:
    # Review I2: Windows PowerShell 5.1's Out-File / Set-Content -Encoding utf8 write a BOM.
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xef\xbb\xbfport = 8761\n")
    assert cf.load_config(path) == {"VAM_MCP_PORT": "8761"}


@pytest.mark.parametrize("blank", ["", "${user_config.config}"])
def test_a_blank_or_placeholder_VAM_MCP_CONFIG_means_the_default(
    tmp_path: Path, blank: str
) -> None:
    env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_CONFIG": blank}
    assert cf.config_path(env) == tmp_path / "config.toml"


def test_a_type_error_never_echoes_the_value(tmp_path: Path) -> None:
    # Review I5: `token = 123456789` printed the token on stderr and in doctor's FAIL line.
    path = _write(tmp_path, "token = 123456789\n")
    with pytest.raises(cf.ConfigFileError) as exc:
        cf.load_config(path)
    assert "123456789" not in str(exc.value) and "token" in str(exc.value)


def test_every_VAM_MCP_setting_in_the_code_has_a_key() -> None:
    # Review I6: the old test repeated the same hand-written list as the code. This one scans the
    # source for VAM_MCP_ constants, so a new setting fails here until it is in the file too.
    import re

    src = Path(cf.__file__).parent
    found = set()
    for path in src.glob("*.py"):
        found |= set(re.findall(r'^[A-Z_]+ = "(VAM_MCP_[A-Z_]+)"$', path.read_text("utf-8"), re.M))
    # Every variable the code names is known: no other is warned about as unknown (D8).
    assert cf.known_variables() == found
    # Not settings for the file: the file's own path and where it lives.
    found -= {"VAM_MCP_CONFIG", "VAM_MCP_STATE_DIR"}
    assert {f"VAM_MCP_{k.upper()}" for k in cf.KEYS} == found


def test_state_dir_in_the_file_says_why_it_cannot_be_there(tmp_path: Path) -> None:
    with pytest.raises(cf.ConfigFileError, match="lives in"):
        cf.load_config(_write(tmp_path, "state_dir = 'x'\n"))


@pytest.mark.parametrize("text", ["hub_linger = nan\n", "hub_linger = inf\n"])
def test_a_non_finite_number_is_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(cf.ConfigFileError, match="hub_linger"):
        cf.load_config(_write(tmp_path, text))


def test_a_directory_at_the_config_path_is_a_config_error(tmp_path: Path) -> None:
    (tmp_path / "config.toml").mkdir()
    with pytest.raises(cf.ConfigFileError):
        cf.load_config(tmp_path / "config.toml")


@pytest.mark.parametrize("argv", [["hub", "stop"], ["uninstall", "--dry-run"], ["--help"]])
def test_the_ways_OUT_still_work_with_a_bad_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    # Review minor: a bad file blocked `hub stop` and `uninstall` too -- the commands a person
    # reaches for when the setup is broken.
    from vam_mcp import runtime

    _write(tmp_path, "vam_rot = 'x'\n")
    monkeypatch.setenv("VAM_MCP_STATE_DIR", str(tmp_path))
    seen: list[list[str]] = []

    def fake_run_cli(a: Any, env: Any = None) -> int:
        seen.append(list(a))
        return 0

    monkeypatch.setattr("vam_mcp.cli.run_cli", fake_run_cli)
    assert runtime.main(argv) == 0
    assert seen == [argv] and "vam_rot" in capsys.readouterr().err  # warned, then ran


def test_the_config_path_variable_is_not_part_of_the_settings_fingerprint() -> None:
    # Review minor: naming the default file explicitly made the proxy warn "DIFFERENT settings".
    from vam_mcp.shared_hub import config_fingerprint

    base = {"VAM_MCP_PORT": "8760"}
    assert config_fingerprint(base) == config_fingerprint({**base, "VAM_MCP_CONFIG": "x.toml"})


def test_doctor_fails_an_explicit_config_path_that_does_not_exist(tmp_path: Path) -> None:
    from vam_mcp.doctor import HubProbe, Probes, run_checks

    env = {
        "VAM_MCP_STATE_DIR": str(tmp_path),
        "VAM_MCP_VAM_ROOT": str(tmp_path),
        "VAM_MCP_CONFIG": str(tmp_path / "typo.toml"),
    }
    probes = Probes(hub=lambda env: HubProbe("absent"), vam_running=lambda: [])
    got = {c.name: c for c in run_checks(env, probes=probes)}["config file"]
    assert got.status == "fail" and "typo.toml" in got.detail


@pytest.mark.parametrize("raw", ["nan", "inf"])
def test_the_linger_variable_refuses_non_finite_values(raw: str) -> None:
    from vam_mcp.shared_hub import linger_from_env

    with pytest.raises(ValueError, match="finite"):
        linger_from_env({"VAM_MCP_HUB_LINGER": raw})


def test_values_become_the_VAM_MCP_variables_as_strings(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        'vam_root = "C:/VaM"\nport = 8761\nself_provision = false\nhub_linger = 30\n',
    )
    assert cf.load_config(path) == {
        "VAM_MCP_VAM_ROOT": "C:/VaM",
        "VAM_MCP_PORT": "8761",
        "VAM_MCP_SELF_PROVISION": "false",
        "VAM_MCP_HUB_LINGER": "30",
    }


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("vam_rot = 'x'\n", "vam_rot"),  # a typo is an error, not a silently ignored setting
        ("state_dir = 'x'\n", "state_dir"),  # the file lives there
        ("port = 'eighty'\n", "port"),
        ("port = true\n", "port"),  # TOML booleans are not numbers here, though Python's are
        ("vam_root = 5\n", "vam_root"),
        ("self_provision = 'yes'\n", "self_provision"),
        ("vam_root = 'a\n", "config.toml"),  # broken TOML names the file
        ("[vam]\nport = 1\n", "vam"),  # tables are not settings
    ],
)
def test_bad_operator_input_fails_loudly_and_names_it(
    tmp_path: Path, text: str, names: str
) -> None:
    path = _write(tmp_path, text)
    with pytest.raises(cf.ConfigFileError, match=names):
        cf.load_config(path)


def test_every_documented_setting_can_be_set_in_the_file() -> None:
    # The file's keys are DERIVED from the code's own variable names, so a new setting cannot be
    # left out of the file by accident (and README's table lists the same names).
    from vam_mcp.configure import ENV_VAM_ROOT
    from vam_mcp.lease_gate import ENV_LEASE_FILE
    from vam_mcp.operator_config import ENV_AUTO_UPDATE, ENV_SELF_PROVISION, ENV_UPDATE_CHECK
    from vam_mcp.runtime import ENV_PORT, ENV_TOKEN
    from vam_mcp.shared_hub import ENV_LINGER
    from vam_mcp.trust_persistence import ENV_TRUST_FILE

    names = {
        ENV_PORT,
        ENV_TOKEN,
        ENV_TRUST_FILE,
        ENV_SELF_PROVISION,
        ENV_VAM_ROOT,
        ENV_LINGER,
        ENV_LEASE_FILE,
        ENV_UPDATE_CHECK,
        ENV_AUTO_UPDATE,
    }
    assert {f"VAM_MCP_{k.upper()}" for k in cf.KEYS} == names


def test_both_update_settings_are_config_file_keys(tmp_path: Path) -> None:
    # Update-channel spec 7.1: both switches live in config.toml too, as booleans.
    path = _write(tmp_path, "update_check = true\nauto_update = false\n")
    assert cf.load_config(path) == {"VAM_MCP_UPDATE_CHECK": "true", "VAM_MCP_AUTO_UPDATE": "false"}
    with pytest.raises(cf.ConfigFileError, match="auto_update"):
        cf.load_config(_write(tmp_path, "auto_update = 'yes'\n"))


def test_update_check_off_in_the_config_file_counts(tmp_path: Path) -> None:
    from vam_mcp.operator_config import load_update_settings

    _write(tmp_path, "update_check = false\nauto_update = true\n")
    env = {"VAM_MCP_STATE_DIR": str(tmp_path)}
    cf.apply_config_file(env)
    s = load_update_settings(env)
    assert (s.check, s.auto, s.off_by) == (False, False, "VAM_MCP_UPDATE_CHECK")


def test_an_EXPLICIT_config_path_that_does_not_exist_is_an_error(tmp_path: Path) -> None:
    # Review I3: a typo in VAM_MCP_CONFIG silently dropped the settings in the file.
    env = {"VAM_MCP_CONFIG": str(tmp_path / "typo.toml")}
    with pytest.raises(cf.ConfigFileError, match="typo.toml"):
        cf.apply_config_file(env)


def test_a_key_from_an_earlier_version_is_an_unknown_setting(tmp_path: Path) -> None:
    # Pre-release cleanup A (D8): no setting is "retired" any more. A key nothing reads is a typo or
    # a leftover, and the file is refused naming it, like any other unknown key.
    path = _write(tmp_path, 'deny_packages = ["Some.Creator.Pack"]\nhub_linger = 30\n')
    with pytest.raises(cf.ConfigFileError, match="unknown setting 'deny_packages'"):
        cf.load_config(path)
