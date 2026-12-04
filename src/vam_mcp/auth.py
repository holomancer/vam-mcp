# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Link auth + zero-copy token provisioning for the VaM<->hub channel (P1-07, D-005 BLOCKING).

The token is the load-bearing local control (loopback bind + Origin/Host allowlist are defense in
depth). This module is the PURE auth core; the LIVE slice wires it into the accept loop (hub side)
and the plugin handshake (VaM side).

Handshake (the FIRST frame on every connection, D-017 pin (c); mutual):

* **hub <- plugin**: the plugin proves it holds the shared token. Canonical form is
  **proof-over-challenge** -- ``proof = HMAC-SHA256(token, f"{nonce}.{ts}")`` -- so the token itself
  never crosses the wire, and :class:`HandshakeVerifier` enforces a fresh ``ts`` + single-use
  ``nonce`` so a captured frame cannot be replayed. It is the ONLY credential: a frame carrying the
  token itself is refused (pre-release cleanup A, D6), as is a proof missing its nonce or ts.
* **plugin <- hub**: :func:`build_hub_ack` returns ``HMAC-SHA256(token, client_nonce)`` over the
  plugin's fresh per-connection nonce, so the plugin can authenticate the hub in return (mutual,
  replay-safe because the plugin picks the nonce).

Everything is **fail-closed**: an unprovisioned (empty) hub token authenticates nothing, a hostile
payload (missing/mistyped fields) is rejected without raising, an unrecognized/``null``/absent
Origin is refused (unless token-gated), and a malformed bridge-info file raises a typed
:class:`AuthError`. Token provisioning is **zero-copy-paste**: the hub writes ``bridge_info.json``
to ``hub_store_dir`` (relocated OUT of ``Saves/`` by P1-09 AND given an owner-only ACL here, so
neither the scoped AI agent nor another local user can read or tamper with it) and the in-VaM
plugin reads the same file. ASCII-only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from vam_mcp.paths import hub_store_dir
from vam_mcp.procs import no_window_kwargs

#: The wire protocol version. MUST match `VamMcpBridge.ProtocolVersion` in the C# plugin -- the
#: handshake compares them, so a mismatch is a refused link rather than a subtly wrong session.
#: 1 from the first release (D-073): the pre-release numbering ended with the wire names settled.
WIRE_PROTOCOL = "1"

#: Token entropy. 32 bytes = 256 bit, comfortably over the >=128-bit floor (D-005).
TOKEN_BYTES = 32
#: Per-connection challenge nonce entropy.
NONCE_BYTES = 16
#: The provisioning file both sides read (hub writes, plugin reads).
BRIDGE_INFO_NAME = "bridge_info.json"
#: Default allowed clock skew for the handshake timestamp (seconds). A captured proof frame is
#: replay-blocked within this window by the single-use nonce cache, and expires past it.
DEFAULT_MAX_AGE_S = 30.0

#: Loopback hostnames accepted in the Host/Origin allowlist (DNS-rebinding defense). An attacker's
#: page that rebinds a domain to 127.0.0.1 still sends its own domain in Host, so a non-loopback
#: name is refused even though the socket is loopback-bound.
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


class AuthError(RuntimeError):
    """A provisioning/parse failure in the auth layer (fail-closed, never a silent bad token)."""


# --- token + proof primitives ---------------------------------------------------------------------


