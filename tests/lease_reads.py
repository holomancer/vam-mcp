# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""A test seam for a lease read that meets a write.

`lease.write_doc` ends in `os.replace`, and on Windows a read that meets the replace fails with
`PermissionError`. `lease.read_doc` and `lease.read_doc_strict` read again for a moment, then raise
`LeaseUnreadable`; they never answer an unreadable file with an empty doc. A test that POLLS the
lease while a monitor tick or a hub thread writes it must treat that error as "not yet", or it can
fail on timing alone.

The race itself cannot be scheduled from Python, so `unreadable_here` stands in for it: the next
reads of one file, from the CALLING thread only, fail exactly as the real one does. Monitor ticks
and hub daemons read from their own threads, so a fault set for a test's own poll never reaches
them; code a test calls on its own thread does meet it.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest


def unreadable_here(monkeypatch: pytest.MonkeyPatch, path: Path, reads: int) -> list[Path]:
    """The next `reads` reads of `path` from this thread raise PermissionError, as a read meeting
    `os.replace` does on Windows. Returns the list each fault is recorded in, so a test can assert
    it really met one (a fault never met proves nothing)."""
    real = Path.read_text
    met: list[Path] = []
    here = threading.current_thread()

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == path and threading.current_thread() is here and len(met) < reads:
            met.append(self)
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    return met
