"""P1-07 link auth + zero-copy token provisioning (D-005 Round-1 BLOCKING).

Covers: >=128-bit token generation; fail-closed handshake crypto (proof-over-challenge,
constant time; a plaintext token is never a credential); anti-replay (single-use nonce + timestamp
freshness via HandshakeVerifier); the hub ack (plugin<-hub half of mutual auth); the strict
Origin/Host allowlist (DNS-rebinding defense, null/absent Origin refused); and bridge-info
provisioning (owner-only, fail-closed on a malformed file).
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

import vam_mcp.auth as auth_module
from vam_mcp.auth import (
    AuthError,
    BridgeInfo,
    HandshakeVerifier,
    build_hub_ack,
    check_http_origin,
    generate_nonce,
    generate_token,
    prove_token,
    provision,
    read_bridge_info,
    verify_handshake,
    verify_proof,
    write_bridge_info,
)

PROTOCOL = "1"
NOW = 1_000_000_000.0


def _proof_handshake(
    token: str, *, ts: str = str(NOW), nonce: str | None = None, protocol: str = PROTOCOL
) -> dict[str, str]:
    nonce = nonce or generate_nonce()
    return {
        "protocol": protocol,
        "role": "vam",
        "nonce": nonce,
        "ts": ts,
        "proof": prove_token(token, f"{nonce}.{ts}"),
    }


# --- token generation -----------------------------------------------------------------------------


def test_generate_token_is_at_least_128_bits_and_url_safe() -> None:
    tok = generate_token()
    raw = base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4))
    assert len(raw) >= 16
    assert tok.strip() == tok and " " not in tok


def test_generate_token_is_unique() -> None:
    assert len({generate_token() for _ in range(64)}) == 64


# --- proof primitives -----------------------------------------------------------------------------


def test_prove_and_verify_round_trip() -> None:
    tok, challenge = generate_token(), generate_nonce()
    assert verify_proof(tok, challenge, prove_token(tok, challenge))


def test_verify_proof_rejects_wrong_token_challenge_or_proof() -> None:
    tok, challenge = generate_token(), generate_nonce()
    good = prove_token(tok, challenge)
    assert not verify_proof(generate_token(), challenge, good)
    assert not verify_proof(tok, generate_nonce(), good)
    assert not verify_proof(tok, challenge, "deadbeef")
    assert not verify_proof(tok, challenge, "")


# --- stateless handshake crypto (verify_handshake) ------------------------------------------------


def test_handshake_proof_path_authenticates() -> None:
    tok = generate_token()
    res = verify_handshake(_proof_handshake(tok), expected_token=tok, expected_protocol=PROTOCOL)
    assert res.ok and res.role == "vam" and res.reason is None


def test_handshake_refuses_a_direct_token() -> None:
    # Token on the wire, no replay resistance: never a credential (pre-release cleanup A, D6).
    tok = generate_token()
    payload = {"protocol": PROTOCOL, "role": "vam", "token": tok}
    assert not verify_handshake(payload, expected_token=tok, expected_protocol=PROTOCOL).ok


def test_handshake_rejects_forged_proof() -> None:
    tok = generate_token()
    nonce, ts = generate_nonce(), str(NOW)
    payload = {
        "protocol": PROTOCOL,
        "role": "vam",
        "nonce": nonce,
        "ts": ts,
        "proof": prove_token(generate_token(), f"{nonce}.{ts}"),
    }
    assert not verify_handshake(payload, expected_token=tok, expected_protocol=PROTOCOL).ok


def test_handshake_fails_closed_when_hub_token_not_provisioned() -> None:
    # A proof made with the empty token: what an unprovisioned hub would otherwise accept.
    res = verify_handshake(_proof_handshake(""), expected_token="", expected_protocol=PROTOCOL)
    assert not res.ok and res.reason == "hub token not provisioned"


def test_handshake_rejects_protocol_and_role_mismatch() -> None:
    tok = generate_token()
    assert not verify_handshake(
        _proof_handshake(tok, protocol="999"), expected_token=tok, expected_protocol=PROTOCOL
    ).ok
    bad_role = {**_proof_handshake(tok), "role": "attacker"}
    assert not verify_handshake(bad_role, expected_token=tok, expected_protocol=PROTOCOL).ok


def test_handshake_rejects_missing_credential() -> None:
    tok = generate_token()
    res = verify_handshake(
        {"protocol": PROTOCOL, "role": "vam"}, expected_token=tok, expected_protocol=PROTOCOL
    )
    assert not res.ok


def test_handshake_never_raises_on_hostile_payload() -> None:
    tok = generate_token()
    for payload in (
        {},
        {"protocol": 1, "role": "vam", "token": tok},
        {"protocol": PROTOCOL, "role": ["vam"], "token": tok},
        {"protocol": PROTOCOL, "role": "vam", "token": 123},
        {"protocol": PROTOCOL, "role": "vam", "nonce": 5, "ts": "1", "proof": "x"},
        {"protocol": PROTOCOL, "role": "vam", "nonce": "n", "proof": "x"},  # ts missing -> mistyped
    ):
        res = verify_handshake(payload, expected_token=tok, expected_protocol=PROTOCOL)
        assert not res.ok


# --- anti-replay (HandshakeVerifier) --------------------------------------------------------------


def test_verifier_accepts_a_fresh_proof() -> None:
    tok = generate_token()
    v = HandshakeVerifier(tok, PROTOCOL, clock=lambda: NOW)
    assert v.verify(_proof_handshake(tok)).ok


def test_verifier_rejects_a_replayed_nonce() -> None:
    tok = generate_token()
    v = HandshakeVerifier(tok, PROTOCOL, clock=lambda: NOW)
    frame = _proof_handshake(tok)
    assert v.verify(frame).ok
    replay = v.verify(frame)  # identical frame again
    assert not replay.ok and replay.reason == "replayed nonce"


def test_verifier_rejects_a_stale_timestamp() -> None:
    tok = generate_token()
    v = HandshakeVerifier(tok, PROTOCOL, max_age_s=30.0, clock=lambda: NOW)
    stale = _proof_handshake(tok, ts=str(NOW - 120.0))
    res = v.verify(stale)
    assert not res.ok and res.reason == "stale or invalid timestamp"


def test_verifier_prunes_expired_nonces_so_the_cache_does_not_grow() -> None:
    tok = generate_token()
    clock = {"t": NOW}
    v = HandshakeVerifier(tok, PROTOCOL, max_age_s=30.0, clock=lambda: clock["t"])
    assert v.verify(_proof_handshake(tok, ts=str(clock["t"]))).ok
    clock["t"] = NOW + 100.0  # well past the first nonce's expiry
    assert v.verify(_proof_handshake(tok, ts=str(clock["t"]))).ok
    assert len(v._seen) == 1  # the first (expired) nonce was pruned


def test_verifier_refuses_a_direct_token() -> None:
    tok = generate_token()
    payload = {"protocol": PROTOCOL, "role": "vam", "token": tok}
    assert not HandshakeVerifier(tok, PROTOCOL, clock=lambda: NOW).verify(payload).ok


# --- mutual auth (plugin <- hub) ------------------------------------------------------------------


def test_hub_ack_lets_the_plugin_authenticate_the_hub() -> None:
    tok = generate_token()
    client_nonce = generate_nonce()
    ack = build_hub_ack(tok, client_nonce, protocol=PROTOCOL)
    assert ack["role"] == "hub" and ack["protocol"] == PROTOCOL
    assert verify_proof(tok, client_nonce, ack["proof"])
    assert not verify_proof(generate_token(), client_nonce, ack["proof"])


# --- Origin/Host allowlist (DNS-rebinding defense) ------------------------------------------------


def test_origin_allows_loopback_host_with_present_loopback_origin() -> None:
    for host in ("127.0.0.1:8760", "localhost:8760", "[::1]:8760"):
        assert check_http_origin({"Host": host, "Origin": "http://localhost:8760"}, port=8760).ok, (
            host
        )


def test_origin_rejects_foreign_or_missing_host() -> None:
    o = "http://localhost:8760"
    assert not check_http_origin({"Origin": o}, port=8760).ok  # missing Host
    assert not check_http_origin({"Host": "evil.com:8760", "Origin": o}, port=8760).ok
    assert not check_http_origin({"Host": "192.168.1.5:8760", "Origin": o}, port=8760).ok
    assert not check_http_origin({"Host": "127.0.0.1:9999", "Origin": o}, port=8760).ok  # port


def test_origin_null_or_absent_is_refused_by_default() -> None:
    assert not check_http_origin({"Host": "127.0.0.1:8760", "Origin": "null"}, port=8760).ok
    assert not check_http_origin({"Host": "127.0.0.1:8760"}, port=8760).ok  # absent Origin
    # A foreign present Origin is always refused.
    assert not check_http_origin(
        {"Host": "127.0.0.1:8760", "Origin": "http://evil.com"}, port=8760
    ).ok


def test_absent_origin_allowed_only_when_token_gated() -> None:
    # Non-browser MCP clients omit Origin; allowed only under allow_no_origin (caller checks token).
    assert check_http_origin({"Host": "127.0.0.1:8760"}, port=8760, allow_no_origin=True).ok
    # null (opaque) is refused even under allow_no_origin -- it is a browser signal, not absence.
    assert not check_http_origin(
        {"Host": "127.0.0.1:8760", "Origin": "null"}, port=8760, allow_no_origin=True
    ).ok


def test_origin_headers_are_case_insensitive() -> None:
    assert check_http_origin(
        {"host": "127.0.0.1:8760", "ORIGIN": "http://127.0.0.1:8760"}, port=8760
    ).ok


def test_authority_parser_rejects_malformed_forms() -> None:
    o = "http://localhost:8760"
    # bracketed IPv6 with trailing garbage must not slip through as a wildcard-port loopback.
    assert not check_http_origin({"Host": "[::1]evil", "Origin": o}, port=8760).ok
    assert not check_http_origin({"Host": "[::1]@evil.com", "Origin": o}, port=8760).ok
    # bare trailing colon (empty port) is not a wildcard.
    assert not check_http_origin({"Host": "127.0.0.1:", "Origin": o}, port=8760).ok


# --- bridge-info provisioning (zero-copy-paste channel) -------------------------------------------


def test_bridge_info_write_read_round_trip(tmp_path: Path) -> None:
    info = BridgeInfo(host="127.0.0.1", port=8760, token=generate_token(), protocol=PROTOCOL)
    path = write_bridge_info(tmp_path, info)
    assert path.exists()
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["token"] == info.token and int(doc["port"]) == 8760
    assert read_bridge_info(tmp_path) == info


def _grants(path: Path) -> list[str]:
    """The access entries icacls lists for ``path`` (its own spelling of each account)."""
    out = subprocess.run(
        ["icacls", str(path)], capture_output=True, text=True, check=True, timeout=30
    ).stdout
    first, *rest = out.split("\n\n")[0].splitlines()
    return [first[len(str(path)) :].strip(), *(line.strip() for line in rest)]


#: Who may still hold an entry the restriction does not remove: an EXPLICIT entry for the machine
#: itself (a CI runner's temp folder carries SYSTEM, Administrators and OWNER RIGHTS explicitly;
#: `/inheritance:r` drops only inherited ones). None of them is another ordinary user.
_MACHINE = {"nt authority\\system", "builtin\\administrators", "owner rights"}


def test_the_token_store_and_its_file_are_the_owners_alone(tmp_path: Path) -> None:
    # G-049 kept the Windows half of the owner-only rule (the POSIX chmod went with Linux and Mac):
    # inheritance cut, so the Users group a folder outside the profile grants is gone, and the
    # current user granted full control. Nothing inherited is left, and nobody but the user and
    # the machine itself.
    store = tmp_path / "claude_mcp"
    info = BridgeInfo(host="127.0.0.1", port=8760, token=generate_token(), protocol=PROTOCOL)
    path = write_bridge_info(store, info)
    user = os.environ["USERNAME"].casefold()
    for target in (store, path):
        grants = _grants(target)
        assert not [g for g in grants if "(I)" in g], grants  # no inherited entry survives
        accounts = [g.split(":", 1)[0].casefold() for g in grants]
        mine = [g for g, a in zip(grants, accounts, strict=True) if a.rsplit("\\", 1)[-1] == user]
        assert mine and all("F)" in g for g in mine), grants
        others = {a for a in accounts if a.rsplit("\\", 1)[-1] != user}
        assert others <= _MACHINE, grants


def test_the_folder_grant_is_inherited_by_what_is_made_inside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    def run(argv: list[str], **_kw: Any) -> Any:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("USERNAME", "someone")
    folder, file = tmp_path / "d", tmp_path / "f.json"
    folder.mkdir()
    file.write_text("{}", encoding="utf-8")
    auth_module.restrict_to_owner(folder)
    auth_module.restrict_to_owner(file)
    assert seen == [
        ["icacls", str(folder), "/inheritance:r", "/grant:r", "someone:(OI)(CI)F"],
        ["icacls", str(file), "/inheritance:r", "/grant:r", "someone:F"],
    ]


def test_read_bridge_info_fails_closed_on_malformed_file(tmp_path: Path) -> None:
    (tmp_path / "bridge_info.json").write_text("{ not json", encoding="utf-8")
    with pytest.raises(AuthError):
        read_bridge_info(tmp_path)
    with pytest.raises(AuthError):  # missing file
        read_bridge_info(tmp_path / "nope")


def test_provision_generates_a_fresh_token_and_persists_it(tmp_path: Path) -> None:
    a = provision(tmp_path, host="127.0.0.1", port=8760, protocol=PROTOCOL)
    b = provision(tmp_path, host="127.0.0.1", port=8760, protocol=PROTOCOL)
    assert a.token != b.token  # fresh per hub start
    assert read_bridge_info(_store(tmp_path)) == b


def _store(vam_root: Path) -> Path:
    from vam_mcp.paths import hub_store_dir

    return hub_store_dir(vam_root)


# --- the PLUGIN's actual handshake (P1-32) --------------------------------------------------------
# Measured live 2026-07-28: the plugin sent `{protocol, token, role}` and `run_hub` refused every
# dial-in with "no valid credential (proof required)". These pin BOTH halves of the fix -- the shape
# the plugin now emits must be accepted, and the shape it used to emit must still be refused.

#: The same vector `tests/csharp/HandshakeProofTests.cs` asserts, so a divergence between the two
#: implementations breaks a test rather than silently breaking the link on a user's machine.
VECTOR_TOKEN = "vam-mcp-test-token"
VECTOR_NONCE = "Zm9vYmFy"
VECTOR_TS = "1753660800.0"
VECTOR_PROOF = "0308ed0f3d5e029ce18a6da6e60a0b2b8da09abcdc613f1c5b87c09db88b7733"


def test_the_cross_language_proof_vector_is_stable() -> None:
    assert prove_token(VECTOR_TOKEN, f"{VECTOR_NONCE}.{VECTOR_TS}") == VECTOR_PROOF


def test_the_verifier_accepts_the_payload_the_PLUGIN_now_builds() -> None:
    tok = generate_token()
    ts = f"{NOW:.3f}"  # the plugin formats "F3" invariantly
    nonce = "9f86d081884c7d659a2feaa0c55ad015"  # 16 random bytes, hex -- the plugin's shape
    # Written key-for-key as `BuildHandshake` emits it, NOT via a helper, so that a change to the
    # plugin's key set makes this test fail instead of quietly passing on a helper's older shape.
    payload = {
        "protocol": PROTOCOL,
        "role": "vam",
        "nonce": nonce,
        "ts": ts,
        "proof": prove_token(tok, f"{nonce}.{ts}"),
    }
    v = HandshakeVerifier(tok, PROTOCOL, clock=lambda: NOW)
    assert v.verify(payload).ok


def test_the_payload_the_plugin_USED_to_send_is_still_refused() -> None:
    tok = generate_token()
    v = HandshakeVerifier(tok, PROTOCOL, clock=lambda: NOW)
    res = v.verify({"protocol": PROTOCOL, "role": "vam", "token": tok})
    assert not res.ok
    # The exact reason observed in the live hub log, so the record stays legible.
    assert res.reason == "no valid credential (proof required)"


# --- the hub's ACK, as the PLUGIN verifies it (P1-33) ---------------------------------------------
# The plugin now refuses to dispatch anything until the hub proves token knowledge over the nonce
# the PLUGIN minted. These pin the ack's shape and value from this side, so a change here breaks a
# test instead of silently dropping every link on a user's machine.

#: The same vector `tests/csharp/HubTrustTests.cs` asserts.
ACK_CLIENT_NONCE = "9f86d081884c7d659a2feaa0c55ad015"
ACK_PROOF = "784e30b1acc331dc5004c192fb874619d0cc932d853e9b1fb9c2c0ba260b7cb9"


def test_the_hub_ack_vector_is_stable() -> None:
    ack = build_hub_ack(VECTOR_TOKEN, ACK_CLIENT_NONCE, protocol=PROTOCOL)
    assert ack["proof"] == ACK_PROOF
    # The plugin checks role and protocol before the proof, so their VALUES are load-bearing.
    assert ack["role"] == "hub"
    assert ack["protocol"] == PROTOCOL


def test_the_hub_ack_proves_over_the_CLIENT_nonce_not_its_own() -> None:
    # If the hub proved over its own fresh nonce instead, the ack would be replayable: the plugin
    # picking the challenge is the entire reason a recorded ack is worthless.
    ack = build_hub_ack(VECTOR_TOKEN, ACK_CLIENT_NONCE, protocol=PROTOCOL)
    assert ack["proof"] == prove_token(VECTOR_TOKEN, ACK_CLIENT_NONCE)
    assert ack["proof"] != prove_token(VECTOR_TOKEN, ack["nonce"])
