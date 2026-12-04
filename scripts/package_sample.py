# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Build the "MCP Tools Sample" VaM package (pre-launch Task 12): Holomancer.MCPToolsSample.<n>.var.

    python scripts/package_sample.py                 # -> dist/, the next free number
    python scripts/package_sample.py --number 7      # an explicit package number
    python scripts/package_sample.py --verify X.var  # re-run every check on a built .var

The package version bumps on every build ON PURPOSE: one released number must name one content, so
changed code never ships under a number already out (pre-launch spec 3 and 7). A user's approval
binds the declared tools, not the number (D-082): a build that changes no tool keeps it.

What goes in: meta.json and the plugin folder (Custom/Scripts/Holomancer/MCPToolsSample/), nothing
else -- the golden manifest.json and the test-only fixtures/ never ship. The build FAILS, writing
nothing, when:
- the .cslist does not name exactly the packaged .cs files;
- the plugin folder holds anything but .cs and .cslist;
- meta.json is not JSON, names another creator or package, or does not list the plugin folder;
- the number is not above the last released one (plugins/mcp-tools-sample/RELEASED, committed),
  or the .var already exists (a package number is never reused);
- source_lint's MVRScript rules find something VaM refuses or crashes on: reflection,
  .Keys/.Values, an enum declaration or an auto-property (csc accepts them all).
Zip entries carry a fixed timestamp, so the same sources always give a byte-identical .var.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
import zipfile
from pathlib import Path

try:  # run as a script (python scripts/package_sample.py): scripts/ is on the path
    import source_lint  # type: ignore[import-not-found,unused-ignore]
except ImportError:  # imported as scripts.package_sample (the tests)
    from scripts import source_lint

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "plugins" / "mcp-tools-sample"
DIST = ROOT / "dist"
CREATOR = "Holomancer"
PACKAGE = "MCPToolsSample"
PLUGIN_REL = "Custom/Scripts/Holomancer/MCPToolsSample/"
CSLIST = "MCPToolsSample.cslist"
ALLOWED = (".cs", ".cslist")
ZIP_TIME = (2020, 1, 1, 0, 0, 0)
VAR_NAME = re.compile(rf"^{CREATOR}\.{PACKAGE}\.(\d+)\.var$")


class PackageError(Exception):
    """The package cannot be built (or a built one fails verification); the reasons are listed."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("\n".join("  - " + p for p in problems))


def _files(source: Path) -> dict[str, bytes]:
    """The package's entries, by their path inside the .var."""
    plugin = source / PLUGIN_REL
    entries = {"meta.json": (source / "meta.json").read_bytes()}
    for path in sorted(plugin.iterdir()):
        entries[PLUGIN_REL + path.name] = path.read_bytes()
    return entries


def problems_in(entries: dict[str, bytes]) -> list[str]:
    """Every reason these entries are not a valid sample package (empty: valid)."""
    out: list[str] = []
    plugin = {n[len(PLUGIN_REL) :]: b for n, b in entries.items() if n.startswith(PLUGIN_REL)}
    for name in sorted(plugin):
        if not name.endswith(ALLOWED):
            out.append(
                f"{PLUGIN_REL}{name}: only .cs and .cslist files belong in the plugin folder"
            )
    if CSLIST not in plugin:
        out.append(f"{PLUGIN_REL}{CSLIST} is missing")
    else:
        listed = [ln.strip() for ln in plugin[CSLIST].decode("utf-8").splitlines() if ln.strip()]
        packaged = sorted(n for n in plugin if n.endswith(".cs"))
        for name in listed:
            if name not in plugin:
                out.append(f"{CSLIST} names {name}, which is not in the plugin folder")
        for name in packaged:
            if name not in listed:
                out.append(f"{name} is in the plugin folder but {CSLIST} does not name it")
    for name in sorted(plugin):
        if not name.endswith(".cs"):
            continue
        # source_lint's MVRScript rules, as the repo's gate applies them (review of the Task 12
        # live fix: this check used to look only for .Keys/.Values, and so it built the .var whose
        # enum crashed VaM). Reflection, .Keys/.Values, enums and auto-properties are all refused.
        for v in source_lint.scan(
            plugin[name].decode("utf-8"), path=name, extra=source_lint.MVRSCRIPT_BANNED
        ):
            out.append(f"{name}:{v.line}: {v.reason} -- {v.text}")
    try:
        meta = json.loads(entries.get("meta.json", b"").decode("utf-8"))
    except ValueError as exc:
        return [*out, f"meta.json is not JSON: {exc}"]
    if not isinstance(meta, dict):
        return [*out, "meta.json is not a JSON object"]
    if meta.get("creatorName") != CREATOR:
        out.append(f"meta.json creatorName is {meta.get('creatorName')!r}, not {CREATOR!r}")
    if meta.get("packageName") != PACKAGE:
        out.append(f"meta.json packageName is {meta.get('packageName')!r}, not {PACKAGE!r}")
    if PLUGIN_REL not in (meta.get("contentList") or []):
        out.append(f"meta.json contentList does not list {PLUGIN_REL}")
    return out


