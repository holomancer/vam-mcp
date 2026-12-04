"""P4-11: the hub AUTHENTICATES the dial-in. It did not, for the whole life of the runtime.

`HandshakeVerifier` has existed since P1-07 with a full test suite and had NO production caller:
`run_hub` called `serve_vam` without one, which that function's own docstring names "the pre-auth
dev window". Any local process could connect to the loopback port, present itself as VaM, and
answer the agent's tool calls with whatever it liked. Loopback-only is not authentication -- it
narrows the attacker to something already running on the machine, which for a desktop app is
precisely the case worth defending.

WHAT THIS FILE TESTS, AND WHAT IT DOES NOT. The socket-level gate is already proven in
`tests/test_net.py`, which drives `serve_vam` with a verifier over a real connection and shows a
bad token gets no session. Re-staging that here would test the same thing twice. The gap was the
WIRING -- whether the runtime supplies a verifier at all -- so that is what these assert, by
capturing what `run_hub` actually hands to `serve_vam`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

import pytest

import vam_mcp.configure as configure
import vam_mcp.runtime as runtime
from vam_mcp.app import build_hub
from vam_mcp.auth import BridgeInfo, HandshakeVerifier, read_bridge_info, write_bridge_info
from vam_mcp.link import VamLink
from vam_mcp.paths import hub_store_dir
from vam_mcp.runtime import ENV_TOKEN, PROTOCOL_VERSION, token_from_env


class TestTheTokenIsOperatorConfigured:
    def test_it_reads_the_environment(self) -> None:
        assert token_from_env({ENV_TOKEN: "s3cret"}) == "s3cret"

    def test_whitespace_only_counts_as_UNSET(self) -> None:
        # Otherwise a stray space in a config file becomes a "token" of one space -- technically
        # set, effectively guessable.
        assert token_from_env({ENV_TOKEN: "   "}) == ""

    def test_unset_is_empty_so_the_hub_GENERATES_one(self) -> None:
        # Empty means generate-and-log, never "no auth": a token nobody configured must not turn
        # into a hub anybody can connect to.
        assert token_from_env({}) == ""


class TestTheProtocolConstantMatchesThePlugin:
    def test_it_matches_the_C_sharp_side(self) -> None:
        # The handshake compares protocol strings, so drift here is a link that silently refuses to
        # form. Read from the plugin SOURCE rather than restated, so a change there fails HERE.
        source = (Path(__file__).resolve().parent.parent / "bepinex" / "VamMcpBridge.cs").read_text(
            encoding="utf-8"
        )
        assert f'ProtocolVersion = "{PROTOCOL_VERSION}"' in source


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Capture what `run_hub` hands to `serve_vam`, then stop it before it touches stdio."""
    seen: dict[str, Any] = {}

    class FakeServer:
        def close(self) -> None: ...

        async def wait_closed(self) -> None: ...

    async def fake_serve_vam(handler: Any, **kwargs: Any) -> FakeServer:
        seen.update(kwargs)
        raise asyncio.CancelledError  # stop before the stdio server takes over the process

    monkeypatch.setattr(runtime, "serve_vam", fake_serve_vam)
    return seen


async def drive(captured: dict[str, Any], env: dict[str, str]) -> None:
    with pytest.raises(asyncio.CancelledError):
        await runtime.run_hub(env=env, port=0)


