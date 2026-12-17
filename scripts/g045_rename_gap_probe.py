# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""D-064 amended (2026-12-16): does a Windows rename leave the target name MISSING for a moment?

The evidence behind `lease._replace_in_flight` and `LEFTOVER_TMP_S`. Windows only. Run it again
before changing either; NEVER point <root> at a real VaM's claude_coord.

    python scripts/g045_rename_gap_probe.py <root> <pairs> <seconds> <ioburners> <writer> <reader>

writer: replace   -- tmp then os.replace (MoveFileExW REPLACE_EXISTING), like lease.write_doc
        classic   -- tmp then SetFileInformationByHandle(FileRenameInfo, ReplaceIfExists=TRUE)
        posix     -- tmp then FileRenameInfoEx with REPLACE_IF_EXISTS | POSIX_SEMANTICS
        none      -- control: the file is never touched
reader: open      -- CreateFileW(GENERIC_READ, share READ|WRITE) + ReadFile, like Python open()
        attrs     -- GetFileAttributesW only (holds no handle)
ioburners: processes that create, write, close and delete small files in <root>/io (scanner load).

Every reader failure is counted by its Win32 error AND NTSTATUS (RtlGetLastNtStatus). A not-found
failure records whether the .tmp sibling was there, and how long until the name came back (one
gap, counted once). Each writer times its rename calls (`renameOver5ms`, `gapMaxRenameUs`).

