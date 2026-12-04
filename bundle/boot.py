# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""The release bundle's entry point: `<VaM>/vam-mcp/boot.py` (update-channel spec 5).

Every AI app starts vam-mcp as `<VaM>/vam-mcp/python/python.exe <VaM>/vam-mcp/boot.py`, and so
does vam-mcp when it starts itself again (`vam_mcp.bundle.self_command`). That line never changes
across updates. This file picks the version and runs it:

* the version `current.json` names, when its folder under `app/` is complete;
* else the newest complete one, by number, not by text (0.10.0 is newer than 0.9.0). A user who
  extracts a zip by hand over a running hub, or an update that never finished, can leave a pointer
  naming a folder that is not there; the hub must still start (Review Focus 2);
* else it says so in one line and exits 2.

A version folder is complete when it holds `vam_mcp/__init__.py` and `vam_mcp/__main__.py`. An
update unpacks into `app/<version>.partial` and renames it, so a half-unpacked folder never has a
version's name.

`--boot-try <version>`, as the first two arguments, runs that version instead and strips the pair.
An update uses it to check a new version starts before `current.json` names it. It is honoured only
for a complete version folder under `app/`. An argument, not an environment variable: a variable
would leak into the daemon the version spawns, and every `VAM_MCP_*` name is a user setting.

The bundle's Python is python.org's embeddable one, its `._pth` left as shipped: no `import site`,
so no user site-packages, no `sitecustomize`, and neither this folder nor the working folder on
`sys.path`. Version selection in `sitecustomize` was tried in the spike and rejected, because it
needs `import site`, which enabled the user's own site-packages, and a `.pth` planted there ran code
inside the hub. This file never calls `site.main()`. It adds the version's folder with
`site.addsitedir`, which reads that folder's own `.pth` files (pywin32 needs its own).

Standard library only, and outside the vam_mcp package: it must start whichever version is there.
"""

from __future__ import annotations

import json
import os
import re
import runpy
import site
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "app")
CURRENT = os.path.join(HERE, "current.json")
TRY = "--boot-try"

#: A version folder's name: a version in the plain form `vam_mcp.updater.plain_version` writes
#: (one to four parts, each 0 or up to six digits without a leading zero).
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){0,3}", re.ASCII)


def _key(version: str) -> tuple[int, ...]:
    parts = [int(p) for p in version.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()  # 1.2 and 1.2.0 are the same version
    return tuple(parts)


def complete(version: object) -> bool:
    """Is ``version`` a version folder under `app/` that holds vam_mcp?"""
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        return False
    package = os.path.join(APP, version, "vam_mcp")
    return all(os.path.isfile(os.path.join(package, n)) for n in ("__init__.py", "__main__.py"))


def named() -> str | None:
    """The version `current.json` names, if its folder is complete."""
    try:
        with open(CURRENT, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    version = doc.get("version") if isinstance(doc, dict) else None
    return version if isinstance(version, str) and complete(version) else None


def newest() -> str | None:
    """The newest complete version folder, by number."""
    try:
        names = os.listdir(APP)
    except OSError:
        return None
    found = [name for name in names if complete(name)]
    return max(found, key=_key) if found else None


def choose(argv: list[str]) -> tuple[str | None, list[str]]:
    """(the version to run, the arguments it gets)."""
    if argv[:1] == [TRY]:
        wanted = argv[1] if len(argv) > 1 else ""
        return (wanted if complete(wanted) else None), argv[2:]
    return named() or newest(), argv


def main() -> int:
    argv = sys.argv[1:]
    version, rest = choose(argv)
    if version is None:
        if argv[:1] == [TRY]:
            print(f"vam-mcp: {TRY} names no complete version folder in {APP}", file=sys.stderr)
        else:
            print(
                f"vam-mcp: no usable version in {APP}; extract the VaM MCP release zip into your "
                "VaM folder again",
                file=sys.stderr,
            )
        return 2
    # Never this script's own folder, which an ordinary Python puts first (the embeddable one's
    # `._pth` keeps it off). The working folder is not filtered: neither Python puts it on the
    # path for `python boot.py`, and the `._pth`'s `.` is the Python's own folder, where the
    # extension modules live; a user running from there must keep it (review of the bundle PR).
    here = os.path.normcase(HERE)
    sys.path[:] = [p for p in sys.path if p and os.path.normcase(os.path.abspath(p)) != here]
    site.addsitedir(os.path.join(APP, version))
    sys.argv = [sys.argv[0], *rest]
    runpy.run_module("vam_mcp", run_name="__main__", alter_sys=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
