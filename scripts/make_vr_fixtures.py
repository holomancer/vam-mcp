# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Build three of tests/fixtures/vr/*.txt from REAL SteamVR logs.

It writes three_startups.txt, vd_connected.txt and no_headset.txt: excerpts of a PC's current and
previous SteamVR server logs, cut to the lines the vr_status parser reads, with the headset's
serial, the Windows user name, the times and the process ids made up. It shows how those fixtures
were made; rerun it only to rebuild them from new logs:

    python scripts/make_vr_fixtures.py "C:/Program Files (x86)/Steam/logs" <serial>

``<serial>`` is the real serial to replace (read it from the log's ``Active HMD set to`` line). The
script refuses to write a fixture that still contains it.
"""

from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "vr"
FAKE_SERIAL = "1FAKESERIAL0042"

#: The lines the parser reads, plus one it does not (an Oculus init line naming the serial), so the
#: masking test sees a serial where no rule expects one.
KEEP = re.compile(
    r"startup with PID=|VirtualDesktop: |Loaded server driver |Unable to load driver |"
    r"has no suitable devices|No connected devices found|Active HMD set to |"
    r"finished adding tracked device|started activation of tracked device|"
    r"oculus: Initialized Oculus device|- entering standby|- leaving standby|Graceful exit"
)
USER_DIR = re.compile(r"([A-Za-z]:\\Users\\)[^\\\s]+")
STAMP = re.compile(r"^\w{3} \w{3} \d\d \d{4} \d\d:\d\d:\d\d\.\d{3}")
STAMP_FORMAT = "%a %b %d %Y %H:%M:%S.%f"
PID = re.compile(r"(?<=startup with PID=)\d+")
MADE_UP_START = datetime(2026, 1, 1, 10)


def excerpt(lines: list[str], serial: str) -> list[str]:
    out = []
    for line in lines:
        if not KEEP.search(line):
            continue
        line = line.replace(serial, FAKE_SERIAL)
        out.append(USER_DIR.sub(lambda m: m.group(1) + "someone", line))
    return out


def make_up(lines: list[str]) -> list[str]:
    """The lines with made-up times and process ids, in the order logged.

    Intervals are kept, except that the wait before a new SteamVR startup is at most an hour, so
    a recording of several days fits on one."""
    out = []
    pids: dict[str, int] = {}
    previous: datetime | None = None
    made = MADE_UP_START
    for line in lines:
        stamp = STAMP.match(line)
        if stamp:
            real = datetime.strptime(stamp[0], STAMP_FORMAT)
            if previous is not None:
                gap = real - previous
                if PID.search(line):
                    gap = max(timedelta(), min(gap, timedelta(hours=1)))
                made += gap
            previous = real
            shown = made.strftime("%a %b %d %Y %H:%M:%S.") + f"{made.microsecond // 1000:03d}"
            line = shown + line[stamp.end() :]
        out.append(PID.sub(lambda m: str(pids.setdefault(m[0], 1001 + len(pids))), line))
    return out


def write(name: str, header: str, lines: list[str], serial: str) -> None:
    text = header + "".join(lines)
    if serial in text:
        raise SystemExit(f"{name}: the real serial survived; not written")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(text, encoding="utf-8", newline="\n")
    print(f"{name}: {len(lines)} lines")


def main(log_dir: str, serial: str) -> None:
    logs = Path(log_dir)
    previous = (logs / "vrserver.previous.txt").read_text(encoding="utf-8", errors="replace")
    current = (logs / "vrserver.txt").read_text(encoding="utf-8", errors="replace")
    prev_lines = previous.splitlines(keepends=True)
    starts = [i for i, ln in enumerate(prev_lines) if "startup with PID=" in ln]
    head = "# a SteamVR log excerpt; times, process ids, serial and user name are made up\n"
    older = excerpt(prev_lines, serial)
    newer = excerpt(current.splitlines(keepends=True), serial)
    both = make_up(older + newer)  # one clock for the two logs
    older, newer = both[: len(older)], both[len(older) :]
    last = len(excerpt(prev_lines[starts[-1] :], serial))
    write("three_startups.txt", head, older, serial)
    write("vd_connected.txt", head, older[-last:], serial)
    write("no_headset.txt", head, newer, serial)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
