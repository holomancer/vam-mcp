# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The hub writes the link token where the plugin reads it, so the user need not paste one.

The hub writes its token into the VaM install it knows; a pinned token, only when VAM_MCP_VAM_ROOT
names that install. The plugin prefers that token over the one in its BepInEx config. Covered here:
how the root is read, and where the file lives and what is in it.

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

from vam_mcp.auth import BRIDGE_INFO_NAME
from vam_mcp.configure import ENV_VAM_ROOT
from vam_mcp.paths import hub_store_dir
from vam_mcp.runtime import vam_root_from_env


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
