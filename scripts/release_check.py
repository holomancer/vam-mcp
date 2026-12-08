# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P5-02: the release checklist, MECHANISED -- so "checklist complete" is a check, not a claim.

A release checklist that lives in prose is one somebody eyeballs at 2am and passes. Everything here
is something a human would otherwise squint at, and each item FAILS LOUDLY rather than warning.

IT ALSO REPORTS WHAT IT CANNOT CHECK, and that is deliberate: P5-02's acceptance includes publishing
artifacts and a from-zero install, neither of which can be done or faked from a developer
workstation. A checklist that silently omitted them would read as complete while two clauses were
untested; naming them keeps the gap visible to whoever does the release.

Usage: python scripts/release_check.py   (exit 1 if any checkable item fails)
       python scripts/release_check.py --release --tag v<version>   (the workflow, on a tag)
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

#: The vam-mcp Licence's SPDX id (D-068): `LicenseRef-` is SPDX's form for an unlisted licence.
LICENCE_ID = "LicenseRef-vam-mcp-1.0"

#: Directories whose shipped Python sources must carry the vam-mcp Licence header (D-068).
_SPDX_TREES = ("src/vam_mcp", "scripts")

#: Directories whose shipped C# sources must carry the vam-mcp Licence header (D-068): the plugin
#: and the build helpers. Tests are not shipped, as for Python.
_SPDX_CS_TREES = ("bepinex", "scripts")

#: The MIT carve-out: the copy-me author template, so a plugin author's own code stays theirs.
_MIT_FILE = "examples/VamMcpExampleTool.cs"

#: The MIT carve-out in the sample package: the helper an author vendors into their own plugin.
_MIT_GLOB = "plugins/mcp-tools-sample/**/VamMcpTools.cs"

#: The plugin source whose `[BepInPlugin(guid, name, version)]` the update check reads back.
_PLUGIN_SOURCE = "bepinex/VamMcpBridge.cs"
_PLUGIN_VERSION = re.compile(r'\[BepInPlugin\(\s*"[^"]*"\s*,\s*"[^"]*"\s*,\s*"([^"]+)"\s*\)\]')


@dataclass(frozen=True)
class Result:
    name: str
    ok: bool
    detail: str


def _pyproject_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, flags=re.MULTILINE)
    if match is None:
        raise AssertionError("pyproject.toml has no version")
    return match.group(1)


def check_version_agreement() -> Result:
    """`__version__` and pyproject's version MUST match, and this is not cosmetic.

    PyPI serves whatever `pyproject.toml` declared, while the running hub reports `__version__`
    (its User-Agent among others). If the two drift, the installed hub reports a version it does
    not have. (`vam-mcp update` does NOT compare this number: since P0-13 it reads the INSTALLED
    plugin DLL's own version, which `check_plugin_version_agreement` ties to this one.)
    """
    from vam_mcp import __version__

    declared = _pyproject_version()
    ok = declared == __version__
    return Result(
        "version agreement",
        ok,
        f"pyproject={declared} __version__={__version__}"
        + ("" if ok else "  <- `vam-mcp update` would compare the wrong number"),
    )


def check_plugin_version_agreement() -> Result:
    """The plugin's `[BepInPlugin]` version MUST equal pyproject's.

    `vam-mcp update` reads the version out of the INSTALLED VamMcpBridge.dll (that attribute) and
    compares it with the latest GitHub release tag, which is cut from pyproject's version. If the
    attribute lags, every user is told an update is available forever; if it leads, never.
    """
    declared = _pyproject_version()
    path = ROOT / _PLUGIN_SOURCE
    match = _PLUGIN_VERSION.search(path.read_text(encoding="utf-8")) if path.is_file() else None
    if match is None:
        return Result(
            "plugin version agreement", False, f"no [BepInPlugin] version found in {_PLUGIN_SOURCE}"
        )
    plugin = match.group(1)
    ok = plugin == declared
    return Result(
        "plugin version agreement",
        ok,
        f"pyproject={declared} [BepInPlugin]={plugin}"
        + ("" if ok else "  <- `vam-mcp update` compares the plugin's number with the tag"),
    )


