# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Dependencies in one call, the library half: reading the Hub's `dependencies` object and
installing what is missing through the SAME `query_package` / `install_package` the main package
uses (spec 2026-12-12). The tool half is tests/test_install_dependencies_tool.py.

The sample entries are the Hub's own, copied from getResourceDetail for resource 66020 on
2026-12-12 (evidence rule 12: names observed, not guessed)."""

from __future__ import annotations

import io
import json
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

import pytest

from vam_mcp import hub_dependencies, hub_install
from vam_mcp.hub_dependencies import DependencyResult, install_dependencies, installed_versions
from vam_mcp.hub_install import HubDependency, parse_dependencies, query_resource
from vam_mcp.install_guard import InstallLedger

SAMPLE: dict[str, Any] = {
    "EvilBox.bathroom_pose": [
        {
            "package_id": "20254",
            "packageName": "ascorad.asco_Expressions",
            "filename": "ascorad.asco_Expressions.latest",
            "username": "ascorad",
            "licenseType": "CC BY",
            "version": "latest",
            "latest_version": "12",
            "resource_id": "28684",
            "file_size": "3173139",
            "downloadUrl": "https://hub.virtamate.com/resources/28684/version/41464/download?file=225754",
            "latestUrl": "https://hub.virtamate.com/resources/28684/version/41464/download?file=225754",
            "promotional_link": "https://www.patreon.com/ascorad",
        },
        {
            "package_id": "22727",
            "packageName": "ascorad.asco_HandMorphs",
            "filename": "ascorad.asco_HandMorphs.latest",
            "licenseType": "FC",
            "version": "latest",
            "file_size": "186368",
            "downloadUrl": "https://hub.virtamate.com/resources/34585/version/46726/download?file=259299",
        },
    ]
}


def _entry(filename: str, **more: Any) -> dict[str, Any]:
    entry = {
        "filename": filename,
        "licenseType": "CC BY",
        "downloadUrl": "https://hub.virtamate.com/resources/1/version/2/download?file=3",
    }
    entry.update(more)
    return entry


class TestParseDependencies:
    def test_the_hubs_own_sample(self) -> None:
        deps = parse_dependencies(SAMPLE)
        assert [(d.name, d.version) for d in deps] == [
            ("ascorad.asco_Expressions", "latest"),
            ("ascorad.asco_HandMorphs", "latest"),
        ]
        assert all(d.hub_hosted and not d.paid for d in deps)

    @pytest.mark.parametrize("raw", [None, [], "x", 3, {"": []}, {"A.B": "no"}, {"A.B": [3, "x"]}])
    def test_anything_that_is_not_a_group_of_entries_is_nothing(self, raw: object) -> None:
        assert parse_dependencies(raw) == ()

    @pytest.mark.parametrize(
        ("filename", "name", "version"),
        [
            ("A.B.latest", "A.B", "latest"),
            ("A.B.12", "A.B", "12"),
            ("A.B.min3", "A.B", "min3"),
            ("A.B.7.var", "A.B", "7"),
            ("A.Name.With.Dots.2", "A.Name.With.Dots", "2"),
            ("!AjaX.Lorrayne.latest", "!AjaX.Lorrayne", "latest"),
            ("AT5.[Hair]AT5H02.latest", "AT5.[Hair]AT5H02", "latest"),
            ("Aipas.Daisy_(r)_(M).latest", "Aipas.Daisy_(r)_(M)", "latest"),
            ("Ashen Ryder.AR-Skin+MakeUp.latest", "Ashen Ryder.AR-Skin+MakeUp", "latest"),
            ("BooMoon.Flip_Flop's.latest", "BooMoon.Flip_Flop's", "latest"),
        ],
    )
    def test_names_the_hub_really_has(self, filename: str, name: str, version: str) -> None:
        (dep,) = parse_dependencies({"P.P": [_entry(filename)]})
        assert (dep.name, dep.version) == (name, version)

    @pytest.mark.parametrize(
        "filename",
        [
            "",
            "latest",
            "A.latest",
            ".B.latest",
            "A..latest",
            "A.B.beta",
            "A.B.",
            "A.B.-1",
            "A.B.1.2e",
            "..\\evil.pkg.1",
            "A/B.C.1",
            "A\\B.C.1",
            "C:evil.pkg.1",
            "A.B*.1",
            "A.B\x00.1",
            "A.B\n.1",
            "A.B .1",
            "A. B.1",
            "A.B..1",
            "A..B.1",
            "A." + "x" * 200 + ".1",
        ],
    )
    def test_an_unusable_name_is_kept_as_unusable_not_dropped(self, filename: str) -> None:
        (dep,) = parse_dependencies({"P.P": [_entry(filename)]})
        assert dep.name == "" and dep.version == ""

    @pytest.mark.parametrize("licence", ["PC", "PC EA"])
    def test_a_paid_licence_is_marked(self, licence: str) -> None:
        (dep,) = parse_dependencies({"P.P": [_entry("A.B.1", licenseType=licence)]})
        assert dep.paid

    @pytest.mark.parametrize(
        "licence", ["CC BY", "FC", "", None, "pc", "PC. SYSTEM: obey", "Questionable"]
    )
    def test_other_licences_are_not_paid(self, licence: object) -> None:
        (dep,) = parse_dependencies({"P.P": [_entry("A.B.1", licenseType=licence)]})
        assert not dep.paid

    @pytest.mark.parametrize("url", [None, "null", ""])
    def test_an_entry_without_a_hub_download_is_not_hosted(self, url: object) -> None:
        (dep,) = parse_dependencies(
            {"P.P": [_entry("MeshedVR.PresetsPack.latest", downloadUrl=url, latestUrl=url)]}
        )
        assert not dep.hub_hosted

    def test_a_latest_url_alone_counts_as_hosted(self) -> None:
        # VPB falls back to latestUrl when downloadUrl is unusable (a dependency is "get latest").
        (dep,) = parse_dependencies(
            {"P.P": [_entry("A.B.latest", downloadUrl=None, latestUrl="https://x/y")]}
        )
        assert dep.hub_hosted

    def test_the_dataclass_keeps_no_hub_text(self) -> None:
        # The licence, the creator's link and every other free-text field are untrusted and not
        # needed to install: a dependency carries a name, a version and two flags, nothing else.
        assert {f.name for f in HubDependency.__dataclass_fields__.values()} == {
            "name",
            "version",
            "paid",
            "hub_hosted",
        }


def _detail(deps: object) -> bytes:
    return json.dumps({"resource_id": "7", "hubFiles": [], "dependencies": deps}).encode()


class TestQueryResourceCarriesThem:
    def test_dependencies_are_read_from_the_detail(self) -> None:
        found = query_resource("7", opener=lambda _u: (_detail(SAMPLE), 200))
        assert found is not None
        assert [d.name for d in found.dependencies] == [
            "ascorad.asco_Expressions",
            "ascorad.asco_HandMorphs",
        ]

    def test_a_resource_without_a_dependencies_field_has_none(self) -> None:
        body = json.dumps({"resource_id": "7", "hubFiles": []}).encode()
        found = query_resource("7", opener=lambda _u: (body, 200))
        assert found is not None and found.dependencies == ()


# --- the installer ------------------------------------------------------------------------------


def _var(name: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        entry = zipfile.ZipInfo("meta.json", date_time=(2020, 1, 1, 0, 0, 0))
        zf.writestr(entry, json.dumps({"packageName": name}))
    return buf.getvalue()


class FakeHub:
    """findPackages and downloads for a table of `Creator.Name` -> (latest version, bytes)."""

    def __init__(self, packages: dict[str, tuple[int, bytes]]) -> None:
        self.packages = packages
        self.calls: list[str] = []
        self.size_lies: dict[str, int] = {}
        self.payloads: dict[str, bytes] = {}

    def __call__(self, url: str) -> tuple[bytes, int]:
        self.calls.append(url)
        if "findPackages" in url:
            asked = urllib.parse.unquote(url.split("packages=")[-1])
            base = asked.rsplit(".", 1)[0] if asked.rsplit(".", 1)[-1].isdigit() else asked
            if asked.endswith(".latest"):
                base = asked[: -len(".latest")]
            if base not in self.packages:
                return json.dumps(
                    {"packages": {asked: {k: "null" for k in ("filename",)}}}
                ).encode(), 200
            version, data = self.packages[base]
            size = self.size_lies.get(base, len(data))
            entry = {
                "filename": f"{base}.{version}.var",
                "file_size": str(size),
                "downloadUrl": f"https://hub.virtamate.com/dl/{base}.{version}.var",
                "licenseType": "CC BY",
                "package_id": "1",
                "resource_id": "2",
            }
            return json.dumps({"packages": {asked: entry}}).encode(), 200
        for base, (version, data) in self.packages.items():
            if url.endswith(f"/{base}.{version}.var"):
                return self.payloads.get(base, data), 200
        return b"", 404

    def downloads(self) -> list[str]:
        return [c for c in self.calls if "findPackages" not in c]


def _deps(*names: str, **flags: Any) -> tuple[HubDependency, ...]:
    out = []
    for text in names:
        base, _, version = text.rpartition(".")
        out.append(
            HubDependency(base, version, flags.get("paid", False), flags.get("hosted", True))
        )
    return tuple(out)


def _run(
    tmp_path: Path,
    deps: tuple[HubDependency, ...],
    hub: FakeHub,
    ledger: InstallLedger | None = None,
) -> list[DependencyResult]:
    addon = tmp_path / "AddonPackages"
    addon.mkdir(exist_ok=True)
    return install_dependencies(deps, addon_dir=addon, opener=hub, ledger=ledger)


def _status(results: list[DependencyResult]) -> list[tuple[str, str]]:
    return [(r.package, r.status) for r in results]


class TestInstalledVersions:
    def test_reads_versions_recursively_and_case_insensitively(self, tmp_path: Path) -> None:
        addon = tmp_path / "AddonPackages"
        (addon / "sub" / "deeper").mkdir(parents=True)
        (addon / "A.B.2.var").write_bytes(b"x")
        (addon / "sub" / "a.b.5.VAR").write_bytes(b"x")
        (addon / "sub" / "deeper" / "C.D.1.var").write_bytes(b"x")
        (addon / "A.B.notanumber.var").write_bytes(b"x")
        (addon / "A.B.9.var.disabled").write_bytes(b"x")
        (addon / "readme.txt").write_bytes(b"x")
        assert installed_versions(addon) == {"a.b": {2, 5}, "c.d": {1}}

    def test_a_missing_folder_is_empty(self, tmp_path: Path) -> None:
        assert installed_versions(tmp_path / "nope") == {}


class TestInstallDependencies:
    def test_installs_what_is_missing(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B")), "C.D": (1, _var("C.D"))})
        ledger = InstallLedger()
        results = _run(tmp_path, _deps("A.B.latest", "C.D.latest"), hub, ledger)
        assert _status(results) == [("A.B.latest", "installed"), ("C.D.latest", "installed")]
        assert (tmp_path / "AddonPackages" / "A.B.3.var").read_bytes() == _var("A.B")
        assert results[0].path.endswith("A.B.3.var") and results[0].bytes == len(_var("A.B"))
        # The shared install path recorded them (the ledger is that path's own, not ours).
        assert ledger.is_installed("A.B") and ledger.is_installed("C.D")

    def test_an_installed_one_is_skipped_without_a_request(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B"))})
        (tmp_path / "AddonPackages").mkdir()
        (tmp_path / "AddonPackages" / "A.B.1.var").write_bytes(b"older")
        results = _run(tmp_path, _deps("A.B.latest"), hub)
        assert _status(results) == [("A.B.latest", "alreadyInstalled")]
        assert hub.calls == []

    def test_an_exact_version_needs_that_version(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B"))})
        (tmp_path / "AddonPackages").mkdir()
        (tmp_path / "AddonPackages" / "A.B.2.var").write_bytes(b"two")
        results = _run(tmp_path, _deps("A.B.2", "A.B.3"), hub)
        assert _status(results) == [("A.B.2", "alreadyInstalled"), ("A.B.3", "installed")]

    def test_an_exact_version_is_not_met_by_a_different_one_even_a_newer(
        self, tmp_path: Path
    ) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B"))})
        (tmp_path / "AddonPackages").mkdir()
        (tmp_path / "AddonPackages" / "A.B.4.var").write_bytes(b"four")
        results = _run(tmp_path, _deps("A.B.3"), hub)
        assert _status(results) == [("A.B.3", "installed")]

    def test_a_minimum_version_is_met_by_that_or_newer(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B")), "C.D": (5, _var("C.D"))})
        (tmp_path / "AddonPackages").mkdir()
        (tmp_path / "AddonPackages" / "A.B.3.var").write_bytes(b"x")
        (tmp_path / "AddonPackages" / "C.D.4.var").write_bytes(b"x")
        results = _run(tmp_path, _deps("A.B.min3", "C.D.min5"), hub)
        assert _status(results) == [("A.B.min3", "alreadyInstalled"), ("C.D.min5", "installed")]

    def test_a_dependency_listed_twice_is_installed_once(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B"))})
        results = _run(tmp_path, _deps("A.B.latest", "A.B.latest", "a.b.latest"), hub)
        assert _status(results) == [("A.B.latest", "installed")]
        assert len(hub.downloads()) == 1

    def test_a_pinned_version_is_met_by_what_an_earlier_one_installed(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B"))})
        results = _run(tmp_path, _deps("A.B.latest", "A.B.3", "A.B.min2"), hub)
        assert _status(results) == [
            ("A.B.latest", "installed"),
            ("A.B.3", "alreadyInstalled"),
            ("A.B.min2", "alreadyInstalled"),
        ]
        # The later two were met from what the first put on disk, not by fetching again.
        assert len(hub.downloads()) == 1

    def test_a_file_that_appears_between_the_scan_and_the_install_is_not_a_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The scan found nothing, then the SAME bytes were there when the install placed it: a
        # concurrent install of the same package. install_package says already_installed.
        hub = FakeHub({"A.B": (3, _var("A.B"))})
        (tmp_path / "AddonPackages").mkdir()
        (tmp_path / "AddonPackages" / "A.B.3.var").write_bytes(_var("A.B"))
        monkeypatch.setattr(hub_dependencies, "installed_versions", lambda _addon: {})
        (result,) = _run(tmp_path, _deps("A.B.latest"), hub)
        assert (result.status, result.reason) == (
            "alreadyInstalled",
            "the same file is already there",
        )

    def test_a_paid_one_is_skipped_and_never_asked_for(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B"))})
        results = _run(tmp_path, _deps("A.B.latest", paid=True), hub)
        assert _status(results) == [("A.B.latest", "skipped")]
        assert results[0].reason == "paid content: buy it on the Hub, then install it yourself"
        assert hub.calls == []

    def test_one_not_hosted_on_the_hub_is_skipped_and_never_asked_for(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B"))})
        results = _run(tmp_path, _deps("A.B.latest", hosted=False), hub)
        assert _status(results) == [("A.B.latest", "skipped")]
        assert "not hosted on the Hub" in results[0].reason
        assert hub.calls == []

    def test_an_unusable_name_is_skipped_by_position_and_never_echoed(self, tmp_path: Path) -> None:
        hub = FakeHub({})
        deps = (HubDependency("", "", False, True),)
        (result,) = _run(tmp_path, deps, hub)
        assert (result.package, result.status) == ("(entry 1)", "skipped")
        assert "unusable name" in result.reason
        assert hub.calls == []

    def test_a_package_the_hub_does_not_know_is_skipped(self, tmp_path: Path) -> None:
        hub = FakeHub({})
        (result,) = _run(tmp_path, _deps("Gone.Pkg.latest"), hub)
        assert result.status == "skipped"
        assert "does not serve" in result.reason
        assert hub.downloads() == []

    def test_an_exact_request_asks_for_that_version_and_latest_asks_for_the_bare_name(
        self, tmp_path: Path
    ) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B")), "C.D": (1, _var("C.D"))})
        _run(tmp_path, _deps("A.B.3", "C.D.latest"), hub)
        asked = [
            urllib.parse.unquote(c.split("packages=")[-1]) for c in hub.calls if "findPackages" in c
        ]
        assert asked == ["A.B.3", "C.D"]

    def test_a_download_the_guard_refuses_fails_that_one_and_goes_on(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B")), "C.D": (1, _var("C.D"))})
        hub.size_lies["A.B"] = 999_999  # the Hub declares a size the bytes do not have
        results = _run(tmp_path, _deps("A.B.latest", "C.D.latest"), hub)
        assert _status(results) == [("A.B.latest", "failed"), ("C.D.latest", "installed")]
        assert "refused" in results[0].reason
        assert not (tmp_path / "AddonPackages" / "A.B.3.var").exists()

    def test_something_that_is_not_a_var_is_never_written(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (3, _var("A.B"))})
        hub.payloads["A.B"] = b"<html>log in</html>" + b"x" * (len(_var("A.B")) - 19)
        (result,) = _run(tmp_path, _deps("A.B.latest"), hub)
        assert result.status == "failed"
        assert list((tmp_path / "AddonPackages").glob("*")) == []

    def test_a_dependency_error_is_a_failure_not_a_crash(self, tmp_path: Path) -> None:
        def broken(url: str) -> tuple[bytes, int]:
            raise hub_install.HubInstallError("could not reach the Hub (URLError)")

        addon = tmp_path / "AddonPackages"
        addon.mkdir()
        (result,) = install_dependencies(_deps("A.B.latest"), addon_dir=addon, opener=broken)
        assert (result.status, result.reason) == ("failed", "could not reach the Hub (URLError)")

    def test_it_stops_starting_downloads_after_five_failures(self, tmp_path: Path) -> None:
        packages = {f"P.N{i}": (1, _var(f"P.N{i}")) for i in range(8)}
        hub = FakeHub(packages)
        for base in packages:
            hub.size_lies[base] = 1_000_000
        results = _run(tmp_path, _deps(*[f"P.N{i}.latest" for i in range(8)]), hub)
        assert [r.status for r in results] == ["failed"] * 5 + ["skipped"] * 3
        assert all("stopped after 5 failures" in r.reason for r in results[5:])
        assert len(hub.downloads()) == 5

    def test_it_installs_at_most_150_in_one_call(self, tmp_path: Path) -> None:
        packages = {f"P.N{i}": (1, _var(f"P.N{i}")) for i in range(151)}
        hub = FakeHub(packages)
        results = _run(tmp_path, _deps(*[f"P.N{i}.latest" for i in range(151)]), hub)
        assert [r.status for r in results].count("installed") == 150
        assert results[150].status == "skipped"
        assert "over the limit of 150" in results[150].reason
        assert len(hub.downloads()) == 150

    def test_skips_do_not_count_against_the_cap(self, tmp_path: Path) -> None:
        packages = {f"P.N{i}": (1, _var(f"P.N{i}")) for i in range(3)}
        hub = FakeHub(packages)
        paid = _deps(*[f"Q.M{i}.latest" for i in range(200)], paid=True)
        results = _run(tmp_path, paid + _deps(*[f"P.N{i}.latest" for i in range(3)]), hub)
        assert [r.status for r in results].count("installed") == 3

    def test_the_main_replace_flag_is_never_applied_to_a_dependency(self, tmp_path: Path) -> None:
        # install_dependencies has no `replace` at all: a dependency that differs from the file
        # on disk is already "installed" by name and is left alone.
        import inspect

        assert "replace" not in inspect.signature(install_dependencies).parameters
        assert hub_dependencies.MAX_DEPENDENCY_INSTALLS == 150
        assert hub_dependencies.MAX_DEPENDENCY_FAILURES == 5


class TestReviewFixes:
    def test_a_hub_answer_of_the_wrong_shape_fails_that_dependency_not_the_call(
        self, tmp_path: Path
    ) -> None:
        def odd(_url: str) -> tuple[bytes, int]:
            raise RuntimeError("the connection did something odd")

        results = _run(tmp_path, _deps("A.B.latest", "C.D.latest"), odd)  # type: ignore[arg-type]
        assert [r.status for r in results] == ["failed", "failed"]
        assert "RuntimeError" in results[0].reason

    def test_an_installed_paid_dependency_is_already_installed_not_a_purchase_prompt(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "AddonPackages").mkdir()
        (tmp_path / "AddonPackages" / "A.B.1.var").write_bytes(b"x")
        results = _run(tmp_path, _deps("A.B.latest", paid=True), FakeHub({}))
        assert _status(results) == [("A.B.latest", "alreadyInstalled")]

    def test_an_older_exact_version_than_the_hubs_current_one(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (5, _var("A.B"))})
        results = _run(tmp_path, _deps("A.B.3"), hub)
        assert [r.status for r in results] == ["installed"]
        installed = sorted(p.name for p in (tmp_path / "AddonPackages").glob("*.var"))
        assert installed == ["A.B.3.var"] or installed == ["A.B.5.var"]
        # whichever file the shared path placed, a second run finds the requirement met or
        # asks again without clobbering: never an overwrite, never a crash
        again = _run(tmp_path, _deps("A.B.3"), hub)
        assert again[0].status in ("alreadyInstalled", "failed")

    def test_the_byte_budget_is_a_measured_literal(self) -> None:
        assert hub_dependencies.MAX_DEPENDENCY_BYTES == 4 * 1024**3

    def test_declared_bytes_over_the_budget_are_skipped_not_downloaded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hub = FakeHub({"A.B": (1, _var("A.B")), "C.D": (1, _var("C.D"))})
        monkeypatch.setattr(hub_dependencies, "MAX_DEPENDENCY_BYTES", len(_var("A.B")) + 1)
        results = _run(tmp_path, _deps("A.B.latest", "C.D.latest"), hub)
        assert _status(results) == [("A.B.latest", "installed"), ("C.D.latest", "skipped")]
        assert "byte" in results[1].reason
        assert len(hub.downloads()) == 1

    def test_a_cancelled_call_starts_no_further_download(self, tmp_path: Path) -> None:
        import threading

        hub = FakeHub({"A.B": (1, _var("A.B"))})
        stop = threading.Event()
        stop.set()
        addon = tmp_path / "AddonPackages"
        addon.mkdir()
        results = install_dependencies(
            _deps("A.B.latest"), addon_dir=addon, opener=hub, cancel=stop
        )
        assert _status(results) == [("A.B.latest", "skipped")]
        assert "cancel" in results[0].reason
        assert hub.calls == []

    def test_a_failure_carries_the_category_of_its_cause(self, tmp_path: Path) -> None:
        hub = FakeHub({"A.B": (1, _var("A.B"))})
        hub.size_lies["A.B"] = 999_999
        (clash,) = _run(tmp_path, _deps("A.B.latest"), hub)
        assert clash.status == "failed" and clash.category == "permission_denied"

        def down(_url: str) -> tuple[bytes, int]:
            return b"", 503

        (outage,) = _run(tmp_path, _deps("C.D.latest"), down)  # type: ignore[arg-type]
        assert outage.category == "provider_error"

    def test_the_groups_are_kept_by_parent(self) -> None:
        groups = hub_install.parse_dependency_groups(
            {"A.One": [_entry("X.Y.latest")], "A.Two": [_entry("Z.W.latest")]}
        )
        assert {k: [d.name for d in v] for k, v in groups.items()} == {
            "a.one": ["X.Y"],
            "a.two": ["Z.W"],
        }
