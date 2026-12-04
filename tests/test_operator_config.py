"""Operator configuration that is left, and what a leftover setting does.

The MCP client is the only human gate (pre-launch spec sections 1-2) and installs have no operator
package list (section 4), so the arm, the class switches and the deny list are gone. A leftover
line in an operator's environment must still start the hub and mean nothing; the hub names it in
one warning, as it names any `VAM_MCP_*` variable no setting reads (pre-release cleanup A, D8).
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from vam_mcp.operator_config import (
    OperatorConfigError,
    UpdateSettings,
    build_policy,
    load_update_settings,
)

#: The settings that were removed (pre-launch spec section 2; D-048 for the audio-output block).
REMOVED = (
    "VAM_MCP_REQUIRE_ARM",
    "VAM_MCP_ALLOW_AUDIO",
    "VAM_MCP_ALLOW_NETWORK_EGRESS",
    "VAM_MCP_ALLOW_UNSAFE",
    "VAM_MCP_DENY_PACKAGES",
    "VAM_MCP_POLICY_FILE",
    "VAM_MCP_BLOCK_AUDIO_OUTPUT",
)


class TestTheRetiredSwitches:
    """The arm and the operator class switches are gone (pre-launch spec section 2): a leftover line
    in an operator's environment must start the hub and mean nothing (tests/test_no_arm.py pins
    the warning)."""

    def test_they_build_the_same_policy_as_none(self) -> None:
        stale = build_policy(
            {
                "VAM_MCP_REQUIRE_ARM": "1",
                "VAM_MCP_ALLOW_AUDIO": "maybe",
                "VAM_MCP_ALLOW_NETWORK_EGRESS": "true",
                "VAM_MCP_ALLOW_UNSAFE": "true",
                "VAM_MCP_DENY_PACKAGES": "Some.Pack",
                "VAM_MCP_POLICY_FILE": "missing.json",
            }
        )
        assert stale.deny_list == build_policy({}).deny_list
        assert not hasattr(stale, "armory")

    async def test_NO_SWITCH_LETS_SET_PARAM_CHANGE_AUDIO_OUTPUT(self) -> None:
        """D-048: audio output state has ONE route, whatever the operator allows. With every
        out-of-band class allowed, set_param on a volume is still refused with a pointer to
        vam_core_audio_output -- the tool the user's client gates."""
        from tests.test_core_tools import _counting, _make, _run
        from vam_mcp.testing import MockVamTransport

        every = {name: "true" for name in REMOVED}
        t = MockVamTransport()
        calls = _counting(t, "set_param")
        disp, queue = _make(t, policy=build_policy(every))
        args = {"atom": "P", "storable": "HeadAudioSource", "param": "volume", "value": 1.0}
        res = await _run(disp.dispatch("p", "c", "vam_core_set_param", args), queue)
        assert not res.ok and "vam_core_audio_output" in (res.error or "") and calls == []


class TestTheAudioOutputBlockSwitchIsGone:
    """D-048 (applying D-047): VAM_MCP_BLOCK_AUDIO_OUTPUT (D-038) is removed. Audio output state is
    its own tool, and the user's client setting on it is the rule; no server switch remains."""

    def test_the_switch_no_longer_exists(self) -> None:
        from vam_mcp import operator_config

        assert not hasattr(operator_config, "ENV_BLOCK_AUDIO_OUTPUT")
        assert not hasattr(operator_config, "load_block_audio_output")

    def test_setting_it_changes_nothing(self) -> None:
        # A leftover line in an operator's environment must not quietly mean something.
        plain = build_policy({})
        stale = build_policy({"VAM_MCP_BLOCK_AUDIO_OUTPUT": "true"})
        assert not hasattr(stale.deny_list, "audio_output_blocked")
        assert stale.deny_list == plain.deny_list

    def test_setting_it_WARNS_like_any_unknown_setting(self, caplog: Any) -> None:
        # Final security review M2: an operator who still sets it believes it blocks audio output
        # changes; the hub must say it does not (no replacement setting exists: the client's gate
        # on vam_core_audio_output is the rule now). D8: it is named like any unknown variable.
        with caplog.at_level(logging.WARNING, logger="vam_mcp.operator_config"):
            build_policy({"VAM_MCP_BLOCK_AUDIO_OUTPUT": "true"})
        assert "VAM_MCP_BLOCK_AUDIO_OUTPUT" in caplog.text