def check_changelog_section(release: bool = False) -> Result:
    """CHANGELOG.md has an `[Unreleased]` section or one for the version being released.

    With ``release`` (the workflow's run on a tag), only the CUT section counts: `[Unreleased]`
    alone means docs/RELEASING.md's "cut the CHANGELOG" step was skipped.
    """
    declared = _pyproject_version()
    path = ROOT / "CHANGELOG.md"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    wanted: tuple[str, ...] = (
        (f"## [{declared}]",) if release else (f"## [{declared}]", "## [Unreleased]")
    )
    ok = any(line.strip().startswith(wanted) for line in text.splitlines())
    return Result(
        "CHANGELOG has a cut section for this version"
        if release
        else "CHANGELOG has an [Unreleased] or current-version section",
        ok,
        f"looked for {' or '.join(wanted)}",
    )


def check_tag(tag: str) -> Result:
    """The release tag is `v` + pyproject's version, the only shape the updater compares.

    A `v0.0.2` tag on a tree that still says 0.0.1 would build and attest a plugin whose own
    version is lower than its tag, so every user would be told an update is waiting, forever.
    """
    expected = f"v{_pyproject_version()}"
    ok = tag == expected
    return Result("tag names this version", ok, f"tag={tag!r} expected={expected!r}")


def check_release_source() -> Result:
    """The daily update check asks this project's own repo (D-075). Read from the source, so a
    tree whose `RELEASE_SOURCE` is "none" or another account's fails before it is released: with
    "none" no user hears about the next release, and another account's would put its code in
    every user's VaM."""
    text = (ROOT / "src" / "vam_mcp" / "updater.py").read_text(encoding="utf-8")
    source = re.search(r'^RELEASE_SOURCE: str = "([^"]*)"$', text, re.MULTILINE)
    repo = re.search(r'^DEFAULT_REPO = "([^"]*)"$', text, re.MULTILINE)
    found = source.group(1) if source else None
    wanted = repo.group(1) if repo else None
    ok = found is not None and found == wanted
    return Result(
        "the daily update check asks this repo", ok, f"RELEASE_SOURCE={found!r} repo={wanted!r}"
    )


def check_license_shipped() -> Result:
    path = ROOT / "LICENSE"
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    ok = text.startswith("vam-mcp Licence 1.0") and LICENCE_ID in text
    return Result("LICENSE present and is the vam-mcp Licence", ok, str(path))


def check_spdx_headers() -> Result:
    """Every shipped source carries its SPDX identifier (D-068), with the MIT carve-outs."""
    missing: list[str] = []
    for trees, pattern in ((_SPDX_TREES, "*.py"), (_SPDX_CS_TREES, "*.cs")):
        for tree in trees:
            for path in sorted((ROOT / tree).rglob(pattern)):
                if {"__pycache__", "bin", "obj"} & set(path.parts):
                    continue
                head = path.read_text(encoding="utf-8", errors="replace")[:200]
                if f"SPDX-License-Identifier: {LICENCE_ID}" not in head:
                    missing.append(path.relative_to(ROOT).as_posix())
    vendored = sorted(ROOT.glob(_MIT_GLOB))
    if not vendored:
        missing.append(f"{_MIT_GLOB} (no file matched)")
    for mit in [ROOT / _MIT_FILE, *vendored]:
        if (
            mit.is_file()
            and "SPDX-License-Identifier: MIT"
            not in mit.read_text(encoding="utf-8", errors="replace")[:400]
        ):
            missing.append(f"{mit.relative_to(ROOT).as_posix()} (expected the MIT carve-out)")
    return Result(
        "SPDX headers",
        not missing,
        "all sources carry one" if not missing else f"missing: {', '.join(missing[:5])}",
    )


def check_ci_present() -> Result:
    path = ROOT / ".github" / "workflows" / "ci.yml"
    return Result("CI workflow present", path.is_file(), str(path))


def check_backlog_has_no_ghosts() -> Result:
    """The plan must parse: a ghost id means release notes written from a broken map."""
    import subprocess

    parser = ROOT / "scripts" / "backlog_status.py"
    if not parser.is_file():
        # P3-2: the plan and its parser stay in the private repo, where this check still runs.
        return Result("backlog parses with no ghosts", True, "no backlog here (private repo only)")
    proc = subprocess.run(
        [sys.executable, str(parser)],
        capture_output=True,
        text=True,
        check=False,
    )
    last = [line for line in proc.stdout.splitlines() if line.strip()]
    return Result(
        "backlog parses with no ghosts",
        proc.returncode == 0,
        last[-1] if last else "(no output)",
    )


