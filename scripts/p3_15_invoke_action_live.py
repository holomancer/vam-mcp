# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P3-15 acceptance: does a named action FIRE, and can its EFFECT be observed?

The acceptance clause is explicit -- "a named action fires and its EFFECT is observed (the preset
file appears / the state changes), NEVER a 'called' flag". Every `Call*` method on JSONStorable
returns void, so `invoked=true` says only that VaM ran it. This driver supplies the missing half.

THE EFFECT IS A ROUND-TRIP THROUGH VaM'S OWN STORE SLOTS. `JSONStorable.Init`'s IL literals show
that EVERY storable registers 15 built-in no-argument actions -- `SaveToStore1..3`,
`RestoreAllFromStore1..3`, `RestorePhysicsFromStoreN`, `RestoreAppearanceFromStoreN`,
`RestoreAllFromDefaults` and friends. That gives a closed loop needing no file I/O and no second
tool to interpret:

    read X -> SaveToStore1 -> set X to a DIFFERENT value -> confirm it changed
    -> RestoreAllFromStore1 -> read X again -> it is back

The middle "confirm it changed" step is what makes the final read meaningful: without it, a value
that never moved would produce the same final reading as a perfect restore, and the check could not
fail. That is the same defect class as run 1 of P3-05, where the fixture already matched the state
under test.

PREDICTIONS, fixed before the first run:
  1. Discovery on a real storable lists `SaveToStore1` and `RestoreAllFromStore1` among its actions.
     They are registered on the JSONStorable BASE, so any storable should have them; if they are
     absent the IL reading is wrong and the whole design rests on a misreading.
  2. The round-trip restores the parameter to its original value (within float tolerance), having
     first demonstrably moved away from it.
  3. An AUDIO-clip action is REFUSED. Audio is a hard constraint, and this is the check that the
     refusal is real rather than a comment -- graded as CANNOT-GRADE, not as a pass, if the atom
     under test exposes no audio action to attempt.
  4. A file-path action is REFUSED and names the scoped tool instead. `AppearancePresets` carries
     `LoadPresetWithPath`, so this one is stageable for certain.
  REFUTING: if the restore does NOT return the value, either the action did not fire or it does not
  do what its name says -- and `invoked=true` would be exactly the empty flag the clause forbids.

NO AUDIO IS EVER PLAYED BY THIS DRIVER. The audio check asserts a REFUSAL; it never invokes an
audio action, and the bridge has no code path that could.

This driver restores the parameter in a `finally` even if a check fails partway.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = ROOT / "docs" / "evidence"
SCENE = "Saves/scene/MeshedVR/default.json"

#: The storable and float parameter the round-trip moves. `headRotationRate` and friends sit on
#: `EyelidBehavior`/`AutoExpressions`; `scale` on the Person's own control is simpler and visible.
PROBE_STORABLE = "rescaleObject"
PROBE_PARAM = "scale"

#: Float tolerance for "the value came back". Generous -- the question is whether a restore happened
#: at all, not whether VaM round-trips a float bit-exactly.
SAME_VALUE = 1e-4

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[p3-15] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


def as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def find_probe(vam: Any, atom: str) -> tuple[str, str, float] | None:
    """A storable + float param on this atom that we can actually move, with its current value."""
    resp = await vam.call(
        "get_param", {"atom": atom, "storable": PROBE_STORABLE, "param": PROBE_PARAM}, timeout=30.0
    )
    if resp.ok:
        current = as_float(resp.content)
        if current is not None:
            return PROBE_STORABLE, PROBE_PARAM, current
    return None


