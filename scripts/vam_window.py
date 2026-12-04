# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Window control for a VaM instance the harness launched -- monitor-aware minimize.

Ported from the sibling project's minimize_vam.ps1, which encodes a preference learned the hard way:

  * MINIMIZE only on a SINGLE-monitor setup. There, VaM covers the screen the human is working on.
  * With MULTIPLE monitors, LEAVE IT ALONE. The user parks VaM on the second screen to watch scene
    work live, and minimizing it takes away the thing they are watching. ``--force`` overrides.
  * Minimize only AFTER the scene has loaded. An early ShowWindow races Unity/BepInEx startup and
    VaM quits before the scene commits -- so this is never called during launch, only past the
    readiness gate.
  * Target the PID we launched, never a blanket name match: the user may have their own VaM open,
    and minimizing someone else's window is not ours to do.

VaM has Run-In-Background enabled, so it keeps rendering while minimized and the capture path still
returns current frames. The capture's ``blankFrame`` guard is the backstop if that ever stops being
true on some install -- a minimized window presenting a stale buffer is exactly what it detects.

Windows-only by nature; every entry point degrades to a no-op elsewhere rather than raising.
ASCII-only, stdlib-only.
"""

from __future__ import annotations

import argparse
import ctypes

SW_MINIMIZE = 6
SM_CMONITORS = 80


def monitor_count() -> int:
    """Number of display monitors, or 1 if it cannot be determined.

    Failing to 1 deliberately mirrors the sibling: if we cannot tell, assume the single-monitor
    case and minimize. Covering the user's only screen is the worse of the two mistakes, and it is
    the one they cannot ignore.
    """
    try:
        n = int(ctypes.windll.user32.GetSystemMetrics(SM_CMONITORS))
    except Exception:  # noqa: BLE001 - any failure means "we do not know"
        return 1
    return n if n > 0 else 1


def _main_window_for_pid(pid: int) -> int | None:
    """The top-level, visible window owned by ``pid`` (0 if it has none yet)."""
    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _cb(hwnd, _lparam):  # type: ignore[no-untyped-def]
        owner = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            # A process has many windows; the one with a title is the real one.
            if user32.GetWindowTextLengthW(hwnd) > 0:
                found.append(hwnd)
        return True

    try:
        user32.EnumWindows(_cb, 0)
    except Exception:  # noqa: BLE001
        return None
    return found[0] if found else None


def minimize_vam(pid: int, *, force: bool = False) -> str:
    """Minimize the VaM window owned by ``pid``. Returns a one-line human-readable outcome.

    Never raises: a live run must not fail because a cosmetic window tweak did not land.
    """
    monitors = monitor_count()
    if not force and monitors > 1:
        return (
            f"skipped minimize: {monitors} monitors detected "
            "(VaM stays visible for co-development; pass force=True to override)"
        )
    hwnd = _main_window_for_pid(pid)
    if not hwnd:
        return f"no VaM window found for pid {pid} (nothing minimized)"
    try:
        ctypes.windll.user32.ShowWindow(ctypes.c_void_p(hwnd), SW_MINIMIZE)
    except Exception as exc:  # noqa: BLE001
        return f"minimize failed for pid {pid}: {exc}"
    return f"minimized VaM pid={pid} ({monitors} monitor{'s' if monitors != 1 else ''})"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pid", type=int, required=True, help="PID of the VaM instance WE launched")
    ap.add_argument("--force", action="store_true", help="minimize even with multiple monitors")
    args = ap.parse_args()
    print(minimize_vam(args.pid, force=args.force))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
