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

import contextlib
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


def test_apply_records_the_keys_the_file_supplied(tmp_path: Path) -> None:
    # Spec F1: inside the daemon a merged file value looks like an environment value, so the entry
    # point names the keys the FILE supplied in a marker the spawned daemon inherits.
    _write(tmp_path, 'vam_root = "C:/VaM"\nport = 8761\nauto_update = true\n')
    env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_PORT": "9000"}
    cf.apply_config_file(env)
    assert env["VAM_MCP_FILE_KEYS"] == "VAM_MCP_AUTO_UPDATE,VAM_MCP_VAM_ROOT"
    assert cf.file_keys(env) == {"VAM_MCP_AUTO_UPDATE", "VAM_MCP_VAM_ROOT"}


def test_no_file_and_an_env_only_start_write_no_marker(tmp_path: Path) -> None:
    env = {"VAM_MCP_STATE_DIR": str(tmp_path)}
    cf.apply_config_file(env)
    assert "VAM_MCP_FILE_KEYS" not in env and cf.file_keys(env) == frozenset()
    _write(tmp_path, "port = 8761\n")
    env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_PORT": "9000"}
    cf.apply_config_file(env)  # the environment won every key: the file supplied none
    assert "VAM_MCP_FILE_KEYS" not in env


def test_the_daemons_own_start_keeps_the_marker_it_inherited(tmp_path: Path) -> None:
    # `hub serve` runs the entry point again: by then the file's values are already in its
    # environment, so the file supplies nothing new, and the proxy's marker must survive that.
    _write(tmp_path, "auto_update = true\nupdate_check = true\n")
    proxy = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_UPDATE_CHECK": "true"}
    cf.apply_config_file(proxy)
    assert proxy["VAM_MCP_FILE_KEYS"] == "VAM_MCP_AUTO_UPDATE"
    daemon = dict(proxy)
    cf.apply_config_file(daemon)
    assert daemon["VAM_MCP_FILE_KEYS"] == "VAM_MCP_AUTO_UPDATE"
    # And when the file gained a key in between (or a hub restarts into a new daemon after an
    # edit), the new key joins the inherited list instead of replacing it.
    _write(tmp_path, "auto_update = true\nupdate_check = true\nhub_linger = 5\n")
    restarted = dict(daemon)
    cf.apply_config_file(restarted)
    assert restarted["VAM_MCP_FILE_KEYS"] == "VAM_MCP_AUTO_UPDATE,VAM_MCP_HUB_LINGER"


def test_the_marker_is_not_a_file_key(tmp_path: Path) -> None:
    with pytest.raises(cf.ConfigFileError, match="unknown setting 'file_keys'"):
        cf.load_config(_write(tmp_path, 'file_keys = "VAM_MCP_AUTO_UPDATE"\n'))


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
    # Not settings for the file: the file's own path, where it lives, and the marker the entry
    # point writes naming the keys the file supplied (F1).
    found -= {"VAM_MCP_CONFIG", "VAM_MCP_STATE_DIR", "VAM_MCP_FILE_KEYS"}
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


# ---- set_bool: the writer behind the in-VaM update switches (spec B5) ----


def _bytes(tmp_path: Path, data: bytes) -> Path:
    path = tmp_path / "config.toml"
    path.write_bytes(data)
    return path


def test_set_bool_replaces_in_place_keeping_comments_and_crlf(tmp_path: Path) -> None:
    before = (
        b"# my settings\r\n"
        b"\r\n"
        b"vam_root = 'D:/Games/VaM'  # where VaM lives\r\n"
        b"  auto_update   =   false   # off for now\r\n"
        b"hub_linger = 60\r\n"
    )
    path = _bytes(tmp_path, before)
    cf.set_bool(path, "auto_update", True)
    assert path.read_bytes() == before.replace(b"false", b"true")
    lf = _bytes(tmp_path, b"# c\nupdate_check = true\nhub_linger = 5\n")
    cf.set_bool(lf, "update_check", False)
    assert lf.read_bytes() == b"# c\nupdate_check = false\nhub_linger = 5\n"


def test_set_bool_keeps_a_BOM_and_a_missing_final_newline(tmp_path: Path) -> None:
    path = _bytes(tmp_path, b"\xef\xbb\xbfauto_update = true")
    cf.set_bool(path, "auto_update", False)
    assert path.read_bytes() == b"\xef\xbb\xbfauto_update = false"


def test_set_bool_appends_when_absent(tmp_path: Path) -> None:
    crlf = _bytes(tmp_path, b"hub_linger = 60\r\n")
    cf.set_bool(crlf, "auto_update", True)
    assert crlf.read_bytes() == b"hub_linger = 60\r\nauto_update = true\r\n"
    bare = _bytes(tmp_path, b"hub_linger = 60")  # no final newline: the new line starts on its own
    cf.set_bool(bare, "auto_update", False)
    assert bare.read_bytes() == b"hub_linger = 60\nauto_update = false\n"


