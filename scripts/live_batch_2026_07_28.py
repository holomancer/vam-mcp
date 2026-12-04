# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""STAGED LIVE BATCH: the `batch` op, the ~10k-morph budget, and `view-set`. ONE VaM launch.

Four backlog ids depend on things that have only ever run against a stub or not at all. VaM startup
is the expensive part, so they run together.

--- 1. P2-09, the `batch` op (NEVER run against real VaM) --------------------------------------
PREDICTION 1a: a batch of sync ops returns per-op results, in order, with indices matching what was
  sent. REFUTING: results out of order or missing -> the index mapping is wrong and a caller cannot
  tell which of its N ops failed.
PREDICTION 1b: an ASYNC op (`transform`) inside a batch is refused `not_batchable` AND ITS
  COROUTINE NEVER STARTS. The live observable is an EFFECT: the controller must not move. A started
  coroutine would both move the controller and later answer over the batch's request id.
  REFUTING: the controller moves -> the refusal happens after dispatch and this frame's reply can be
  corrupted. That is the failure the whole allow-list design exists to prevent.
  CONTROL: the SAME transform sent on its own MUST move the controller. Without that, "did not move"
  would read identically if the args were malformed, and would prove nothing.
PREDICTION 1c: an over-cap batch (9 > MaxBatchOps 8) is refused WHOLESALE, carrying no `okCount`.
  REFUTING: it runs anyway, or runs some -> the queue-fairness cap is decorative.

--- 2. P2-09's caller, live: add_light_rig costs 9 frames not 30 -------------------------------
PREDICTION 2: driven through a REAL CoreDispatcher over the live transport, `add_light_rig` sends
  exactly 9 wire frames carrying 30 ops. The known answer (30) comes from `lighting.light_plan`, an
  INDEPENDENT source, not from the batching code. REFUTING: 30 frames means the batch never engages
  live; carrying <30 ops means work was silently dropped, which would make the frame saving a lie.

--- 3. P1-16 + P1-17's shared clause: a REAL ~10k-morph describe_atom stays within budget -------
PREDICTION 3: the HUB's `describe_atom` response over a real Person is BOUNDED -- at most
  DESCRIBE_MAX_PAGE items and no item longer than DESCRIBE_MAX_ITEM_CHARS -- even though the atom
  really does carry thousands of morphs. The morph count is established INDEPENDENTLY by the
  `find_morphs` op, a different code path. REFUTING: an unbounded page, or an atom that turns out to
  have few morphs (then the run proves nothing and must NOT be graded as a pass -- a vacuous
  measurement is not evidence in either direction).

--- 4. P3-02: `view-set` live ------------------------------------------------------------------
PREDICTION 4: `camera` mode `view-set` returns one entry PER REQUESTED ANGLE, each carrying a
  visibility report. REFUTING: fewer entries than angles, or no visibility data -> the mode the
  acceptance names does not actually deliver occlusion-scored shots.
NOT GRADED HERE: skin-correctness of the pixels. P3-01 spike A already established the capture path
  renders real skin (lit_fraction 0.923) and re-deriving it would cost a session to prove something
  already known. This run grades the STRUCTURAL half only, and P3-02 closes on that clause alone.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from live_link import serve_vam_authenticated  # noqa: E402

from vam_mcp.core_tools import DESCRIBE_MAX_ITEM_CHARS, CoreDispatcher
from vam_mcp.errors import _is_true  # noqa: E402
from vam_mcp.lighting import DEFAULT_PRESET, light_plan  # noqa: E402
from vam_mcp.op_queue import SerialOpQueue  # noqa: E402
from vam_mcp.policy import PolicyEngine  # noqa: E402
from vam_mcp.tools.schema_parts import DESCRIBE_MAX_PAGE
from vam_mcp.transport import TransportError  # noqa: E402

EVIDENCE = Path(__file__).resolve().parent.parent / "docs" / "evidence"
SCENE = "Saves/scene/MeshedVR/default.json"

OUT: dict[str, Any] = {"ok": False, "checks": [], "data": {}}
DONE = asyncio.Event()


