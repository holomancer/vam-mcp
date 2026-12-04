# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""VaM's and the system's memory, read by the HUB through the operating system.

Spec: docs/superpowers/specs/2026-11-20-vam-memory-watchdog-logs-design.md (requests 1 and 6 of the
performance session). Why the hub and not the bridge: the G-029 heavy load paged for ~8 min and
every bridge call timed out -- the figures that explain a hung VaM have to come from outside it.

Rules:
- Every figure is in BYTES (`units: "bytes"`); limits elsewhere are in GiB.
- A figure that could not be read is ABSENT and named in `unreadable`, never a 0.
- Several VaMs: all listed in `processes`, `process` is None -- no guess at which one is meant.
- The effects are injected (`MemoryOps`), so every rule is tested with no VaM and on any OS; the
  real ones (`real_memory_ops`) are Windows-only and use ctypes (the hub adds no dependency).

ASCII-only.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

#: Windows FILETIME (100 ns ticks since 1601-01-01) of the Unix epoch.
FILETIME_EPOCH_OFFSET = 116_444_736_000_000_000

#: What `process_memory` may report. `pageFaults` counts soft AND hard faults together, so it is
#: NOT a paging-to-disk signal (perf review); commit vs physical, and available RAM, are.
PROCESS_KEYS: tuple[str, ...] = (
    "privateBytes",
    "peakPrivateBytes",
    "workingSetBytes",
    "peakWorkingSetBytes",
    "pageFaults",
)
SYSTEM_KEYS: tuple[str, ...] = (
    "commitBytes",
    "commitPeakBytes",
    "commitLimitBytes",
    "physicalTotalBytes",
    "availableBytes",
)

#: The window's bounds. A whole load is the launch MONITOR's job: a blocking call longer than the
#: MCP client's own tool timeout fails in the client (perf review).
MAX_WINDOW_S = 120.0
MIN_HZ = 0.25
MAX_HZ = 4.0


@dataclass(frozen=True)
class MemoryOps:
    #: pid -> the PROCESS_KEYS it could read, or None when the process could not be read at all.
    process_memory: Callable[[int], Mapping[str, int] | None]
    #: the SYSTEM_KEYS it could read (a missing key = unreadable).
    system_memory: Callable[[], Mapping[str, int]]
    #: bytes of pagefile in use, summed over pagefiles; None when unreadable.
    pagefile_in_use: Callable[[], int | None]
    #: False when VaM's window has not pumped messages for ~5 s (IsHungAppWindow); None when it has
    #: no window yet. REPORT-ONLY: VaM legitimately stops answering during a load.
    responding: Callable[[int], bool | None]


def filetime_to_epoch(filetime: int) -> float:
    """A Windows FILETIME (as `vam_process` records a process's creation time) in Unix seconds."""
    return (filetime - FILETIME_EPOCH_OFFSET) / 10_000_000


