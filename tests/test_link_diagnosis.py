# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-14: the hub-without-plugin state must name the missing piece and the next action.

Every case stages REAL FILES, because the whole design claim is that the diagnosis is decided by
looking rather than guessed from a template. A test that injected a pre-computed answer would prove
the message formatting and nothing about the reasoning.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from vam_mcp.configure import BRIDGE_CFG_RELATIVE, VAM_ROOT_MARKERS
from vam_mcp.link_diagnosis import (
    BEPINEX_CORE_RELATIVE,
    PLUGIN_RELATIVE,
    LinkCause,
    diagnose_link,
)

TOKEN = "a" * 32


def _touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")


def _vam_root(tmp_path: Path) -> Path:
    """A directory that `looks_like_vam_root` accepts -- every marker present."""
    root = tmp_path / "VaM"
    for marker in VAM_ROOT_MARKERS:
        _touch(root / marker)
    return root


def _with_bepinex(root: Path) -> Path:
    _touch(root.joinpath(*BEPINEX_CORE_RELATIVE))
    return root


def _with_plugin(root: Path) -> Path:
    _touch(root.joinpath(*PLUGIN_RELATIVE))
    return root


def _with_token(root: Path, token: str = TOKEN, *, section: str = "[bridge]") -> Path:
    cfg = root.joinpath(*BRIDGE_CFG_RELATIVE)
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f"{section}\ntoken = {token}\nport = 8760\n", encoding="utf-8")
    return root


class TestItNamesTheMissingPiece:
    def test_a_CONNECTED_link_is_not_diagnosed_at_all(self, tmp_path: Path) -> None:
        # The cheapest correct answer to "why is it down" is "it isn't", and a healthy call must not
        # pay for filesystem checks or hand back install advice.
        d = diagnose_link(connected=True, vam_root=_vam_root(tmp_path))
        assert d.cause is LinkCause.CONNECTED
        assert d.connected is True
        assert d.action == ""
        assert d.evidence == ()

    def test_NO_VAM_ROOT_when_the_hub_was_never_told_where_VaM_is(self) -> None:
        d = diagnose_link(connected=False, vam_root=None)
        assert d.cause is LinkCause.NO_VAM_ROOT
        assert "--vam-root" in d.action

    def test_NO_VAM_ROOT_when_the_path_is_not_a_VaM_install(self, tmp_path: Path) -> None:
        # A path that exists but is not VaM must not read as "VaM is fine, something else is wrong".
        d = diagnose_link(connected=False, vam_root=tmp_path)
        assert d.cause is LinkCause.NO_VAM_ROOT

    def test_NO_BEPINEX_is_reported_BEFORE_the_missing_plugin(self, tmp_path: Path) -> None:
        # CAUSAL ORDER, not cosmetic: without BepInEx nothing can load the plugin, so telling the
        # user to copy a DLL would send them to fix the wrong thing.
        root = _vam_root(tmp_path)
        d = diagnose_link(connected=False, vam_root=root)
        assert d.cause is LinkCause.NO_BEPINEX
        assert "5.4" in d.action  # the version constraint that actually matters

    def test_NO_PLUGIN_when_BepInEx_is_there_but_our_DLL_is_not(self, tmp_path: Path) -> None:
        root = _with_bepinex(_vam_root(tmp_path))
        d = diagnose_link(connected=False, vam_root=root)
        assert d.cause is LinkCause.NO_PLUGIN
        assert "BepInEx/plugins" in d.action

    def test_NO_TOKEN_when_the_plugin_was_never_configured(self, tmp_path: Path) -> None:
        root = _with_plugin(_with_bepinex(_vam_root(tmp_path)))
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.NO_TOKEN
        assert "configure" in d.action

    def test_TOKEN_MISMATCH_when_both_sides_hold_DIFFERENT_secrets(self, tmp_path: Path) -> None:
        # The state `vam-mcp configure` exists to prevent, and the one a user is least likely to
        # guess: everything is installed, and the plugin's connection is refused anyway.
        root = _with_token(_with_plugin(_with_bepinex(_vam_root(tmp_path))), token="b" * 32)
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.TOKEN_MISMATCH
        assert "DIFFERENT" in d.action

    def test_WAITING_FOR_VAM_when_everything_checkable_is_in_place(self, tmp_path: Path) -> None:
        # The most COMMON case, and it must be the least alarming: a correctly-installed user
        # told to reinstall would be worse off than one told nothing.
        root = _with_token(_with_plugin(_with_bepinex(_vam_root(tmp_path))))
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.WAITING_FOR_VAM
        assert "Start VaM" in d.action
        assert "reinstall" not in d.action.lower()

    def test_WAITING_FOR_VAM_names_the_plugin_as_the_log_shows_it(self, tmp_path: Path) -> None:
        # Review of D-084, I1: the advice said to look for 'VamMcpBridge', which the log stopped
        # printing when the [BepInPlugin] name became "VaM MCP". The name comes from one place.
        from vam_mcp.updater import PLUGIN_NAME

        root = _with_token(_with_plugin(_with_bepinex(_vam_root(tmp_path))))
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert f"'{PLUGIN_NAME}'" in d.action
        assert "VamMcpBridge" not in d.action


