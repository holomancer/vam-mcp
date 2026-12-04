# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-035: the live smoke check for vam_core_export_person (pre-launch spec 8: every tool has one).

The check is judged by the files ON DISK (body.json's nUV x 3 numbers, the open shape's skinned
delta, a PNG) and by the shape's morph read back through find_morphs, not by the reply's own
counts. The fake writes a real export folder; each fault breaks one thing the check must see.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "live_smoke_export", ROOT / "scripts" / "live_smoke.py"
)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_export"] = smoke
_spec.loader.exec_module(smoke)

N_UV = 24928


class ExportVaM:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.morph = 0.0
        self.faults: set[str] = set()
        self.calls: list[str] = []
        self.made: list[Path] = []

    def ctx(self) -> dict[str, Any]:
        return {"vam_root": str(self.root), "person": "SmokePerson"}

    def _write(self, folder: Path) -> None:
        (folder / "tex").mkdir(parents=True)
        n = N_UV
        verts = [0.0] * (3 * n - (3 if "short_body" in self.faults else 0))
        (folder / "body.json").write_text(json.dumps({"nUV": n, "verts": verts}), "utf-8")
        pi = [] if "no_posed_delta" in self.faults else [5, 6]
        (folder / "shapes.json").write_text(json.dumps({"open": {"i": [], "pi": pi}}), "utf-8")
        (folder / "export.json").write_text(json.dumps({"files": [{"path": "body.json"}]}), "utf-8")
        if "no_png" not in self.faults:
            (folder / "tex" / "skin_4096_0a1b2c3d.png").write_bytes(b"\x89PNG")

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        self.calls.append(name)
        if name == "vam_core_find_morphs":
            if "morph_unreadable" in self.faults:
                return True, "[not_found] no such atom"
            return False, {"morphs": [{"value": f"{self.morph:g}", "uid": "Mouth Open Wide"}]}
        if name == "vam_core_export_person":
            folder = self.root / "Saves" / "vam_mcp" / "exports" / args["name"]
            if folder.exists():
                if "overwrites" in self.faults:
                    return False, {"path": "x", "nUV": str(N_UV)}
                return True, "[precondition_failed; not retriable] already exists"
            if "export_errs" in self.faults:
                partial = folder.with_name(folder.name + ".partial")
                (partial / "tex").mkdir(parents=True, exist_ok=True)
                self.made.append(partial)
                return True, "[internal] boom"
            self._write(folder)
            self.made.append(folder)
            if "morph_left_set" in self.faults:
                self.morph = 1.0
            held = "1" if "not_held" in self.faults else "0"
            reply: dict[str, Any] = {
                "path": "Saves/vam_mcp/exports/" + args["name"],
                "absolutePath": str(self.root / "elsewhere")
                if "wrong_location" in self.faults
                else str(folder),
                "nUV": str(N_UV),
                "notHeldCount": held,
                # G-041: a real Person's physics and eyelid morphs do not hold under `rest`; they
                # are reported apart, and they must not fail the check.
                "driven": ["zero:Breast Impact now=0.31 -- VaM drives it: SetDAZMorph 'x'"] * 22,
                "drivenCount": "22",
                "vamDrivenMorphs": "0" if "no_vam_drivers" in self.faults else "31",
                # Eyelids alone keep the total above 0 when the component resolution is broken.
                "vamDrivenBy": {
                    "component": "0"
                    if {"no_vam_drivers", "no_component_drivers"} & self.faults
                    else "29",
                    "eyelid": "0" if "no_vam_drivers" in self.faults else "2",
                    "formula": "0",
                },
            }
            if "pre_g041_bridge" in self.faults:  # a bridge from before G-041
                for key in ("driven", "drivenCount", "vamDrivenMorphs", "vamDrivenBy"):
                    del reply[key]
            if "no_driven_field" in self.faults:  # the counts, but not the list itself
                for key in ("driven", "drivenCount"):
                    del reply[key]
            return False, reply
        raise AssertionError(name)


def run(vam: ExportVaM) -> dict[str, Any]:
    result: dict[str, Any] = asyncio.run(smoke.check_export_person(vam.call, vam.ctx()))
    return result


def test_the_check_PASSES_against_a_working_vam_and_deletes_its_folder(tmp_path: Path) -> None:
    vam = ExportVaM(tmp_path)
    assert run(vam)["passed"] is True
    assert vam.made and not any(p.exists() for p in vam.made)
    assert vam.calls.count("vam_core_export_person") == 2


@pytest.mark.parametrize(
    "fault",
    [
        "short_body",
        "no_posed_delta",
        "no_png",
        "export_errs",
        "morph_left_set",
        "not_held",
        "overwrites",
        "wrong_location",
        "no_driven_field",
        "pre_g041_bridge",
        "no_vam_drivers",
        "no_component_drivers",
    ],
)
def test_a_single_fault_FAILS_the_check(tmp_path: Path, fault: str) -> None:
    vam = ExportVaM(tmp_path)
    vam.faults.add(fault)
    assert run(vam)["passed"] is False
    assert not any(p.exists() for p in vam.made)


def test_a_failed_export_leaves_no_partial_folder(tmp_path: Path) -> None:
    vam = ExportVaM(tmp_path)
    vam.faults.add("export_errs")
    assert run(vam)["passed"] is False
    assert vam.made and not any(p.exists() for p in vam.made)


def test_the_morph_is_read_by_uid_not_the_first_row(tmp_path: Path) -> None:
    vam = ExportVaM(tmp_path)
    real = vam.call

    async def twin(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_find_morphs":
            # A same-named package morph listed first, at another value.
            return False, {
                "morphs": [
                    {"value": "0.7", "uid": "Pkg.1:/Custom/Mouth Open Wide.vmi"},
                    {"value": f"{vam.morph:g}", "uid": "Mouth Open Wide"},
                ]
            }
        return await real(name, args)

    result = asyncio.run(smoke.check_export_person(twin, vam.ctx()))
    assert result["before"] == {"morph": 0.0}


def test_an_unreadable_morph_FAILS_and_its_folder_is_still_removed(tmp_path: Path) -> None:
    vam = ExportVaM(tmp_path)
    vam.faults.add("morph_unreadable")
    assert run(vam)["passed"] is False
    assert vam.made and not any(p.exists() for p in vam.made)


def test_without_a_person_it_FAILS_and_calls_nothing(tmp_path: Path) -> None:
    vam = ExportVaM(tmp_path)
    result = asyncio.run(smoke.check_export_person(vam.call, {"person": ""}))
    assert result["passed"] is False
    assert vam.calls == []


def test_the_check_runs_while_the_smoke_person_exists() -> None:
    order = [fn.__name__ for fn in smoke.CHECKS]
    assert order.index("check_export_person") < order.index("check_remove_person")
