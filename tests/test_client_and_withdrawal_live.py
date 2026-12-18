# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-039: `scripts/client_and_withdrawal_live.py` passes its own checks against a fake VaM.

The driver opted the example plugin in with `trust.opt_in(provider_id, "hash1")` over a dispatcher
whose content hash was `lambda _p: "hash1"`. Phase 5 E-2 (D-042) keyed a grant by the provider's
SUBJECT and bound it to the real version+surface hash, so the opt-in matched nothing the gate reads,
and 3 of its checks failed live on 2026-11-27 -- the first time anyone ran it after E-2. Nothing ran
the driver offline, so the drift was invisible until then.

This runs the driver's own `run()` against `MockVamTransport`, shaped like the bridge: ping,
manifests (the example plugin until it is removed), the plugin's call, list_atoms and
remove_plugin. All 12 checks must pass. A future change to how a grant is keyed, or to the approval
tools, now fails here instead of on the next live run.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"

#: The example plugin's manifest, as `examples/VamMcpExampleTool.cs` declares it.
EXAMPLE_MANIFEST = json.dumps(
    {
        "vam_mcp_manifest": True,
        "abiVersion": 1,
        "tools": [
            {
                "name": "echo_upper",
                "title": "Echo upper",
                "description": "Returns the given text converted to upper case.",
                "permissionClass": "read",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "The text to convert."}
                    },
                    "required": ["text"],
                },
            }
        ],
    }
)

#: How the plugin can be loaded on atom Girl. A package or a local script names its subject
#: (identified: D-042 keeps the grant across a withdrawal); no url leaves it keyed to its slot
#: (unidentified: the withdrawal purges it).
PACKAGE_URL = "Holomancer.VamMcpExample.3:/Custom/Scripts/Holomancer/VamMcpExampleTool.cs"
LOCAL_URL = "Custom/Scripts/VamMcpExample/VamMcpExampleTool.cs"


