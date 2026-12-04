# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-01/D-100: VaM-root detection and client-config merging.

Two properties carry this module, and both are failure modes with expensive symptoms:
detection that GUESSES provisions a token into an install nobody runs (the hub then sits at
`connected:false` with no error anywhere), and a config write that CLOBBERS destroys MCP servers
someone set up by hand.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.configure import (
    SERVER_KEY,
    ConfigureError,
    bridge_cfg_path,
    check_plugin_source,
    clear_bridge_token,
    default_candidates,
    detect_vam_root,
    install_plugin_dll,
    looks_like_vam_root,
    merge_bridge_cfg,
    merge_client_config,
    plugin_dll_path,
    plugin_install_plan,
    read_client_config,
    remove_server_entry,
    self_provision,
    server_entry,
    write_client_config,
)


class TestDetection:
    ROOTS = (Path("C:/VaM"), Path("C:/VaMX"), Path("D:/Games/VaM"))

    def test_exactly_one_install_is_found(self) -> None:
        found = detect_vam_root(self.ROOTS, exists=lambda p: p == Path("C:/VaMX"))
        assert found.root == Path("C:/VaMX")

    def test_NO_install_REFUSES_and_says_where_it_looked(self) -> None:
        found = detect_vam_root(self.ROOTS, exists=lambda _p: False)
        assert found.root is None
        assert "no VaM install" in found.reason
        assert found.considered == self.ROOTS  # a human can see what was checked

    def test_TWO_installs_REFUSE_rather_than_picking_one(self) -> None:
        # The property worth the most here. Picking the first would provision the token into one
        # install while the person runs the other, and nothing downstream would say so.
        found = detect_vam_root(
            self.ROOTS, exists=lambda p: p in (Path("C:/VaMX"), Path("D:/Games/VaM"))
        )
        assert found.root is None
        assert "more than one" in found.reason
        assert "VaMX" in found.reason  # the actual paths are named, separator aside

    def test_an_explicit_env_root_is_considered_FIRST(self) -> None:
        candidates = default_candidates({"VAM_MCP_VAM_ROOT": "Q:/Custom/VaM"})
        assert candidates[0] == Path("Q:/Custom/VaM")

    def test_the_candidate_list_has_no_duplicates(self) -> None:
        candidates = default_candidates({"ProgramFiles": "C:/Program Files"})
        lowered = [str(p).lower() for p in candidates]
        assert len(lowered) == len(set(lowered))

    def test_a_VaM_root_needs_BOTH_markers(self, tmp_path: Path) -> None:
        # VaM.exe alone is a shortcut target or a partial copy; provisioning a token into one is
        # the "connected:false forever" failure. Every other test injects `exists`, so the real
        # probe was never run -- P3-4 sweep: `all` -> `any` survived the whole suite.
        exe_only = tmp_path / "exe_only"
        exe_only.mkdir()
        (exe_only / "VaM.exe").write_text("stub")
        data_only = tmp_path / "data_only"
        (data_only / "VaM_Data").mkdir(parents=True)
        both = tmp_path / "both"
        (both / "VaM_Data").mkdir(parents=True)
        (both / "VaM.exe").write_text("stub")

        assert not looks_like_vam_root(exe_only)
        assert not looks_like_vam_root(data_only)
        assert looks_like_vam_root(both)


class TestMerge:
    ENTRY = {"command": "vam-mcp", "args": []}

    def test_an_UNRELATED_server_survives_untouched(self) -> None:
        # The clobber this module exists to prevent.
        existing = {"mcpServers": {"someone-elses": {"command": "other", "args": ["--x"]}}}
        merged = merge_client_config(existing, self.ENTRY)
        servers = merged["mcpServers"]
        assert isinstance(servers, dict)
        assert servers["someone-elses"] == {"command": "other", "args": ["--x"]}
        assert servers[SERVER_KEY] == self.ENTRY

    def test_UNRELATED_TOP_LEVEL_keys_survive(self) -> None:
        # Some clients keep their own settings alongside mcpServers.
        merged = merge_client_config({"theme": "dark", "mcpServers": {}}, self.ENTRY)
        assert merged["theme"] == "dark"

    def test_an_empty_config_gains_only_our_entry(self) -> None:
        merged = merge_client_config({}, self.ENTRY)
        servers = merged["mcpServers"]
        assert isinstance(servers, dict)
        assert list(servers) == [SERVER_KEY]

    def test_a_config_with_mcpServers_of_the_WRONG_TYPE_is_not_propagated(self) -> None:
        # Fail safe rather than crash: a malformed value is replaced by a real map, and the write
        # still preserves the other top-level keys.
        merged = merge_client_config({"mcpServers": "nonsense", "keep": 1}, self.ENTRY)
        servers = merged["mcpServers"]
        assert isinstance(servers, dict)
        assert list(servers) == [SERVER_KEY]
        assert merged["keep"] == 1


