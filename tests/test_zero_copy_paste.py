# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The hub writes the link token where the plugin reads it, so the user need not paste one.

The hub writes its token into the VaM install it knows; a pinned token, only when VAM_MCP_VAM_ROOT
names that install. The plugin prefers that token over the one in its BepInEx config. Covered here:
how the root is read, `auth.provision`, and where the file lives and what is in it.

Covered elsewhere: the plugin's PREFERENCE for the provisioned token, behaviourally, in the C# tier
(`tests/csharp/ZeroCopyTokenTests.cs`), and the runtime's own `_provision_token` in
`tests/test_runtime_auth.py`.

NOT COVERED: the end-to-end link itself. Proving that a fresh install connects with no paste needs a
real VaM plus a real hub process.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from vam_mcp.auth import BRIDGE_INFO_NAME, read_bridge_info
from vam_mcp.configure import ENV_VAM_ROOT
from vam_mcp.paths import hub_store_dir
from vam_mcp.runtime import ENV_TOKEN, vam_root_from_env


def _vam_root(tmp_path: Path) -> Path:
    root = tmp_path / "VaMX"
    (root / "VaM_Data").mkdir(parents=True)
    (root / "VaM.exe").write_bytes(b"")  # a setting that is not a VaM install is ignored
    return root


class TestVamRootFromEnv:
    def test_an_absent_root_is_NORMAL_not_an_error(self) -> None:
        # The hub runs fine without the setting.
        assert vam_root_from_env({}) is None
        assert vam_root_from_env({ENV_VAM_ROOT: "   "}) is None

    def test_a_configured_root_is_read(self, tmp_path: Path) -> None:
        root = _vam_root(tmp_path)
        assert vam_root_from_env({ENV_VAM_ROOT: str(root)}) == root


class TestProvisioningPrecedence:
    """The order in `_run`, this test's own outline: a pinned token, else one that `provision` makes
    and writes when the root is set, else a generated one. The runtime has two sources only, pinned
    or generated; writing the token where the plugin reads it is a later step, `_provision_token`
    (tests/test_runtime_auth.py)."""

    @staticmethod
    def _run(env: dict[str, str]) -> tuple[str, Path | None]:
        """This test's own outline of the order, over an injected env and without a server. The
        runtime's code is `_provision_token`, which also writes the file for a pinned token when the
        root is set."""
        from vam_mcp.auth import provision
        from vam_mcp.runtime import PROTOCOL_VERSION, token_from_env

        token = token_from_env(env)
        if token:
            return token, None
        root = vam_root_from_env(env)
        if root is None:
            return "generated", None
        info = provision(root, host="127.0.0.1", port=8760, protocol=PROTOCOL_VERSION)
        return info.token, hub_store_dir(root) / BRIDGE_INFO_NAME

    def test_an_EXPLICIT_token_wins_over_provisioning(self, tmp_path: Path) -> None:
        # The operator pinned it deliberately; provisioning must not silently override that.
        root = _vam_root(tmp_path)
        token, written = self._run({ENV_TOKEN: "pinned-value", ENV_VAM_ROOT: str(root)})
        assert token == "pinned-value"
        assert written is None
        assert not (hub_store_dir(root) / BRIDGE_INFO_NAME).exists()

    def test_a_known_root_PROVISIONS_a_readable_file(self, tmp_path: Path) -> None:
        root = _vam_root(tmp_path)
        token, written = self._run({ENV_VAM_ROOT: str(root)})
        assert written is not None and written.exists()
        assert read_bridge_info(hub_store_dir(root)).token == token

    def test_the_provisioned_token_DIFFERS_every_run(self, tmp_path: Path) -> None:
        # A generated secret must differ every run, or a leaked one is leaked forever.
        root = _vam_root(tmp_path)
        first, _ = self._run({ENV_VAM_ROOT: str(root)})
        second, _ = self._run({ENV_VAM_ROOT: str(root)})
        assert first != second

    def test_NO_root_falls_back_rather_than_failing(self, tmp_path: Path) -> None:
        token, written = self._run({})
        assert token and written is None


def test_the_PLUGIN_and_the_HUB_agree_on_where_the_file_lives() -> None:
    """The path exists in Python and again as C# constants. If they diverged, the hub would write a
    file the plugin never looks for, and VaM would present the token in its config instead."""
    source = (Path(__file__).resolve().parent.parent / "bepinex" / "VamMcpBridge.cs").read_text(
        encoding="utf-8"
    )
    directory = re.search(r'BridgeInfoDir = "([^"]+)"', source)
    filename = re.search(r'BridgeInfoFile = "([^"]+)"', source)
    assert directory is not None and filename is not None, "the plugin's constants are gone"

    # The hub's own answer, derived rather than retyped.
    assert hub_store_dir(Path("C:/VaMX")).name == directory.group(1)
    assert filename.group(1) == BRIDGE_INFO_NAME


def test_a_provisioned_file_is_shaped_the_way_the_plugin_parses_it(tmp_path: Path) -> None:
    # The plugin reads doc["token"] out of this JSON. From a different shape it would read nothing
    # and silently fall back to its config token -- so the shape is pinned from the hub side.
    from vam_mcp.auth import provision

    root = _vam_root(tmp_path)
    provision(root, host="127.0.0.1", port=8760, protocol="1")
    doc = json.loads((hub_store_dir(root) / BRIDGE_INFO_NAME).read_text(encoding="utf-8"))
    assert isinstance(doc.get("token"), str) and doc["token"]
