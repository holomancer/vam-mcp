# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""G-045 / D-064: what a lease read sees beside a REAL process rewriting the file.

The numbers behind `lease.READ_RETRY_S` / `READ_TIMEOUT_S` come from this script (2026-11-28, the
dev machine; spec `docs/superpowers/specs/2026-11-28-g045-lease-transient-reads-design.md`). Run it
again before changing either constant.

    python scripts/g045_lease_read_race.py [dir] [seconds]

A child process rewrites a lease doc in `dir` (default: a new temp folder; NEVER point it at a real
VaM's claude_coord) with `lease.write_doc` under `lease.locked`, in a loop. This process reads the
same file in a loop, two ways per turn:

- RAW, `Path.read_text` + `json.loads`: counts PermissionError, FileNotFoundError and any other
  error. A failed raw read is retried at once, in a tight loop, until it succeeds, and that time is
  the failure WINDOW (one list per kind);
- `lease.read_doc`: counts reads that lost the `vam.monitor` block (the G-045 bug: the old lenient
  read returned an empty doc), reads that raised `LeaseUnreadable` (a window longer than the
  retry), and how often its own retry slept (so a run where `read_doc` never met the race shows
  as such, not as a pass).

It prints one JSON line. The first runs (2026-11-28, 5 s each, an earlier version of this script
that did not retry the raw read): 54 and 80 writes, ~35,000 reads, 48 and 69 raw PermissionErrors
and no other error; the 80-write run had 51 windows, 1.5 ms median and 8.3 ms longest. With the
old `read_doc`, its lost-monitor count equalled the raw count (48, 73); since G-045 both
`readDoc*` counts are 0. The replace race is a Windows effect: on POSIX every count is 0.

2026-12-16 (Windows 11 10.0.26300, D-064 amended): under load the raw read ALSO meets the file
MISSING, with its `.tmp` still beside it, for as long as the writer's rename call blocks (up to
82 ms seen; about one rename in 15,000 with a reader that only asks for the attributes). Hence
`rawMissing` and its windows; `readDocLostMonitor` must stay 0 with them.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from vam_mcp import lease


def _doc(generation: int) -> dict[str, Any]:
    doc = lease.empty_doc()
    doc["generation"] = generation
    doc["vam"] = {"pid": 1, "launched_by": "claude:1", "monitor": {"maxPrivateGiB": 20}}
    return doc


def _writer(path: str, stop_at: float, counter: Any) -> None:
    p = Path(path)
    n = 0
    while time.time() < stop_at:
        with lease.locked(p):
            lease.write_doc(p, _doc(n))
        n += 1
    counter.value = n


def _raw_failure(path: Path) -> str | None:
    """None when a raw read succeeds; else the kind of replace it met."""
    try:
        json.loads(path.read_text(encoding="utf-8"))
    except PermissionError:
        return "permission"
    except FileNotFoundError:
        return "missing"
    return None


def _ms(values: list[float], pick: str) -> float:
    if not values:
        return 0
    ordered = sorted(values)
    value = ordered[len(ordered) // 2] if pick == "p50" else ordered[-1]
    return round(value * 1000, 3)


def main() -> int:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="g045-race-"))
    seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 5.0
    root.mkdir(parents=True, exist_ok=True)
    path = root / "vam_lease.json"
    lease.write_doc(path, _doc(0))
    retried = [0]

    def counting_sleep(s: float) -> None:
        retried[0] += 1
        time.sleep(s)

    # Only the time lease.py sees, so read_doc's own retries are counted.
    lease.time = SimpleNamespace(monotonic=time.monotonic, sleep=counting_sleep)  # type: ignore[assignment]
    stop_at = time.time() + seconds
    counter = mp.Value("i", 0)
    proc = mp.Process(target=_writer, args=(str(path), stop_at, counter))
    proc.start()
    reads = raw_other = lost = unreadable = 0
    raw = {"permission": 0, "missing": 0}
    other_kinds: dict[str, int] = {}
    windows: dict[str, list[float]] = {"permission": [], "missing": []}
    while time.time() < stop_at:
        reads += 1
        try:
            kind = _raw_failure(path)
            if kind is not None:
                raw[kind] += 1
                began = time.perf_counter()
                while (again := _raw_failure(path)) is not None:
                    raw[again] += 1
                windows[kind].append(time.perf_counter() - began)
        except (OSError, ValueError) as exc:
            raw_other += 1
            other_kinds[type(exc).__name__] = other_kinds.get(type(exc).__name__, 0) + 1
        try:
            doc = lease.read_doc(path)
        except lease.LeaseUnreadable:
            unreadable += 1
            continue
        record = doc.get("vam")
        if not isinstance(record, dict) or "monitor" not in record:
            lost += 1
    proc.join()
    print(
        json.dumps(
            {
                "seconds": seconds,
                "writes": counter.value,
                "reads": reads,
                "rawPermissionError": raw["permission"],
                "rawMissing": raw["missing"],
                "rawOther": raw_other,
                "otherKinds": other_kinds,
                "failureWindows": len(windows["permission"]),
                "p50WindowMs": _ms(windows["permission"], "p50"),
                "maxWindowMs": _ms(windows["permission"], "max"),
                "missingWindows": len(windows["missing"]),
                "maxMissingWindowMs": _ms(windows["missing"], "max"),
                "readDocRetries": retried[0],
                "readDocLostMonitor": lost,
                "readDocUnreadable": unreadable,
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
