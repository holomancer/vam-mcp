# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The content family of live smoke checks.

The fake answers in shapes recorded from a live run
(tests/fixtures/smoke/live-shapes-content.json). It keeps REAL files on disk, because the
checks are judged by them: the chosen clothing item must be inside its package's .var, and a saved
look is a .vap file. Worn-ness is judged by the Person's own `clothing:<uid>` toggle on the geometry
storable (get_param), which, as live, exists only once the item is catalogued, and by worn_items; a
morph by get_param on the param find_morphs names.
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.core_tools import unpublished_refusal
from vam_mcp.tools.merges import dispatched, member_names

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "live_smoke_content", ROOT / "scripts" / "live_smoke.py"
)
assert _spec is not None and _spec.loader is not None
smoke = importlib.util.module_from_spec(_spec)
sys.modules["live_smoke_content"] = smoke
_spec.loader.exec_module(smoke)

PERSON = "SmokePerson"
PKG = "Maker.Dresses.2"
INNER = "Custom/Clothing/Female/Maker/Dresses/red dress.vam"
REF = f"{PKG}:/{INNER}"
OTHER_PKG = "Other.Hats.1"
OTHER_REF = f"{OTHER_PKG}:/Custom/Clothing/Female/Other/hat.vam"
GONE_PKG = "Gone.Pkg.1"  # indexed, but its .var is not on disk
GONE_REF = f"{GONE_PKG}:/Custom/Clothing/Female/Gone/x.vam"
MOUNT_PKG = "Off.Pkg.1"  # its .var holds the item, but it needs mounting
MOUNT_INNER = "Custom/Clothing/Female/Off/skirt.vam"
MOUNT_REF = f"{MOUNT_PKG}:/{MOUNT_INNER}"
MALE_PKG = "Maker.Suits.1"
MALE_INNER = "Custom/Clothing/Male/Maker/Suits/suit.vam"
MALE_REF = f"{MALE_PKG}:/{MALE_INNER}"
STAMP = "20261116_120000_000000"
STOCK = {"Tank Top": "clothing", "Shorts": "clothing", "SimV2 Hair": "hair"}
MORPHS: list[dict[str, Any]] = [
    {"uid": "Pose Arm Up", "poseControl": True},
    {"uid": "Breast Tiny", "max": 0.3},
    {"uid": "Breasts Narrow", "max": 0.6, "value": 0.3},  # no room either way
    {"uid": "Breasts Small (pkg)", "display": "Breasts Small", "value": 0.9, "settable": False},
    {"uid": "Breasts Small", "value": 0.8},  # room only downwards
    {"uid": "Breasts Large"},
]
PRESET = f"Custom/Atom/Person/Appearance/Preset_vam_mcp_smoke_{STAMP}.vap"
SHAPES = json.loads(
    (ROOT / "tests" / "fixtures" / "smoke" / "live-shapes-content.json").read_text(encoding="utf-8")
)


def _var(root: Path, pkg: str, inner: list[str], folder: str = "AddonPackages/Maker") -> None:
    path = root / folder / f"{pkg}.var"
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("meta.json", "{}")
        for name in inner:
            z.writestr(name, "{}")


def _s(v: Any) -> str:
    """As SimpleJSON sends it: every bool and number a string."""
    return str(v).lower() if isinstance(v, bool) else str(v)