def generate_token() -> str:
    """A fresh URL-safe >=128-bit link token (per hub start)."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def generate_nonce() -> str:
    """A fresh URL-safe per-connection challenge nonce."""
    return secrets.token_urlsafe(NONCE_BYTES)


def prove_token(token: str, challenge: str) -> str:
    """``HMAC-SHA256(token, challenge)`` hex -- proves token knowledge, token off-wire."""
    return hmac.new(token.encode("utf-8"), challenge.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_proof(token: str, challenge: str, proof: str) -> bool:
    """Constant-time check that ``proof`` is a valid token-proof over ``challenge``. Empty fails."""
    if not proof or not proof.isascii() or not challenge.isascii():
        # compare_digest RAISES TypeError on a non-ASCII str, and encoding a challenge with a lone
        # surrogate (legal as a JSON escape) raises UnicodeEncodeError. This runs on hostile input
        # in the accept path: a crash there recorded no refusal and left the connection open. The
        # plugin sends a hex proof, a hex nonce and a decimal ts, so non-ASCII is simply wrong.
        return False
    return hmac.compare_digest(prove_token(token, challenge), proof)


# --- handshake verification (hub <- plugin) -------------------------------------------------------


@dataclass(frozen=True)
class HandshakeResult:
    """The outcome of verifying an inbound handshake. ``ok`` gates the whole session."""

    ok: bool
    reason: str | None = None
    role: str | None = None


def verify_handshake(
    payload: Mapping[str, object],
    *,
    expected_token: str,
    expected_protocol: str,
    expected_role: str = "vam",
) -> HandshakeResult:
    """Verify the first-frame handshake crypto + fields, fail-closed. Never raises on hostile input.

    This is the STATELESS check (protocol/role/credential). Replay resistance (fresh ``ts`` +
    single-use ``nonce``) is layered on by :class:`HandshakeVerifier`, which the hub accept loop
    uses. A success requires a provisioned hub token, an exact protocol + role match, and the one
    credential: a ``proof`` over ``f"{nonce}.{ts}"`` (token off-wire). A ``token`` in the payload is
    never read.
    """
    if not expected_token:
        return HandshakeResult(False, "hub token not provisioned")

    protocol = payload.get("protocol")
    if not isinstance(protocol, str) or protocol != expected_protocol:
        return HandshakeResult(False, "protocol mismatch")

    role = payload.get("role")
    if not isinstance(role, str) or role != expected_role:
        return HandshakeResult(False, "unexpected role")

    proof = payload.get("proof")
    nonce = payload.get("nonce")
    ts = payload.get("ts")
    if proof is None and nonce is None and ts is None:
        return HandshakeResult(False, "no valid credential (proof required)")
    if not (isinstance(proof, str) and isinstance(nonce, str) and isinstance(ts, str)):
        return HandshakeResult(False, "malformed proof/nonce/ts")
    if not verify_proof(expected_token, f"{nonce}.{ts}", proof):
        return HandshakeResult(False, "proof verification failed")
    return HandshakeResult(True, None, role)


@dataclass
class HandshakeVerifier:
    """Stateful hub-side handshake verifier: :func:`verify_handshake` + anti-replay.

    Every accepted frame must have a timestamp within ``max_age_s`` of the injected clock and a
    single-use ``nonce`` (a captured frame is rejected on replay, and the nonce cache is pruned by
    expiry). Unconditional (D6): the proof is the only credential, so there is no path to exempt.
    """

    expected_token: str
    expected_protocol: str
    expected_role: str = "vam"
    max_age_s: float = DEFAULT_MAX_AGE_S
    clock: Callable[[], float] = time.time
    _seen: dict[str, float] = field(default_factory=dict, init=False, repr=False)

    def verify(self, payload: Mapping[str, object]) -> HandshakeResult:
        res = verify_handshake(
            payload,
            expected_token=self.expected_token,
            expected_protocol=self.expected_protocol,
            expected_role=self.expected_role,
        )
        if not res.ok:
            return res
        # Freshness and single use for EVERY accepted frame. `ok` implies the nonce is a str
        # (verify_handshake checked it); refused anyway if not, so no edit can open a frame that
        # skips both checks.
        nonce = payload.get("nonce")
        if not isinstance(nonce, str):
            return HandshakeResult(False, "malformed proof/nonce/ts")
        now = self.clock()
        self._prune(now)
        if not self._fresh(payload.get("ts"), now):
            return HandshakeResult(False, "stale or invalid timestamp")
        if nonce in self._seen:
            return HandshakeResult(False, "replayed nonce")
        self._seen[nonce] = now + self.max_age_s
        return res

    def _fresh(self, ts: object, now: float) -> bool:
        if not isinstance(ts, str):
            return False
        try:
            t = float(ts)
        except ValueError:
            return False
        return abs(now - t) <= self.max_age_s

    def _prune(self, now: float) -> None:
        for n in [n for n, exp in self._seen.items() if exp <= now]:
            del self._seen[n]


def build_hub_ack(token: str, client_nonce: str, *, protocol: str) -> dict[str, str]:
    """The hub's half of mutual auth: prove token knowledge over the plugin's (fresh) nonce, plus a
    fresh hub nonce for the plugin's reciprocal proof in the full exchange. Replay-safe because the
    plugin picks ``client_nonce`` per connection."""
    return {
        "protocol": protocol,
        "role": "hub",
        "nonce": generate_nonce(),
        "proof": prove_token(token, client_nonce),
    }


# --- Origin/Host allowlist (MCP HTTP surface; DNS-rebinding defense) ------------------------------


@dataclass(frozen=True)
class OriginResult:
    ok: bool
    reason: str | None = None


def _split_authority(authority: str) -> tuple[str, str | None] | None:
    """Split ``host[:port]`` (incl. bracketed IPv6) to ``(host, port|None)``; None if malformed.

    Rejects trailing garbage after ``]`` and an empty port (a bare trailing ``:``) so neither can
    slip past the loopback/port check as a wildcard.
    """
    authority = authority.strip()
    if authority.startswith("["):
        end = authority.find("]")
        if end == -1:
            return None
        rest = authority[end + 1 :]
        if rest == "":
            return authority[1:end], None
        if rest.startswith(":") and len(rest) > 1:
            return authority[1:end], rest[1:]
        return None  # trailing garbage after the bracket
    if authority.count(":") == 1:
        host, port = authority.split(":")
        if port == "":
            return None  # bare trailing colon, empty port
        return host, port
    if ":" in authority:  # bare IPv6 with multiple colons has no brackets -> reject
        return None
    return authority, None


def _is_loopback_authority(authority: str, port: int) -> bool:
    parsed = _split_authority(authority)
    if parsed is None:
        return False
    host, host_port = parsed
    if host.lower() not in _LOOPBACK_HOSTS:
        return False
    if host_port is not None and host_port != str(port):
        return False
    return True


def _is_loopback_origin(origin: str, port: int) -> bool:
    try:
        parts = urlsplit(origin)
        origin_port = parts.port
    except ValueError:
        return False
    if parts.scheme not in {"http", "https"}:
        return False
    host = parts.hostname  # urlsplit lowercases + de-brackets IPv6
    if host is None or host not in _LOOPBACK_HOSTS:
        return False
    if origin_port is not None and origin_port != port:
        return False
    return True


def check_http_origin(
    headers: Mapping[str, str], *, port: int, allow_no_origin: bool = False
) -> OriginResult:
    """Allow only a loopback Host and a loopback Origin. Header names are case-insensitive.

    The Host header must name a loopback host on the hub's port. Because a browser request to
    ``http://127.0.0.1:<port>`` ALWAYS carries a loopback Host, the real cross-site signal is the
    Origin: a present Origin must be loopback, and an ABSENT or ``null`` Origin is REFUSED by
    default (a sandboxed iframe / opaque origin emits ``null``). ``allow_no_origin`` re-permits an
    absent Origin ONLY for a caller that separately requires the token (non-browser MCP clients) --
    never gate a state-changing request on Host alone.
    """
    lower = {k.lower(): v for k, v in headers.items()}
    host = lower.get("host")
    if host is None:
        return OriginResult(False, "missing Host header")
    if not _is_loopback_authority(host, port):
        return OriginResult(False, "foreign or mismatched Host")
    origin = lower.get("origin")
    if origin in (None, ""):
        return OriginResult(True) if allow_no_origin else OriginResult(False, "missing Origin")
    if origin == "null":
        return OriginResult(False, "opaque/null Origin refused")
    if not _is_loopback_origin(origin or "", port):
        return OriginResult(False, "foreign Origin")
    return OriginResult(True)


# --- bridge-info provisioning (zero-copy-paste channel) -------------------------------------------


@dataclass(frozen=True)
class BridgeInfo:
    host: str
    port: int
    token: str
    protocol: str
    pid: int | None = None


def restrict_to_owner(path: Path) -> None:
    """Public name for :func:_restrict, for other token writers (P0-12: the bridge cfg)."""
    _restrict(path)


def _restrict(path: Path) -> None:
    """Best-effort owner-only access to the token store (defense in depth behind the token).

    Windows chmod only toggles the read-only bit; real owner-only access needs an ACL. Reset
    inheritance (drop the default Users:Read that a path outside the user profile carries) and
    grant only the current user, the folder's grant inherited by what is made inside it. Best
    effort: the primary protection is still the token itself.
    """
    user = os.environ.get("USERNAME")
    if not user:
        return
    perm = f"{user}:(OI)(CI)F" if path.is_dir() else f"{user}:F"
    try:
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", perm],
            capture_output=True,
            check=False,
            timeout=10,
            **no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError):
        pass


def write_owner_only_json(dest: Path, doc: Mapping[str, object]) -> Path:
    """Atomically write a SECRET-BEARING json file (temp + ``os.replace``), owner-only.

    The dir and the temp file are locked down BEFORE the secret is written into the temp, closing
    the window where the plaintext token sits at default (world-readable) permissions. Shared by
    the plugin's bridge-info and the shared hub's attach file (G-005): two token files, one writer.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _restrict(dest.parent)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.touch()
    _restrict(tmp)  # lock the temp BEFORE the secret lands in it
    tmp.write_text(json.dumps(dict(doc), indent=2), encoding="utf-8", newline="\n")
    try:
        os.replace(tmp, dest)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    _restrict(dest)
    return dest