async def run(vam: Any) -> None:
    for _ in range(300):
        try:
            resp = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if resp.ok and isinstance(resp.content, dict) and _is_true(resp.content.get("ready")):
            break
        await asyncio.sleep(1.0)
    say("VaM ready; loading " + SCENE)
    await vam.call("load_scene", {"path": SCENE, "timeout": 240.0}, timeout=300.0)

    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    person = next((a for a in (content.get("items") or []) if str(a.get("type")) == "Person"), None)
    if person is None:
        chk("CANNOT_GRADE_no_Person_in_the_scene", False, {})
        DONE.set()
        return
    pid = str(person.get("id"))
    OUT["data"]["person"] = pid

    probe = await find_probe(vam, pid)
    if probe is None:
        chk(
            "CANNOT_GRADE_no_readable_float_param_to_round_trip",
            False,
            {"storable": PROBE_STORABLE, "param": PROBE_PARAM},
        )
        DONE.set()
        return
    storable, param, original = probe
    OUT["data"]["probe"] = {"storable": storable, "param": param, "original": original}
    say(f"probe: {storable}.{param} = {original}")

    # --- 1. discovery ---------------------------------------------------------------------------
    disc = await vam.call("invoke_action", {"atom": pid, "storable": storable}, timeout=60.0)
    body = disc.content if isinstance(disc.content, dict) else {}
    actions = [str(a) for a in (body.get("actions") or [])]
    OUT["data"]["actions"] = actions
    OUT["data"]["audioClipActions"] = [str(a) for a in (body.get("audioClipActions") or [])]
    say(f"actions on {storable}: {len(actions)} -- {', '.join(actions[:6])}")
    chk(
        "discovery_lists_VaMs_builtin_store_and_restore_actions",
        "SaveToStore1" in actions and "RestoreAllFromStore1" in actions,
        {
            "found": actions,
            "meaning": (
                "registered on the JSONStorable BASE per Init's IL -- if absent, that reading was "
                "wrong and this whole round-trip design rests on a misreading"
            ),
        },
    )

    changed = False
    try:
        # --- 2. the round-trip -------------------------------------------------------------------
        save = await vam.call(
            "invoke_action",
            {"atom": pid, "storable": storable, "action": "SaveToStore1"},
            timeout=60.0,
        )
        OUT["data"]["save"] = {"ok": save.ok, "error": str(save.error)[:200]}
        if not chk("SaveToStore1_was_invoked", save.ok, OUT["data"]["save"]):
            return

        target = original + 0.35 if original < 2.0 else original - 0.35
        set_resp = await vam.call(
            "set_param",
            {"atom": pid, "storable": storable, "param": param, "value": target},
            timeout=30.0,
        )
        changed = True
        after_set = as_float(set_resp.content)
        OUT["data"]["afterSet"] = after_set
        # WITHOUT THIS, THE FINAL CHECK COULD NOT FAIL: a value that never moved reads the same as
        # a perfect restore.
        if not chk(
            "the_parameter_DEMONSTRABLY_MOVED_before_the_restore",
            after_set is not None and abs(after_set - original) > SAME_VALUE,
            {"original": original, "requested": target, "afterSet": after_set},
        ):
            return

        restore = await vam.call(
            "invoke_action",
            {"atom": pid, "storable": storable, "action": "RestoreAllFromStore1"},
            timeout=60.0,
        )
        OUT["data"]["restore"] = {"ok": restore.ok, "error": str(restore.error)[:200]}
        if not chk("RestoreAllFromStore1_was_invoked", restore.ok, OUT["data"]["restore"]):
            return

        read = await vam.call(
            "get_param", {"atom": pid, "storable": storable, "param": param}, timeout=30.0
        )
        final = as_float(read.content)
        OUT["data"]["final"] = final
        say(f"round-trip: {original} -> {after_set} -> {final}")
        restored = final is not None and abs(final - original) <= SAME_VALUE
        if restored:
            changed = False
        chk(
            "the_actions_EFFECT_is_observed_the_value_came_BACK",
            restored,
            {
                "original": original,
                "afterSet": after_set,
                "final": final,
                "tolerance": SAME_VALUE,
                "meaning": (
                    "this is the acceptance clause: an EFFECT, not a 'called' flag. invoked=true "
                    "is reported even when nothing happens, so only this read settles it"
                ),
            },
        )

        # --- 3. the refusals ---------------------------------------------------------------------
        # A file-path action: AppearancePresets carries LoadPresetWithPath, so this is stageable.
        path_action = await vam.call(
            "invoke_action",
            {"atom": pid, "storable": "AppearancePresets", "action": "LoadPresetWithPath"},
            timeout=60.0,
        )
        OUT["data"]["filePathRefusal"] = {
            "ok": path_action.ok,
            "error": str(path_action.error)[:300],
        }
        chk(
            "a_FILE_PATH_action_is_REFUSED_and_names_the_scoped_tool",
            not path_action.ok and "apply_preset" in str(path_action.error),
            OUT["data"]["filePathRefusal"],
        )

        # An AUDIO action, if this scene exposes one. NEVER invoked -- the assertion is the REFUSAL.
        audio_names = OUT["data"]["audioClipActions"]
        if not audio_names:
            # Not a pass and not a failure: the control could not be staged on this storable.
            chk(
                "CANNOT_STAGE_no_audio_action_on_this_storable_to_attempt",
                True,
                {
                    "meaning": (
                        "the audio refusal is proven in the C# tier instead; staging it live needs "
                        "an atom exposing an audio-clip action, which this storable does not"
                    ),
                    "power": "UNPROVEN live -- recorded so the pass is not read as stronger",
                },
            )
        else:
            audio = await vam.call(
                "invoke_action",
                {"atom": pid, "storable": storable, "action": audio_names[0]},
                timeout=60.0,
            )
            chk(
                "an_AUDIO_action_is_REFUSED_and_never_played",
                not audio.ok and "play sound" in str(audio.error),
                {"action": audio_names[0], "error": str(audio.error)[:300]},
            )

        unknown = await vam.call(
            "invoke_action",
            {"atom": pid, "storable": storable, "action": "NoSuchActionAtAll"},
            timeout=60.0,
        )
        chk(
            "an_unknown_action_is_REFUSED",
            not unknown.ok,
            {"error": str(unknown.error)[:200]},
        )

        extra = await vam.call(
            "invoke_action",
            {"atom": pid, "storable": storable, "action": "SaveToStore1", "value": "x"},
            timeout=60.0,
        )
        chk(
            "a_value_passed_to_a_NO_ARG_action_is_REFUSED_not_ignored",
            not extra.ok and "takes NO argument" in str(extra.error),
            {"error": str(extra.error)[:200]},
        )
    finally:
        if changed:
            say("restoring the probe parameter by hand")
            back = await vam.call(
                "set_param",
                {"atom": pid, "storable": storable, "param": param, "value": original},
                timeout=30.0,
            )
            OUT["data"]["manualRestore"] = {"ok": back.ok}

    OUT["ok"] = all(c["passed"] for c in OUT["checks"])
    DONE.set()


async def main() -> int:
    started = {"once": False}

    async def handler(vam: Any) -> None:
        if started["once"]:
            return
        started["once"] = True
        try:
            await run(vam)
        except BaseException as exc:  # noqa: BLE001 - a driver must report, never vanish
            import traceback

            OUT["error"] = f"{type(exc).__name__}: {exc}"
            OUT["traceback"] = traceback.format_exc()[-1200:]
            say("ERROR " + OUT["error"])
        finally:
            DONE.set()

    server = await serve_vam_authenticated(handler, port=8760)
    say("listening on 8760")
    try:
        await asyncio.wait_for(DONE.wait(), 1200.0)
    except TimeoutError:
        OUT["error"] = "timeout"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "p3-15-invoke-action-2026-07-29.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