def say(msg: str) -> None:
    print("[live-batch] " + msg, flush=True)


def chk(name: str, passed: bool, detail: Any = "") -> bool:
    OUT["checks"].append({"check": name, "passed": bool(passed), "detail": detail})
    say(("PASS " if passed else "FAIL ") + name)
    return bool(passed)


class CountingTransport:
    """Delegates to the live transport and COUNTS frames -- the unit P2-09 is about."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.frames: list[tuple[str, dict[str, Any]]] = []

    async def call(
        self, tool: str, arguments: dict[str, Any], *, timeout: float | None = None
    ) -> Any:
        self.frames.append((tool, arguments))
        return await self._inner.call(tool, arguments, timeout=timeout)

    def events(self) -> Any:
        return self._inner.events()


async def wait_ready(vam: Any) -> None:
    for _ in range(300):
        try:
            resp = await vam.call("ping", {}, timeout=15.0)
        except TransportError:
            await asyncio.sleep(1.0)
            continue
        if resp.ok and isinstance(resp.content, dict) and _is_true(resp.content.get("ready")):
            return
        await asyncio.sleep(1.0)
    raise RuntimeError("VaM never reported ready")


def op(tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"tool": tool, "arguments": args or {}}


async def read_pos(vam: Any, atom: str, ctrl: str) -> Any:
    resp = await vam.call("transform", {"atom": atom, "controller": ctrl}, timeout=30.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    return content.get("position")


async def check_batch(vam: Any, person: str) -> None:
    # --- 1a: per-op results, in order -----------------------------------------------------
    resp = await vam.call(
        "batch", {"ops": [op("ping"), op("list_atoms"), op("ping")]}, timeout=60.0
    )
    content = resp.content if isinstance(resp.content, dict) else {}
    OUT["data"]["batchBasic"] = content
    entries = content.get("ops") or []
    chk(
        "batch_ran_every_op_and_indexed_the_results",
        resp.ok
        and int(content.get("count") or 0) == 3
        and int(content.get("okCount") or 0) == 3
        and [int(e.get("index", -1)) for e in entries] == [0, 1, 2]
        and [e.get("tool") for e in entries] == ["ping", "list_atoms", "ping"],
        {"count": content.get("count"), "okCount": content.get("okCount")},
    )

    # --- 1b: an ASYNC op cannot get inside, proven BY EFFECT -------------------------------
    before = await read_pos(vam, person, "hipControl")
    move = {
        "atom": person,
        "controller": "hipControl",
        "position": {"x": 0.0, "y": 1.4, "z": 0.35},
    }
    resp = await vam.call("batch", {"ops": [op("ping"), op("transform", move)]}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    OUT["data"]["batchAsync"] = content
    refused = (content.get("ops") or [{}, {}])[1].get("result") or {}
    after = await read_pos(vam, person, "hipControl")
    chk(
        "an_ASYNC_op_is_refused_and_its_coroutine_NEVER_started",
        (not _is_true(refused.get("ok")))
        and refused.get("category") == "not_batchable"
        and before == after,
        {
            "category": refused.get("category"),
            "posBefore": before,
            "posAfter": after,
            "meaning": "an unchanged controller is the EFFECT proving nothing was dispatched",
        },
    )

    # CONTROL: the same payload alone MUST move it, or the zero above means nothing.
    await vam.call("transform", move, timeout=60.0)
    moved = await read_pos(vam, person, "hipControl")
    chk(
        "CONTROL_the_same_payload_DOES_move_it_when_sent_alone",
        moved != before,
        {"posBefore": before, "posAfterDirect": moved},
    )

    # --- 1c: over-cap refused wholesale ----------------------------------------------------
    resp = await vam.call("batch", {"ops": [op("ping")] * 9}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    OUT["data"]["batchOverCap"] = {"ok": resp.ok, "error": str(resp.error)[:160]}
    chk(
        "an_over_cap_batch_is_refused_WHOLESALE",
        (not resp.ok) and "okCount" not in json.dumps(content),
        {"ok": resp.ok, "error": str(resp.error)[:160]},
    )


async def check_rig(disp: CoreDispatcher, counting: CountingTransport) -> None:
    plan = light_plan((0.0, 1.5, 0.0), DEFAULT_PRESET, 1.0)
    expected_ops = sum(1 + len(s.params) + 1 for s in plan)  # INDEPENDENT known answer
    start = len(counting.frames)
    res = await disp.add_light_rig("live", "batchrun", {"aim": {"x": 0.0, "y": 1.5, "z": 0.0}})
    frames = counting.frames[start:]
    carried = sum(len(a.get("ops", [])) if t == "batch" else 1 for t, a in frames)
    OUT["data"]["rig"] = {
        "ok": res.ok,
        "frames": len(frames),
        "tools": [t for t, _ in frames],
        "opsCarried": carried,
        "expectedOps": expected_ops,
        "content": res.content if isinstance(res.content, dict) else None,
    }
    chk(
        "add_light_rig_costs_NINE_frames_not_thirty",
        res.ok and len(frames) == 9,
        {"frames": len(frames), "tools": [t for t, _ in frames]},
    )
    chk(
        "the_nine_frames_still_CARRY_all_thirty_ops",
        carried == expected_ops == 30,
        {
            "carried": carried,
            "expected": expected_ops,
            "meaning": "fewer ops would mean work was dropped, not saved",
        },
    )


async def resolve_person(vam: Any) -> str:
    """Re-resolve the Person NOW. A uid captured earlier can go stale: this run held "Person",
    which existed and moved, yet by this check the live uid was "Girl"."""
    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    for a in content.get("items") or []:
        if str(a.get("type")) == "Person":
            return str(a.get("id"))
    return ""


async def check_describe(disp: CoreDispatcher, vam: Any, person: str) -> None:
    fresh = await resolve_person(vam)
    OUT["data"]["personAtCheck3"] = {"captured": person, "fresh": fresh}
    person = fresh or person
    # The atom's real morph count, from an INDEPENDENT op (find_morphs), not from describe_atom.
    resp = await vam.call("find_morphs", {"atom": person, "keyword": "e"}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    total = int(content.get("matched") or 0)
    OUT["data"]["morphs"] = {
        "reportedTotal": total,
        "ok": resp.ok,
        "error": str(resp.error)[:300],
        "raw": content,
    }

    res = await disp.describe_atom("live", "batchrun", {"atom": person, "storable": "geometry"})
    body = res.content if isinstance(res.content, dict) else {}
    OUT["data"]["describeError"] = {
        "ok": res.ok,
        "error": str(res.error)[:300],
        "category": res.category,
    }
    items = body.get("items") or body.get("params") or []
    longest = max((len(json.dumps(i)) for i in items), default=0)
    size = len(json.dumps(body))
    OUT["data"]["describe"] = {
        "ok": res.ok,
        "itemCount": len(items),
        "longestItemChars": longest,
        "responseBytes": size,
        "maxPage": DESCRIBE_MAX_PAGE,
        "maxItemChars": DESCRIBE_MAX_ITEM_CHARS,
    }
    # A vacuous measurement must not be graded EITHER WAY: if this atom has no large morph bank,
    # the run cannot answer the question it was staged to answer.
    if total < 1000:
        chk(
            "CANNOT_GRADE_the_atom_has_too_few_morphs_to_test_the_budget",
            False,
            {
                "reportedTotal": total,
                "meaning": "not a failure of the budget -- the run could not stage the condition",
            },
        )
        return
    chk(
        "a_REAL_large_morph_atom_describes_within_the_BOUNDED_page",
        res.ok and len(items) <= DESCRIBE_MAX_PAGE and longest <= DESCRIBE_MAX_ITEM_CHARS,
        OUT["data"]["describe"],
    )


async def check_view_set(vam: Any, person: str, key_points: list[Any]) -> None:
    # view-set FITS and SCORES against key points, so it refuses without them -- the subject's head
    # and root, read from list_atoms (P3-04), are exactly what a caller would have.
    angles = ["front", "left", "right", "back"]
    resp = await vam.call(
        "camera",
        # `subjects`, NOT `atom`. There is no `atom` arg on camera: the hub's schema is
        # additionalProperties:false so it would REJECT one, but this driver talks to the BRIDGE
        # directly, which simply ignores an unknown key -- so the old `"atom": person` silently
        # declared NO subject. The subject then counts as its own occluder, the camera is pulled
        # onto its surface, and every key point scores invisible. That is the exact failure P3-32
        # root-caused (requested z=5.28, placed z=0.27, 0 of 2 key points visible).
        {"mode": "view-set", "subjects": [person], "angles": angles, "keyPoints": key_points},
        timeout=180.0,
    )
    content = resp.content if isinstance(resp.content, dict) else {}
    views = content.get("angles") or []
    OUT["data"]["viewSet"] = {"ok": resp.ok, "error": str(resp.error)[:200], "content": content}
    scored = [v for v in views if isinstance(v, dict) and "visibleKeyPoints" in v]
    chk(
        "view_set_returns_one_OCCLUSION_SCORED_entry_per_angle",
        resp.ok and len(views) == len(angles) and len(scored) == len(angles),
        {
            "requested": len(angles),
            "returned": len(views),
            "withVisibility": len(scored),
            "notGraded": "skin-correctness (P3-01 spike A already established the capture path)",
        },
    )


async def run(vam: Any) -> None:
    await wait_ready(vam)
    say("VaM ready; loading " + SCENE)
    await vam.call("load_scene", {"path": SCENE, "timeout": 240.0}, timeout=300.0)

    resp = await vam.call("list_atoms", {}, timeout=60.0)
    content = resp.content if isinstance(resp.content, dict) else {}
    atoms = content.get("items") or []
    person = next(
        (a.get("id") or a.get("uid") for a in atoms if str(a.get("type")) == "Person"), None
    )
    OUT["data"]["person"] = person
    if not person:
        raise RuntimeError("no Person atom in the loaded scene; the batch cannot run")
    say("person = " + str(person))
    prow = next((a for a in atoms if (a.get("id") or a.get("uid")) == person), {})
    key_points = [p for p in (prow.get("headPosition"), prow.get("position")) if p]
    OUT["data"]["keyPoints"] = key_points

    counting = CountingTransport(vam)
    queue = SerialOpQueue()
    queue.start()
    disp = CoreDispatcher(transport=counting, queue=queue, policy=PolicyEngine(), now=time.time)
    try:
        say("1. batch op")
        await check_batch(vam, str(person))
        say("2. add_light_rig frame count")
        await check_rig(disp, counting)
        say("3. describe_atom budget")
        await check_describe(disp, vam, str(person))
        say("4. view-set")
        await check_view_set(vam, str(person), key_points)
    finally:
        await queue.aclose()

    OUT["ok"] = all(c["passed"] for c in OUT["checks"])
    DONE.set()


async def main() -> int:
    started = {"once": False}

    async def handler(vam: Any) -> None:
        if started["once"]:
            say("ignoring a reconnect")
            return
        started["once"] = True
        try:
            await run(vam)
        except BaseException as exc:  # noqa: BLE001 - a driver must report, never vanish
            import traceback

            OUT["error"] = f"{type(exc).__name__}: {exc}"
            OUT["traceback"] = traceback.format_exc()[-2000:]
            say("ERROR " + OUT["error"])
        finally:
            DONE.set()

    server = await serve_vam_authenticated(handler, port=8760)
    say("listening on 8760")
    try:
        await asyncio.wait_for(DONE.wait(), 1200.0)
    except TimeoutError:
        OUT["error"] = "timeout waiting for the run to finish"
    finally:
        server.close()
        await server.wait_closed()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    out_path = EVIDENCE / "live-batch-2026-07-28.json"
    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump(OUT, handle, indent=2, default=str)
    for entry in OUT["checks"]:
        print(("PASS " if entry["passed"] else "FAIL ") + entry["check"], flush=True)
    say("evidence -> " + str(out_path))
    return 0 if OUT.get("ok") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
