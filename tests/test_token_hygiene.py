# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Audit 2026-11-12, P0-12 (04 M2): the link token stays out of logs, and the cfg holding it is
owner-only.

(a) When self-provisioning did not happen, the hub LOGGED the generated token (`runtime.py`),
    against SPEC section 6 "never in URLs/logs". Logs are copied into bug reports and chats.
(b) Self-provisioning wrote the token into `BepInEx/config/vam.mcp.bridge.cfg` at default
    permissions, unlike the hub's own token files (`auth.write_owner_only_json`).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

import vam_mcp.runtime as runtime
from vam_mcp.operator_config import ENV_SELF_PROVISION


class TestTheGeneratedTokenIsNeverLogged:
    async def test_a_token_that_could_not_be_provisioned_is_NOT_in_the_log(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        seen: dict[str, Any] = {}

        class FakeServer:
            sockets = ()

            def close(self) -> None: ...

            async def wait_closed(self) -> None: ...

        async def fake_serve_vam(handler: Any, **kwargs: Any) -> FakeServer:
            seen.update(kwargs)
            return FakeServer()

        monkeypatch.setattr(runtime, "serve_vam", fake_serve_vam)
        # No real lease file may be touched by a unit test.
        monkeypatch.setattr(runtime, "attach_coordination", lambda _hub, _env: None)
        # The fallback tier: no root, self-provisioning off -> a generated, unprovisioned token.
        env = {ENV_SELF_PROVISION: "false"}

        with caplog.at_level(logging.DEBUG):
            async with runtime.running_hub(env=env, port=0):
                pass

        token = seen["verifier"].expected_token
        assert len(token) >= 24  # the setup really generated one
        assert token not in caplog.text
        # Still actionable without the secret: it says how to make the link work.
        assert runtime.ENV_TOKEN in caplog.text


class TestTheBridgeCfgIsOwnerOnly:
    def test_the_temp_is_locked_BEFORE_the_token_lands_and_the_result_is_locked_too(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import vam_mcp.configure as configure

        calls: list[tuple[str, str]] = []

        def spy(path: Path) -> None:
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            calls.append((path.name, text))

        monkeypatch.setattr(configure, "restrict_to_owner", spy)
        dest = tmp_path / "BepInEx" / "config" / "vam.mcp.bridge.cfg"

        configure.write_bridge_cfg(dest, "[bridge]\ntoken = SECRET-VALUE\n")

        assert dest.read_text(encoding="utf-8") == "[bridge]\ntoken = SECRET-VALUE\n"
        names = [name for name, _ in calls]
        assert names[0] == "vam.mcp.bridge.cfg.tmp"
        # Locked while still EMPTY: the secret never sits in a file at default permissions.
        assert "SECRET" not in calls[0][1]
        assert names[-1] == "vam.mcp.bridge.cfg"
        # The directory is BepInEx's own: it must not be restricted (VaM and BepInEx write there).
        assert all(name.endswith((".cfg", ".tmp")) for name in names)
