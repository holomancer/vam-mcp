# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-037 item 5, the hub half of the batch mount: `packages` is validated before VaM hears
anything, each package meets the deny list as its own target, and the hub fills in a whole-batch
`timeout` it then waits out (its deadline must outlast the bridge's)."""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_core_tools import _counting, _make, _run
from vam_mcp.core_tools import CORE_TOOLS, CoreToolError, _write_target, validate_args
from vam_mcp.errors import OP_DEADLINE_MARGIN_SECONDS
from vam_mcp.policy import PolicyEngine, TargetDenyList, WriteTarget
from vam_mcp.testing import MockVamTransport
from vam_mcp.transport import VamResponse

MOUNT = "vam_core_mount_package"


def test_mount_packages_must_be_a_list_of_strings() -> None:
    for bad in ("A.B.1", [1, 2], ["A.B.1", ""], [None], {"a": 1}):
        with pytest.raises(CoreToolError, match="packages"):
            validate_args(MOUNT, {"packages": bad})


def test_mount_package_and_packages_together_is_refused() -> None:
    with pytest.raises(CoreToolError, match="one of"):
        validate_args(MOUNT, {"package": "A.B.1", "packages": ["C.D.1"]})


def test_mount_needs_package_or_packages() -> None:
    with pytest.raises(CoreToolError, match="one of"):
        validate_args(MOUNT, {})


def test_verify_item_and_kind_are_single_package_arguments() -> None:
    for extra in ({"verifyItem": "A.B.1:/Custom/x.vam"}, {"kind": "hair"}):
        with pytest.raises(CoreToolError, match="one package"):
            validate_args(MOUNT, {"packages": ["A.B.1"], **extra})


def test_a_batch_longer_than_32_is_refused() -> None:
    with pytest.raises(CoreToolError, match="32"):
        validate_args(MOUNT, {"packages": [f"A.P{i}.1" for i in range(33)]})
    validate_args(MOUNT, {"packages": [f"A.P{i}.1" for i in range(32)]})


def test_an_empty_list_is_the_resync_call() -> None:
    validate_args(MOUNT, {"packages": []})


def test_the_single_package_target_is_unchanged() -> None:
    target = _write_target(CORE_TOOLS[MOUNT], {"package": "Creator.Pack.1"})
    assert target == WriteTarget(storable="Creator.Pack.1", param="mount_package")


async def test_batch_mount_fills_a_timeout_the_hub_waits_out() -> None:
    t = MockVamTransport()
    calls = _counting(t, "mount_package", content={"status": "mounted", "packages": []})
    disp, queue = _make(t)
    res = await _run(disp.dispatch("p", "c", MOUNT, {"packages": ["A.B.1", "C.D.2"]}), queue)
    assert res.ok, res.error
    assert calls[0]["timeout"] == 16.0  # 8 s per package
    assert calls[0]["packages"] == ["A.B.1", "C.D.2"]


async def test_a_long_batch_default_is_capped_at_60() -> None:
    t = MockVamTransport()
    calls = _counting(t, "mount_package", content={"status": "mounted", "packages": []})
    disp, queue = _make(t)
    await _run(disp.dispatch("p", "c", MOUNT, {"packages": [f"A.P{i}.1" for i in range(9)]}), queue)
    assert calls[0]["timeout"] == 60.0


async def test_a_callers_batch_timeout_is_kept() -> None:
    t = MockVamTransport()
    calls = _counting(t, "mount_package", content={"status": "mounted", "packages": []})
    disp, queue = _make(t)
    await _run(disp.dispatch("p", "c", MOUNT, {"packages": ["A.B.1"], "timeout": 3}), queue)
    assert calls[0]["timeout"] == 3


async def test_an_empty_batch_gets_one_packages_budget() -> None:
    t = MockVamTransport()
    calls = _counting(t, "mount_package", content={"status": "resynced", "packages": []})
    disp, queue = _make(t)
    await _run(disp.dispatch("p", "c", MOUNT, {"packages": []}), queue)
    assert calls[0]["timeout"] == 8.0


async def test_the_hub_waits_longer_than_the_batch_it_filled_in() -> None:
    seen: list[float | None] = []
    t = MockVamTransport()

    async def handler(args: dict[str, Any]) -> VamResponse:
        return VamResponse(ok=True, content={"status": "mounted"})

    t.on_call("mount_package", handler)
    original = t.call

    async def spy(
        tool: str, arguments: dict[str, Any], *, timeout: float | None = None
    ) -> VamResponse:
        seen.append(timeout)
        return await original(tool, arguments, timeout=timeout)

    t.call = spy  # type: ignore[method-assign]
    disp, queue = _make(t)
    await _run(disp.dispatch("p", "c", MOUNT, {"packages": ["A.B.1", "C.D.2", "E.F.3"]}), queue)
    assert seen and seen[0] is not None
    assert seen[0] >= 24.0 + OP_DEADLINE_MARGIN_SECONDS


class _DenyOne(TargetDenyList):
    def denies(self, target: WriteTarget) -> str | None:
        return "nope" if target.storable == "Bad.Pkg.1" else None


async def test_each_batch_package_meets_the_deny_list() -> None:
    t = MockVamTransport()
    calls = _counting(t, "mount_package", content={"status": "mounted"})
    disp, queue = _make(t, policy=PolicyEngine(deny_list=_DenyOne()))
    res = await _run(
        disp.dispatch("p", "c", MOUNT, {"packages": ["Good.Pkg.1", "Bad.Pkg.1"]}), queue
    )
    assert not res.ok
    assert res.category == "permission_denied"
    assert calls == []  # the WHOLE batch is refused before VaM hears any of it


def test_the_batch_limits_match_the_bridge() -> None:
    import re
    from pathlib import Path

    from vam_mcp.tools.content import MAX_MOUNT_BATCH, MOUNT_BATCH_PER_PACKAGE_S

    src = (Path(__file__).resolve().parents[1] / "bepinex" / "MountBatchOps.cs").read_text()
    assert re.search(r"const int MaxMountBatch = (\d+);", src).group(1) == str(MAX_MOUNT_BATCH)  # type: ignore[union-attr]
    per = re.search(r"const float MountBatchPerPackageSec = ([\d.]+)f;", src)
    assert per is not None and float(per.group(1)) == MOUNT_BATCH_PER_PACKAGE_S
    assert MAX_MOUNT_BATCH == 32
    assert MOUNT_BATCH_PER_PACKAGE_S == 8.0


async def test_a_content_path_meets_the_deny_list_as_its_package() -> None:
    # review M4: the bridge trims 'X:/path' to X, so the deny list must judge X.
    t = MockVamTransport()
    calls = _counting(t, "mount_package", content={"status": "mounted"})
    disp, queue = _make(t, policy=PolicyEngine(deny_list=_DenyOne()))
    res = await _run(
        disp.dispatch("p", "c", MOUNT, {"packages": ["Bad.Pkg.1:/Custom/Clothing/x.vam"]}), queue
    )
    assert res.category == "permission_denied"
    assert calls == []
    target = _write_target(CORE_TOOLS[MOUNT], {"package": "Bad.Pkg.1:/Custom/x.vam"})
    assert target is not None and target.storable == "Bad.Pkg.1"


async def test_a_mount_cannot_go_through_the_internal_batch_path() -> None:
    # review M4: dispatch_batch authorises per CALL and would miss a batch's packages.
    disp, queue = _make(MockVamTransport())
    try:
        with pytest.raises(CoreToolError, match="on its own"):
            await disp.dispatch_batch("p", "c", MOUNT, [{"package": "A.B.1"}, {"package": "C.D.1"}])
    finally:
        await queue.aclose()
