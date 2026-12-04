# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P1-18 / D-008: the dated lifecycle-conformance gate.

D-008 parked this until the MCP spec RC dated **2026-07-28** existed, because P1-05 (transport
lifecycle) and P1-14 (stateful queue) locked their model PROVISIONALLY pending it. The RC has now
landed -- confirmed by listing the spec repo's `schema/` directory, which really does contain a
`2026-07-28` revision alongside `2025-11-25` -- and its changelog was read as raw bytes rather than
recalled.

WHAT THE RC DOES, in the two places it touches us:

* **It makes MCP STATELESS.** The `initialize`/`notifications/initialized` handshake is REMOVED;
  every request now carries its protocol version and client capabilities in `_meta`. Protocol-level
  sessions and `Mcp-Session-Id` are gone, and a server needing cross-call state is told to use
  explicit, SERVER-MINTED handles passed as ordinary tool arguments.
* **It removes surfaces D-008 warned against depending on** -- `ping`, `logging/setLevel`,
  `notifications/roots/list_changed`, and the server-initiated `roots/list`,
  `sampling/createMessage` and `elicitation/create` requests (replaced by the Multi Round-Trip
  Requests pattern).

THE GAP THAT MATTERS: the installed SDK implements **2025-11-25**, not the RC. So nothing here is
broken today, and this is NOT the moment to rewrite the lifecycle -- it is the moment to record what
re-validation found and to make the next SDK bump FAIL A TEST rather than the field, which is
exactly what D-008 asked for.

These tests are the gate. They are deliberately change-detectors, not behaviour tests: their whole
job is to stop a version moving underneath a model that was validated against a different one.
"""

from __future__ import annotations

from pathlib import Path

import mcp.types

#: The spec revision this project has been read against, by hand, changelog included.
VALIDATED_SPEC_REVISION = "2026-07-28"

#: What the installed SDK actually speaks. P2-1 (SDK 2.3.0) moved it from 2025-11-25 to the revision
#: above, and the re-validation this gate demanded was done from the 2.3.0 source (audit 07 sec 7):
#: the hub builds ONE Server per attached proxy with the principal in a closure, and Server.run
#: serves one stream in one era -- so identity and the per-client queue fairness never rode on the
#: SDK's session (now rebuilt per request) and need no re-deriving. Legacy clients still get the
#: initialize handshake (LATEST_HANDSHAKE_VERSION). The NEXT revision trips this again.
SDK_IMPLEMENTED_VERSION = "2026-07-28"
SDK_HANDSHAKE_VERSION = "2025-11-25"

#: Protocol methods the RC REMOVES. D-008 said not to hard-depend on these; this is the assertion
#: that we did not. Absence is the property, so it has to be asserted rather than assumed.
REMOVED_BY_RC = (
    "sampling/createMessage",
    "roots/list",
    "logging/setLevel",
    "notifications/roots/list_changed",
    "elicitation/create",
)

SRC = Path(__file__).resolve().parent.parent / "src" / "vam_mcp"


def _src_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(SRC.glob("**/*.py")))


def test_the_SDK_still_speaks_the_version_our_runtime_was_validated_against() -> None:
    # THE GATE D-008 ASKED FOR: "add a lifecycle conformance test so a future bump fails a test,
    # not the field." When the SDK moves to the stateless RC this fails, and the failure message is
    # the re-validation checklist.
    assert mcp.types.LATEST_PROTOCOL_VERSION == SDK_IMPLEMENTED_VERSION, (
        f"The MCP SDK now speaks {mcp.types.LATEST_PROTOCOL_VERSION}, not "
        f"{SDK_IMPLEMENTED_VERSION}. RE-VALIDATE FIRST: the "
        f"{VALIDATED_SPEC_REVISION}"
        " RC removes the initialize/initialized handshake and protocol-level sessions, so P1-05's "
        "lifecycle and P1-14's per-client queue fairness both need re-deriving. See D-008."
    )


def test_legacy_clients_still_get_the_handshake_era_we_serve() -> None:
    # Dual-era serving (audit 07 sec 1): a client that sends `initialize` is served the newest
    # HANDSHAKE revision. Pinned so a bump of that era is noticed too.
    from mcp_types.version import LATEST_HANDSHAKE_VERSION

    assert LATEST_HANDSHAKE_VERSION == SDK_HANDSHAKE_VERSION


def test_we_do_not_depend_on_any_surface_the_RC_REMOVES() -> None:
    # D-008's standing instruction, checked rather than trusted. An ABSENCE is the security/
    # portability property here, so it is asserted explicitly -- if one of these ever appears, the
    # stateless migration acquires a blocker that nobody chose.
    source = _src_text()
    present = [method for method in REMOVED_BY_RC if method in source]
    assert not present, (
        f"src/ now references surfaces the {VALIDATED_SPEC_REVISION} RC removes: {present}"
    )


def test_queue_fairness_does_NOT_key_on_a_CLIENT_SUPPLIED_identity() -> None:
    # The sharpest consequence of going stateless, and the reason this test exists at all.
    #
    # Today one stdio server serves one client and `client_id` is a HUB-SIDE default, so the
    # per-client cap means something. Under the RC there are no protocol sessions and client
    # identity arrives per-request in `_meta` (`io.modelcontextprotocol/clientInfo`) -- which is
    # CLIENT-SUPPLIED. Keying the fairness cap on that would let a greedy client rotate its
    # clientInfo and defeat the cap entirely, which is the "never take a security fact off the
    # wire" rule in its next disguise. The RC itself points at the answer: SERVER-MINTED handles.
    source = _src_text()
    assert "clientInfo" not in source, (
        "src/ reads clientInfo. Per-client queue fairness must key on a HUB-DERIVED identity "
        "(the connection, or a server-minted handle), never on an identifier the caller supplies."
    )

    import inspect

    from vam_mcp.server import build_gated_server

    default = inspect.signature(build_gated_server).parameters["client_id"].default
    assert isinstance(default, str) and default, (
        "client_id must have a hub-side default; if it becomes required-from-the-caller, the "
        "fairness cap becomes caller-controlled"
    )