def test_set_bool_appends_above_the_first_table_so_it_stays_top_level(tmp_path: Path) -> None:
    path = _bytes(tmp_path, b"hub_linger = 60\n[extra]\nx = 1\n")
    cf.set_bool(path, "auto_update", True)
    assert path.read_bytes() == b"hub_linger = 60\nauto_update = true\n[extra]\nx = 1\n"
    import tomllib

    assert tomllib.loads(path.read_text("utf-8"))["auto_update"] is True


def test_set_bool_creates_the_file(tmp_path: Path) -> None:
    path = tmp_path / "state" / "config.toml"
    cf.set_bool(path, "update_check", False)
    assert path.read_bytes() == b"update_check = false\n"


def test_set_bool_refuses_a_broken_file_and_leaves_it(tmp_path: Path) -> None:
    cases = [
        (b"auto_update = = true\n", "not valid TOML"),
        (b"hub_linger = 'x\n", "not valid TOML"),
        (b"\xff\xfe auto_update = true\n", "not UTF-8"),
    ]
    for data, why in cases:
        path = _bytes(tmp_path, data)
        with pytest.raises(cf.ConfigFileError, match=why):
            cf.set_bool(path, "auto_update", True)
        assert path.read_bytes() == data
        assert [p.name for p in tmp_path.iterdir()] == ["config.toml"]  # no temp file left


def test_set_bool_refuses_an_unknown_key(tmp_path: Path) -> None:
    for key in ("vam_root", "hub_linger", "nope", "state_dir"):  # not a boolean setting
        path = tmp_path / f"{key}.toml"
        with pytest.raises(cf.ConfigFileError, match=key):
            cf.set_bool(path, key, True)
        assert not path.exists()


def test_set_bool_refuses_a_value_that_is_not_a_bool(tmp_path: Path) -> None:
    path = _bytes(tmp_path, b"auto_update = false\n")
    with pytest.raises(cf.ConfigFileError, match="must be a boolean"):
        cf.set_bool(path, "auto_update", "true")  # type: ignore[arg-type]
    assert path.read_bytes() == b"auto_update = false\n"


def test_set_bool_refuses_a_line_that_is_not_a_boolean_and_says_which_key(tmp_path: Path) -> None:
    secret = b"auto_update = 'hunter2'\n"
    path = _bytes(tmp_path, secret)
    with pytest.raises(cf.ConfigFileError, match="auto_update") as info:
        cf.set_bool(path, "auto_update", True)
    assert "hunter2" not in str(info.value)  # the message never carries a value
    assert path.read_bytes() == secret


def test_set_bool_ignores_a_same_named_key_inside_a_table(tmp_path: Path) -> None:
    before = b"[other]\nauto_update = false\n[[list]]\nauto_update = false\n"
    path = _bytes(tmp_path, before)
    cf.set_bool(path, "auto_update", True)
    assert path.read_bytes() == b"auto_update = true\n" + before


@pytest.mark.parametrize(
    "decoy",
    [
        b'note = """\nauto_update = false\n"""\n',
        b"note = '''\n[table]\nauto_update = false\n'''\n",
        b"names = [\n  'a',\n  'auto_update = false',\n]\n",
        b"# auto_update = false\n",
        b'q = "an escaped \\" quote ["\nr = \'a\\b [\'\n',
        b'q = """a \\""" b [\nauto_update = false\n"""\n',
    ],
)
def test_set_bool_is_not_fooled_by_a_decoy_line(tmp_path: Path, decoy: bytes) -> None:
    import tomllib

    path = _bytes(tmp_path, decoy)
    cf.set_bool(path, "auto_update", True)
    data = tomllib.loads(path.read_text("utf-8"))
    assert data["auto_update"] is True
    assert decoy in path.read_bytes()  # every original byte is still there, in order


def test_set_bool_finds_a_quoted_key(tmp_path: Path) -> None:
    path = _bytes(tmp_path, b'"auto_update" = false\n')
    cf.set_bool(path, "auto_update", True)
    assert path.read_bytes() == b'"auto_update" = true\n'


def test_set_bool_never_writes_through_a_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real.toml"
    real.write_bytes(b"auto_update = false\n")
    link = tmp_path / "config.toml"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("this account cannot create symlinks")
    with pytest.raises(cf.ConfigFileError, match="symlink"):
        cf.set_bool(link, "auto_update", True)
    assert real.read_bytes() == b"auto_update = false\n"
    assert link.is_symlink()


