# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-3 .mcpb review C1/I1: what `VAM_MCP_VAM_ROOT` means when a HOST filled it in.

A Claude Desktop extension passes the user's "VaM folder" setting as `${user_config.vam_root}`. The
host's own substitution code (modelcontextprotocol/mcpb `src/shared/config.ts`) leaves that literal
in place when the user never set it, passes "" when they cleared it, and "null" for a null. The hub
used to take each of those as a real folder: the token went into `<cwd>/${user_config.vam_root}/`,
self-provisioning was skipped, and VaM never connected while the log said "provisioned" (C1).

And a VALID setting is the operator naming THE install: detection must not then refuse because a
second install also exists (I1) -- that left every path tool refused and the lease ungated while the
token still went to the named install.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vam_mcp.configure import ENV_VAM_ROOT, explicit_vam_root, resolve_vam_root
from vam_mcp.runtime import vam_root_from_env


def _make_vam(path: Path) -> Path:
    (path / "VaM_Data").mkdir(parents=True)
    (path / "VaM.exe").write_bytes(b"")
    return path


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "${user_config.vam_root}", "null", "undefined", "None", "relative/VaM"],
)
def test_a_host_placeholder_or_non_path_means_UNSET(raw: str) -> None:
    assert explicit_vam_root({ENV_VAM_ROOT: raw}) is None


def test_an_absolute_path_is_the_explicit_root(tmp_path: Path) -> None:
    assert explicit_vam_root({ENV_VAM_ROOT: str(tmp_path)}) == tmp_path


@pytest.mark.parametrize("raw", ["${user_config.vam_root}", "", "null"])
def test_the_hub_does_not_provision_into_a_placeholder(raw: str) -> None:
    # C1: the runtime's "operator told us where VaM is" branch must not fire, so the ordinary
    # self-provisioning path runs instead.
    assert vam_root_from_env({ENV_VAM_ROOT: raw}) is None


def test_the_hub_does_not_provision_into_a_folder_that_is_not_VaM(tmp_path: Path) -> None:
    # The user picked VaM\Saves, or any other folder: no token is written there.
    assert vam_root_from_env({ENV_VAM_ROOT: str(tmp_path)}) is None


def test_the_hub_provisions_into_a_real_VaM_folder(tmp_path: Path) -> None:
    root = _make_vam(tmp_path / "VaMX")
    assert vam_root_from_env({ENV_VAM_ROOT: str(root)}) == root


def test_a_valid_setting_WINS_over_a_second_detected_install(tmp_path: Path) -> None:
    # I1: the setting's own description says to set it when there is more than one install.
    named = tmp_path / "VAMX2"
    other = Path("C:/Games/VaMX")  # one of the default candidates
    found = resolve_vam_root({ENV_VAM_ROOT: str(named)}, exists=lambda p: p in (named, other))
    assert found.root == named


def test_an_invalid_setting_REFUSES_rather_than_detecting_another_install(tmp_path: Path) -> None:
    # The operator named an install; falling back to detection could pick a different one.
    other = Path("C:/Games/VaMX")
    found = resolve_vam_root({ENV_VAM_ROOT: str(tmp_path)}, exists=lambda p: p == other)
    assert found.root is None
    assert ENV_VAM_ROOT in found.reason


def test_an_unset_or_placeholder_setting_falls_back_to_detection() -> None:
    other = Path("C:/Games/VaMX")
    for env in ({}, {ENV_VAM_ROOT: "${user_config.vam_root}"}, {ENV_VAM_ROOT: ""}):
        assert resolve_vam_root(env, exists=lambda p: p == other).root == other


def test_the_write_scope_follows_the_setting_when_two_installs_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # I1, end to end at the hub's own resolver: a scope of None refuses every path tool.
    from vam_mcp import app, configure

    named = _make_vam(tmp_path / "VAMX2")
    other = _make_vam(tmp_path / "VaMX")
    monkeypatch.setattr(configure, "default_candidates", lambda env=None: (other,))
    scope = app._detect_write_scope({ENV_VAM_ROOT: str(named)})
    assert scope is not None and scope.vam_root == named
