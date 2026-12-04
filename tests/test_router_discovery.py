"""P3-16 wiring: the two discovery tools on the router's transport-free branch.

The properties worth testing here are NOT "does find return items" -- test_content_index.py covers
the index. They are the wiring claims:

  * it works with VaM CLOSED (no transport call at all),
  * the scan root comes from the write scope and NEVER from a tool argument,
  * a hit carries the needsMount bit, which is what decides whether a wear works,
  * the published description tells an agent this tool is where a package uid comes from.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.core_tools import CoreDispatcher
from vam_mcp.models import ProviderKind
from vam_mcp.op_queue import SerialOpQueue
from vam_mcp.paths import WriteScope
from vam_mcp.policy import PolicyEngine
from vam_mcp.registry import ProviderRegistry
from vam_mcp.router import HubRouter, HubToolError, hub_tool_definitions
from vam_mcp.testing import MockVamTransport
from vam_mcp.trust import TrustStore

CLOTHING = "Custom/Clothing/Female/AmineKunai/Vanel Dress/Vanel Dress.vam"
HAIR = "Custom/Hair/Female/vs1/Olivia/Olivia.vam"


def make_var(path: Path, entries: dict[str, str], meta: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("meta.json", json.dumps(meta))
        for name, body in entries.items():
            archive.writestr(name, body)


class ExplodingTransport(MockVamTransport):
    """Any use of the bridge is a FAILURE for these tools.

    A discovery tool that quietly needed VaM running would pass a test that merely checked its
    return value, and then fail for every user whose game is closed -- which is the normal case
    when planning a scene.
    """

    async def call(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("discovery must not touch the transport")


@pytest.fixture
def vam_root(tmp_path: Path) -> Path:
    root = tmp_path / "VaM"
    make_var(
        root / "AddonPackages" / "Enabled.Pack.1.var",
        {CLOTHING: "x"},
        {"creatorName": "AmineKunai", "licenseType": "CC BY"},
    )
    make_var(root / "AllPackages" / "Disabled.Pack.2.var", {HAIR: "x"}, {"creatorName": "vs1"})
    (root / "Saves").mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture
def router(vam_root: Path) -> HubRouter:
    registry = ProviderRegistry()
    registry.register("core", ProviderKind.CORE, [])
    dispatcher = CoreDispatcher(
        transport=ExplodingTransport(),
        queue=SerialOpQueue(),
        policy=PolicyEngine(),
        now=lambda: 1000.0,
        registry=registry,
        trust=TrustStore(),
        write_scope=WriteScope(vam_root=vam_root),
    )
    return HubRouter(dispatcher, registry)


async def call(router: HubRouter, name: str, args: dict[str, Any]) -> Any:
    return await router.route("p", "c", name, args)


class TestFindContent:
    @pytest.mark.asyncio
    async def test_it_works_with_VaM_CLOSED(self, router: HubRouter) -> None:
        # The transport raises on any use, so reaching a result at all proves this is headless.
        out = await call(router, "vam_find_content", {"kind": "clothing"})
        assert out["total"] == 1
        assert out["items"][0]["name"] == "Vanel Dress"

    @pytest.mark.asyncio
    async def test_a_hit_carries_a_ref_that_wear_item_accepts(self, router: HubRouter) -> None:
        out = await call(router, "vam_find_content", {"keyword": "vanel"})
        ref = out["items"][0]["ref"]
        assert ref == f"Enabled.Pack.1:/{CLOTHING}"
        # Shaped like the argument wear_item takes: "<package uid>:/<path inside it>".
        assert ref.split(":/")[0] == "Enabled.Pack.1"

    @pytest.mark.asyncio
    async def test_keyword_narrows_the_results(self, router: HubRouter) -> None:
        # Review of the argument rename (I5): a hub reading the wrong argument name ignored the
        # narrowing, and a one-item library could not tell. A keyword nothing matches finds
        # nothing; the same search without it finds the item.
        assert (await call(router, "vam_find_content", {"kind": "clothing"}))["total"] == 1
        miss = await call(router, "vam_find_content", {"kind": "clothing", "keyword": "zzz-none"})
        assert miss["total"] == 0 and miss["items"] == []

    @pytest.mark.asyncio
    async def test_it_reports_needsMount_per_hit(self, router: HubRouter) -> None:
        # The bit that decides whether a wear works or silently drops. Per hit, so a caller never
        # needs a second call to learn it.
        clothing = await call(router, "vam_find_content", {"kind": "clothing"})
        hair = await call(router, "vam_find_content", {"kind": "hair"})
        assert clothing["items"][0]["needsMount"] is False  # AddonPackages
        assert hair["items"][0]["needsMount"] is True  # AllPackages

    @pytest.mark.asyncio
    async def test_it_reports_the_PRE_PAGE_total(self, router: HubRouter) -> None:
        out = await call(router, "vam_find_content", {"limit": 1})
        assert out["total"] == 2
        assert out["returned"] == 1

    @pytest.mark.asyncio
    async def test_no_tool_argument_can_redirect_the_SCAN(self, router: HubRouter) -> None:
        # SECURITY: the roots are derived from the write scope. The schema has no path argument at
        # all, so this is enforced by construction -- assert the schema stays that way, because a
        # later "convenience" root/path argument would turn discovery into an arbitrary disk read.
        schema = next(
            d.input_schema for d in hub_tool_definitions() if d.name == "vam_find_content"
        )
        assert schema["additionalProperties"] is False
        forbidden = {"root", "path", "dir", "directory", "vamRoot", "vam_root"}
        assert not forbidden & set(schema["properties"])

    @pytest.mark.asyncio
    async def test_it_REFUSES_without_a_configured_root(self, vam_root: Path) -> None:
        # Rather than guessing at a default install path -- guessing would either read the wrong
        # library or, worse, some unrelated directory.
        registry = ProviderRegistry()
        registry.register("core", ProviderKind.CORE, [])
        dispatcher = CoreDispatcher(
            transport=ExplodingTransport(),
            queue=SerialOpQueue(),
            policy=PolicyEngine(),
            now=lambda: 1000.0,
            registry=registry,
            trust=TrustStore(),
            write_scope=None,
        )
        with pytest.raises(HubToolError, match="VaM root"):
            await HubRouter(dispatcher, registry).route("p", "c", "vam_find_content", {})

    @pytest.mark.asyncio
    async def test_the_index_is_reused_across_calls(self, router: HubRouter) -> None:
        # A cold scan of a real library takes about a minute; rescanning per call would make the
        # tool unusable. Proven by DELETING the packages after the first call.
        first = await call(router, "vam_find_content", {})
        for var in (router.dispatcher.write_scope.vam_root).rglob("*.var"):  # type: ignore[union-attr]
            var.unlink()
        second = await call(router, "vam_find_content", {})
        assert first["total"] == second["total"] == 2

    @pytest.mark.asyncio
    async def test_refresh_RE_SCANS(self, router: HubRouter) -> None:
        # The other half: a cache with no way to invalidate it would go stale the moment the user
        # installs something, with no way back short of restarting the hub.
        await call(router, "vam_find_content", {})
        for var in (router.dispatcher.write_scope.vam_root).rglob("*.var"):  # type: ignore[union-attr]
            var.unlink()
        refreshed = await call(router, "vam_find_content", {"refresh": True})
        assert refreshed["total"] == 0


class TestDescribePackage:
    @pytest.mark.asyncio
    async def test_it_describes_metadata_and_contents(self, router: HubRouter) -> None:
        out = await call(router, "vam_describe_package", {"package": "Enabled.Pack.1"})
        assert out["creator"] == "AmineKunai"
        assert out["license"] == "CC BY"
        assert out["needsMount"] is False
        assert out["counts"] == {"clothing": 1}

    @pytest.mark.asyncio
    async def test_a_versionless_name_resolves(self, router: HubRouter) -> None:
        out = await call(router, "vam_describe_package", {"package": "Disabled.Pack"})
        assert out["package"] == "Disabled.Pack.2"
        assert out["needsMount"] is True

    @pytest.mark.asyncio
    async def test_an_unknown_package_says_what_to_do_next(self, router: HubRouter) -> None:
        # An error that names the recovery path, rather than one that just says no.
        with pytest.raises(HubToolError, match="vam_find_content"):
            await call(router, "vam_describe_package", {"package": "No.Such.Package"})


class TestPublishedSurface:
    def test_both_tools_are_PUBLISHED(self) -> None:
        names = {d.name for d in hub_tool_definitions()}
        assert {"vam_find_content", "vam_describe_package"} <= names

    def test_find_contents_description_says_it_is_the_STARTING_POINT(self) -> None:
        # The agent-facing contract. If the description does not say a uid comes from here, an
        # agent has no reason to call it before wearing an item -- which is the exact gap P3-16
        # exists to close, and a generic "Hub meta-tool: vam_find_content" would not close it.
        # (Task 10 step 7: wear_item is now vam_core_wear, mode item.)
        definition = next(d for d in hub_tool_definitions() if d.name == "vam_find_content")
        text = definition.description.lower()
        assert "vam_core_wear" in text or "mount_package" in text
        assert "ref" in text
        assert "closed" in text  # it works without the game running


class TestCameraAutoResetIsDocumented:
    """P3-26: the camera undoes itself by default, and that must be SAID, not inferred.

    `auto_reset` defaults to True, so the pre-op view is restored the moment the call returns and a
    screenshot taken afterwards shows the OLD view. The camera op still reports visibility for the
    position it briefly held, so the response looks like a success either way.

    This cost two full live runs of the P3-16 acceptance. The second one placed the camera, verified
    "2 of 3 ankle keypoints visible", and then photographed the original torso framing, in which no
    heel could ever appear -- a guard certifying a view that no longer existed. The default itself
    is right (it stops an agent leaving the user's view yanked somewhere else); being SILENT about
    it is the defect, and a description is a contract an agent reads rather than derives.
    """

    def test_the_description_warns_that_the_view_is_RESTORED_by_default(self) -> None:
        camera = next(d for d in hub_tool_definitions() if d.name == "vam_core_camera")
        text = camera.description.lower()
        assert "auto_reset" in text, camera.description
        assert "restored" in text, camera.description
        # ...and specifically that a SCREENSHOT is the thing this breaks, which is the workflow an
        # agent actually reaches for.
        assert "screenshot" in text, camera.description

    def test_the_auto_reset_ARGUMENT_states_its_default(self) -> None:
        # The tool description is easy to skim past; an agent inspecting the argument must not be
        # left thinking this is opt-IN. The old text said only "Restore the pre-op view
        # afterwards", which reads exactly like a flag that is off unless you set it.
        camera = next(d for d in hub_tool_definitions() if d.name == "vam_core_camera")
        auto_reset = camera.input_schema["properties"]["auto_reset"]["description"].lower()
        assert "defaults to true" in auto_reset, auto_reset

    def test_the_description_has_no_dangling_fragment(self) -> None:
        # It read "...scores N named angles in ONE call. for a clear angle." -- a sentence fragment
        # left by an earlier edit, shipped in the published surface an agent reads.
        camera = next(d for d in hub_tool_definitions() if d.name == "vam_core_camera")
        assert ". for a clear angle" not in camera.description
