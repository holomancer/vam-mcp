# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Pure protocol helpers between the wire codec and the transport model (no sockets/async).

* :func:`build_request` - a hub->VaM REQUEST frame + its correlation id.
* :func:`translate_event` - a VaM->hub EVENT frame -> a typed :class:`~vam_mcp.transport.VamEvent`,
  **fail-closed** on a malformed or unknown event. The bridge sends ``plugin_stall``, and from
  1.2 ``update_requested`` (a person's press in VaM, spec B3), only to a hub that offered it.
  Providers register and withdraw through the plugin sweep (`discovery.diff_manifests`), which
  knows each one's host; no event can register one (pre-release cleanup A).

The async correlation dispatcher (read loop, pending futures, timeout tiers) wires these to a live
byte channel - a later P1-05 slice. That slice MUST register the correlation id in its pending map
**before** writing the request bytes, or a fast RESPONSE can race an unregistered id. Note: full
third-party manifest-injection defence is P2-01 (`manifest.parse_manifest`, which the sweep uses).
"""

from __future__ import annotations

import uuid
from typing import Any

from vam_mcp.discovery import derive_provider_id
from vam_mcp.transport import ProviderStalled, UpdateRequested, VamEvent
from vam_mcp.wire import Frame, FrameType, WireError, encode_frame

#: 1.2 spec B3: the event a press of Update, Check or an update switch in VaM sends.
UPDATE_REQUESTED = "update_requested"
#: Every key an `update_requested` payload may have; any other refuses it (spec F4 freezes it).
_UPDATE_KEYS = frozenset({"event", "mode", "setting", "on"})
#: The switches a press may set: the config file's keys, nothing else.
UPDATE_SETTINGS = ("auto_update", "update_check")
#: How `on` may arrive: VaM's SimpleJSON writes a bool as the text "true"/"false"; a JSON bool
#: reads the same. Nothing else ("1", "yes", "True") is a bool here.
_ON = {"true": True, "false": False, True: True, False: False}


def build_request(tool: str, arguments: dict[str, Any]) -> tuple[str, bytes]:
    """Build a REQUEST frame for a tool call; returns ``(correlation_id, encoded_bytes)``."""
    cid = uuid.uuid4().hex
    frame = Frame(type=FrameType.REQUEST, id=cid, payload={"tool": tool, "arguments": arguments})
    return cid, encode_frame(frame)


def translate_event(frame: Frame) -> VamEvent:
    """Translate an EVENT frame into a typed VamEvent; raise ``WireError`` on malformed/unknown."""
    if frame.type is not FrameType.EVENT:
        raise WireError(f"expected an EVENT frame, got {frame.type}")
    payload = frame.payload
    kind = payload.get("event")
    if kind == "plugin_stall":
        # P2-10. The in-VaM side reports the HOST (scope/atom/storable) and never a provider id --
        # the id is hub-derived by design, and a plugin must not be able to name one. DERIVE it here
        # with the same function discovery uses, from the SEPARATE fields (not by re-parsing the
        # joined `host` string, which would be a second place to get field boundaries wrong).
        #
        # This derivation is load-bearing: without it provider_id is "" forever, the registry lookup
        # misses, and BOTH the tool withdrawal and the trust purge silently no-op while the in-VaM
        # side refuses every call. That was the real behaviour, and three reviewers found it
        # independently -- the unit tests missed it by hand-building the event with an id already
        # set, a shape the wire can never produce.
        scope = str(payload.get("scope") or "")
        atom = str(payload.get("atom") or "")
        storable = str(payload.get("storable") or "")
        provider_id = derive_provider_id(atom, storable, scope) if scope and storable else ""
        return ProviderStalled(
            provider_id=provider_id,
            host=_req_str(payload, "host"),
            elapsed_ms=_elapsed_ms(payload.get("elapsedMs")),
        )
    if kind == UPDATE_REQUESTED:
        return _update_requested(payload)
    raise WireError(f"unknown event kind {kind!r}")


def _update_requested(payload: dict[str, Any]) -> UpdateRequested:
    """1.2 spec B3, re-gated field by field: `mode` check | apply | set; only set names a
    `setting` (a known switch) and `on` (a bool); no other key. The error text is fixed, never a
    value from the payload (the client logs it)."""
    if not set(payload) <= _UPDATE_KEYS:
        raise WireError("update_requested has a field it may not have")
    mode = payload.get("mode")
    setting = payload.get("setting")
    on = payload.get("on")
    if mode == "check" or mode == "apply":
        if setting is not None or on is not None:
            raise WireError("update_requested: only mode set names a setting")
        return UpdateRequested("check" if mode == "check" else "apply", None, None)
    if mode != "set":
        raise WireError("update_requested: mode must be check, apply or set")
    if not isinstance(setting, str) or setting not in UPDATE_SETTINGS:
        raise WireError("update_requested: set names auto_update or update_check")
    if (type(on) is not bool and type(on) is not str) or on not in _ON:
        raise WireError("update_requested: set needs on, true or false")
    return UpdateRequested(
        "set", "auto_update" if setting == "auto_update" else "update_check", _ON[on]
    )


def _elapsed_ms(value: object) -> int:
    """The bridge sends whole milliseconds as text. Anything else is a malformed frame (G-059: a
    ValueError escaped VamClient._route, which logs and drops a WireError)."""
    try:
        return int(str(value or 0))
    except ValueError as exc:
        raise WireError(f"'elapsedMs' must be whole milliseconds, got {str(value)[:40]!r}") from exc


def _req_str(d: dict[str, Any], key: str) -> str:
    value = d.get(key)
    if not isinstance(value, str):
        raise WireError(f"{key!r} must be a string")
    return value