def _load_driver(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A FRESH copy of the driver module (its OUT and DONE are module state)."""
    monkeypatch.syspath_prepend(str(SCRIPTS))  # it imports `live_link` as a sibling
    spec = importlib.util.spec_from_file_location(
        "client_and_withdrawal_live_under_test", SCRIPTS / "client_and_withdrawal_live.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_vam(url: str | None) -> tuple[MockVamTransport, dict[str, Any]]:
    """A bridge with the example plugin on atom Girl, until `remove_plugin` takes it away."""
    vam = MockVamTransport()
    state: dict[str, Any] = {"loaded": True, "removed": [], "plugin_calls": []}
    row: dict[str, Any] = {
        "atom": "Girl",
        "storable": "plugin#2_VamMcpExample.VamMcpExampleTool",
        "scope": "atom",
        "manifest": EXAMPLE_MANIFEST,
        "callable": "true",
    }
    if url is not None:
        row["url"] = url

    async def ping(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"ready": "true"})

    async def manifests(_args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"providers": [row] if state["loaded"] else []})

    async def plugin_call(args: dict[str, Any]) -> VamResponse:
        inner = json.loads(args["arguments"])
        state["plugin_calls"].append(args)
        body = {
            "status": "ok",
            "content": str(inner.get("text", "")).upper(),
            "callId": inner["callId"],
        }
        return VamResponse(ok=True, content={"result": json.dumps(body)})

    async def list_atoms(args: dict[str, Any]) -> VamResponse:
        atoms = [{"id": "Girl", "type": "Person"}, {"id": "WindowCamera", "type": "WindowCamera"}]
        wanted = args.get("type")
        items = [a for a in atoms if not wanted or a["type"] == wanted]
        return VamResponse(ok=True, content={"items": items, "total": len(items)})

    async def remove_plugin(args: dict[str, Any]) -> VamResponse:
        state["removed"].append(args)
        state["loaded"] = False
        return VamResponse(ok=True, content={})

    for op, handler in {
        "ping": ping,
        "manifests": manifests,
        "plugin-call": plugin_call,
        "list_atoms": list_atoms,
        "remove_plugin": remove_plugin,
    }.items():
        vam.on_call(op, handler)
    return vam, state


@pytest.mark.parametrize(
    ("url", "keeps_grant"),
    [(PACKAGE_URL, True), (LOCAL_URL, True), (None, False)],
    ids=["package", "local-script", "unidentified"],
)
async def test_the_driver_passes_all_twelve_checks_against_a_fake_vam(
    monkeypatch: pytest.MonkeyPatch, url: str | None, keeps_grant: bool
) -> None:
    driver = _load_driver(monkeypatch)
    vam, state = _fake_vam(url)

    await driver.run(vam)

    checks = driver.OUT["checks"]
    failed = [c for c in checks if not c["passed"]]
    assert failed == [], json.dumps(failed, indent=2, default=str)
    assert len(checks) == 12, [c["check"] for c in checks]
    assert driver.OUT["ok"] is True
    # Verify by effect, not by the driver's own say-so: the fake VaM really saw the call and the
    # removal.
    assert len(state["plugin_calls"]) == 1
    assert state["removed"] == [{"scope": "atom", "atom": "Girl", "uid": "plugin#2"}]
    (grant,) = [c for c in checks if c["check"] == "tools_withdrawn_and_grant_follows_d042"]
    assert grant["detail"]["identified"] is keeps_grant
    assert grant["detail"]["grant_kept"] is keeps_grant


async def test_the_driver_opts_in_through_the_approval_tools_not_the_trust_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The drift was a hand copy of the gate's key. The driver must ask for approval the way a
    # person's agent does (vam_trust_list, then vam_trust_plugin), so the ONE grant it makes is the
    # approval service's.
    from vam_mcp.plugin_trust import PluginTrust
    from vam_mcp.trust import TrustStore

    approvals: list[str] = []
    grants: list[str] = []
    real_approve, real_opt_in = PluginTrust.approve, TrustStore.opt_in

    def approve(self: PluginTrust, print_: str, **kwargs: Any) -> dict[str, Any]:
        approvals.append(print_)
        return real_approve(self, print_, **kwargs)

    def opt_in(self: TrustStore, subject: str, *args: Any, **kwargs: Any) -> None:
        grants.append(subject)
        real_opt_in(self, subject, *args, **kwargs)

    monkeypatch.setattr(PluginTrust, "approve", approve)
    monkeypatch.setattr(TrustStore, "opt_in", opt_in)
    driver = _load_driver(monkeypatch)
    vam, _ = _fake_vam(PACKAGE_URL)

    await driver.run(vam)

    assert driver.OUT["ok"] is True, driver.OUT
    assert len(approvals) == 1
    assert grants == [
        "Holomancer.VamMcpExample:Custom/Scripts/Holomancer/VamMcpExampleTool.cs#VamMcpExample.VamMcpExampleTool"
    ]


async def test_the_driver_never_reads_or_writes_the_operators_trust_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Its hub is built with an EMPTY environment, so an operator's VAM_MCP_TRUST_FILE cannot be
    # touched by an acceptance run (D-042: only production entry points set a trust file).
    from vam_mcp.trust_persistence import ENV_TRUST_FILE

    trust_file = tmp_path / "operator-trust.json"
    monkeypatch.setenv(ENV_TRUST_FILE, str(trust_file))
    driver = _load_driver(monkeypatch)
    vam, _ = _fake_vam(PACKAGE_URL)

    await driver.run(vam)

    assert driver.OUT["ok"] is True, driver.OUT
    assert not trust_file.exists()


def test_the_watchdog_driver_checks_the_echo_not_a_correlated_flag() -> None:
    # D-073: the bridge no longer sends `correlated`; a live check reading it fails every run.
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "plugin_watchdog_live.py"
    src = script.read_text("utf-8")
    assert '"correlated"' not in src
    assert 'payload.get("callId") == "good-1"' in src
