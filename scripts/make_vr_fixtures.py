# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Build three of tests/fixtures/vr/*.txt from REAL SteamVR logs.

It writes three_startups.txt, vd_connected.txt and no_headset.txt: excerpts of a PC's current and
previous SteamVR server logs, cut to the lines the vr_status parser reads, with the headset's serial
and the Windows user name replaced. It shows how those fixtures were made; rerun it only to rebuild
them from new logs:

    python scripts/make_vr_fixtures.py "C:/Program Files (x86)/Steam/logs" <serial>

``<serial>`` is the real serial to replace (read it from the log's ``Active HMD set to`` line). The
script refuses to write a fixture that still contains it.
"""

from __future__ import annotations

import re
import sys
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


def excerpt(lines: list[str], serial: str) -> list[str]:
    out = []
    for line in lines:
        if not KEEP.search(line):
            continue
        line = line.replace(serial, FAKE_SERIAL)
        out.append(USER_DIR.sub(lambda m: m.group(1) + "someone", line))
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
    head = "# excerpt of a real SteamVR log, serial and user name replaced (make_vr_fixtures.py)\n"
    write("three_startups.txt", head, excerpt(prev_lines, serial), serial)
    write("vd_connected.txt", head, excerpt(prev_lines[starts[-1] :], serial), serial)
    write("no_headset.txt", head, excerpt(current.splitlines(keepends=True), serial), serial)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
