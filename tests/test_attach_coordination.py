# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""`attach_coordination` gives a production hub its lease, from the configured lease file.

(It also attached the human arm until the arm was removed, pre-launch spec section 2.)
"""

from __future__ import annotations

from pathlib import Path

from vam_mcp.app import build_hub
from vam_mcp.lease_gate import ENV_LEASE_FILE
from vam_mcp.runtime import attach_coordination
from vam_mcp.testing import MockVamTransport


def test_the_built_hub_gets_the_lease_at_the_configured_file(tmp_path: Path) -> None:
    env = {ENV_LEASE_FILE: str(tmp_path / "vam_lease.json")}
    hub = build_hub(MockVamTransport(), env=env, start_queue=False)
    assert hub.router.lease is None  # a built hub has none until the entry point attaches it
    attach_coordination(hub, env)
    assert hub.router.lease is not None
    assert hub.router.lease.path == tmp_path / "vam_lease.json"
