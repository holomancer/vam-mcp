# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Shared live-capture measurement helpers for the acceptance drivers.

EXTRACTED, not rewritten: every function here was moved verbatim out of
`p3_33_noise_floor.py` once a second driver needed the same measurement. The bodies are unchanged
apart from taking the driver's output dict and log prefix explicitly instead of closing over module
globals -- the alternative was a copy, and two copies of a noise-floor routine would drift the
moment one of them was corrected.

The constants live here for the same reason: a floor measured with a different warm-up or a
different sample count is not comparable with one measured here, and comparability is the entire
point of measuring two conditions.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
from pathlib import Path
from typing import Any

from phase1_exit import _png_grey_samples

from vam_mcp.acceptance import image_difference

#: Captures per condition. 4 gives 6 pairwise diffs -- a distribution, not an anecdote.
SAMPLES_PER_CONDITION = 4

#: Captures DISCARDED after any state change, before measurement starts.
#:
#: A run of `p3_33_noise_floor.py` was INVALID for a reason that was mine. A 2-second sleep after
#: the freeze toggle was a MAGIC DELAY, and the first frozen capture caught the Person mid-resolve
#: -- bulging eyes, unresolved face -- which alone more than doubled that condition's floor
#: (0.052 -> 0.113) and produced the absurd reading that freezing makes a scene NOISIER. Looking at
#: the image settled it in seconds; the numbers alone would have sent me hunting a phantom.
#:
#: This is a WARM-UP, not outlier rejection: the count is fixed in advance, applied IDENTICALLY to
#: every condition, and the discarded captures are still reported so nothing is hidden. Dropping
#: whichever samples looked wrong AFTER seeing them would be exactly the dishonest version.
WARMUP_CAPTURES = 2


async def capture(
    vam: Any, label: str, *, out: dict[str, Any], vam_root: Path, shot_dir: str, say: Any
) -> list[float]:
    """One screenshot, decoded to greyscale samples. Records SIZE and SHA so "identical bytes" is
    an observation rather than a deduction."""
    rel = f"{shot_dir}/{label}.png"
    target = vam_root / rel
    if target.exists():
        target.unlink()
    resp = await vam.call("screenshot", {"path": rel, "includeUi": "false"}, timeout=120.0)
    for _ in range(30):
        if target.exists() and target.stat().st_size > 0:
            break
        await asyncio.sleep(1.0)
    digest, size = "", 0
    if target.exists():
        raw = target.read_bytes()
        size, digest = len(raw), hashlib.sha256(raw).hexdigest()[:16]
    out.setdefault("captures", {})[label] = {
        "ok": resp.ok,
        "bytes": size,
        "sha256_16": digest,
    }
    return _png_grey_samples(str(target))


def spread(shots: list[list[float]]) -> dict[str, Any]:
    """Every pairwise diff among a set of captures, as a distribution."""
    usable = [s for s in shots if s and len(s) == len(shots[0])]
    diffs = [image_difference(a, b) for a, b in itertools.combinations(usable, 2)]
    return {
        "captures": len(usable),
        "pairs": len(diffs),
        "diffs": diffs,
        "mean": (sum(diffs) / len(diffs)) if diffs else None,
        "max": max(diffs) if diffs else None,
    }


async def noise_floor(
    vam: Any, tag: str, *, out: dict[str, Any], vam_root: Path, shot_dir: str, say: Any
) -> dict[str, Any]:
    """Every pairwise diff among N back-to-back captures of an unchanged scene.

    Takes `WARMUP_CAPTURES` extra shots FIRST and excludes them from the measurement, identically
    in every condition. The warm-up's own spread is reported alongside, so a condition that never
    settles is visible rather than absorbed.
    """
    kw = {"out": out, "vam_root": vam_root, "shot_dir": shot_dir, "say": say}
    warm = [await capture(vam, f"{tag}_warm{i}", **kw) for i in range(WARMUP_CAPTURES)]
    shots = [await capture(vam, f"{tag}{i}", **kw) for i in range(SAMPLES_PER_CONDITION)]
    result = spread(shots)
    result["warmupSpread"] = spread(warm + shots[:1]) if warm else None
    result["warmupDiscarded"] = len(warm)
    out.setdefault("floors", {})[tag] = result
    say(f"  floor[{tag}]: {result['pairs']} pairs, mean={result['mean']}, max={result['max']}")
    return result


#: How long to let the freeze aggregate settle after a set that disagrees with the request.
#:
#: NOT a magic delay, and not added until the cause was known. `freezeAnimation` is
#: `_freezeAnimation || _isLoading || _resetSimulation || !_autoSimulation`, and a BISECT identified
#: the trigger: `set_atom_state {on:false}` then `{on:true}` on a Person starts a simulation
#: reset, which holds the aggregate on through the unobservable `_resetSimulation` term. Measured
#: live, the release was WITNESSED at t=1.0s. This bound is ~5x that, and the wait is a STABILITY
#: CONDITION --
#: it polls until the aggregate matches the request and REPORTS how long it took, rather than
#: sleeping a fixed amount and hoping.
FREEZE_SETTLE_TIMEOUT_SEC = 5.0
FREEZE_SETTLE_POLL_SEC = 0.25


async def freeze(
    vam: Any, on: bool | None, *, say: Any, settle: float = FREEZE_SETTLE_TIMEOUT_SEC
) -> Any:
    """Set or QUERY VaM's animation freeze. Omitting `on` reads without writing, which is what lets
    a driver restore the caller's state instead of guessing it.

    After a SET that does not immediately agree, waits for the aggregate to settle -- because the
    setter cannot refuse (the IL assigns unconditionally), so a disagreement means another term is
    transiently holding it, not that the write failed.
    """
    args: dict[str, Any] = {} if on is None else {"on": "true" if on else "false"}
    resp = await vam.call("freeze", args, timeout=30.0)
    content = resp.content if isinstance(resp.content, dict) else {}

    if on is not None and settle > 0:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + settle
        waited = 0.0
        while str(content.get("frozen", "")).lower() != str(bool(on)).lower():
            if loop.time() >= deadline:
                content = dict(content, settleTimedOutSec=waited)
                break
            await asyncio.sleep(FREEZE_SETTLE_POLL_SEC)
            waited += FREEZE_SETTLE_POLL_SEC
            probe = await vam.call("freeze", {}, timeout=30.0)  # QUERY: never writes
            content = probe.content if isinstance(probe.content, dict) else content
            content = dict(content, settledAfterSec=waited)
    holders = content.get("holders") or {}
    held = [k for k, v in holders.items() if str(v).lower() == "true"]
    say(
        f"  freeze(on={on}) -> frozen={content.get('frozen')} "
        f"masked={content.get('flagMasked')} holders={held or 'none'}"
    )
    if content.get("note"):
        say("    note: " + str(content["note"]))
    return content