def released(source: Path) -> int:
    """The last RELEASED package number, committed in <source>/RELEASED (review of Task 12, I-7).
    dist/ is not in git, so without it a fresh clone would rebuild a released number with
    different code -- and one released number must name one content. A release bumps it."""
    path = source / "RELEASED"
    return int(path.read_text(encoding="utf-8").strip()) if path.is_file() else 0


def _next_number(source: Path, out_dir: Path) -> int:
    numbers = [
        int(m.group(1))
        for p in (out_dir.iterdir() if out_dir.is_dir() else [])
        if (m := VAR_NAME.match(p.name))
    ]
    return max([released(source), *numbers]) + 1


def build(source: Path, out_dir: Path, *, number: int | None = None) -> Path:
    """Check, then write ``<out_dir>/Holomancer.MCPToolsSample.<number>.var``; return its path."""
    entries = _files(source)
    problems = problems_in(entries)
    if problems:
        raise PackageError(problems)
    n = number if number is not None else _next_number(source, out_dir)
    last = released(source)
    if n <= last:
        raise PackageError(
            [f"package number {n} is not above the last released one ({last}, in RELEASED)"]
        )
    var = out_dir / f"{CREATOR}.{PACKAGE}.{n}.var"
    if var.exists():
        raise PackageError([f"{var} already exists; a package number is never reused"])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, date_time=ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, entries[name])
    out_dir.mkdir(parents=True, exist_ok=True)
    var.write_bytes(buf.getvalue())
    return var


def verify(var: Path) -> list[str]:
    """Every check build() makes, on a built .var; also nothing outside meta.json + the folder."""
    try:
        with zipfile.ZipFile(var) as z:
            entries = {n: z.read(n) for n in z.namelist()}
    except zipfile.BadZipFile as exc:
        return [f"{var.name}: not a zip archive ({exc})"]
    stray = [n for n in entries if n != "meta.json" and not n.startswith(PLUGIN_REL)]
    return [*(f"{n}: not part of the sample package" for n in sorted(stray)), *problems_in(entries)]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--number", type=int, help="the package number (default: the next free one)")
    ap.add_argument("--out", type=Path, default=DIST, help="output folder (default: dist/)")
    ap.add_argument("--verify", type=Path, help="check an existing .var instead of building")
    args = ap.parse_args(argv)
    if args.verify is not None:
        problems = verify(args.verify)
        for p in problems:
            print(f"  - {p}")
        print(f"--- {args.verify.name}: {'FAILED' if problems else 'OK'} ---")
        return 1 if problems else 0
    try:
        var = build(SOURCE, args.out, number=args.number)
    except PackageError as exc:
        print(f"package build FAILED, nothing written:\n{exc}")
        return 1
    print(f"--- built {var} ({var.stat().st_size} bytes) ---")
    return 0


if __name__ == "__main__":
    sys.exit(main())