class ContentVaM:
    """A Person's worn set and catalog, a content index, packages on disk, morphs and presets."""

    def __init__(self, root: Path) -> None:
        self.root = root
        _var(root, PKG, [INNER, "Custom/Clothing/Female/Maker/Dresses/blue dress.vam"])
        _var(root, OTHER_PKG, [], folder="AddonPackages/Other")  # the hat is not in its .var
        _var(root, MOUNT_PKG, [MOUNT_INNER], folder="AddonPackages/Off")
        _var(root, MALE_PKG, [MALE_INNER])
        self.index: list[dict[str, Any]] = [
            {"ref": GONE_REF, "package": GONE_PKG, "needsMount": False, "gender": "female"},
            {"ref": MOUNT_REF, "package": MOUNT_PKG, "needsMount": True, "gender": "female"},
            {"ref": OTHER_REF, "package": OTHER_PKG, "needsMount": False, "gender": "female"},
            {"ref": REF, "package": PKG, "needsMount": False, "gender": "female"},
            {"ref": MALE_REF, "package": MALE_PKG, "needsMount": False, "gender": "male"},
        ]
        self.character = "Female 3"
        self.worn: dict[str, str] = dict(STOCK)
        # Items in the Person's catalog: their clothing:<uid> toggle exists (readable). A packaged
        # item joins it when mounted for this Person or worn (live: not before).
        self.catalogued: set[str] = set(STOCK)
        self.locked: set[str] = set()
        # Not "real" clothing (live: a decal-like item): remove_all_worn leaves it on unless
        # includeNonReal is passed.
        self.non_real: set[str] = {REF}
        self.morphs = {
            m["uid"]: {
                "uid": m["uid"],
                "displayName": m.get("display", m["uid"]),
                "value": m.get("value", 0.0),
                "min": 0.0,
                "max": m.get("max", 1.0),
                "poseControl": m.get("poseControl", False),
                "paramName": f"morph: {m['uid']}",
                "settable": m.get("settable", True),
                "builtIn": True,
            }
            for m in MORPHS
        }
        self.start_values = {u: m["value"] for u, m in self.morphs.items()}
        self.faults: set[str] = set()
        self.calls: list[str] = []
        self.args: list[tuple[str, dict[str, Any]]] = []
        self.exact_reads = 0
        self.morph_sets = 0
        self.ever_worn: set[str] = set()

    def ctx(self) -> dict[str, Any]:
        return {"vam_root": str(self.root), "person": PERSON, "stamp": STAMP, "sleep": _no_sleep}

    async def call(self, name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        # The checks call vam_core_wear with a mode; answer as the member.
        if name in member_names():  # a member's own name is refused, as the hub refuses it
            self.calls.append(name)
            return True, f"[not_found; not retriable] {unpublished_refusal(name)}"
        name, args = dispatched(name, args)
        self.calls.append(name)
        self.args.append((name, dict(args)))
        handler = getattr(self, "_" + name.removeprefix("vam_core_").removeprefix("vam_"), None)
        if handler is None:
            return True, f"unexpected {name}"
        result: tuple[bool, Any] = handler(args)
        return result

    def args_of(self, name: str) -> list[dict[str, Any]]:
        return [a for n, a in self.args if n == name]

    # --- the index ---------------------------------------------------------------------------
    def _find_content(self, args: dict[str, Any]) -> tuple[bool, Any]:
        items = list(self.index)
        if args.get("gender"):
            items = [i for i in items if i["gender"] == args["gender"]]
        if args.get("keyword") and "find_ignores_match" not in self.faults:
            items = [i for i in items if str(args["keyword"]).lower() in i["ref"].lower()]
        rows = [{"kind": "clothing", "wearable": True, **i} for i in items]
        return False, {"total": len(rows), "returned": len(rows), "items": rows}

    def _describe_package(self, args: dict[str, Any]) -> tuple[bool, Any]:
        refs = [i["ref"] for i in self.index if i["package"] == args["package"]]
        if args["package"] == PKG:
            refs.insert(0, f"{PKG}:/Custom/Clothing/Female/Maker/Dresses/blue dress.vam")
        if "describe_misses_item" in self.faults:
            refs = [r for r in refs if r != REF]
        offset, limit = int(args.get("offset", 0)), int(args.get("limit", 50))
        if "describe_tiny_pages" in self.faults:
            limit = 1  # the dress is on the second page
        page = refs[offset : offset + limit]
        return False, {
            "package": args["package"],
            "items": [{"kind": "clothing", "ref": r} for r in page],
            "totalItems": len(refs),
            "returned": len(page),
            "offset": offset,
        }

    def _mount_package(self, args: dict[str, Any]) -> tuple[bool, Any]:
        pkg, item = args["package"], args.get("verifyItem", "")
        if pkg not in (PKG, OTHER_PKG, MALE_PKG):
            if "missing_other_error" in self.faults:
                return True, "[lease_held; retriable] another session holds the lease"
            if "mount_invents_package" in self.faults:
                return False, {"package": pkg, "mounted": "true", "resolvedUid": item}
            return True, SHAPES["vam_core_mount_package#missing"]
        if args.get("atom") == PERSON and "mount_catalogues_nothing" not in self.faults:
            self.catalogued.add(item)
        reply = copy.deepcopy(SHAPES["vam_core_mount_package"])
        reply.update(package=pkg, item=item, resolvedUid=item, loadPath=item)
        if "mount_not_mounted" in self.faults:
            reply["mounted"] = "false"
        if "mount_wrong_uid" in self.faults:
            reply["resolvedUid"] = OTHER_REF
        if "mount_incomplete" in self.faults:
            reply["complete"] = "false"
        return False, reply

    # --- worn set ----------------------------------------------------------------------------
    def _subs(self, item: str) -> list[str]:
        return [f"{item.rsplit('/', 1)[-1]}Material"]

    def _wear_item(self, args: dict[str, Any]) -> tuple[bool, Any]:
        item = args["item"]
        if ":/" not in item:
            return True, "[internal; not retriable] wear_item requires a full addressed 'item' path"
        on = args.get("worn", True) is not False
        if on and "/Male/" in item and not self.character.lower().startswith("male"):
            return True, "[item_missing; retriable] wear_item: item not in this Person's catalog"
        if on and "wear_noop" not in self.faults:
            self.worn[item] = "clothing"
            self.catalogued.add(item)
            self.ever_worn.add(item)
        if not on and "unwear_noop" not in self.faults:
            self.worn.pop(item, None)
        reply: dict[str, Any] = {"atom": args["atom"], "item": item, "requestedWorn": _s(on)}
        if on:
            worn = "wear_says_not_worn" not in self.faults
            reply.update(worn=_s(worn), status="worn" if worn else "load_timeout")
            reply["subStorables"] = (
                [] if "item_has_no_materials" in self.faults else self._subs(item)
            )
            if "wear_reply_without_subs" in self.faults:
                del reply["subStorables"]
        return on and "wear_errs_but_wears" in self.faults, reply

    def _worn_items(self, args: dict[str, Any]) -> tuple[bool, Any]:
        items = [
            {"uid": u, "kind": k, "package": u.split(":/")[0] if ":/" in u else ""}
            for u, k in self.worn.items()
        ]
        if "worn_items_stale" in self.faults:
            items = [i for i in items if i["uid"] != REF]
        stuck = "worn_items_stuck" in self.faults and REF in self.ever_worn
        if stuck and REF not in self.worn:
            items.append({"uid": REF, "kind": "clothing", "package": PKG})
        return False, {"atom": args["atom"], "count": _s(len(items)), "items": items}

    def _remove_all_worn(self, args: dict[str, Any]) -> tuple[bool, Any]:
        kind = args.get("kind", "")
        before = len(self.worn)
        stays = set(self.locked)
        if args.get("includeNonReal") is not True:
            stays |= self.non_real
        if "strip_noop" not in self.faults:
            self.worn = {u: k for u, k in self.worn.items() if u in stays or (kind and k != kind)}
        # Live, each row is an object: {uid, displayName, kind, ...}.
        still = [{"uid": u, "kind": k} for u, k in self.worn.items() if u in stays]
        return False, {
            "wornBefore": _s(before),
            "wornAfter": _s(len(self.worn)),
            "removed": _s(before - len(self.worn)),
            "stillWorn": still,
        }

    def _describe_atom(self, args: dict[str, Any]) -> tuple[bool, Any]:
        storable = args.get("storable", "")
        subs = {s for item in self.worn for s in self._subs(item) if ":/" in item}
        if storable in subs and "substorables_missing" not in self.faults:
            return False, {"items": ["Diffuse Color"], "total": 1}
        return True, f"[item_missing; retriable] no storable '{storable}'"

    # --- params ------------------------------------------------------------------------------
    def _get_param(self, args: dict[str, Any]) -> tuple[bool, Any]:
        param = args["param"]
        if args.get("storable") != "geometry":
            return True, "[not_found; not retriable] no such storable"
        if param == "characterSelection":
            return False, self.character
        if param.startswith("clothing:") or param.startswith("hair:"):
            uid = param.split(":", 1)[1]
            if uid not in self.catalogued:
                return True, f"[not_found; not retriable] no float/bool/string param '{param}'"
            if "toggle_blind" in self.faults:
                return False, False
            on = uid in self.worn
            if not on and uid == REF and "toggle_garbage_when_off" in self.faults:
                return False, {"what": "?"}
            if uid == REF and "toggle_stuck_on" in self.faults and REF in self.ever_worn:
                return False, True
            return False, on
        for m in self.morphs.values():
            if m["paramName"] == param:
                if "morph_get_stale" in self.faults:
                    return False, _s(self.start_values[m["uid"]])
                return False, _s(m["value"])
        return True, f"[not_found; not retriable] no param {param}"

    def _set_param(self, args: dict[str, Any]) -> tuple[bool, Any]:
        m = next((m for m in self.morphs.values() if m["paramName"] == args["param"]), None)
        if m is None:
            return True, "[not_found; not retriable] no such param"
        self.morph_sets += 1
        put_back = self.morph_sets == 2
        noop = "morph_set_noop" in self.faults or (put_back and "morph_putback_noop" in self.faults)
        if not noop:
            m["value"] = min(m["max"], max(m["min"], float(args["value"])))  # VaM clamps
        err = (not put_back and "morph_set_errs_but_sets" in self.faults) or (
            put_back and "morph_putback_errs_but_sets" in self.faults
        )
        return err, {"param": args["param"], "value": str(args["value"])}

    def _find_morphs(self, args: dict[str, Any]) -> tuple[bool, Any]:
        q = str(args.get("keyword", "")).lower()
        if args.get("exact"):
            rows = [m for m in self.morphs.values() if m["displayName"].lower() == q]
            self.exact_reads += 1
            if self.exact_reads == 1 and "find_morphs_late" in self.faults:
                rows = [{**m, "value": 0.25} for m in rows]  # wrong before the set, right after
        else:
            rows = [m for m in self.morphs.values() if q in m["displayName"].lower()]
        rows = copy.deepcopy(rows)
        if "find_morphs_stale" in self.faults:
            for r in rows:
                r["value"] = self.start_values[r["uid"]]
        # Live, every field is a string (SimpleJSON): "false" must not read as true.
        rows = [{k: _s(v) for k, v in r.items()} for r in rows]
        return False, {
            "atom": args["atom"],
            "morphs": rows,
            "matched": _s(len(rows)),
            "returned": _s(len(rows)),
            "storable": "geometry",
        }

    # --- looks -------------------------------------------------------------------------------
    def _save_look(self, args: dict[str, Any]) -> tuple[bool, Any]:
        rel = f"Custom/Atom/Person/Appearance/Preset_{args['name']}.vap"
        path = self.root / rel
        if path.exists() and "save_look_second_errs_other" in self.faults:
            return True, "[indeterminate; retriable] the bridge timed out"
        if path.exists() and "save_look_overwrites" not in self.faults:
            return True, SHAPES["vam_core_save_look#exists"]
        if "save_look_writes_nothing" not in self.faults:
            path.parent.mkdir(parents=True, exist_ok=True)
            worn = dict(self.worn)
            if "save_look_omits_clothing" in self.faults:
                worn = {u: k for u, k in worn.items() if k != "clothing"}
            doc = {
                "storables": [
                    {
                        "id": "geometry",
                        "clothing": [{"id": u} for u, k in worn.items() if k == "clothing"],
                        "hair": [{"id": u} for u, k in worn.items() if k == "hair"],
                    }
                ]
            }
            path.write_text(json.dumps(doc), encoding="utf-8")
        reply = copy.deepcopy(SHAPES["vam_core_save_look"])
        reply.update(atom=args["atom"], name=args["name"], preset=rel)
        if "save_look_reports_other_path" in self.faults:
            reply["preset"] = "Custom/Atom/Person/Appearance/Preset_elsewhere.vap"
        return False, reply

    def _overwrite_look(self, args: dict[str, Any]) -> tuple[bool, Any]:
        self.tokens = getattr(self, "tokens", 0) + 1
        return False, {"commit_token": f"t{self.tokens}", "arguments": args}

    def _overwrite_look_commit(self, args: dict[str, Any]) -> tuple[bool, Any]:
        """The bridge moves the old preset aside, then stores the new one."""
        rel = f"Custom/Atom/Person/Appearance/Preset_{args['name']}.vap"
        path = self.root / rel
        reply: dict[str, Any] = {"atom": args["atom"], "name": args["name"], "preset": rel}
        if path.exists() and "overwrite_look_moves_nothing" not in self.faults:
            aside = f"Saves/vam_mcp/replaced/20260101_000000_000/{rel}"
            (self.root / aside).parent.mkdir(parents=True, exist_ok=True)
            path.replace(self.root / aside)
            if "overwrite_look_keeps_other_bytes" in self.faults:
                (self.root / aside).write_text("{}", encoding="utf-8")
            reply["movedAside"] = aside
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"storables": [], "new": True}), encoding="utf-8")
        return False, reply

    def _apply_preset(self, args: dict[str, Any]) -> tuple[bool, Any]:
        doc = json.loads((self.root / args["path"]).read_text(encoding="utf-8"))
        geo = doc["storables"][0]
        if "apply_noop" not in self.faults:
            kept = {u: k for u, k in self.worn.items() if u in self.locked}
            self.worn = {i["id"]: "clothing" for i in geo["clothing"]}
            self.worn.update({i["id"]: "hair" for i in geo["hair"]})
            self.worn.update(kept)
        return False, {"atom": args["atom"], "path": args["path"], "applied": "true"}