class TestReadWrite:
    def test_a_missing_file_reads_as_empty(self, tmp_path: Path) -> None:
        assert read_client_config(tmp_path / "nope.json") == {}

    def test_MALFORMED_json_REFUSES_rather_than_reading_as_empty(self, tmp_path: Path) -> None:
        # Reading unparseable JSON as "nothing there" would overwrite a file we could not read.
        path = tmp_path / "broken.json"
        path.write_text("{ not json", encoding="utf-8")
        with pytest.raises(ConfigureError) as excinfo:
            read_client_config(path)
        assert "Refusing to overwrite" in str(excinfo.value)

    def test_valid_json_that_is_not_an_object_is_REFUSED(self, tmp_path: Path) -> None:
        path = tmp_path / "list.json"
        path.write_text("[1, 2]", encoding="utf-8")
        with pytest.raises(ConfigureError):
            read_client_config(path)

    def test_a_round_trip_preserves_a_neighbours_entry(self, tmp_path: Path) -> None:
        # End to end over a REAL file, because that is where the clobber would actually happen.
        path = tmp_path / "cfg" / "claude_desktop_config.json"
        path.parent.mkdir()
        path.write_text(
            json.dumps({"mcpServers": {"neighbour": {"command": "n"}}}), encoding="utf-8"
        )
        write_client_config(
            path, merge_client_config(read_client_config(path), server_entry("vam-mcp", []))
        )
        reloaded = json.loads(path.read_text(encoding="utf-8"))
        assert reloaded["mcpServers"]["neighbour"] == {"command": "n"}
        assert reloaded["mcpServers"][SERVER_KEY]["command"] == "vam-mcp"

    def test_no_stray_tmp_file_is_left_behind(self, tmp_path: Path) -> None:
        path = tmp_path / "cfg.json"
        write_client_config(path, {"mcpServers": {}})
        assert [p.name for p in tmp_path.iterdir()] == ["cfg.json"]


class TestConfigureCommand:
    """Through the REAL CLI entry point. Last iteration a validator looked tested while being
    unwired, because every test called the helper directly -- these go through `run_cli`."""

    @staticmethod
    def _fake_vam_root(tmp_path: Path) -> Path:
        root = tmp_path / "VaMX"
        (root / "VaM_Data").mkdir(parents=True)
        (root / "VaM.exe").write_text("", encoding="utf-8")
        return root

    def test_dry_run_writes_NOTHING(self, tmp_path: Path) -> None:
        from vam_mcp.cli import run_cli

        root = self._fake_vam_root(tmp_path)
        cfg = tmp_path / "client.json"
        code = run_cli(
            ["configure", "--vam-root", str(root), "--client-config", str(cfg), "--dry-run"]
        )
        assert code == 0
        assert not cfg.exists()

    def test_the_SAME_token_reaches_BOTH_sides_so_nothing_is_copied_by_hand(
        self, tmp_path: Path
    ) -> None:
        # THE POINT OF THE COMMAND. The plugin reads its token from the BepInEx cfg
        # (`Config.Bind("bridge", "token", ...)`); the hub reads VAM_MCP_TOKEN. Both must carry the
        # SAME value or the link silently refuses to authenticate. Asserting only one side would
        # have missed that `auth.provision` writes bridge_info.json, which NOTHING reads.
        from vam_mcp.cli import run_cli
        from vam_mcp.configure import bridge_cfg_path

        root = self._fake_vam_root(tmp_path)
        cfg = tmp_path / "client.json"
        assert run_cli(["configure", "--vam-root", str(root), "--client-config", str(cfg)]) == 0

        written = json.loads(cfg.read_text(encoding="utf-8"))
        env = written["mcpServers"][SERVER_KEY]["env"]
        assert env["VAM_MCP_VAM_ROOT"] == str(root)
        hub_token = env["VAM_MCP_TOKEN"]

        plugin_cfg = bridge_cfg_path(root).read_text(encoding="utf-8")
        assert f"token = {hub_token}" in plugin_cfg
        assert len(hub_token) >= 16

    def test_the_token_DIFFERS_between_runs(self, tmp_path: Path) -> None:
        # A generated secret must differ every run, or a leaked one is leaked forever.
        from vam_mcp.cli import run_cli
        from vam_mcp.configure import bridge_cfg_path

        root = self._fake_vam_root(tmp_path)
        cfg = tmp_path / "client.json"
        run_cli(["configure", "--vam-root", str(root), "--client-config", str(cfg)])
        first = bridge_cfg_path(root).read_text(encoding="utf-8")
        run_cli(["configure", "--vam-root", str(root), "--client-config", str(cfg)])
        assert bridge_cfg_path(root).read_text(encoding="utf-8") != first

    def test_REPLACING_an_entry_names_it_but_never_prints_its_token(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # G-055: the old entry was printed whole, VAM_MCP_TOKEN included, into the terminal.
        from vam_mcp.cli import run_cli

        root = self._fake_vam_root(tmp_path)
        cfg = tmp_path / "client.json"
        old_secret = "old-secret-token-value-1234"
        old = {"command": "old-vam-mcp", "args": [], "env": {"VAM_MCP_TOKEN": old_secret}}
        cfg.write_text(json.dumps({"mcpServers": {SERVER_KEY: old}}), encoding="utf-8")
        assert run_cli(["configure", "--vam-root", str(root), "--client-config", str(cfg)]) == 0
        out = capsys.readouterr().out
        replacing = [line for line in out.splitlines() if line.startswith("REPLACING")]
        assert len(replacing) == 1 and "old-vam-mcp" in replacing[0], out
        assert "VAM_MCP_TOKEN" in replacing[0]
        assert old_secret not in out
        new_token = json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"][SERVER_KEY]["env"][
            "VAM_MCP_TOKEN"
        ]
        assert new_token not in out

    def test_a_BAD_vam_root_is_refused_and_writes_nothing(self, tmp_path: Path) -> None:
        from vam_mcp.cli import run_cli

        cfg = tmp_path / "client.json"
        code = run_cli(
            ["configure", "--vam-root", str(tmp_path / "not-vam"), "--client-config", str(cfg)]
        )
        assert code == 2
        assert not cfg.exists()

    def test_a_MALFORMED_client_config_stops_the_run_BEFORE_provisioning(
        self, tmp_path: Path
    ) -> None:
        # Ordering matters: reading the config happens before any token is minted, so a refusal
        # leaves no half-configured machine behind.
        from vam_mcp.cli import run_cli
        from vam_mcp.configure import bridge_cfg_path

        root = self._fake_vam_root(tmp_path)
        cfg = tmp_path / "client.json"
        cfg.write_text("{ broken", encoding="utf-8")
        code = run_cli(["configure", "--vam-root", str(root), "--client-config", str(cfg)])
        assert code == 2
        assert cfg.read_text(encoding="utf-8") == "{ broken"  # untouched
        assert not bridge_cfg_path(root).exists()  # no token minted into the game install


