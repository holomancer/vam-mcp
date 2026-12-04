# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-07's zero-copy-paste half: the hub provisions the token where the plugin reads it.

D-005 set out to eliminate the manual paste of a link token into VaM's BepInEx config. The pieces
existed in `auth.py` since P1-07 -- `provision`, `write_bridge_info`, `read_bridge_info` -- with
atomic writes and owner-only ACLs, and NONE had a production caller. That is why nobody noticed the
plugin had no reader for the file, so calling `provision` would have written into the void.

Both ends are wired now: the hub provisions when it knows the VaM root, and the plugin prefers the
provisioned token over its config one.

The plugin's PREFERENCE for the provisioned token is proved behaviourally in the C# tier
(`tests/csharp/ZeroCopyTokenTests.cs`), not by reading the source here -- a source assertion was
written first and then deleted once the real test existed, because it was a weaker proxy for the
same claim and would only have gone stale.

NOT COVERED HERE: the end-to-end link itself. Proving a fresh install connects with no paste needs
a real VaM plus a real hub process, which is P1-07's clause (d) and remains unrun.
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
        # The hub runs fine without knowing; it just cannot do the no-paste provisioning.
        assert vam_root_from_env({}) is None
        assert vam_root_from_env({ENV_VAM_ROOT: "   "}) is None

    def test_a_configured_root_is_read(self, tmp_path: Path) -> None:
        root = _vam_root(tmp_path)
        assert vam_root_from_env({ENV_VAM_ROOT: str(root)}) == root


class TestProvisioningPrecedence:
    """Three tiers, and which one fires is a decision with consequences."""

    @staticmethod
    def _run(env: dict[str, str]) -> tuple[str, Path | None]:
        """Re-implements the runtime's precedence decision over injected env, without a server."""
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
    """TWO CLOCKS. The path exists in Python and again as C# constants; a divergence would mean the
    hub writes a file the plugin never looks for, and the symptom is a silent auth failure."""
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
    # The plugin reads doc["token"] out of this JSON. If the hub ever wrote a different shape the
    # plugin would read empty and fall back silently -- so the shape is pinned from the hub side.
    from vam_mcp.auth import provision

    root = _vam_root(tmp_path)
    provision(root, host="127.0.0.1", port=8760, protocol="1")
    doc = json.loads((hub_store_dir(root) / BRIDGE_INFO_NAME).read_text(encoding="utf-8"))
    assert isinstance(doc.get("token"), str) and doc["token"]