def test_a_failed_replace_leaves_the_file_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import vam_mcp.bundle as bundle

    def boom(source: str, target: Path) -> None:
        raise PermissionError("held open")

    monkeypatch.setattr(bundle, "replace_retrying", boom)
    path = _bytes(tmp_path, b"auto_update = false\n")
    with pytest.raises(cf.ConfigFileError, match="config.toml"):
        cf.set_bool(path, "auto_update", True)
    assert path.read_bytes() == b"auto_update = false\n"
    assert [p.name for p in tmp_path.iterdir()] == ["config.toml"]


def test_written_file_reads_back_the_value(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    cf.set_bool(path, "auto_update", True)
    assert cf.load_config(path) == {"VAM_MCP_AUTO_UPDATE": "true"}
    cf.set_bool(path, "update_check", False)
    cf.set_bool(path, "auto_update", False)
    assert cf.load_config(path) == {"VAM_MCP_AUTO_UPDATE": "false", "VAM_MCP_UPDATE_CHECK": "false"}


def test_a_written_switch_takes_effect_on_the_next_live_read(tmp_path: Path) -> None:
    from vam_mcp.operator_config import live_update_settings

    path = tmp_path / "config.toml"
    env = {"VAM_MCP_STATE_DIR": str(tmp_path)}
    cf.set_bool(path, "update_check", True)
    assert live_update_settings(env, config_path=path).auto is True  # D-095: on by default
    cf.set_bool(path, "auto_update", False)
    assert live_update_settings(env, config_path=path).auto is False
    cf.set_bool(path, "auto_update", True)
    now = live_update_settings(env, config_path=path)
    assert (now.check, now.auto) == (True, True)
    cf.set_bool(path, "auto_update", False)
    assert live_update_settings(env, config_path=path).auto is False


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # an escaped quote must not end the string early and leave the scanner inside a bracket
        (b'q = "esc \\" ["\nauto_update = false\n', b'q = "esc \\" ["\nauto_update = true\n'),
        # a nested array's inner line starts with [ but is not a table
        (b"m = [\n  [1, 2],\n]\n", b"m = [\n  [1, 2],\n]\nauto_update = true\n"),
    ],
)
def test_set_bool_reads_tricky_lines_the_way_toml_does(
    tmp_path: Path, before: bytes, after: bytes
) -> None:
    path = _bytes(tmp_path, before)
    cf.set_bool(path, "auto_update", True)
    assert path.read_bytes() == after


def test_set_bool_proves_its_own_result_and_refuses_a_misread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # If the line scanner ever picked a line inside a string, the edit would change another
    # setting's value. The read-back check must catch that: nothing is written.
    monkeypatch.setattr(cf, "_scan_top_level", lambda lines: [True] * len(lines))
    before = b'note = """\nauto_update = false\n"""\n'
    path = _bytes(tmp_path, before)
    with pytest.raises(cf.ConfigFileError, match="safely"):
        cf.set_bool(path, "auto_update", True)
    assert path.read_bytes() == before


def test_set_bool_adds_no_byte_to_a_file_that_starts_with_a_table(tmp_path: Path) -> None:
    # No final newline and the first line is the table: nothing above it, so nothing to terminate.
    path = _bytes(tmp_path, b"[t]\nx = 1")
    cf.set_bool(path, "auto_update", True)
    assert path.read_bytes() == b"auto_update = true\n[t]\nx = 1"


def test_set_bool_adds_above_the_comment_that_introduces_the_first_table(tmp_path: Path) -> None:
    path = _bytes(tmp_path, b"a = 1\n\n# the extras\n# more\n[t]\nx = 1\n")
    cf.set_bool(path, "auto_update", True)
    assert path.read_bytes() == b"a = 1\n\nauto_update = true\n# the extras\n# more\n[t]\nx = 1\n"
    tail = _bytes(tmp_path, b"a = 1\n# a closing note\n")  # no table: the comment is not an intro
    cf.set_bool(tail, "auto_update", True)
    assert tail.read_bytes() == b"a = 1\n# a closing note\nauto_update = true\n"


def test_set_bool_never_leaks_the_temp_descriptor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import tempfile

    seen: list[int] = []
    real_mkstemp = tempfile.mkstemp

    def spy(*args: Any, **kwargs: Any) -> tuple[int, str]:
        fd, name = real_mkstemp(*args, **kwargs)
        seen.append(fd)
        return fd, name

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise OSError("no handle")

    monkeypatch.setattr(tempfile, "mkstemp", spy)
    monkeypatch.setattr(os, "fdopen", boom)
    path = _bytes(tmp_path, b"auto_update = false\n")
    with contextlib.suppress(cf.ConfigFileError):
        cf.set_bool(path, "auto_update", True)
    assert seen
    for fd in seen:
        with pytest.raises(OSError):
            os.fstat(fd)  # closed
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