def check_entry_points() -> Result:
    """The console script a client config names must actually resolve."""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    ok = 'vam-mcp = "vam_mcp.runtime:main"' in text
    detail = "vam-mcp -> vam_mcp.runtime:main"
    if ok:
        try:
            from vam_mcp.runtime import main  # noqa: F401
        except Exception as exc:  # noqa: BLE001 - an import failure is the thing being checked
            ok = False
            detail = f"declared but does not import: {type(exc).__name__}: {exc}"
    return Result("console entry point resolves", ok, detail)


def check_smoke_suite_complete() -> Result:
    """Pre-launch spec 8: every published tool has a live smoke check or a recorded reason."""
    import importlib.util

    path = ROOT / "scripts" / "live_smoke.py"
    spec = importlib.util.spec_from_file_location("live_smoke_release", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["live_smoke_release"] = module
    spec.loader.exec_module(module)
    pending = sorted(module.PENDING)
    if pending:
        return Result(
            "smoke suite complete", False, f"{len(pending)} tool(s) still PENDING: {pending[:5]}"
        )
    return Result("smoke suite complete", True, "every published tool has a check or a reason")


def check_readme_documents_both_halves() -> Result:
    """A release whose docs omit the plugin leaves every user at `connected: false`. The user
    README and docs/DEVELOPMENT.md (the setup and commands moved there) are read together."""
    text = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in (ROOT / "README.md", ROOT / "docs" / "DEVELOPMENT.md")
        if path.exists()
    )
    needed = ("BepInEx", "vam-mcp configure", "vam-mcp update", "VamMcpBridge.dll")
    missing = [n for n in needed if n not in text]
    return Result(
        "user docs cover hub + plugin + configure + update",
        not missing,
        "all present" if not missing else f"missing: {', '.join(missing)}",
    )


#: What this script CANNOT establish, and why. Printed every run so the gap stays visible.
CANNOT_CHECK_HERE: tuple[tuple[str, str], ...] = (
    (
        "publish the artifacts",
        "needs a PyPI account, a GitHub release and a real tag. Nothing here can fake it, and "
        "D-025 already settled that SIGNING is not a gate: no certificate is needed to ship.",
    ),
    (
        "from-zero install + first tool call",
        "this workstation already has VaM, BepInEx and a client config, so the from-zero path "
        "cannot be staged on it (P4-01's NFR-9 clause, recorded as a CANNOT-GRADE).",
    ),
    (
        "the CI gates (every command in .github/workflows/ci.yml)",
        "run separately, each as its own command, and required green before any commit. This "
        "script deliberately does not shell out to them -- a checklist that reruns the suite "
        "invites treating ITS pass as the suite's.",
    ),
)


def all_checks() -> list[Callable[[], Result]]:
    return [
        check_version_agreement,
        check_plugin_version_agreement,
        check_changelog_section,
        check_release_source,
        check_license_shipped,
        check_spdx_headers,
        check_ci_present,
        check_entry_points,
        check_readme_documents_both_halves,
        check_smoke_suite_complete,
        check_backlog_has_no_ghosts,
    ]


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="The mechanised release checklist.")
    parser.add_argument(
        "--release",
        action="store_true",
        help="a tag run: the CHANGELOG must have this version's cut section",
    )
    parser.add_argument("--tag", help="with --release: the tag must be v<pyproject version>")
    args = parser.parse_args(argv)
    if args.tag is not None and not args.release:
        print("--tag is checked only in a --release run")
        return 2
    checks = all_checks()
    if args.release:
        checks = [c for c in checks if c is not check_changelog_section]
        checks.append(lambda: check_changelog_section(release=True))
        if args.tag is not None:
            tag: str = args.tag
            checks.append(lambda: check_tag(tag))
    results = [check() for check in checks]
    for res in results:
        print(f"[{'PASS' if res.ok else 'FAIL'}] {res.name}: {res.detail}")
    print("\nNOT CHECKABLE FROM A DEV WORKSTATION -- do these by hand at release time:")
    for name, why in CANNOT_CHECK_HERE:
        print(f"  - {name}: {why}")
    failed = [r for r in results if not r.ok]
    if failed:
        print(f"\n--- release check FAILED: {len(failed)} item(s) ---")
        return 1
    print(f"\n--- release check OK: {len(results)} item(s) verified ---")
    return 0


if __name__ == "__main__":
    sys.exit(main())