def _utc(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _note(unreadable: list[str], reasons: dict[str, str], name: str, why: str) -> None:
    """Name an absent figure and say WHY (spec anti-goal: absent, with the reason; review M14)."""
    if name not in unreadable:
        unreadable.append(name)
        reasons[name] = why


def _process_block(
    pid: int,
    ops: MemoryOps,
    started: Callable[[int], int | None],
    t: float,
    unreadable: list[str],
    reasons: dict[str, str],
) -> dict[str, Any]:
    block: dict[str, Any] = {"pid": pid}
    figures = ops.process_memory(pid)
    if figures is None:
        _note(
            unreadable,
            reasons,
            "process",
            "the process could not be opened or read (it exited, or access was denied)",
        )
    else:
        for key in PROCESS_KEYS:
            value = figures.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                block[key] = value
            else:
                _note(unreadable, reasons, key, "the OS did not report it")
    answering = ops.responding(pid)
    if answering is None:
        _note(unreadable, reasons, "responding", "VaM has no visible main window yet")
    else:
        block["responding"] = answering
    created = started(pid)
    if created is None:
        _note(unreadable, reasons, "uptimeS", "the process creation time could not be read")
    else:
        block["uptimeS"] = round(t - filetime_to_epoch(created), 3)
    return block


def reading(
    pids: list[int],
    ops: MemoryOps,
    *,
    started: Callable[[int], int | None],
    now: Callable[[], float],
) -> dict[str, Any]:
    """One reading: the system, and the VaM process(es) in `pids` (see the module rules)."""
    t = now()
    unreadable: list[str] = []
    reasons: dict[str, str] = {}
    system: dict[str, Any] = {}
    figures = ops.system_memory()
    for key in SYSTEM_KEYS:
        value = figures.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            system[key] = value
        else:
            _note(unreadable, reasons, key, "the OS performance counters could not be read")
    pagefile = ops.pagefile_in_use()
    if pagefile is None:
        _note(unreadable, reasons, "pagefileInUseBytes", "the pagefile usage could not be read")
    else:
        system["pagefileInUseBytes"] = pagefile
    out: dict[str, Any] = {"at": _utc(t), "units": "bytes", "system": system}
    blocks = [_process_block(pid, ops, started, t, unreadable, reasons) for pid in pids]
    out["process"] = blocks[0] if len(blocks) == 1 else None
    if len(blocks) > 1:
        out["processes"] = blocks
    out["unreadable"] = unreadable
    if reasons:
        out["reasons"] = reasons
    return out


def _point(r: Mapping[str, Any], offset: float) -> dict[str, Any]:
    """A compact sample: what a curve needs, not the whole reading (a 120 s x 4 Hz window would be
    a reply of hundreds of KB otherwise). Several VaMs: one entry per process (review M20)."""
    p: dict[str, Any] = {"t": round(offset, 3)}
    system = r.get("system") or {}
    for key in ("availableBytes", "commitBytes"):
        if key in system:
            p[key] = system[key]
    proc = r.get("process")
    if isinstance(proc, Mapping):
        for key in ("privateBytes", "workingSetBytes", "responding"):
            if key in proc:
                p[key] = proc[key]
    elif r.get("processes"):
        p["processes"] = [
            {k: q[k] for k in ("pid", "privateBytes", "workingSetBytes") if k in q}
            for q in r["processes"]
            if isinstance(q, Mapping)
        ]
    return p


async def sample(
    pids: Callable[[], list[int]],
    ops: MemoryOps,
    *,
    started: Callable[[int], int | None],
    now: Callable[[], float],
    sleep: Callable[[float], Awaitable[None]],
    seconds: float,
    hz: float = 1.0,
) -> dict[str, Any]:
    """Readings every 1/hz s for `seconds` (both ends included): the compact curve, the peaks and
    the minimum available RAM. Hub-side; each reading runs off the event loop (review I4), and the
    schedule keeps to a deadline so slow readings never stretch the window (review M13). Never
    on the VaM lane, never the lease."""
    if not 0.0 <= seconds <= MAX_WINDOW_S:
        raise ValueError(
            f"seconds must be between 0 and {MAX_WINDOW_S:g}; for a whole load start a monitor "
            "at launch (vam_process launch {monitor: {}})"
        )
    if not MIN_HZ <= hz <= MAX_HZ:
        raise ValueError(f"hz must be between {MIN_HZ:g} and {MAX_HZ:g}")
    count = int(seconds * hz) + 1
    start = now()
    samples: list[dict[str, Any]] = []
    peak: dict[str, int] = {}
    by_pid: dict[int, dict[str, int]] = {}
    least: dict[str, int] = {}
    last: dict[str, Any] = {}
    for i in range(count):
        r = await asyncio.to_thread(lambda: reading(pids(), ops, started=started, now=now))
        samples.append(_point(r, now() - start))
        procs = _all_processes(r)
        for proc in procs:
            mine = by_pid.setdefault(int(proc.get("pid", -1)), {})
            for key in ("privateBytes", "peakPrivateBytes", "workingSetBytes"):
                v = proc.get(key)
                if isinstance(v, int):
                    mine[key] = max(mine.get(key, v), v)
        system = r["system"]
        for key in ("commitBytes", "commitPeakBytes"):
            if key in system:
                peak[key] = max(peak.get(key, system[key]), system[key])
        if "availableBytes" in system:
            v = system["availableBytes"]
            least["availableBytes"] = min(least.get("availableBytes", v), v)
        last = r
        if i < count - 1:
            await sleep(max(0.0, start + (i + 1) / hz - now()))
    if len(by_pid) == 1:
        peak.update(next(iter(by_pid.values())))
    out: dict[str, Any] = {
        "units": "bytes",
        "seconds": seconds,
        "hz": hz,
        "samples": samples,
        "peak": peak,
        "min": least,
        "last": last,
    }
    if len(by_pid) > 1:
        out["peakByPid"] = {str(pid): v for pid, v in by_pid.items()}
    return out


def _all_processes(r: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if isinstance(r.get("process"), Mapping):
        return [r["process"]]
    return [p for p in r.get("processes") or [] if isinstance(p, Mapping)]


# --- real effects (Windows, ctypes) ---------------------------------------------------------------
# Review M12: PRIVATE WinDLL handles with full argtypes/restypes. ctypes.windll is shared by the
# whole process, so setting a restype there changed behaviour for every other caller; and without
# argtypes a HANDLE/HWND past 2^31 would not pass at all.


def real_memory_ops() -> MemoryOps:
    return MemoryOps(
        process_memory=_win_process_memory,
        system_memory=_win_system_memory,
        pagefile_in_use=_win_pagefile_in_use,
        responding=_win_responding,
    )


@functools.cache
def _win() -> Any:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined, unused-ignore]
    psapi = ctypes.WinDLL("psapi", use_last_error=True)  # type: ignore[attr-defined, unused-ignore]
    ntdll = ctypes.WinDLL("ntdll")  # type: ignore[attr-defined, unused-ignore]
    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined, unused-ignore]
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD)
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    psapi.GetPerformanceInfo.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    psapi.GetPerformanceInfo.restype = wintypes.BOOL
    ntdll.NtQuerySystemInformation.argtypes = (
        ctypes.c_ulong,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong),
    )
    ntdll.NtQuerySystemInformation.restype = ctypes.c_long
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (enum_proc, wintypes.LPARAM)
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetWindow.restype = wintypes.HWND
    user32.IsHungAppWindow.argtypes = (wintypes.HWND,)
    user32.IsHungAppWindow.restype = wintypes.BOOL
    return {
        "kernel32": kernel32,
        "psapi": psapi,
        "ntdll": ntdll,
        "user32": user32,
        "enum_proc": enum_proc,
    }