class TestAnUnknownSettingIsNamed:
    """Pre-release cleanup A (D8): the retired-settings list is gone. Any `VAM_MCP_*` variable
    no setting reads -- a typo, or a line left from an earlier version -- gets ONE warning at hub
    start, naming the variable and never its value (a value may be a token)."""

    SECRET = "s3cr3t-value-prea4"

    def test_each_unknown_variable_is_warned_about_once_by_name(self, caplog: Any) -> None:
        env = {
            "VAM_MCP_REQUIRE_ARM": self.SECRET,
            "VAM_MCP_TOKNE": self.SECRET,  # a typo of VAM_MCP_TOKEN
            "VAM_MCP_PORT": "8761",
        }
        with caplog.at_level(logging.WARNING, logger="vam_mcp.operator_config"):
            build_policy(env)
        warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warned) == 2
        assert sum("VAM_MCP_REQUIRE_ARM" in m for m in warned) == 1
        assert sum("VAM_MCP_TOKNE" in m for m in warned) == 1
        assert self.SECRET not in caplog.text

    def test_a_known_or_blank_one_is_not_warned_about(self, caplog: Any) -> None:
        from vam_mcp.config_file import known_variables

        env = {name: "1" for name in known_variables()}
        env["VAM_MCP_SOMETHING_BLANK"] = "  "
        env["VAM_MCP_SOMETHING_PLACEHOLDER"] = "${user_config.x}"
        env["NOT_OURS"] = "x"
        with caplog.at_level(logging.WARNING, logger="vam_mcp.operator_config"):
            build_policy(env)
        assert caplog.records == []

    def test_the_known_variables_are_every_setting_the_file_takes_and_its_own_two(self) -> None:
        from vam_mcp import config_file as cf

        assert cf.known_variables() == {f"VAM_MCP_{k.upper()}" for k in cf.KEYS} | {
            "VAM_MCP_CONFIG",
            "VAM_MCP_STATE_DIR",
        }

    def test_nothing_else_lists_retired_settings(self) -> None:
        from vam_mcp import config_file, operator_config

        for gone in ("RETIRED_SETTINGS", "retired_settings", "retired_report", "RETIRED_NOTE"):
            assert not hasattr(operator_config, gone), gone
        for gone in ("RETIRED_KEYS", "retired_keys_in"):
            assert not hasattr(config_file, gone), gone


class TestTheUpdateSettings:
    """Update-channel spec 7.1: `update_check` (default ON) governs only the automatic check;
    `auto_update` (default OFF) means nothing while the check is off."""

    def test_the_check_is_on_and_auto_update_off_by_default(self) -> None:
        assert load_update_settings({}) == UpdateSettings(check=True, auto=False, off_by="")

    @pytest.mark.parametrize("word", ["0", "false", "no", "off", "FALSE"])
    def test_update_check_off_means_no_automatic_request(self, word: str) -> None:
        s = load_update_settings({"VAM_MCP_UPDATE_CHECK": word, "VAM_MCP_AUTO_UPDATE": "true"})
        assert (s.check, s.auto, s.off_by) == (False, False, "VAM_MCP_UPDATE_CHECK")

    def test_auto_update_on_with_the_check_on(self) -> None:
        got = load_update_settings({"VAM_MCP_AUTO_UPDATE": "yes"})
        assert got == UpdateSettings(check=True, auto=True, off_by="")

    def test_auto_update_without_the_check_is_off(self) -> None:
        s = load_update_settings({"VAM_MCP_UPDATE_CHECK": "off", "VAM_MCP_AUTO_UPDATE": "on"})
        assert s.auto is False

    @pytest.mark.parametrize("blank", ["", "  ", "${user_config.update_check}"])
    def test_a_blank_or_placeholder_is_the_default(self, blank: str) -> None:
        # A Claude Desktop extension passes the placeholder for a setting the user left alone.
        got = load_update_settings({"VAM_MCP_UPDATE_CHECK": blank, "VAM_MCP_AUTO_UPDATE": blank})
        assert got == UpdateSettings(check=True, auto=False, off_by="")

    def test_a_word_it_does_not_know_is_refused_naming_the_setting(self) -> None:
        with pytest.raises(OperatorConfigError, match="VAM_MCP_AUTO_UPDATE"):
            load_update_settings({"VAM_MCP_AUTO_UPDATE": "sometimes"})