class TestTheEvidenceIsReportedNotJustTheConclusion:
    def test_every_check_is_reported_so_a_WRONG_diagnosis_is_debuggable(
        self, tmp_path: Path
    ) -> None:
        root = _with_plugin(_with_bepinex(_vam_root(tmp_path)))
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        found = dict(d.evidence)
        assert found["vamRootFound"] is True
        assert found["bepinexInstalled"] is True
        assert found["pluginDllPresent"] is True
        assert found["pluginTokenConfigured"] is False
        assert found["hubTokenConfigured"] is True
        assert found["tokensMatch"] is False

    def test_the_diagnosis_NEVER_reports_a_token_VALUE(self, tmp_path: Path) -> None:
        # Printing the shared secret would be a worse problem than the one it solves.
        root = _with_token(_with_plugin(_with_bepinex(_vam_root(tmp_path))), token="b" * 32)
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        blob = d.action + repr(d.evidence)
        assert TOKEN not in blob
        assert "b" * 32 not in blob


class TestReadingThePluginsOwnConfig:
    def test_a_token_outside_the_bridge_section_does_NOT_count(self, tmp_path: Path) -> None:
        # Another plugin's `token` in its own section says nothing about ours, and treating it as
        # ours would produce a confident MISMATCH diagnosis about an unrelated setting.
        root = _with_token(
            _with_plugin(_with_bepinex(_vam_root(tmp_path))), section="[someotherplugin]"
        )
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.NO_TOKEN

    def test_a_COMMENTED_OUT_token_does_not_count(self, tmp_path: Path) -> None:
        root = _with_plugin(_with_bepinex(_vam_root(tmp_path)))
        cfg = root.joinpath(*BRIDGE_CFG_RELATIVE)
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text("[bridge]\n# token = " + TOKEN + "\n", encoding="utf-8")
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.NO_TOKEN

    def test_an_EMPTY_token_value_reads_as_unconfigured(self, tmp_path: Path) -> None:
        # BepInEx writes the key with an empty value before anything sets it, so this is the state a
        # fresh install is actually in -- not a hypothetical.
        root = _with_token(_with_plugin(_with_bepinex(_vam_root(tmp_path))), token="")
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.NO_TOKEN

    def test_an_UNREADABLE_config_degrades_to_NO_TOKEN_rather_than_raising(
        self, tmp_path: Path
    ) -> None:
        # A diagnosis must not itself fail. Staged by making the config path a DIRECTORY, which is
        # the one filesystem shape a read cannot recover from.
        root = _with_plugin(_with_bepinex(_vam_root(tmp_path)))
        root.joinpath(*BRIDGE_CFG_RELATIVE).mkdir(parents=True, exist_ok=True)
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.NO_TOKEN

    def test_a_hub_with_NO_token_does_not_claim_a_mismatch(self, tmp_path: Path) -> None:
        # An unset hub token means the hub generates one per start (documented), so it cannot be
        # compared. Claiming MISMATCH would be an accusation the evidence does not support.
        root = _with_token(_with_plugin(_with_bepinex(_vam_root(tmp_path))))
        d = diagnose_link(connected=False, vam_root=root, hub_token=None)
        assert d.cause is LinkCause.WAITING_FOR_VAM