class TestBridgeCfgMerge:
    """BepInEx owns this file and writes the plugin's other settings into it."""

    EXISTING = (
        "## Settings file was created by plugin VamMcpBridge\n"
        "\n"
        "[bridge]\n"
        "\n"
        "## Connect to the vam-mcp hub\n"
        "enabled = true\n"
        "host = 127.0.0.1\n"
        "port = 8760\n"
        "token = \n"
        "maxOpsPerFrame = 8\n"
    )

    def test_the_token_is_set_and_every_OTHER_setting_survives(self) -> None:
        # Rewriting this file wholesale would silently reset maxOpsPerFrame/enabled to defaults.
        merged = merge_bridge_cfg(self.EXISTING, "abc123", port=8760)
        assert "token = abc123" in merged
        assert "maxOpsPerFrame = 8" in merged
        assert "enabled = true" in merged
        assert "## Connect to the vam-mcp hub" in merged  # comments too

    def test_a_MISSING_file_produces_a_usable_one(self) -> None:
        merged = merge_bridge_cfg(None, "abc123", port=9000)
        assert "[bridge]" in merged and "token = abc123" in merged and "port = 9000" in merged

    def test_a_token_key_that_is_ABSENT_is_ADDED_to_the_section(self) -> None:
        merged = merge_bridge_cfg("[bridge]\nenabled = true\n", "abc123", port=8760)
        assert "token = abc123" in merged and "enabled = true" in merged

    def test_a_key_ABSENT_from_a_bridge_section_that_is_NOT_LAST_lands_INSIDE_it(self) -> None:
        # BepInEx orders sections as it likes. When [bridge] is followed by another section, the
        # missing token must be added as [bridge] ENDS, not appended to whatever section is last
        # -- there the plugin would never read it. P3-4 sweep: dropping that branch survived,
        # because the only absent-key test had [bridge] as the last section.
        merged = merge_bridge_cfg("[bridge]\nenabled = true\n\n[other]\nx = 1\n", "abc", port=8760)
        bridge, other = merged.split("[other]")
        assert "token = abc" in bridge and "port = 8760" in bridge
        assert "token" not in other and "x = 1" in other

    def test_a_file_with_NO_bridge_section_gains_one_and_keeps_the_rest(self) -> None:
        # BepInEx wrote the file for some other setting before the plugin ever ran. The token must
        # still land, under [bridge], and the existing section must survive. P3-4 sweep: dropping
        # the append survived -- no test had a file without the section.
        merged = merge_bridge_cfg("[other]\nx = 1\n", "abc", port=8760)
        other, bridge = merged.split("[bridge]")
        assert "x = 1" in other
        assert "token = abc" in bridge and "port = 8760" in bridge

    def test_a_bridge_header_only_in_a_COMMENT_still_gains_a_real_section(self) -> None:
        # P3-4 sweep report: the "is there a [bridge]?" test was a substring search, so a comment
        # mentioning it meant no section was added and the token never landed (the link failed).
        existing = "## Settings file was created by plugin [bridge]\n[other]\nx = 1\n"
        merged = merge_bridge_cfg(existing, "abc", port=8760)
        lines = [line.strip() for line in merged.splitlines()]
        header = lines.index("[bridge]")
        assert "token = abc" in lines[header:] and "port = 8760" in lines[header:]
        assert lines[0].startswith("## Settings")  # the comment survives

    def test_a_key_in_ANOTHER_section_is_not_touched(self) -> None:
        # `token` under a different section belongs to something else entirely.
        existing = "[other]\ntoken = leave-me\n\n[bridge]\ntoken = old\n"
        merged = merge_bridge_cfg(existing, "new", port=8760)
        assert "token = leave-me" in merged
        assert "token = new" in merged
        assert "token = old" not in merged


