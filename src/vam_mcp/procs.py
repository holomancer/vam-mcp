# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Process liveness, shared by the hub's start-race handling and the VaM lease.

One implementation, because two callers that disagreed about whether a PID is alive would disagree
about whether a daemon is starting, or whether a lease holder still holds VaM.
"""

from __future__ import annotations

import functools
from typing import Any

#: Windows: a console that is never SHOWN. A process with no console at all that starts a console
#: program gets a NEW visible window for it -- reported by the user as "a million terminals pop up
#: with no content, then mostly disappear" (2026-10-09).
CREATE_NO_WINDOW = 0x08000000


def no_window_kwargs() -> dict[str, Any]:
    """subprocess kwargs that never open a console window."""
    return {"creationflags": CREATE_NO_WINDOW}


#: OpenProcess's last error when a process IS there but may not be opened (System, a protected
#: process, another user's).
ERROR_ACCESS_DENIED = 5
#: OpenProcess's last error when no process has the pid: the only failure that means "dead".
ERROR_INVALID_PARAMETER = 87


#: :func:`process_started`'s answer when Windows will not say (the pid cannot be opened for a
#: reason other than "no such process", or its times cannot be read).
UNKNOWN = -1
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


@functools.cache
def _kernel32() -> Any:
    """kernel32 with ctypes' own copy of the last error, so `_last_error` reads OpenProcess's,
    and with the signatures that keep a 64-bit HANDLE whole."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    filetime = ctypes.POINTER(wintypes.FILETIME)
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, filetime, filetime, filetime, filetime)
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def _last_error() -> int:
    import ctypes

    return ctypes.get_last_error()


def process_started(pid: int) -> int | None:
    """When the RUNNING process ``pid`` was created, in FILETIME ticks; None when no process with
    that pid runs; :data:`UNKNOWN` when Windows will not say.

    THE one rule for every process check here (#312 review, minor 1), :func:`pid_alive` included:
    an OpenProcess failure means "gone" only when Windows says no process has the pid
    (ERROR_INVALID_PARAMETER); access denied (System, a protected process, another user's) or any
    other error is "cannot tell". Liveness and the creation time come from ONE handle, so a pid
    that exits and is reused between two calls cannot pair one process's liveness with another's
    time."""
    # Final fix wave, M1: a pid past 32 bits (a hand-edited lease file) is no process's -- a
    # Windows pid is a DWORD. Checked HERE, not left to ctypes: with the argument declared a DWORD,
    # ctypes MASKS a wider int, so 2**32 + n would open pid n (and raising failed every session's
    # lease check before that).
    if not 0 < pid < 2**32:
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = _kernel32()
    try:
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    except (ctypes.ArgumentError, OverflowError):
        return None  # not an int ctypes can pass at all
    if not handle:
        return None if _last_error() == ERROR_INVALID_PARAMETER else UNKNOWN
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return None
        if code.value != _STILL_ACTIVE:
            return None  # exited: a handle someone else holds keeps the process object
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(created),
            ctypes.byref(exited),
            ctypes.byref(kernel),
            ctypes.byref(user),
        ):
            return UNKNOWN
        return (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid: int) -> bool:
    """Is a process with this PID running? (PID reuse is why callers pair this with a TTL, or
    with the creation time :func:`process_started` gives.)

    A process that cannot be OPENED is alive unless Windows says no process has the pid (#311
    review): reading access denied as dead made `shared_hub.sweep_dead_claims` delete a claim it
    could not query, and would let the lease drop a holder it cannot see."""
    return process_started(pid) is not None
