# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A refused handshake's sentence ends in ONE full stop, in the log and in vam_health.

The explanation (`explain_refused_proof`) is a sentence of its own, ending in a full stop, and both
log lines punctuate after it. Joined as they are, the first line would read `... on its next
retry.. While it repeats, ...`, and the repeat line `retry.; 3 refused since the last line`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.test_refusal_logging import FakeClock, _carrier, _install, _proof_with
from vam_mcp import net
from vam_mcp.link_diagnosis import RefusalLog, RefusalRecord, diagnose_link, explain_refused_proof
from vam_mcp.net import HandshakeRejected

DETAIL = (
    "Restart this hub to write its own token there; the plugin reads it again on its next retry."
)


@pytest.fixture
def refusals(monkeypatch: pytest.MonkeyPatch) -> RefusalLog:
    """A refusal log of its own, whose window has always passed: every refusal is logged."""
    log = RefusalLog(repeat_s=0.0, clock=FakeClock())
    monkeypatch.setattr(net, "REFUSALS", log)
    return log


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "VaM dial-in" in r.getMessage()]


def test_the_first_refusal_line_has_one_full_stop_after_the_explanation(
    refusals: RefusalLog, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="vam_mcp.net")
    net._note_refusal(
        HandshakeRejected("proof verification failed", peer_protocol="2"), DETAIL, "2"
    )
    (line,) = _lines(caplog)
    assert "retry.. " not in line, line
    assert "on its next retry. While it repeats" in line, line


def test_the_repeat_line_does_not_put_a_semicolon_after_the_full_stop(
    refusals: RefusalLog, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="vam_mcp.net")
    exc = HandshakeRejected("proof verification failed", peer_protocol="2")
    net._note_refusal(exc, DETAIL, "2")
    net._note_refusal(exc, DETAIL, "2")
    first, repeat = _lines(caplog)
    assert repeat.startswith("still rejecting"), repeat
    assert "retry.;" not in repeat, repeat
    assert "on its next retry; 1 refused since the last line" in repeat, repeat


def test_a_detail_without_a_full_stop_is_logged_as_it_is(
    refusals: RefusalLog, caplog: pytest.LogCaptureFixture
) -> None:
    # Only a duplicated full stop goes, never a word of the explanation.
    caplog.set_level(logging.WARNING, logger="vam_mcp.net")
    detail = "ends with no stop"
    net._note_refusal(HandshakeRejected("proof verification failed"), detail, "2")
    (line,) = _lines(caplog)
    assert f"-- {detail}. While it repeats" in line, line


def test_only_one_full_stop_is_taken_from_an_ellipsis(
    refusals: RefusalLog, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="vam_mcp.net")
    net._note_refusal(HandshakeRejected("proof verification failed"), "and so on...", "2")
    (line,) = _lines(caplog)
    assert "-- and so on... While it repeats" in line, line


def test_no_detail_leaves_no_dash_and_one_full_stop(
    refusals: RefusalLog, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="vam_mcp.net")
    net._note_refusal(HandshakeRejected("proof verification failed"), "", "2")
    (line,) = _lines(caplog)
    assert "this hub speaks 2). While it repeats" in line, line


# --- vam_health: one explanation of each kind ----------------------------------------------------


def _carrier_stale(tmp_path: Path) -> str:
    root = _install(tmp_path, cfg_token="cfg-token")
    _carrier(root, "older")
    return explain_refused_proof(_proof_with("older"), hub_token="hub", vam_root=root)


def _config_with_carrier(tmp_path: Path) -> str:
    root = _install(tmp_path, cfg_token="cfg-token")
    _carrier(root, "older")
    return explain_refused_proof(_proof_with("cfg-token"), hub_token="hub", vam_root=root)


def _config_no_carrier(tmp_path: Path) -> str:
    root = _install(tmp_path, cfg_token="cfg-token")
    return explain_refused_proof(_proof_with("cfg-token"), hub_token="hub", vam_root=root)


def _matches_nothing(tmp_path: Path) -> str:
    root = _install(tmp_path, cfg_token="cfg-token")
    _carrier(root, "hub")
    return explain_refused_proof(_proof_with("nobody"), hub_token="hub", vam_root=root)


@pytest.mark.parametrize(
    "explain", [_carrier_stale, _config_with_carrier, _config_no_carrier, _matches_nothing]
)
def test_vam_healths_action_never_doubles_a_full_stop(
    tmp_path: Path, explain: Callable[[Path], str]
) -> None:
    detail = explain(tmp_path)
    assert detail.endswith("."), detail  # a real explanation, so the check below can fail
    record = RefusalRecord(reason="proof verification failed", peer_protocol="2", detail=detail)
    action = diagnose_link(
        connected=False, vam_root=None, last_refusal=record, hub_protocol="2"
    ).action
    assert detail in action
    assert ".." not in action, action
    assert ".;" not in action, action
