# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The lifecycle-conformance gate: which MCP protocol revisions the hub's model was checked against.

The hub serves two eras: the initialize handshake (up to revision 2025-11-25) and the sessionless
revision 2026-07-28, called "the RC" in the names and messages below. That revision touches the hub
in two places:

* **It makes MCP STATELESS.** There is no `initialize`/`notifications/initialized` handshake: every
  request carries its protocol version and client capabilities in `_meta`. There are no
  protocol-level sessions and no `Mcp-Session-Id`, and a server needing cross-call state is told to
  use explicit, SERVER-MINTED handles passed as ordinary tool arguments.
* **It removes** `ping`, `logging/setLevel`, `notifications/roots/list_changed`, and the
  server-initiated `roots/list`, `sampling/createMessage` and `elicitation/create` requests
  (replaced by the Multi Round-Trip Requests pattern).

These tests are deliberately change-detectors, not behaviour tests: an SDK that moves to another
revision fails one of them, instead of changing the protocol under a model that was checked against
a different one.
"""

from __future__ import annotations

from pathlib import Path

import mcp.types

#: The newest spec revision the hub's lifecycle model has been checked against.
VALIDATED_SPEC_REVISION = "2026-07-28"

#: The newest revision the installed SDK speaks. The hub builds ONE Server per attached proxy and
#: passes it that proxy's identity, so identity and the per-client queue fairness do not depend on
#: the SDK's session.
SDK_IMPLEMENTED_VERSION = "2026-07-28"
#: The newest revision it speaks to a client that sends `initialize`.
SDK_HANDSHAKE_VERSION = "2025-11-25"

#: Protocol methods the RC REMOVES. The hub must not depend on any of them, and that absence has to
#: be asserted rather than assumed. (`ping` is left out: the plain word is common in the source.)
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


def test_the_SDK_speaks_the_version_our_runtime_was_validated_against() -> None:
    # An SDK that speaks another revision fails here, and the message says what to check again
    # before the constant above is changed.
    assert mcp.types.LATEST_PROTOCOL_VERSION == SDK_IMPLEMENTED_VERSION, (
        f"The MCP SDK now speaks {mcp.types.LATEST_PROTOCOL_VERSION}, not "
        f"{SDK_IMPLEMENTED_VERSION}. RE-VALIDATE FIRST: the "
        f"{VALIDATED_SPEC_REVISION}"
        " RC removes the initialize/initialized handshake and protocol-level sessions, so the "
        "session lifecycle and per-client queue fairness both need re-deriving."
    )


def test_legacy_clients_get_the_handshake_era_we_serve() -> None:
    # A client that sends `initialize` is served the newest HANDSHAKE revision. Pinned so a bump of
    # that era is noticed too.
    from mcp_types.version import LATEST_HANDSHAKE_VERSION

    assert LATEST_HANDSHAKE_VERSION == SDK_HANDSHAKE_VERSION


def test_we_do_not_depend_on_any_surface_the_RC_REMOVES() -> None:
    # Code that used one of these would not work with a client of the sessionless revision.
    source = _src_text()
    present = [method for method in REMOVED_BY_RC if method in source]
    assert not present, (
        f"src/ now references surfaces the {VALIDATED_SPEC_REVISION} RC removes: {present}"
    )


def test_queue_fairness_does_NOT_key_on_a_CLIENT_SUPPLIED_identity() -> None:
    # The per-client cap means something because `client_id` is HUB-DERIVED: the principal the
    # shared hub gives each attached proxy, or a hub-side default. Under the RC there are no
    # protocol sessions, and client identity arrives per request in `_meta`
    # (`io.modelcontextprotocol/clientInfo`), which is CLIENT-SUPPLIED. Keying the fairness cap on
    # that would let a greedy client rotate its clientInfo and defeat the cap entirely.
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