def _win_process_memory(pid: int) -> dict[str, int] | None:
    import ctypes
    from ctypes import wintypes

    class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):  # noqa: N801 - the Win32 name
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    win = _win()
    # PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ
    handle = win["kernel32"].OpenProcess(0x1000 | 0x0010, False, pid)
    if not handle:
        return None
    try:
        counters = PROCESS_MEMORY_COUNTERS_EX()
        counters.cb = ctypes.sizeof(counters)
        if not win["psapi"].GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return None
        return {
            "privateBytes": int(counters.PrivateUsage),
            "peakPrivateBytes": int(counters.PeakPagefileUsage),
            "workingSetBytes": int(counters.WorkingSetSize),
            "peakWorkingSetBytes": int(counters.PeakWorkingSetSize),
            "pageFaults": int(counters.PageFaultCount),
        }
    finally:
        win["kernel32"].CloseHandle(handle)


#: The page size, read once (it does not change while the machine runs; review M12).
_PAGE_SIZE: list[int] = []


def _perf_info() -> dict[str, int] | None:
    import ctypes
    from ctypes import wintypes

    class PERFORMANCE_INFORMATION(ctypes.Structure):  # noqa: N801 - the Win32 name
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("CommitTotal", ctypes.c_size_t),
            ("CommitLimit", ctypes.c_size_t),
            ("CommitPeak", ctypes.c_size_t),
            ("PhysicalTotal", ctypes.c_size_t),
            ("PhysicalAvailable", ctypes.c_size_t),
            ("SystemCache", ctypes.c_size_t),
            ("KernelTotal", ctypes.c_size_t),
            ("KernelPaged", ctypes.c_size_t),
            ("KernelNonpaged", ctypes.c_size_t),
            ("PageSize", ctypes.c_size_t),
            ("HandleCount", wintypes.DWORD),
            ("ProcessCount", wintypes.DWORD),
            ("ThreadCount", wintypes.DWORD),
        ]

    info = PERFORMANCE_INFORMATION()
    info.cb = ctypes.sizeof(info)
    if not _win()["psapi"].GetPerformanceInfo(ctypes.byref(info), info.cb):
        return None
    page = int(info.PageSize)
    if not _PAGE_SIZE:
        _PAGE_SIZE.append(page)
    return {
        "commitBytes": int(info.CommitTotal) * page,
        "commitPeakBytes": int(info.CommitPeak) * page,
        "commitLimitBytes": int(info.CommitLimit) * page,
        "physicalTotalBytes": int(info.PhysicalTotal) * page,
        "availableBytes": int(info.PhysicalAvailable) * page,
    }


def _win_system_memory() -> dict[str, int]:
    return _perf_info() or {}


def _win_pagefile_in_use() -> int | None:
    import ctypes

    if not _PAGE_SIZE and _perf_info() is None:
        return None
    page = _PAGE_SIZE[0]
    buf = ctypes.create_string_buffer(64 * 1024)
    needed = ctypes.c_ulong(0)
    # SystemPageFileInformation = 18; entries: SYSTEM_PAGEFILE_INFORMATION, chained by offset.
    status = _win()["ntdll"].NtQuerySystemInformation(18, buf, len(buf), ctypes.byref(needed))
    if status != 0:
        return None
    if needed.value == 0:
        return 0  # no pagefile configured: genuinely zero in use, and said by the OS
    total = 0
    offset = 0
    raw = buf.raw
    while True:
        next_entry = int.from_bytes(raw[offset : offset + 4], "little")
        in_use = int.from_bytes(raw[offset + 8 : offset + 12], "little")
        total += in_use * page
        if next_entry == 0:
            return total
        offset += next_entry
        if offset >= len(raw):
            return None


def _win_responding(pid: int) -> bool | None:
    import ctypes
    from ctypes import wintypes

    win = _win()
    user32 = win["user32"]
    found: list[Any] = []

    def visit(hwnd: Any, _lparam: Any) -> bool:
        owner = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        # GW_OWNER = 4: a top-level, unowned, visible window is the main one.
        if owner.value == pid and user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, 4):
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(win["enum_proc"](visit), 0)
    if not found:
        return None
    return not bool(user32.IsHungAppWindow(found[0]))