class TestUninstall:
    """P4-02's clean one-click uninstall. `configure` must not CLOBBER what it did not write;
    this must not DELETE what it did not write. Same duty, opposite direction."""

    @staticmethod
    def _vam_root(tmp_path: Path) -> Path:
        root = tmp_path / "VaMX"
        (root / "VaM_Data").mkdir(parents=True)
        (root / "VaM.exe").write_text("", encoding="utf-8")
        return root

    def test_a_round_trip_leaves_a_NEIGHBOURS_server_untouched(self, tmp_path: Path) -> None:
        from vam_mcp.cli import run_cli
        from vam_mcp.configure import bridge_cfg_path

        root = self._vam_root(tmp_path)
        cfg = tmp_path / "client.json"
        cfg.write_text(
            json.dumps({"mcpServers": {"neighbour": {"command": "n"}}, "theme": "dark"}),
            encoding="utf-8",
        )
        assert run_cli(["configure", "--vam-root", str(root), "--client-config", str(cfg)]) == 0
        assert run_cli(["uninstall", "--vam-root", str(root), "--client-config", str(cfg)]) == 0

        after = json.loads(cfg.read_text(encoding="utf-8"))
        assert after["mcpServers"]["neighbour"] == {"command": "n"}
        assert SERVER_KEY not in after["mcpServers"]
        assert after["theme"] == "dark"
        # The token is gone but BepInEx's file survives.
        assert "token = \n" in bridge_cfg_path(root).read_text(encoding="utf-8")

    def test_the_plugins_OTHER_settings_and_COMMENTS_survive(self, tmp_path: Path) -> None:
        from vam_mcp.cli import run_cli
        from vam_mcp.configure import bridge_cfg_path

        root = self._vam_root(tmp_path)
        path = bridge_cfg_path(root)
        path.parent.mkdir(parents=True)
        path.write_text(
            "## Settings file was created by plugin VamMcpBridge\n"
            "[bridge]\nenabled = true\ntoken = secret\nmaxOpsPerFrame = 8\n",
            encoding="utf-8",
        )
        cfg = tmp_path / "client.json"
        assert run_cli(["uninstall", "--vam-root", str(root), "--client-config", str(cfg)]) == 0

        text = path.read_text(encoding="utf-8")
        assert "token = \n" in text and "secret" not in text
        assert "maxOpsPerFrame = 8" in text
        assert "enabled = true" in text
        assert "## Settings file was created" in text

    def test_it_is_IDEMPOTENT_and_says_which_it_did(self, tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
        # "Nothing to remove" must read differently from "removed", or nobody reads either.
        from vam_mcp.cli import run_cli

        root = self._vam_root(tmp_path)
        cfg = tmp_path / "client.json"
        run_cli(["configure", "--vam-root", str(root), "--client-config", str(cfg)])
        run_cli(["uninstall", "--vam-root", str(root), "--client-config", str(cfg)])
        capsys.readouterr()

        assert run_cli(["uninstall", "--vam-root", str(root), "--client-config", str(cfg)]) == 0
        assert "already uninstalled" in capsys.readouterr().out

    def test_DRY_RUN_changes_nothing(self, tmp_path: Path) -> None:
        from vam_mcp.cli import run_cli

        root = self._vam_root(tmp_path)
        cfg = tmp_path / "client.json"
        run_cli(["configure", "--vam-root", str(root), "--client-config", str(cfg)])
        before = cfg.read_text(encoding="utf-8")

        assert (
            run_cli(
                ["uninstall", "--vam-root", str(root), "--client-config", str(cfg), "--dry-run"]
            )
            == 0
        )
        assert cfg.read_text(encoding="utf-8") == before

    def test_a_MALFORMED_client_config_STOPS_rather_than_being_rewritten(
        self, tmp_path: Path
    ) -> None:
        # Deleting from a file we could not parse is the same mistake as overwriting one.
        from vam_mcp.cli import run_cli

        root = self._vam_root(tmp_path)
        cfg = tmp_path / "client.json"
        cfg.write_text("{ broken", encoding="utf-8")
        assert run_cli(["uninstall", "--vam-root", str(root), "--client-config", str(cfg)]) == 2
        assert cfg.read_text(encoding="utf-8") == "{ broken"


class TestRemovePrimitives:
    def test_removing_reports_whether_the_entry_WAS_there(self) -> None:
        _, had = remove_server_entry({"mcpServers": {SERVER_KEY: {"command": "x"}}})
        assert had
        _, had_none = remove_server_entry({"mcpServers": {"other": {}}})
        assert not had_none

    def test_a_token_under_ANOTHER_section_is_left_alone(self) -> None:
        text, cleared = clear_bridge_token("[other]\ntoken = keep\n\n[bridge]\ntoken = drop\n")
        assert cleared
        assert text is not None and "token = keep" in text and "drop" not in text

    def test_an_ALREADY_EMPTY_token_reports_nothing_cleared(self) -> None:
        # Otherwise a second uninstall would claim it did work it did not do.
        _, cleared = clear_bridge_token("[bridge]\ntoken = \n")
        assert not cleared


# --- P4-01: installing the prebuilt plugin DLL (D-025) --------------------------------------------
#
# The DLL is the ONE component no distribution framework can deliver: a `.mcpb` installs a server
# for a HOST, a Claude Code plugin installs components for CLAUDE CODE, and neither knows VaM
# exists or can write into a game directory. So this step is the project's own, and the failure
# modes it has to refuse are ones this project has actually hit.


def _fake_dll(size: int = 64 * 1024) -> bytes:
    """A plausible assembly: PE header plus enough bytes to clear the size floor."""
    return b"MZ" + b"\x00" * (size - 2)


def _vam_install(tmp_path: Path, *, with_plugins: bool = True) -> Path:
    root = tmp_path / "VaMX"
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM.exe").write_text("stub")
    if with_plugins:
        (root / "BepInEx" / "plugins").mkdir(parents=True)
    return root


class TestThePluginSourceIsCheckedBeforeAnythingIsWritten:
    def test_a_MISSING_source_is_refused_by_name(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigureError, match="cannot read the plugin DLL"):
            check_plugin_source(tmp_path / "nope.dll")

    def test_a_FILE_THAT_IS_NOT_AN_ASSEMBLY_is_refused(self, tmp_path: Path) -> None:
        # The ordinary shape of a failed download: an HTML error page saved under the right name.
        src = tmp_path / "VamMcpBridge.dll"
        src.write_bytes(b"<html><body>404 Not Found</body></html>" + b" " * 40000)
        with pytest.raises(ConfigureError, match="not a Windows assembly"):
            check_plugin_source(src)

    def test_A_TINY_DLL_IS_REFUSED_because_this_project_has_produced_one(
        self, tmp_path: Path
    ) -> None:
        # `build_plugin.py` takes its output path POSITIONALLY, so a mistyped flag is read as the
        # destination and it writes a ~3 KB assembly with exit code 0. That DLL loads in VaM and
        # does nothing -- the worst kind of failure: silent. Refusing it here is the cheap catch.
        src = tmp_path / "VamMcpBridge.dll"
        src.write_bytes(_fake_dll(3 * 1024))
        with pytest.raises(ConfigureError, match="only 3072 bytes"):
            check_plugin_source(src)

    def test_a_PLAUSIBLE_dll_is_accepted_and_its_bytes_returned(self, tmp_path: Path) -> None:
        # The control. Without it, "refuses everything" would pass every test above.
        src = tmp_path / "VamMcpBridge.dll"
        src.write_bytes(_fake_dll())
        assert check_plugin_source(src) == _fake_dll()


class TestTheInstallPlan:
    def test_it_REFUSES_when_BepInEx_is_not_installed_and_says_what_to_do(
        self, tmp_path: Path
    ) -> None:
        # Creating `plugins/` ourselves would produce a directory no loader reads -- the user would
        # see a successful install and a plugin that never loads. BepInEx makes that directory, so
        # its absence IS the diagnosis.
        root = _vam_install(tmp_path, with_plugins=False)
        with pytest.raises(ConfigureError, match="Install BepInEx 5.4.x"):
            plugin_install_plan(
                _fake_dll(), root, exists=lambda p: p.exists(), read_bytes=lambda p: p.read_bytes()
            )

    def test_a_FIRST_install_reports_installed_and_plans_no_backup(self, tmp_path: Path) -> None:
        root = _vam_install(tmp_path)
        plan = plugin_install_plan(
            _fake_dll(), root, exists=lambda p: p.exists(), read_bytes=lambda p: p.read_bytes()
        )
        assert plan.action == "installed"
        assert plan.backup is None

    def test_an_IDENTICAL_dll_is_CURRENT_so_nothing_is_backed_up_or_written(
        self, tmp_path: Path
    ) -> None:
        # Idempotence matters: a re-run is the normal way to re-provision a token, and a backup per
        # run would pile up copies of a DLL that never changed.
        root = _vam_install(tmp_path)
        plugin_dll_path(root).write_bytes(_fake_dll())
        plan = plugin_install_plan(
            _fake_dll(), root, exists=lambda p: p.exists(), read_bytes=lambda p: p.read_bytes()
        )
        assert plan.action == "current"
        assert plan.backup is None

    def test_a_DIFFERENT_dll_is_REPLACED_with_a_content_addressed_backup(
        self, tmp_path: Path
    ) -> None:
        root = _vam_install(tmp_path)
        plugin_dll_path(root).write_bytes(_fake_dll(40 * 1024))
        plan = plugin_install_plan(
            _fake_dll(64 * 1024),
            root,
            exists=lambda p: p.exists(),
            read_bytes=lambda p: p.read_bytes(),
        )
        assert plan.action == "replaced"
        assert plan.backup is not None
        # Content-addressed, so a second install never overwrites the first backup.
        assert plan.backup.name.endswith(".bak")
        assert plan.backup != plan.target


class TestTheInstallItself:
    def test_it_writes_the_dll_where_BepInEx_looks(self, tmp_path: Path) -> None:
        root = _vam_install(tmp_path)
        src = tmp_path / "VamMcpBridge.dll"
        src.write_bytes(_fake_dll())

        plan = install_plugin_dll(src, root)

        assert plan.action == "installed"
        assert plugin_dll_path(root).read_bytes() == _fake_dll()

    def test_it_BACKS_UP_the_previous_dll_before_replacing_it(self, tmp_path: Path) -> None:
        root = _vam_install(tmp_path)
        old = _fake_dll(40 * 1024)
        plugin_dll_path(root).write_bytes(old)
        src = tmp_path / "VamMcpBridge.dll"
        src.write_bytes(_fake_dll(64 * 1024))

        plan = install_plugin_dll(src, root)

        assert plan.backup is not None
        assert plan.backup.read_bytes() == old, "the replaced DLL must be recoverable"
        assert plugin_dll_path(root).read_bytes() == _fake_dll(64 * 1024)

    def test_a_DRY_RUN_writes_nothing_at_all(self, tmp_path: Path) -> None:
        root = _vam_install(tmp_path)
        src = tmp_path / "VamMcpBridge.dll"
        src.write_bytes(_fake_dll())

        plan = install_plugin_dll(src, root, dry_run=True)

        assert plan.action == "installed"
        assert not plugin_dll_path(root).exists()

    def test_LEAVES_NO_TMP_FILE_behind(self, tmp_path: Path) -> None:
        # The write is tmp+replace; a leftover .tmp in `plugins/` is a file BepInEx may try to
        # read.
        root = _vam_install(tmp_path)
        src = tmp_path / "VamMcpBridge.dll"
        src.write_bytes(_fake_dll())

        install_plugin_dll(src, root)

        leftovers = [p.name for p in (root / "BepInEx" / "plugins").iterdir() if ".tmp" in p.name]
        assert leftovers == []

    def test_a_write_that_READS_BACK_DIFFERENT_is_REFUSED(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Verified by effect: an antivirus quarantine or a filter driver can let the replace
        # "succeed" and leave other bytes behind. P3-4 sweep: deleting the read-back survived.
        import os

        root = _vam_install(tmp_path)
        src = tmp_path / "VamMcpBridge.dll"
        src.write_bytes(_fake_dll())
        real_replace = os.replace

        def quarantined(source: str | Path, target: str | Path) -> None:
            real_replace(source, target)
            Path(target).write_bytes(b"MZ")  # what is left after something else got to it

        monkeypatch.setattr(os, "replace", quarantined)

        with pytest.raises(ConfigureError, match="reads back different"):
            install_plugin_dll(src, root)

    def test_re_installing_the_SAME_dll_leaves_no_backup(self, tmp_path: Path) -> None:
        root = _vam_install(tmp_path)
        src = tmp_path / "VamMcpBridge.dll"
        src.write_bytes(_fake_dll())
        install_plugin_dll(src, root)

        plan = install_plugin_dll(src, root)

        assert plan.action == "current"
        backups = [p.name for p in (root / "BepInEx" / "plugins").iterdir() if p.suffix == ".bak"]
        assert backups == []


class TestTheDllInstallIsWIREDIntoTheConfigureCommand:
    """Through the REAL CLI, for the reason the class above exists: a validator that is only ever
    called directly can be perfectly correct and completely unreachable."""

    @staticmethod
    def _root(tmp_path: Path) -> Path:
        root = tmp_path / "VaMX"
        (root / "VaM_Data").mkdir(parents=True)
        (root / "VaM.exe").write_text("", encoding="utf-8")
        (root / "BepInEx" / "plugins").mkdir(parents=True)
        return root

    def test_the_flag_INSTALLS_the_dll_alongside_the_tokens(self, tmp_path: Path) -> None:
        from vam_mcp.cli import run_cli

        root = self._root(tmp_path)
        src = tmp_path / "VamMcpBridge.dll"
        src.write_bytes(_fake_dll())
        cfg = tmp_path / "client.json"

        code = run_cli(
            [
                "configure",
                "--vam-root",
                str(root),
                "--client-config",
                str(cfg),
                "--plugin-dll",
                str(src),
            ]
        )

        assert code == 0
        assert plugin_dll_path(root).read_bytes() == _fake_dll()

    def test_a_BAD_dll_REFUSES_BEFORE_WRITING_ANYTHING(self, tmp_path: Path) -> None:
        # ORDER THE GATE SO A REFUSAL COSTS NOTHING. The DLL is checked before a token is minted, so
        # a mistyped --plugin-dll leaves the machine exactly as it was -- no client config, no
        # BepInEx cfg, no half-configured install to clean up by hand.
        from vam_mcp.cli import run_cli
        from vam_mcp.configure import bridge_cfg_path

        root = self._root(tmp_path)
        bad = tmp_path / "VamMcpBridge.dll"
        bad.write_bytes(_fake_dll(3 * 1024))  # the tiny-build failure this project has produced
        cfg = tmp_path / "client.json"

        code = run_cli(
            [
                "configure",
                "--vam-root",
                str(root),
                "--client-config",
                str(cfg),
                "--plugin-dll",
                str(bad),
            ]
        )

        assert code == 2
        assert not cfg.exists(), "a refused run must not leave a client config behind"
        assert not bridge_cfg_path(root).exists(), "nor a BepInEx cfg"
        assert not plugin_dll_path(root).exists()

    def test_WITHOUT_the_flag_the_command_STILL_WORKS_and_says_the_dll_is_pending(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # A FIX MUST NOT BREAK THE DEFAULT: someone who already copied the DLL by hand must still
        # be able to re-run configure to re-provision a token. And the remaining step is stated,
        # because a missing DLL shows up only as connected:false forever.
        from vam_mcp.cli import run_cli

        root = self._root(tmp_path)
        cfg = tmp_path / "client.json"

        code = run_cli(["configure", "--vam-root", str(root), "--client-config", str(cfg)])

        assert code == 0
        assert cfg.exists()
        assert "not installed by this run" in capsys.readouterr().out

    def test_a_DRY_RUN_with_the_flag_installs_nothing(self, tmp_path: Path) -> None:
        from vam_mcp.cli import run_cli

        root = self._root(tmp_path)
        src = tmp_path / "VamMcpBridge.dll"
        src.write_bytes(_fake_dll())
        cfg = tmp_path / "client.json"

        code = run_cli(
            [
                "configure",
                "--vam-root",
                str(root),
                "--client-config",
                str(cfg),
                "--plugin-dll",
                str(src),
                "--dry-run",
            ]
        )

        assert code == 0
        assert not plugin_dll_path(root).exists()
        assert not cfg.exists()


def test_a_LOCKED_target_is_reported_as_VaM_BEING_OPEN_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The most likely real failure, and it escaped as a raw traceback until review caught it.

    Windows locks an assembly BepInEx has loaded, so running `configure --plugin-dll` while VaM is
    open fails with a permission error that says nothing about VaM. The test came after the fix --
    recorded that way round because the fix was reasoned, not test-driven.
    """
    import os

    root = tmp_path / "VaMX"
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM.exe").write_text("", encoding="utf-8")
    (root / "BepInEx" / "plugins").mkdir(parents=True)
    src = tmp_path / "VamMcpBridge.dll"
    src.write_bytes(_fake_dll())

    def locked(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(os, "replace", locked)

    with pytest.raises(ConfigureError, match="close it first"):
        install_plugin_dll(src, root)


class TestSelfProvisioning:
    """P4-15: the hub hands the token to the plugin so nobody opens a terminal.

    The user walked the documented install and stopped at the honest place -- "you cannot expect
    general users to use CLI". Installing BepInEx and copying a DLL is fine; running a command is
    not. And nothing needed one: the hub already mints a token, and `configure` existed only because
    the PLUGIN never received it.
    """

    def _fs(self, files: dict[Path, str]) -> tuple[Any, Any, dict[Path, str]]:
        written: dict[Path, str] = dict(files)

        def read(path: Path) -> str | None:
            return written.get(path)

        def write(path: Path, text: str) -> None:
            written[path] = text

        return read, write, written

    def test_it_writes_the_token_where_the_PLUGIN_reads_it(self) -> None:
        root = Path("C:/Games/VaMX")
        read, write, written = self._fs({})
        result = self_provision(
            "TOK", port=8760, candidates=[root], exists=lambda p: True, read=read, write=write
        )
        assert result.wrote
        cfg = bridge_cfg_path(root)
        assert "TOK" in written[cfg]
        assert "8760" in written[cfg]

    def test_it_REFUSES_when_there_is_more_than_one_VaM_install(self) -> None:
        # NOT hypothetical: this user has two. Picking the first would provision into one install
        # while they run the other, and nothing downstream would say so.
        read, write, written = self._fs({})
        result = self_provision(
            "TOK",
            port=8760,
            candidates=[Path("C:/Games/VaMX"), Path("C:/Games/VAMX2")],
            exists=lambda p: True,
            read=read,
            write=write,
        )
        assert not result.wrote
        assert "more than one" in result.reason
        assert written == {}, "it wrote into a game folder it had just refused to choose"

    def test_it_MERGES_rather_than_clobbering_the_users_plugin_settings(self) -> None:
        # BepInEx writes this file with the plugin's other settings. Rewriting it wholesale would
        # silently reset them, which is the kind of damage nobody attributes to the right cause.
        root = Path("C:/Games/VaMX")
        existing = "[bridge]\nenabled = true\nheartbeatMs = 5000\ntoken = OLD\n"
        read, write, written = self._fs({bridge_cfg_path(root): existing})
        result = self_provision(
            "NEW", port=8760, candidates=[root], exists=lambda p: True, read=read, write=write
        )
        assert result.wrote
        merged = written[bridge_cfg_path(root)]
        assert "NEW" in merged and "OLD" not in merged
        assert "heartbeatMs = 5000" in merged
        assert "enabled = true" in merged

    def test_it_is_IDEMPOTENT_and_does_not_churn_the_game_folder(self) -> None:
        root = Path("C:/Games/VaMX")
        read, write, written = self._fs({})
        first = self_provision(
            "TOK", port=8760, candidates=[root], exists=lambda p: True, read=read, write=write
        )
        second = self_provision(
            "TOK", port=8760, candidates=[root], exists=lambda p: True, read=read, write=write
        )
        assert first.wrote
        assert not second.wrote
        assert "already provisioned" in second.reason

    def test_an_UNWRITABLE_config_is_REPORTED_not_RAISED(self) -> None:
        # A hub that refuses to start because a game folder was read-only would be worse than one
        # that starts and reports connected:false. Every failure is a reason the caller logs.
        def boom(path: Path, text: str) -> None:
            raise OSError("read-only")

        result = self_provision(
            "TOK",
            port=8760,
            candidates=[Path("C:/Games/VaMX")],
            exists=lambda p: True,
            read=lambda p: None,
            write=boom,
        )
        assert not result.wrote
        assert "could not write" in result.reason

    @pytest.mark.parametrize("port", [0, -1])
    def test_a_NON_POSITIVE_port_is_REFUSED_and_nothing_is_written(self, port: int) -> None:
        # The guard written after the suite put `port = 0` into a real VaM install (conftest
        # tells the story). Nothing asserted it, so P3-4 sweep: `<= 0` -> `< 0` survived.
        read, write, written = self._fs({})
        result = self_provision(
            "TOK",
            port=port,
            candidates=[Path("C:/Games/VaMX")],
            exists=lambda p: True,
            read=read,
            write=write,
        )
        assert not result.wrote
        assert "non-positive port" in result.reason
        assert written == {}

    def test_NO_VaM_install_is_a_reason_not_a_crash(self) -> None:
        result = self_provision(
            "TOK",
            port=8760,
            candidates=[Path("C:/nope")],
            exists=lambda p: False,
            read=lambda p: None,
            write=lambda p, t: None,
        )
        assert not result.wrote
        assert "no VaM install" in result.reason


def test_an_unreadable_drive_is_not_a_vam_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 2026-12-04: a drive that went bad mid-session made Path.exists raise (WinError 1005 / 87)
    # for E:\VaM\VaM.exe, and detection crashed instead of skipping that candidate.
    def broken(self: Path, *args: object, **kwargs: object) -> bool:
        raise OSError(1005, "The volume does not contain a recognized file system")

    monkeypatch.setattr(Path, "exists", broken)
    assert not looks_like_vam_root(tmp_path / "VaM")
