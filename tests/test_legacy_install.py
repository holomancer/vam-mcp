# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Older content installs (pre-launch spec, section 5): `.vac` scene bundles and loose archives.

Every archive here is built in the test, as a zip or as a folder, so each rule is pinned on the
shape that reaches it. Nothing is written until the whole archive has passed every check.
"""

from __future__ import annotations

import io
import itertools
import json
import os
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from vam_mcp import legacy_install as li
from vam_mcp.legacy_install import LegacyInstallError

SCENE = json.dumps({"atoms": [{"id": "Person", "storables": []}]})


def _var_bytes(creator: str = "A", name: str = "B") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        # A FIXED entry time: callers compare bytes from two separate calls.
        entry = zipfile.ZipInfo("meta.json", date_time=(2020, 1, 1, 0, 0, 0))
        zf.writestr(entry, json.dumps({"creatorName": creator, "packageName": name}))
    return buf.getvalue()


def test_the_var_fixture_is_the_same_bytes_on_every_call(monkeypatch: pytest.MonkeyPatch) -> None:
    # A flake (1 in ~37 runs, 2026-11-18): zipfile stamps an entry with the CURRENT time at
    # 2-second resolution, so two _var_bytes() calls straddling a boundary differed and the
    # installed-bytes comparison failed. The fixture pins its entry time instead.
    # Every read 3 s later than the last, never exhausted: another reader in between cannot hand
    # both builds the same tick (review), and the clock never runs backwards for anyone.
    ticks = itertools.count(1_700_000_000.0, 3.0)
    monkeypatch.setattr("zipfile.time.time", lambda: next(ticks))
    # With SOURCE_DATE_EPOCH set, zipfile ignores the clock and the test could not fail.
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    assert _var_bytes() == _var_bytes()


def _zip(tmp_path: Path, files: dict[str, bytes | str], name: str = "Thing.zip") -> Path:
    path = tmp_path / "in" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for entry, data in files.items():
            zf.writestr(entry, data)
    return path


def _folder(tmp_path: Path, files: dict[str, bytes | str], name: str = "Thing") -> Path:
    root = tmp_path / "in" / name
    for entry, data in files.items():
        target = root / entry
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data.encode() if isinstance(data, str) else data)
    return root


def _vam(tmp_path: Path) -> Path:
    root = tmp_path / "VaM"
    for sub in ("Custom", "Saves", "AddonPackages"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def _plan(source: Path) -> li.InstallPlan:
    with li.read_source(source, vam_root=source.parent) as entries:
        return li.plan_install(entries, name=source.name)


def _install(source: Path, vam: Path) -> li.LegacyOutcome:
    return li.install_archive(source, vam_root=vam)


def _written(vam: Path) -> list[str]:
    return sorted(
        p.relative_to(vam).as_posix()
        for p in vam.rglob("*")
        if p.is_file() and "vam_mcp" not in p.parts
    )


# --- classification -------------------------------------------------------------------------------


class TestClassification:
    def test_a_vac_is_a_scene_bundle(self, tmp_path: Path) -> None:
        src = _zip(tmp_path, {"Lady.json": SCENE, "skin.jpg": b"x"}, name="Lady.vac")
        assert _plan(src).kind == "scene_bundle"

    def test_a_scene_bundle_zip_is_a_scene_bundle(self, tmp_path: Path) -> None:
        src = _zip(tmp_path, {"Lady.json": SCENE, "skin.jpg": b"x"}, name="Lady.zip")
        assert _plan(src).kind == "scene_bundle"

    @pytest.mark.parametrize("make", [_zip, _folder])
    @pytest.mark.parametrize("wrapper", ["", "MyPack v2/"])
    def test_a_loose_tree_with_or_without_one_wrapper_is_loose(
        self,
        tmp_path: Path,
        make: Callable[[Path, dict[str, bytes | str]], Path],
        wrapper: str,
    ) -> None:
        src = make(tmp_path, {f"{wrapper}Custom/Clothing/Female/a/a.vam": "{}"})
        plan = _plan(src)
        assert plan.kind == "loose"
        assert [t for t, _e in plan.files] == ["Custom/Clothing/Female/a/a.vam"]

    def test_a_zip_holding_only_var_files_installs_each_through_the_var_lane(
        self, tmp_path: Path
    ) -> None:
        src = _zip(tmp_path, {"A.B.1.var": _var_bytes(), "C.D.2.var": _var_bytes("C", "D")})
        vam = _vam(tmp_path)
        out = _install(src, vam)
        assert out.plan.kind == "vars_only"
        assert sorted(out.vars) == ["A.B.1.var", "C.D.2.var"]
        assert (vam / "AddonPackages" / "A.B.1.var").read_bytes() == _var_bytes()

    def test_an_archive_with_none_of_these_is_refused_naming_what_was_found(
        self, tmp_path: Path
    ) -> None:
        src = _zip(tmp_path, {"readme.txt": "hi", "Stuff/thing.bin": b"x"})
        with pytest.raises(
            LegacyInstallError, match=r"1 file\(s\) at the top \(types: \.txt\) and 1 other"
        ):
            _plan(src)

    def test_a_var_saved_under_another_name_is_recognised_and_explained(
        self, tmp_path: Path
    ) -> None:
        src = _zip(tmp_path, {"meta.json": json.dumps({"creatorName": "A", "packageName": "B"})})
        with pytest.raises(LegacyInstallError, match=r"\.var package"):
            _plan(src)


# --- path safety: every reason refuses the whole archive and writes nothing ---------------------


BAD_NAMES = [
    ("/etc/passwd", "absolute"),
    ("\\Windows\\x.dll", "absolute"),
    ("C:/Windows/x.dll", "drive"),
    ("C:x.dll", "drive"),
    ("//server/share/x", "UNC"),
    ("Custom/../../x.jpg", "parent"),
    ("Custom/a.jpg:stream", "stream"),
    ("Custom/CON/x.jpg", "reserved"),
    ("Custom/aux.txt", "reserved"),
    ("Custom/PROGRA~1/x.jpg", "short"),
    ("Custom/trailing./x.jpg", "trailing"),
    ("Custom/space /x.jpg", "trailing"),
    ("Saves/vam_mcp/checkpoints/x.json", "vam_mcp"),
]


class TestPathSafety:
    @pytest.mark.parametrize(("bad", "why"), BAD_NAMES)
    def test_each_bad_entry_refuses_the_whole_archive(
        self, tmp_path: Path, bad: str, why: str
    ) -> None:
        src = tmp_path / "in" / "Bad.zip"
        src.parent.mkdir(parents=True)
        with zipfile.ZipFile(src, "w") as zf:
            zf.writestr("Custom/Clothing/ok.vam", "{}")
            info = zipfile.ZipInfo(bad)
            zf.writestr(info, b"x")
        vam = _vam(tmp_path)
        with pytest.raises(LegacyInstallError, match=why):
            _install(src, vam)
        assert _written(vam) == []

    def test_a_NUL_in_an_entry_name_is_refused(self) -> None:
        # Python's zipfile cuts a stored name at the first NUL, so this entry is built directly:
        # another zip reader (or a folder source on some systems) can still hand one over.
        entries = [li.ArchiveEntry("Custom/a\x00b.jpg", 1, False, lambda: io.BytesIO(b"x"))]
        with pytest.raises(LegacyInstallError, match="NUL"):
            li.plan_install(entries, name="Bad.zip")

    def test_a_link_entry_in_a_zip_is_refused(self, tmp_path: Path) -> None:
        src = tmp_path / "in" / "Link.zip"
        src.parent.mkdir(parents=True)
        with zipfile.ZipFile(src, "w") as zf:
            info = zipfile.ZipInfo("Custom/link.jpg")
            info.external_attr = 0o120777 << 16  # a symbolic link
            zf.writestr(info, "../../../outside")
        with pytest.raises(LegacyInstallError, match="link"):
            _install(src, _vam(tmp_path))

    def test_a_link_inside_a_folder_source_is_refused(self, tmp_path: Path) -> None:
        src = _folder(tmp_path, {"Custom/Clothing/a.vam": "{}"})
        outside = tmp_path / "outside"
        outside.mkdir()
        try:
            os.symlink(outside, src / "Custom" / "escape", target_is_directory=True)
        except OSError:
            pytest.skip("this account cannot create symbolic links")
        with pytest.raises(LegacyInstallError, match="link"):
            _install(src, _vam(tmp_path))

    def test_a_junction_inside_a_folder_source_is_refused(self, tmp_path: Path) -> None:
        import subprocess

        src = _folder(tmp_path, {"Custom/Clothing/a.vam": "{}"})
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "x.jpg").write_bytes(b"x")
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(src / "Custom" / "j"), str(outside)],
            check=True,
            capture_output=True,
        )
        with pytest.raises(LegacyInstallError, match="link"):
            _install(src, _vam(tmp_path))

    def test_two_entries_that_collide_after_case_folding_are_refused(self, tmp_path: Path) -> None:
        src = _zip(tmp_path, {"Custom/a/X.jpg": b"1", "custom/A/x.JPG": b"2"})
        with pytest.raises(LegacyInstallError, match="same place"):
            _plan(src)

    def test_an_old_folder_colliding_with_its_modern_home_is_refused(self, tmp_path: Path) -> None:
        src = _zip(tmp_path, {"Textures/x.jpg": b"1", "Custom/Atom/Person/Textures/x.jpg": b"2"})
        with pytest.raises(LegacyInstallError, match="same place"):
            _plan(src)

    def test_vam_mcps_own_folder_is_refused_at_planning(self, tmp_path: Path) -> None:
        # Refused before any target is resolved, not only by the later real-path check.
        src = _zip(tmp_path, {"Saves/vam_mcp/installs/x.json": "{}"})
        with pytest.raises(LegacyInstallError, match="vam_mcp"):
            _plan(src)

    def test_too_many_entries_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(li, "MAX_ENTRIES", 3)
        src = _zip(tmp_path, {f"Custom/a/{i}.jpg": b"x" for i in range(4)})
        with pytest.raises(LegacyInstallError, match="entries"):
            _plan(src)

    def test_too_much_unpacked_data_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(li, "MAX_UNPACKED_BYTES", 10)
        src = _zip(tmp_path, {"Custom/a/big.jpg": b"x" * 11})
        with pytest.raises(LegacyInstallError, match="unpacked"):
            _plan(src)


# --- mapping and placement ------------------------------------------------------------------------


class TestPlacement:
    @pytest.mark.parametrize(
        ("old", "modern"),
        [
            ("Textures/x.jpg", "Custom/Atom/Person/Textures/x.jpg"),
            ("Import/morphs/female/m.vmi", "Custom/Atom/Person/Morphs/female/m.vmi"),
            ("Saves/Scripts/p.cs", "Custom/Scripts/p.cs"),
            ("Saves/Assets/a.assetbundle", "Custom/Assets/a.assetbundle"),
        ],
    )
    def test_old_folders_map_to_their_modern_homes(
        self, tmp_path: Path, old: str, modern: str
    ) -> None:
        vam = _vam(tmp_path)
        _install(_zip(tmp_path, {old: b"data"}), vam)
        assert (vam / modern).read_bytes() == b"data"

    def test_a_scene_bundle_unpacks_to_its_own_scene_folder_without_meta(
        self, tmp_path: Path
    ) -> None:
        vam = _vam(tmp_path)
        src = _zip(
            tmp_path,
            {
                "Lady.json": SCENE,
                "skin.jpg": b"s",
                "meta.json": json.dumps({"dependencies": {"A.B.1": {}, "C.D.latest": {}}}),
            },
            name="Lady Victoria.vac",
        )
        out = _install(src, vam)
        folder = vam / "Saves" / "scene" / "Lady Victoria"
        assert (folder / "Lady.json").read_text() == SCENE
        assert (folder / "skin.jpg").read_bytes() == b"s"
        assert not (folder / "meta.json").exists()
        assert sorted(out.plan.dependencies) == ["A.B.1", "C.D.latest"]

    def test_the_archive_name_passes_the_safe_name_check(self, tmp_path: Path) -> None:
        src = _zip(tmp_path, {"Lady.json": SCENE}, name="con.vac")
        with pytest.raises(LegacyInstallError, match="name"):
            _install(src, _vam(tmp_path))

    def test_programs_and_top_level_files_are_dropped_and_listed(self, tmp_path: Path) -> None:
        vam = _vam(tmp_path)
        src = _zip(
            tmp_path,
            {
                "Custom/Clothing/a.vam": "{}",
                "readme.txt": "hi",
                "BepInEx/plugins/x.dll": b"MZ",
                "Custom/Clothing/setup.exe": b"MZ",
            },
        )
        out = _install(src, vam)
        assert _written(vam) == ["Custom/Clothing/a.vam"]
        assert sorted(out.plan.dropped) == [
            "BepInEx/plugins/x.dll",
            "Custom/Clothing/setup.exe",
            "readme.txt",
        ]

    def test_plugin_code_is_listed(self, tmp_path: Path) -> None:
        src = _zip(
            tmp_path,
            {
                "Custom/Scripts/Me/p.cs": "class P {}",
                "Custom/Scripts/Me/p.cslist": "p.cs",
                "Custom/Scripts/Me/lib.dll": b"MZ",
            },
        )
        out = _install(src, _vam(tmp_path))
        assert sorted(out.plan.plugin_code) == [
            "Custom/Scripts/Me/lib.dll",
            "Custom/Scripts/Me/p.cs",
            "Custom/Scripts/Me/p.cslist",
        ]

    def test_an_identical_existing_file_is_skipped(self, tmp_path: Path) -> None:
        vam = _vam(tmp_path)
        (vam / "Custom" / "a").mkdir()
        (vam / "Custom" / "a" / "x.jpg").write_bytes(b"same")
        out = _install(_zip(tmp_path, {"Custom/a/x.jpg": b"same", "Custom/a/y.jpg": b"y"}), vam)
        assert out.skipped == ["Custom/a/x.jpg"]
        assert out.written == ["Custom/a/y.jpg"]

    def test_a_different_existing_file_refuses_listing_the_clash_and_writes_nothing(
        self, tmp_path: Path
    ) -> None:
        vam = _vam(tmp_path)
        (vam / "Custom" / "a").mkdir()
        (vam / "Custom" / "a" / "x.jpg").write_bytes(b"old")
        src = _zip(tmp_path, {"Custom/a/x.jpg": b"new", "Custom/a/y.jpg": b"y"})
        with pytest.raises(LegacyInstallError, match=r"Custom/a/x\.jpg"):
            _install(src, vam)
        assert (vam / "Custom" / "a" / "x.jpg").read_bytes() == b"old"
        assert not (vam / "Custom" / "a" / "y.jpg").exists()

    def test_a_target_created_between_check_and_write_stops_and_removes_what_was_written(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        vam = _vam(tmp_path)
        src = _zip(tmp_path, {"Custom/a/1.jpg": b"1", "Custom/a/2.jpg": b"2"})
        real = li._create_exclusive
        calls: list[Path] = []

        def racing(path: Path, entry: li.ArchiveEntry) -> None:
            calls.append(path)
            if len(calls) == 2:
                path.write_bytes(b"someone else")
            real(path, entry)

        monkeypatch.setattr(li, "_create_exclusive", racing)
        with pytest.raises(LegacyInstallError, match="appeared"):
            _install(src, vam)
        assert not (vam / "Custom" / "a" / "1.jpg").exists()  # rolled back
        assert (vam / "Custom" / "a" / "2.jpg").read_bytes() == b"someone else"  # not touched

    def test_the_record_lists_every_file_written(self, tmp_path: Path) -> None:
        vam = _vam(tmp_path)
        out = _install(_zip(tmp_path, {"Custom/a/x.jpg": b"x", "A.B.1.var": _var_bytes()}), vam)
        record = json.loads(Path(out.record).read_text(encoding="utf-8"))
        assert Path(out.record).parent == vam / "Saves" / "vam_mcp" / "installs"
        assert record["written"] == ["Custom/a/x.jpg"]
        assert record["vars"] == ["A.B.1.var"]

    def test_a_nested_var_goes_through_the_var_checks(self, tmp_path: Path) -> None:
        src = _zip(tmp_path, {"Custom/a/x.jpg": b"x", "AddonPackages/A.B.1.var": b"not a zip"})
        vam = _vam(tmp_path)
        with pytest.raises(LegacyInstallError, match="A.B.1.var"):
            _install(src, vam)
        assert _written(vam) == []

    def test_a_target_through_a_junction_in_the_vam_folder_is_refused(self, tmp_path: Path) -> None:
        vam = _vam(tmp_path)
        outside = tmp_path / "outside"
        outside.mkdir()
        try:
            os.symlink(outside, vam / "Custom" / "Clothing", target_is_directory=True)
        except OSError:
            pytest.skip("this account cannot create symbolic links")
        with pytest.raises(LegacyInstallError, match="outside"):
            _install(_zip(tmp_path, {"Custom/Clothing/a.vam": "{}"}), vam)
        assert list(outside.iterdir()) == []
