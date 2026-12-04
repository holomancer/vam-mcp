# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P4-14 state 2, against the REAL install: does the hub explain a down link, end to end?

WHY THIS IS NOT COVERED BY THE UNIT TESTS. Those stage a synthetic VaM tree under tmp_path and call
`diagnose_link` directly, which proves the reasoning and nothing about the WIRING -- whether
`build_hub` actually passes a diagnosis to `vam_health`, whether the real install's layout matches
what the checks look for, and whether `detect_vam_root` finds it at all. Every one of those could be
wrong with the unit tests green.

IT NEEDS NO VaM LAUNCH, WHICH IS THE POINT: the state under test is "the hub is up and VaM is not",
so a run with VaM closed IS the scenario rather than a simulation of it. That also makes this the
cheapest live check in the project -- no 60s startup, no serial VaM lane.

PREDICTIONS, fixed before the first run:
  1. `vam_health` reports `vam_connected: false` AND a non-empty `link_action`. The whole
     complaint was a bare false with no hint.
  2. RUN 1 PREDICTED `waiting_for_vam` AND THE PREDICTION WAS WRONG -- the code was right. It
     reported `no_token`, and reading the real file settled it: this install's
     `BepInEx/config/vam.mcp.bridge.cfg` carries `token = ` with an EMPTY value. That is BepInEx
     writing the key from the plugin's declared default before anything sets it, and this project's
     live rig authenticates with a per-run token from `serve_vam_authenticated` rather than
     persisting one -- so nothing ever filled it in. The expectation is now `no_token`, which is the
     honest description of this machine, and it incidentally CONFIRMS the unit test that covers an
     empty token value was modelling something real rather than a hypothetical.
  3. The action does NOT tell a correctly-installed user to reinstall anything.
  4. No token VALUE appears anywhere in the payload. This machine has no token to leak, so the check
     stages one: a SECOND diagnosis against a synthetic root that does have a token, asserting that
     value never appears. A leak check run against an empty secret could not fail.
  REFUTING: a cause of `no_vam_root` means detection failed against a real install; `no_bepinex` or
  `no_plugin` against an install that demonstrably has both means the relative paths are wrong.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from vam_mcp.app import build_hub  # noqa: E402
from vam_mcp.configure import BRIDGE_CFG_RELATIVE, VAM_ROOT_MARKERS  # noqa: E402
from vam_mcp.link_diagnosis import diagnose_link  # noqa: E402
from vam_mcp.testing.mock_transport import MockVamTransport  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
VAM_ROOT = Path(r"C:\Games\VaMX")

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    print(("PASS " if passed else "FAIL ") + name, flush=True)
    return bool(passed)


async def main() -> int:
    # A transport that is NOT connected: exactly the hub-without-plugin state, and the honest way to
    # stage it -- no monkeypatching of the thing under test.
    transport = MockVamTransport()
    transport._connected = False  # noqa: SLF001 - the mock exposes `connected` read-only
    app = build_hub(transport, start_queue=False)

    health = await app.router.route("p", "c", "vam_health", {})
    OUT["data"]["health"] = health
    print(json.dumps(health, indent=2, default=str)[:800], flush=True)

    chk(
        "the_hub_reports_NOT_connected",
        health.get("vam_connected") is False,
        {"vam_connected": health.get("vam_connected")},
    )
    action = str(health.get("link_action") or "")
    cause = str(health.get("link_cause") or "")
    chk(
        "it_says_WHY_and_WHAT_TO_DO_rather_than_a_bare_false",
        bool(cause) and bool(action),
        {"link_cause": cause, "link_action": action},
    )
    # MEASURED, not assumed: this install has BepInEx and the plugin DLL, and an EMPTY token in the
    # plugin config (see prediction 2). So `no_token` is the correct answer here, and any of the
    # earlier causes would mean the evidence checks disagree with the real layout.
    chk(
        "the_cause_matches_THIS_installs_real_state",
        cause == "no_token",
        {
            "cause": cause,
            "bepinexPresent": (VAM_ROOT / "BepInEx" / "core" / "BepInEx.dll").exists(),
            "pluginPresent": (VAM_ROOT / "BepInEx" / "plugins" / "VamMcpBridge.dll").exists(),
            "cfgPresent": VAM_ROOT.joinpath(*BRIDGE_CFG_RELATIVE).exists(),
        },
    )
    chk(
        "a_correctly_installed_user_is_NOT_told_to_reinstall",
        "reinstall" not in action.lower(),
        {"action": action},
    )
    # THE LEAK CHECK NEEDS A SECRET TO LEAK. This machine's plugin token is empty, so asserting "the
    # payload does not contain it" against "" could not fail -- it would be decoration.
    # Staged instead against a synthetic install that DOES carry one.
    secret = "S3CRET-" + "z" * 25
    staged = Path(tempfile.mkdtemp()) / "VaM"
    for marker in VAM_ROOT_MARKERS:
        (staged / marker).parent.mkdir(parents=True, exist_ok=True)
        (staged / marker).write_text("x", encoding="utf-8")
    (staged / "BepInEx" / "core").mkdir(parents=True, exist_ok=True)
    (staged / "BepInEx" / "core" / "BepInEx.dll").write_text("x", encoding="utf-8")
    (staged / "BepInEx" / "plugins").mkdir(parents=True, exist_ok=True)
    (staged / "BepInEx" / "plugins" / "VamMcpBridge.dll").write_text("x", encoding="utf-8")
    cfg = staged.joinpath(*BRIDGE_CFG_RELATIVE)
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("[bridge]\ntoken = " + secret + "\n", encoding="utf-8")
    staged_diag = diagnose_link(connected=False, vam_root=staged, hub_token="a" * 32)
    OUT["data"]["stagedMismatch"] = {
        "cause": staged_diag.cause.value,
        "evidence": [list(e) for e in staged_diag.evidence],
    }
    chk(
        "no_token_VALUE_leaks_even_when_there_IS_one_to_leak",
        staged_diag.cause.value == "token_mismatch"
        and secret not in (staged_diag.action + repr(staged_diag.evidence)),
        {"stagedCause": staged_diag.cause.value, "secretLength": len(secret)},
    )

    OUT["ok"] = all(c["passed"] for c in OUT["checks"])
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p4-14-link-diagnosis-2026-07-29.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    print("evidence -> " + str(out_path), flush=True)
    return 0 if OUT["ok"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