def remove_owner_only_file(path: Path) -> None:
    """Delete one of the hub's own token files. A separate function so the test guard can refuse
    it for a real install, exactly as it refuses the writer (tests/real_install_guard.py)."""
    Path(path).unlink()


def remove_bridge_info(store_dir: Path) -> None:
    """Delete ``bridge_info.json`` from ``store_dir`` (absent is fine); OSError if it stays."""
    path = Path(store_dir) / BRIDGE_INFO_NAME
    if path.exists():
        remove_owner_only_file(path)


def write_bridge_info(store_dir: Path, info: BridgeInfo) -> Path:
    """Atomically write ``bridge_info.json`` into ``store_dir``, owner-only."""
    doc = {
        "host": info.host,
        "port": info.port,
        "token": info.token,
        "protocol": info.protocol,
        "pid": info.pid,
    }
    return write_owner_only_json(Path(store_dir) / BRIDGE_INFO_NAME, doc)


def read_bridge_info(store_dir: Path) -> BridgeInfo:
    """Read back a :class:`BridgeInfo` (the plugin reads exactly what the hub last wrote).

    Fails closed with :class:`AuthError` on a missing/malformed file rather than raising an untyped
    ``KeyError``/``ValueError`` into the plugin's connect path.
    """
    path = Path(store_dir) / BRIDGE_INFO_NAME
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        raw_pid = doc.get("pid")
        return BridgeInfo(
            host=str(doc["host"]),
            port=int(doc["port"]),
            token=str(doc["token"]),
            protocol=str(doc["protocol"]),
            pid=int(raw_pid) if raw_pid is not None else None,
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise AuthError(f"malformed bridge-info at {path}: {exc}") from exc


def provision(vam_root: Path, *, host: str, port: int, protocol: str) -> BridgeInfo:
    """Generate a fresh token and persist a :class:`BridgeInfo` to ``hub_store_dir`` (per start)."""
    info = BridgeInfo(host=host, port=port, token=generate_token(), protocol=protocol)
    write_bridge_info(hub_store_dir(Path(vam_root)), info)
    return info