async def _no_sleep(_s: float) -> None:
    return None


async def _family(vam: ContentVaM, ctx: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = await smoke.run_these(vam.call, ctx, smoke.CONTENT_CHECKS)
    return results


def run_family(vam: ContentVaM, ctx: dict[str, Any] | None = None) -> dict[str, bool]:
    results = asyncio.run(_family(vam, ctx or vam.ctx()))
    return {r["fn"]: r["passed"] for r in results}


# --- the honest run ---------------------------------------------------------------------------


def test_every_content_check_PASSES_and_puts_things_back(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    got = run_family(vam)
    assert all(got.values()), got
    assert vam.worn == STOCK
    assert {u: m["value"] for u, m in vam.morphs.items()} == vam.start_values
    assert not (tmp_path / PRESET).exists()
    assert not (tmp_path / PRESET.replace(".vap", ".jpg")).exists()


def test_the_family_runs_on_the_smoke_person_before_it_is_removed() -> None:
    i = smoke.CHECKS.index(smoke.check_remove_person)
    j = smoke.CHECKS.index(smoke.CONTENT_CHECKS[0])
    assert smoke.CHECKS[j : j + len(smoke.CONTENT_CHECKS)] == smoke.CONTENT_CHECKS
    assert j + len(smoke.CONTENT_CHECKS) <= i


def test_the_item_is_one_the_package_file_really_holds(tmp_path: Path) -> None:
    # Indexed first: an item with no .var, a needs-mount item, and a hat its .var lacks.
    vam = ContentVaM(tmp_path)
    ctx = vam.ctx()
    asyncio.run(smoke.check_find_content(vam.call, ctx))
    assert ctx["content_item"] == REF


def test_a_male_person_gets_a_male_item(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    vam.character = "Male 1"
    ctx = vam.ctx()
    got = run_family(vam, ctx)
    assert ctx["content_item"] == MALE_REF
    assert got["check_find_content"] and got["check_mount_package"] and got["check_wear_item"]


def test_a_package_found_in_a_nested_folder_counts(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    nested = tmp_path / "AddonPackages" / "a" / "b"
    nested.mkdir(parents=True)
    (tmp_path / "AddonPackages" / "Maker" / f"{PKG}.var").rename(nested / f"{PKG}.var")
    assert run_family(vam)["check_find_content"] is True


def test_a_package_name_with_glob_characters_is_found(tmp_path: Path) -> None:
    pkg = "Nora.[Scenes]_Thing.1"
    _var(tmp_path, pkg, ["Custom/Clothing/Female/x.vam"])
    assert smoke._var_holds({"vam_root": str(tmp_path)}, f"{pkg}:/Custom/Clothing/Female/x.vam")


def test_describe_is_paged_until_the_item_is_found(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    vam.faults.add("describe_tiny_pages")
    assert run_family(vam)["check_find_content"] is True


def test_describe_that_never_ends_is_not_a_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One-item pages, and the item is on page two: a reader allowed one page must not say
    # "read it all, not there".
    vam = ContentVaM(tmp_path)
    vam.faults.add("describe_tiny_pages")
    monkeypatch.setattr(smoke, "DESCRIBE_PAGES", 1)
    got = asyncio.run(smoke._described(vam.call, PKG, REF))
    assert got == (False, False)


def test_an_item_is_only_kept_when_the_check_passed(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    vam.faults.add("find_ignores_match")
    ctx = vam.ctx()
    asyncio.run(smoke.check_find_content(vam.call, ctx))
    assert "content_item" not in ctx


# --- without a person or an item nothing changes ----------------------------------------------


CHANGING = {
    "vam_core_wear_item",
    "vam_core_mount_package",
    "vam_core_set_param",
    "vam_core_remove_all_worn",
    "vam_core_apply_preset",
    "vam_core_save_look",
}


def test_without_the_smoke_person_nothing_is_changed(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    got = run_family(vam, {**vam.ctx(), "person": ""})
    assert got["check_find_content"] is True  # a read; needs no Person
    assert not any(v for k, v in got.items() if k != "check_find_content")
    assert not CHANGING & set(vam.calls)


def test_with_no_installed_item_nothing_is_worn_or_mounted(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    vam.index = vam.index[:3]  # no item a .var holds and that needs no mount
    got = run_family(vam)
    assert got["check_find_content"] is False
    assert got["check_mount_package"] is False and got["check_wear_item"] is False
    assert not {"vam_core_wear_item", "vam_core_mount_package"} & set(vam.calls)


def test_an_existing_preset_of_that_name_is_never_touched(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    path = tmp_path / PRESET
    path.parent.mkdir(parents=True)
    path.write_text("THEIRS", encoding="utf-8")
    got = run_family(vam)
    assert got["check_look_round_trip"] is False
    assert path.read_text(encoding="utf-8") == "THEIRS"
    assert "vam_core_remove_all_worn" not in vam.calls


# --- mount ----------------------------------------------------------------------------------------


def test_every_mount_is_scoped_to_the_smoke_person(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    run_family(vam)
    mounts = vam.args_of("vam_core_mount_package")
    assert mounts and all(a.get("atom") == PERSON for a in mounts)


def test_no_mount_names_an_item_its_installed_package_lacks(tmp_path: Path) -> None:
    # Live, such a mount unregisters and re-registers the user's package.
    vam = ContentVaM(tmp_path)
    run_family(vam)
    for a in vam.args_of("vam_core_mount_package"):
        if a["package"] != smoke.NO_SUCH_PACKAGE:
            assert smoke._var_holds({"vam_root": str(tmp_path)}, a["verifyItem"])


# --- the wear and the look ------------------------------------------------------------------------


def test_a_person_with_no_clothing_still_gets_the_look_round_trip(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    vam.worn = {"SimV2 Hair": "hair"}
    got = run_family(vam)
    assert got["check_look_round_trip"] is True
    assert vam.worn == {"SimV2 Hair": "hair"}


def test_a_locked_item_the_strip_leaves_on_is_not_judged(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    vam.locked = {"Tank Top"}
    assert run_family(vam)["check_look_round_trip"] is True


def test_the_strip_takes_clothing_only_and_no_thumbnail_is_written(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    run_family(vam)
    assert [a.get("kind") for a in vam.args_of("vam_core_remove_all_worn")] == ["clothing"]
    saves = vam.args_of("vam_core_save_look")
    assert saves and all(a.get("thumbnail") is False for a in saves)


def test_a_thumbnail_left_beside_the_preset_is_deleted_too(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    real = vam._save_look

    def with_thumbnail(args: dict[str, Any]) -> tuple[bool, Any]:
        result = real(args)
        # Beside the preset this save made (the overwrite_look check saves its own one too).
        jpg = tmp_path / f"Custom/Atom/Person/Appearance/Preset_{args['name']}.jpg"
        jpg.parent.mkdir(parents=True, exist_ok=True)
        jpg.write_bytes(b"jpg")
        return result

    vam._save_look = with_thumbnail  # type: ignore[method-assign]
    run_family(vam)
    assert not (tmp_path / PRESET.replace(".vap", ".jpg")).exists()


def test_an_item_already_worn_is_not_a_before_state(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    ctx = vam.ctx()
    asyncio.run(smoke.check_find_content(vam.call, ctx))
    vam.worn[REF] = "clothing"
    vam.calls.clear()
    assert asyncio.run(smoke.check_wear_item(vam.call, ctx))["passed"] is False
    assert "vam_core_wear_item" not in vam.calls


@pytest.mark.parametrize("fault", ["toggle_blind", "save_look_omits_clothing"])
def test_nothing_is_stripped_without_a_way_to_see_it_put_back(tmp_path: Path, fault: str) -> None:
    vam = ContentVaM(tmp_path)
    vam.faults.add(fault)
    ctx = {**vam.ctx(), "content_item": REF}
    asyncio.run(smoke.check_look_round_trip(vam.call, ctx))
    assert "vam_core_remove_all_worn" not in vam.calls
    assert vam.worn == STOCK


# --- each fault fails its check -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fault", "check"),
    [
        ("find_ignores_match", "check_find_content"),
        ("describe_misses_item", "check_find_content"),
        ("mount_invents_package", "check_mount_package"),
        ("missing_other_error", "check_mount_package"),
        ("mount_not_mounted", "check_mount_package"),
        ("mount_wrong_uid", "check_mount_package"),
        ("mount_incomplete", "check_mount_package"),
        ("mount_catalogues_nothing", "check_mount_package"),
        ("wear_noop", "check_wear_item"),
        ("unwear_noop", "check_wear_item"),
        ("worn_items_stale", "check_wear_item"),
        ("toggle_blind", "check_wear_item"),
        ("toggle_garbage_when_off", "check_wear_item"),
        ("toggle_stuck_on", "check_wear_item"),
        ("worn_items_stuck", "check_wear_item"),
        ("wear_says_not_worn", "check_wear_item"),
        ("wear_reply_without_subs", "check_wear_item"),
        ("wear_errs_but_wears", "check_wear_item"),
        ("substorables_missing", "check_wear_item"),
        ("toggle_blind", "check_look_round_trip"),
        ("morph_set_noop", "check_find_morphs"),
        ("find_morphs_stale", "check_find_morphs"),
        ("find_morphs_late", "check_find_morphs"),
        ("morph_set_errs_but_sets", "check_find_morphs"),
        ("morph_get_stale", "check_find_morphs"),
        ("morph_putback_errs_but_sets", "check_find_morphs"),
        ("morph_putback_noop", "check_find_morphs"),
        ("strip_noop", "check_look_round_trip"),
        ("save_look_writes_nothing", "check_look_round_trip"),
        ("save_look_omits_clothing", "check_look_round_trip"),
        ("save_look_overwrites", "check_look_round_trip"),
        ("save_look_second_errs_other", "check_look_round_trip"),
        ("save_look_reports_other_path", "check_look_round_trip"),
        ("apply_noop", "check_look_round_trip"),
        ("overwrite_look_moves_nothing", "check_overwrite_look"),
        ("overwrite_look_keeps_other_bytes", "check_overwrite_look"),
    ],
)
def test_a_single_fault_FAILS_its_check(tmp_path: Path, fault: str, check: str) -> None:
    vam = ContentVaM(tmp_path)
    vam.faults.add(fault)
    assert run_family(vam)[check] is False


@pytest.mark.parametrize(
    "tool",
    [
        "vam_find_content",
        "vam_describe_package",
        "vam_core_mount_package",
        "vam_core_wear_item",
        "vam_core_worn_items",
        "vam_core_find_morphs",
        "vam_core_set_param",
        "vam_core_get_param",
        "vam_core_save_look",
        "vam_core_remove_all_worn",
        "vam_core_apply_preset",
    ],
)
def test_a_tool_reporting_an_error_FAILS_a_check_that_uses_it(tmp_path: Path, tool: str) -> None:
    vam = ContentVaM(tmp_path)
    used = 0

    async def erring(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        nonlocal used
        err, data = await vam.call(name, args)
        hit = dispatched(name, args)[0] == tool
        used += hit
        return hit or err, data

    ctx = vam.ctx()
    failed = []
    for check in smoke.CONTENT_CHECKS:
        used = 0
        [result] = asyncio.run(smoke.run_these(erring, ctx, [check]))
        if used:
            failed.append((check.__name__, not result["passed"]))
    if tool == "vam_core_get_param":
        # Reads the Person's character to pick an item that fits, and takes a failed read as female.
        failed.remove(("check_find_content", False))
    assert failed and all(bad for _name, bad in failed), failed


# --- put back ------------------------------------------------------------------------------------


@pytest.mark.parametrize("raising", ["vam_core_worn_items", "vam_core_get_param"])
def test_the_item_comes_off_even_when_a_read_raises(tmp_path: Path, raising: str) -> None:
    vam = ContentVaM(tmp_path)
    ctx = vam.ctx()
    asyncio.run(smoke.check_find_content(vam.call, ctx))
    seen = {"n": 0}

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if dispatched(name, args)[0] == raising:
            seen["n"] += 1
            if seen["n"] == 2:  # after the wear
                raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_wear_item(flaky, ctx))
    assert REF not in vam.worn


def test_the_look_item_comes_off_even_when_the_apply_raises(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_apply_preset":
            raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    ctx = {**vam.ctx(), "content_item": REF}
    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_look_round_trip(flaky, ctx))
    assert REF not in vam.worn
    assert not (tmp_path / PRESET).exists()


def test_the_morph_is_put_back_even_when_a_read_raises(tmp_path: Path) -> None:
    vam = ContentVaM(tmp_path)
    calls = {"n": 0}

    async def flaky(name: str, args: dict[str, Any]) -> tuple[bool, Any]:
        if name == "vam_core_find_morphs":
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("transport dropped")
        result: tuple[bool, Any] = await vam.call(name, args)
        return result

    with pytest.raises(RuntimeError):
        asyncio.run(smoke.check_find_morphs(flaky, vam.ctx()))
    assert {u: m["value"] for u, m in vam.morphs.items()} == vam.start_values


def test_a_slow_preset_load_is_waited_for(tmp_path: Path) -> None:
    # A preset loads over several frames: the clothing comes back on a later read.
    vam = ContentVaM(tmp_path)
    real = vam._apply_preset
    pending: dict[str, Any] = {}

    def later(args: dict[str, Any]) -> tuple[bool, Any]:
        pending["args"] = args
        return False, {"applied": "true"}

    real_get = vam._get_param
    reads = {"n": 0}

    def get_after_a_while(args: dict[str, Any]) -> tuple[bool, Any]:
        if "args" in pending:
            reads["n"] += 1
            if reads["n"] == 4:
                real(pending.pop("args"))
        return real_get(args)

    vam._apply_preset = later  # type: ignore[method-assign]
    vam._get_param = get_after_a_while  # type: ignore[method-assign]
    ctx = {**vam.ctx(), "content_item": REF}
    assert asyncio.run(smoke.check_look_round_trip(vam.call, ctx))["passed"] is True


# --- morph choice ---------------------------------------------------------------------------------


def test_the_morph_choice_skips_pose_controls_short_ranges_and_no_room() -> None:
    rows = [
        {
            "uid": "a",
            "settable": "true",
            "poseControl": "true",
            "min": "0",
            "max": "1",
            "value": "0",
        },
        {
            "uid": "b",
            "settable": "true",
            "poseControl": "false",
            "min": "0",
            "max": "0.3",
            "value": "0",
        },
        {
            "uid": "c",
            "settable": "false",
            "poseControl": "false",
            "min": "0",
            "max": "1",
            "value": "0",
        },
        {
            "uid": "d",
            "settable": "true",
            "poseControl": "false",
            "min": "0",
            "max": "0.6",
            "value": "0.3",
        },
        {
            "uid": "e",
            "settable": "true",
            "poseControl": "false",
            "min": "0",
            "max": "1",
            "value": "0.8",
        },
    ]
    assert smoke._pick_morph(rows)["uid"] == "e"
    assert smoke._morph_target(0.8, 0.0, 1.0) == pytest.approx(0.3)
    assert smoke._morph_target(0.1, 0.0, 1.0) == pytest.approx(0.6)
    assert smoke._morph_target(0.3, 0.0, 0.6) is None


def test_the_live_find_morphs_row_is_picked() -> None:
    row = SHAPES["vam_core_find_morphs"]["morphs"][0]
    assert smoke._pick_morph([row]) == row


def test_find_morphs_is_read_for_the_morph_by_uid_not_by_name(tmp_path: Path) -> None:
    # Two morphs share the display name "Breasts Small"; only the uid tells them apart.
    vam = ContentVaM(tmp_path)
    result = asyncio.run(smoke.check_find_morphs(vam.call, vam.ctx()))
    assert result["passed"] is True
    assert result["before"]["morph"] == "Breasts Small"


def test_an_item_with_no_material_storable_is_still_judged_worn(tmp_path: Path) -> None:
    # Nothing claimed, nothing to confirm: an item can have no material storable.
    vam = ContentVaM(tmp_path)
    vam.faults.add("item_has_no_materials")
    assert run_family(vam)["check_wear_item"] is True


def test_the_strip_includes_items_that_are_not_real_clothing(tmp_path: Path) -> None:
    # A decal-like item is not "real" clothing to VaM, as the one put on here: without
    # includeNonReal the strip leaves it on, and the look round trip never tests it.
    vam = ContentVaM(tmp_path)
    run_family(vam)
    assert [a.get("includeNonReal") for a in vam.args_of("vam_core_remove_all_worn")] == [True]