class TestTheProvisionedToken:
    """Task 13 follow-up: the plugin authenticates with the hub's PROVISIONED token
    (claude_mcp/bridge_info.json) before its config token. Reading only the config, the diagnosis
    told a working install (VaM closed) to run `vam-mcp configure`."""

    @staticmethod
    def _provision(root: Path, token: str) -> None:
        import json

        info = root / "claude_mcp" / "bridge_info.json"
        info.parent.mkdir(parents=True, exist_ok=True)
        info.write_text(json.dumps({"token": token, "port": 8760}), encoding="utf-8")

    def _installed(self, tmp_path: Path) -> Path:
        return _with_plugin(_with_bepinex(_vam_root(tmp_path)))

    def test_a_provisioned_token_alone_is_not_no_token(self, tmp_path: Path) -> None:
        root = self._installed(tmp_path)
        self._provision(root, TOKEN)
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.WAITING_FOR_VAM

    def test_the_provisioned_token_wins_over_a_stale_config_token(self, tmp_path: Path) -> None:
        root = _with_token(self._installed(tmp_path), "old-config-token")
        self._provision(root, TOKEN)
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.WAITING_FOR_VAM

    def test_a_provisioned_token_that_differs_from_the_hubs_is_a_mismatch(
        self, tmp_path: Path
    ) -> None:
        root = _with_token(self._installed(tmp_path), TOKEN)
        self._provision(root, "someone-elses-token")
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.TOKEN_MISMATCH

    def test_an_unreadable_provisioning_file_falls_back_to_the_config(self, tmp_path: Path) -> None:
        root = self._installed(tmp_path)
        info = root / "claude_mcp" / "bridge_info.json"
        info.parent.mkdir(parents=True)
        info.write_text("{not json", encoding="utf-8")
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.NO_TOKEN  # neither source has a token

    def test_an_empty_provisioned_token_is_no_token(self, tmp_path: Path) -> None:
        root = self._installed(tmp_path)
        self._provision(root, "")
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.NO_TOKEN


class TestTheProvisionedTokenReview:
    """Review of the follow-up: parity with the plugin's read, the hub's REAL token, advice that
    can cure the mismatch it detects, and the evidence key."""

    def _installed(self, tmp_path: Path) -> Path:
        return _with_plugin(_with_bepinex(_vam_root(tmp_path)))

    @staticmethod
    def _write(root: Path, raw: bytes) -> None:
        info = root / "claude_mcp" / "bridge_info.json"
        info.parent.mkdir(parents=True, exist_ok=True)
        info.write_bytes(raw)

    def test_a_BOM_file_is_read_as_the_plugin_reads_it(self, tmp_path: Path) -> None:
        # C#'s File.ReadAllText strips a UTF-8 BOM (PowerShell 5.1 writes one).
        root = self._installed(tmp_path)
        self._write(root, b'\xef\xbb\xbf{"token": "' + TOKEN.encode() + b'"}')
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.WAITING_FOR_VAM

    def test_a_file_that_is_not_an_object_or_holds_no_string_is_no_token(
        self, tmp_path: Path
    ) -> None:
        root = self._installed(tmp_path)
        for raw in (b"[]", b"null", b'{"token": null}', b'{"token": 5}'):
            self._write(root, raw)
            d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
            assert d.cause is LinkCause.NO_TOKEN, raw

    def test_the_evidence_says_which_token_the_plugin_sends(self, tmp_path: Path) -> None:
        root = self._installed(tmp_path)
        TestTheProvisionedToken._provision(root, TOKEN)
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert dict(d.evidence)["pluginTokenProvisioned"] is True
        root2 = _with_token(self._installed(tmp_path / "b"), TOKEN)
        d2 = diagnose_link(connected=False, vam_root=root2, hub_token=TOKEN)
        assert dict(d2.evidence)["pluginTokenProvisioned"] is False

    def test_a_STALE_provisioned_token_gets_advice_that_names_the_file(
        self, tmp_path: Path
    ) -> None:
        # `vam-mcp configure` rewrites the config, never bridge_info.json, which the plugin reads
        # first: telling the user to run it would loop.
        root = _with_token(self._installed(tmp_path), TOKEN)
        TestTheProvisionedToken._provision(root, "an-earlier-hubs-token")
        d = diagnose_link(connected=False, vam_root=root, hub_token=TOKEN)
        assert d.cause is LinkCause.TOKEN_MISMATCH
        assert "bridge_info.json" in d.action and "Delete" in d.action

    def test_the_hub_diagnoses_with_its_GENERATED_token(
        self, tmp_path: Path, monkeypatch: Any
    ) -> None:
        # Without VAM_MCP_TOKEN the hub mints its own; the diagnosis never saw it, so a stale
        # bridge_info.json read as "start VaM".
        from vam_mcp import app
        from vam_mcp.link_diagnosis import HUB_TOKEN

        root = self._installed(tmp_path)
        TestTheProvisionedToken._provision(root, "an-earlier-hubs-token")
        monkeypatch.setattr(HUB_TOKEN, "value", TOKEN)
        env = {"VAM_MCP_VAM_ROOT": str(root)}
        assert app._diagnose(False, env).cause is LinkCause.TOKEN_MISMATCH