Results on the dev machine (Windows 11 Home 10.0.26300, 4 pairs, attrs readers, no io load):
`replace` 2 gaps in 32,539 renames, `classic` 1 in 33,528, `posix` 7 in 73,523, each with the
.tmp still there; a 45 s `posix` run had 8 gaps, the longest 81.2 ms, and its slowest rename call
82.1 ms. Control `none` (1.3M reads under 12 io burners): never missing. Renames also failed with
a sharing violation when no reader held a handle (`replaceRetries` with attrs readers), so another
component opens the fresh .tmp. Which kernel component leaves the gap was not pinned (that needs
an elevated trace).
"""

from __future__ import annotations

import ctypes
import json
import multiprocessing as mp
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

GENERIC_READ = 0x80000000
DELETE = 0x00010000
SHARE_RW = 0x1 | 0x2
SHARE_ALL = 0x7
OPEN_EXISTING = 3
INVALID = ctypes.c_void_p(-1).value

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
ntdll = ctypes.WinDLL("ntdll")
k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.ReadFile.argtypes = [
    wintypes.HANDLE,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.c_void_p,
]
k32.GetFileAttributesW.restype = wintypes.DWORD
k32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
k32.SetFileInformationByHandle.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
]
ntdll.RtlGetLastNtStatus.restype = ctypes.c_ulong


def _rename_by_handle(src: str, dst: str, posix: bool) -> None:
    h = k32.CreateFileW(src, DELETE, SHARE_ALL, None, OPEN_EXISTING, 0, None)
    if h == INVALID:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        name = dst.encode("utf-16-le")
        # FILE_RENAME_INFO: union{BOOLEAN ReplaceIfExists; DWORD Flags}; HANDLE RootDirectory;
        # DWORD FileNameLength; WCHAR FileName[1]
        size = 8 + 8 + 4 + len(name) + 2
        buf = ctypes.create_string_buffer(size + 8)
        if posix:
            flags = 0x1 | 0x2  # REPLACE_IF_EXISTS | POSIX_SEMANTICS
            ctypes.memmove(buf, ctypes.byref(ctypes.c_uint32(flags)), 4)
            klass = 22  # FileRenameInfoEx
        else:
            buf[0] = b"\x01"
            klass = 3  # FileRenameInfo
        ctypes.memmove(ctypes.addressof(buf) + 16, ctypes.byref(ctypes.c_uint32(len(name))), 4)
        ctypes.memmove(ctypes.addressof(buf) + 20, name, len(name))
        if not k32.SetFileInformationByHandle(h, klass, buf, size):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.CloseHandle(h)


def writer(path: str, stop_at: float, mode: str, out: mp.Queue[object]) -> None:
    p = Path(path)
    tmp = p.with_name(p.name + ".tmp")
    n = fails = 0
    slow_n, slow_max = [0], [0]
    if mode == "none":  # control: the file is never touched
        while time.time() < stop_at:
            time.sleep(0.1)
        out.put(("writer", {"writes": 0}))
        return
    while time.time() < stop_at:
        tmp.write_text(json.dumps({"generation": n, "pad": "x" * 200}), encoding="utf-8")
        while True:
            try:
                t0 = time.perf_counter()
                try:
                    if mode == "replace":
                        os.replace(tmp, p)
                    else:
                        _rename_by_handle(str(tmp), str(p), posix=mode == "posix")
                finally:
                    us = int((time.perf_counter() - t0) * 1e6)
                    slow = "renameOver5ms" if us > 5000 else None
                    if slow:
                        slow_n[0] += 1
                    slow_max[0] = max(slow_max[0], us)
                break
            except PermissionError:
                fails += 1
                time.sleep(0.05)
        n += 1
    out.put(
        (
            "writer",
            {
                "writes": n,
                "replaceRetries": fails,
                "renameOver5ms": slow_n[0],
                "gapMaxRenameUs": slow_max[0],
            },
        )
    )


def reader(path: str, stop_at: float, mode: str, out: mp.Queue[object]) -> None:
    p = str(path)
    tmp = p + ".tmp"
    c: dict[str, int] = {"reads": 0}
    buf = ctypes.create_string_buffer(4096)
    got = wintypes.DWORD()
    while time.time() < stop_at:
        c["reads"] += 1
        if mode == "attrs":
            ok = k32.GetFileAttributesW(p) != 0xFFFFFFFF
        else:
            h = k32.CreateFileW(p, GENERIC_READ, SHARE_RW, None, OPEN_EXISTING, 0, None)
            ok = h != INVALID
            if ok:
                k32.ReadFile(h, buf, 4096, ctypes.byref(got), None)
                k32.CloseHandle(h)
        if ok:
            continue
        err = ctypes.get_last_error()
        status = ntdll.RtlGetLastNtStatus()
        key = f"err{err}/0x{status:08X}"
        c[key] = c.get(key, 0) + 1
        if err in (2, 3):
            tmp_there = k32.GetFileAttributesW(tmp) != 0xFFFFFFFF
            k = "notFoundTmpThere" if tmp_there else "notFoundNoTmp"
            c[k] = c.get(k, 0) + 1
            began = time.perf_counter()
            while k32.GetFileAttributesW(p) == 0xFFFFFFFF and time.perf_counter() - began < 2:
                pass
            gap_us = int((time.perf_counter() - began) * 1e6)
            c["gapMaxUs"] = max(c.get("gapMaxUs", 0), gap_us)
            bucket = (
                "gapUnder1ms"
                if gap_us < 1000
                else ("gapUnder10ms" if gap_us < 10000 else "gapOver10ms")
            )
            c[bucket] = c.get(bucket, 0) + 1
    out.put(("reader", c))


def ioburner(root: str, stop_at: float, out: mp.Queue[object]) -> None:
    d = Path(root)
    d.mkdir(parents=True, exist_ok=True)
    n = 0
    while time.time() < stop_at:
        f = d / f"f{os.getpid()}_{n % 50}.py"
        try:
            f.write_text("x = 1\n" * 50)
            f.unlink()
        except OSError:
            pass
        n += 1
    out.put(("io", {"ioFiles": n}))


def main() -> int:
    root = Path(sys.argv[1])
    pairs, seconds, burners = int(sys.argv[2]), float(sys.argv[3]), int(sys.argv[4])
    wmode, rmode = sys.argv[5], sys.argv[6]
    paths = []
    for i in range(pairs):
        d = root / f"pair{i}"
        d.mkdir(parents=True, exist_ok=True)
        p = d / "vam_lease.json"
        p.write_text("{}", encoding="utf-8")
        paths.append(p)
    stop_at = time.time() + seconds
    out: mp.Queue[object] = mp.Queue()
    procs = [
        mp.Process(target=ioburner, args=(str(root / "io" / str(i)), stop_at, out))
        for i in range(burners)
    ]
    for p in paths:
        procs.append(mp.Process(target=writer, args=(str(p), stop_at, wmode, out)))
        procs.append(mp.Process(target=reader, args=(str(p), stop_at, rmode, out)))
    for pr in procs:
        pr.start()
    total: dict[str, int] = {}
    for _ in procs:
        _, c = out.get(timeout=seconds + 60)  # type: ignore[misc]
        for k, v in c.items():
            total[k] = max(total.get(k, 0), v) if k.startswith("gapMax") else total.get(k, 0) + v
    for pr in procs:
        pr.join()
    print(json.dumps({"root": str(root), "writer": wmode, "reader": rmode, "io": burners, **total}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