class TestTheRuntimeSuppliesAVerifier:
    async def test_it_passes_a_verifier_at_all(self, captured: dict[str, Any]) -> None:
        # THE DEFECT. Without this argument `serve_vam` runs its pre-auth path and every local
        # process is accepted as VaM.
        await drive(captured, {ENV_TOKEN: "configured-token"})

        assert isinstance(captured.get("verifier"), HandshakeVerifier)

    async def test_the_verifier_expects_the_OPERATORS_token(self, captured: dict[str, Any]) -> None:
        await drive(captured, {ENV_TOKEN: "configured-token"})

        assert captured["verifier"].expected_token == "configured-token"

    async def test_with_NO_configured_token_it_generates_a_strong_one(
        self, captured: dict[str, Any]
    ) -> None:
        # Not "no auth", and not a weak placeholder: an unconfigured hub still refuses an attacker
        # who does not know the generated value.
        await drive(captured, {})

        token = captured["verifier"].expected_token
        assert len(token) >= 24
        assert token.strip() == token

    async def test_two_runs_generate_DIFFERENT_tokens(self, captured: dict[str, Any]) -> None:
        # A constant fallback would be worse than none -- it would look authenticated while being
        # identical on every machine.
        await drive(captured, {})
        first = captured["verifier"].expected_token
        captured.clear()
        await drive(captured, {})

        assert captured["verifier"].expected_token != first

    async def test_the_verifier_pins_the_protocol(self, captured: dict[str, Any]) -> None:
        await drive(captured, {ENV_TOKEN: "t"})

        assert captured["verifier"].expected_protocol == PROTOCOL_VERSION

    async def test_the_DIRECT_token_path_stays_closed(self, captured: dict[str, Any]) -> None:
        # A plaintext token skips freshness and anti-replay, so a captured frame would replay
        # forever. The runtime's verifier refuses one, right token or not (D6).
        await drive(captured, {ENV_TOKEN: "t"})

        direct = {"protocol": PROTOCOL_VERSION, "role": "vam", "token": "t"}
        res = captured["verifier"].verify(direct)
        assert not res.ok and res.reason == "no valid credential (proof required)"


class TestALosingHubWritesNoToken:
    async def test_a_hub_that_cannot_bind_the_VaM_port_PROVISIONS_NOTHING(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # G-005 follow-up. When two sessions start together, two daemons race for the VaM port and
        # one loses. The bind IS the lock -- so a loser that wrote its token to disk first would
        # overwrite the WINNER's, VaM would present the loser's token, and the winner would refuse
        # the game. Nothing may be written to the install before the port is won.
        import errno

        async def port_taken(handler: Any, **kwargs: Any) -> Any:
            raise OSError(errno.EADDRINUSE, "address in use")

        monkeypatch.setattr(runtime, "serve_vam", port_taken)
        (tmp_path / "VaM_Data").mkdir()
        (tmp_path / "VaM.exe").write_bytes(b"")  # a real-looking root, or nothing would be tried
        env = {"VAM_MCP_VAM_ROOT": str(tmp_path), "VAM_MCP_SELF_PROVISION": "false"}

        with pytest.raises(OSError):
            await runtime.run_hub(env=env, port=0)

        assert not (tmp_path / "claude_mcp" / "bridge_info.json").exists()

    async def test_a_hub_that_cannot_bind_the_VaM_port_leaves_NO_TASK_behind(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # CI 2026-12-01 (3.11): the loser's op-queue worker was dropped while pending, so when the
        # garbage collector reached it the hub log got "ERROR asyncio: Task was destroyed". Whether
        # and when that line is printed depends on the collector; the task left running does not.
        import errno

        async def port_taken(handler: Any, **kwargs: Any) -> Any:
            raise OSError(errno.EADDRINUSE, "address in use")

        monkeypatch.setattr(runtime, "serve_vam", port_taken)
        before = asyncio.all_tasks()
        env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_SELF_PROVISION": "false"}
        with pytest.raises(OSError, match="address in use"):
            async with runtime.running_hub(env=env, port=0):
                pass

        assert asyncio.all_tasks() - before == set()

    async def test_a_start_CANCELLED_during_the_bind_leaves_no_task_behind(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Review of #301, Minor 3: a cancel is not an OSError, and it leaks the worker the same way.
        binding = asyncio.Event()

        async def never(handler: Any, **kwargs: Any) -> Any:
            binding.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(runtime, "serve_vam", never)
        before = asyncio.all_tasks()
        env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_SELF_PROVISION": "false"}
        starting = asyncio.ensure_future(runtime.running_hub(env=env, port=0).__aenter__())
        await asyncio.wait_for(binding.wait(), 10.0)
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starting

        assert asyncio.all_tasks() - before == set()

    @pytest.mark.parametrize("failing", ["_provision_token", "attach_coordination"])
    async def test_a_start_that_fails_AFTER_the_bind_closes_the_listener_and_leaves_no_task(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
    ) -> None:
        # G-053 (a): the `try` began only after provisioning and attach_coordination, so a raise
        # in either left the VaM port listening and the queue worker running.
        closed: list[str] = []

        class Listener:
            def close(self) -> None:
                closed.append("closed")

            async def wait_closed(self) -> None: ...

        async def bound(handler: Any, **kwargs: Any) -> Any:
            return Listener()

        def boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError(f"{failing} failed")

        monkeypatch.setattr(runtime, "serve_vam", bound)
        monkeypatch.setattr(runtime, failing, boom)
        before = asyncio.all_tasks()
        env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_SELF_PROVISION": "false"}
        with pytest.raises(RuntimeError, match=f"{failing} failed"):
            async with runtime.running_hub(env=env, port=0):
                pass

        assert closed == ["closed"]
        assert asyncio.all_tasks() - before == set()

    async def test_a_hub_that_cannot_bind_sends_no_pending_notice(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Review of #301, Minor 3: a tool-list notice still waiting out its window when the port is
        # lost must not fire from a hub that never started.
        import errno

        env = {"VAM_MCP_STATE_DIR": str(tmp_path), "VAM_MCP_SELF_PROVISION": "false"}
        app = build_hub(VamLink(), env=env)
        sent: list[str] = []

        async def broadcast() -> None:
            sent.append("notice")

        monkeypatch.setattr(app.notifier, "broadcast", broadcast)
        monkeypatch.setattr(app.notifier, "_coalesce_window", 0.05)

        async def port_taken(handler: Any, **kwargs: Any) -> Any:
            app.notifier.changed()
            assert app.notifier._timer is not None, "no notice was pending: the test proves nothing"
            raise OSError(errno.EADDRINUSE, "address in use")

        monkeypatch.setattr(runtime, "serve_vam", port_taken)
        with pytest.raises(OSError, match="address in use"):
            async with runtime.running_hub(env=env, port=0, app=app):
                pass
        await asyncio.sleep(0.3)
        assert sent == []


# --- a stale per-run carrier must never shadow this run's token (live, 2026-11-19) ---------------
# The plugin reads <root>/claude_mcp/bridge_info.json FIRST. A hub started without VAM_MCP_VAM_ROOT
# self-provisioned into VaM's BepInEx config, but left the carrier an EARLIER hub (one that had the
# root) wrote: VaM presented that run's token and every handshake was refused, for hours.
# Review of the first fix: the carrier is PER-RUN (it carries the hub's pid and goes when the hub
# exits), a stale one is removed wherever the hub may write, and a failed write removes it too.

ON = {"VAM_MCP_SELF_PROVISION": "true"}
OFF = {"VAM_MCP_SELF_PROVISION": "false"}


def _vam_root(tmp_path: Path) -> Path:
    (tmp_path / "VaM_Data").mkdir()
    (tmp_path / "VaM.exe").write_bytes(b"")
    return tmp_path


def _carrier(root: Path) -> Path:
    return hub_store_dir(root) / "bridge_info.json"


def _stale_carrier(root: Path, token: str = "OLD", pid: int | None = None) -> None:
    write_bridge_info(
        hub_store_dir(root),
        BridgeInfo(host="127.0.0.1", port=8760, token=token, protocol="1", pid=pid),
    )


def _carrier_token(root: Path) -> str:
    return read_bridge_info(hub_store_dir(root)).token


def _self_provisions(monkeypatch: pytest.MonkeyPatch, root: Path, reason: str) -> list[Any]:
    calls: list[Any] = []

    def fake(token: str, *, port: int, candidates: Any = None) -> configure.Provisioned:
        calls.append(candidates)
        return configure.Provisioned("could not" not in reason, root, reason)

    monkeypatch.setattr(configure, "self_provision", fake)
    return calls


def _never(monkeypatch: pytest.MonkeyPatch, what: str) -> None:
    def never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"{what} must not run here")

    monkeypatch.setattr(configure, "self_provision", never)


def _finds(monkeypatch: pytest.MonkeyPatch, root: Path | None) -> None:
    monkeypatch.setattr(
        configure, "resolve_vam_root", lambda env=None: configure.Detection(root, (), "test")
    )


def test_a_SELF_PROVISIONING_hub_refreshes_the_carrier_in_the_install_it_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _vam_root(tmp_path)
    _stale_carrier(root)
    _self_provisions(monkeypatch, root, "wrote the BepInEx config")

    prov = runtime._provision_token(ON, "NEW", 8760, generated=True)

    assert _carrier_token(root) == "NEW"
    assert prov.carrier == _carrier(root) and prov.cfg is not None


def test_the_carrier_names_the_hub_that_wrote_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _vam_root(tmp_path)
    _self_provisions(monkeypatch, root, "wrote the BepInEx config")
    runtime._provision_token(ON, "NEW", 8760, generated=True)
    assert read_bridge_info(hub_store_dir(root)).pid == os.getpid()


def test_a_hub_whose_CONFIG_could_not_be_written_still_refreshes_the_carrier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The plugin prefers the carrier, so the run stays coherent without the config.
    root = _vam_root(tmp_path)
    _stale_carrier(root)
    _self_provisions(monkeypatch, root, "could not write the BepInEx config")

    prov = runtime._provision_token(ON, "NEW", 8760, generated=True)

    assert _carrier_token(root) == "NEW" and prov.cfg is None


def test_a_PINNED_token_with_the_root_set_refreshes_the_carrier(tmp_path: Path) -> None:
    root = _vam_root(tmp_path)
    _stale_carrier(root)

    runtime._provision_token({"VAM_MCP_VAM_ROOT": str(root)}, "PINNED", 8760, generated=False)

    assert _carrier_token(root) == "PINNED"


def test_self_provisioning_switched_OFF_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _vam_root(tmp_path)
    _stale_carrier(root)
    _never(monkeypatch, "self_provision")

    prov = runtime._provision_token(OFF, "NEW", 8760, generated=True)

    assert _carrier_token(root) == "OLD" and "disabled" in prov.note


def test_a_pinned_token_without_a_root_WRITES_no_token_anywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _vam_root(tmp_path)
    _never(monkeypatch, "self_provision")
    _finds(monkeypatch, root)

    prov = runtime._provision_token(ON, "PINNED", 8760, generated=False)

    assert prov.carrier is None and prov.cfg is None and not _carrier(root).exists()


def test_a_pinned_token_REMOVES_a_stale_carrier_that_would_shadow_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review I1: a default run leaves a carrier; the user then pins a token in env and in VaM's
    # config, as the hub's own warning tells them to. That old carrier would win in the plugin.
    root = _vam_root(tmp_path)
    _stale_carrier(root, "GENERATED-EARLIER")
    _never(monkeypatch, "self_provision")
    _finds(monkeypatch, root)

    runtime._provision_token(ON, "PINNED", 8760, generated=False)

    assert not _carrier(root).exists()


def test_a_carrier_that_already_holds_the_pinned_token_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _vam_root(tmp_path)
    _stale_carrier(root, "PINNED")
    _finds(monkeypatch, root)

    runtime._provision_token(ON, "PINNED", 8760, generated=False)

    assert _carrier_token(root) == "PINNED"


def test_with_self_provisioning_OFF_a_stale_carrier_is_named_not_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    root = _vam_root(tmp_path)
    _stale_carrier(root, "GENERATED-EARLIER")
    _finds(monkeypatch, root)

    with caplog.at_level(logging.WARNING, logger="vam_mcp.runtime"):
        runtime._provision_token(OFF, "PINNED", 8760, generated=False)

    assert _carrier_token(root) == "GENERATED-EARLIER"
    assert str(_carrier(root)) in caplog.text


def test_a_carrier_a_LIVE_other_hub_owns_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    root = _vam_root(tmp_path)
    other = os.getppid()  # alive, and not this process
    _stale_carrier(root, "THEIRS", pid=other)
    _finds(monkeypatch, root)

    with caplog.at_level(logging.WARNING, logger="vam_mcp.runtime"):
        runtime._provision_token(ON, "PINNED", 8760, generated=False)

    assert _carrier_token(root) == "THEIRS" and str(other) in caplog.text


def test_a_FAILED_carrier_write_removes_the_stale_one_so_the_config_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review I2: the stale carrier would keep shadowing the config just written.
    root = _vam_root(tmp_path)
    _stale_carrier(root)
    _self_provisions(monkeypatch, root, "wrote the BepInEx config")

    def fails(store: Path, info: BridgeInfo) -> Path:
        raise OSError("sharing violation")

    monkeypatch.setattr(runtime, "write_bridge_info", fails)

    prov = runtime._provision_token(ON, "NEW", 8760, generated=True)

    assert prov.carrier is None and not _carrier(root).exists()
    assert prov.note.startswith("could not write")


def test_a_failed_write_whose_stale_carrier_cannot_go_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import vam_mcp.auth as auth

    root = _vam_root(tmp_path)
    _stale_carrier(root)
    _self_provisions(monkeypatch, root, "wrote the BepInEx config")

    def fails(store: Path, info: BridgeInfo) -> Path:
        raise OSError("sharing violation")

    def stuck(path: Path) -> None:
        raise OSError("in use")

    monkeypatch.setattr(runtime, "write_bridge_info", fails)
    monkeypatch.setattr(auth, "remove_owner_only_file", stuck)

    with caplog.at_level(logging.WARNING, logger="vam_mcp.runtime"):
        runtime._provision_token(ON, "NEW", 8760, generated=True)

    assert _carrier(root).exists() and str(_carrier(root)) in caplog.text


def test_a_NAMED_root_whose_carrier_cannot_be_written_falls_back_to_the_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Review I3: the old code self-provisioned whenever the carrier was not written.
    root = _vam_root(tmp_path)
    calls = _self_provisions(monkeypatch, root, "wrote the BepInEx config")

    def fails(store: Path, info: BridgeInfo) -> Path:
        raise OSError("read-only")

    monkeypatch.setattr(runtime, "write_bridge_info", fails)

    prov = runtime._provision_token(
        {"VAM_MCP_VAM_ROOT": str(root), **ON}, "NEW", 8760, generated=True
    )

    assert calls == [(root,)] and prov.cfg is not None


def test_the_hub_REMOVES_its_own_carrier_when_it_stops(tmp_path: Path) -> None:
    root = _vam_root(tmp_path)
    _stale_carrier(root, "MINE", pid=os.getpid())
    runtime._retire_own_carrier(_carrier(root), "MINE")
    assert not _carrier(root).exists()


@pytest.mark.parametrize(("token", "pid"), [("ANOTHER", None), ("MINE", 1)])
def test_a_carrier_that_is_no_longer_this_hubs_survives_its_stop(
    tmp_path: Path, token: str, pid: int | None
) -> None:
    root = _vam_root(tmp_path)
    _stale_carrier(root, token, pid=pid if pid is not None else os.getpid())
    runtime._retire_own_carrier(_carrier(root), "MINE")
    assert _carrier(root).exists()


async def test_the_runtime_hands_serve_vam_an_EXPLAINER_for_its_own_install(
    tmp_path: Path, captured: dict[str, Any]
) -> None:
    # G-030: the hub names WHICH token a refused proof was made with. The explainer has to look at
    # the install this hub serves, with this hub's token -- so the wiring is what is pinned here.
    from vam_mcp.auth import generate_nonce, prove_token

    root = _vam_root(tmp_path)
    _stale_carrier(root, "OLDER-HUB", pid=4242)
    await drive(captured, {ENV_TOKEN: "THIS-HUB", "VAM_MCP_VAM_ROOT": str(root)})
    nonce, ts = generate_nonce(), "1"
    payload = {"nonce": nonce, "ts": ts, "proof": prove_token("OLDER-HUB", f"{nonce}.{ts}")}

    detail = captured["explain_refusal"](payload)

    assert str(_carrier(root)) in detail and "not this hub's" in detail


@pytest.mark.parametrize("kind", ["no proof", "this hub's own proof"])
async def test_the_explainer_does_NOT_look_for_the_install_without_a_foreign_proof(
    tmp_path: Path, captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # Review M1: install detection can stat a dozen drives. A protocol or role refusal (or a local
    # process sending junk) must not pay for it -- before this change a refusal did no I/O at all.
    from vam_mcp.auth import generate_nonce, prove_token

    await drive(captured, {ENV_TOKEN: "THIS-HUB"})
    looked: list[object] = []
    monkeypatch.setattr(configure, "resolve_vam_root", lambda *a, **k: looked.append(a))
    nonce, ts = generate_nonce(), "1"
    payload: dict[str, object] = {"protocol": "9", "role": "vam"}
    if kind != "no proof":
        payload.update(nonce=nonce, ts=ts, proof=prove_token("THIS-HUB", f"{nonce}.{ts}"))

    assert captured["explain_refusal"](payload) == ""
    assert looked == []
