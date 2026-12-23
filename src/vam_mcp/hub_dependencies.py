# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Install a package's Hub dependencies in the same call as the package.

The Hub lists what a resource needs (`getResourceDetail.dependencies`, read by
:func:`~vam_mcp.hub_install.parse_dependencies`). This module installs each one that is not already
in AddonPackages, and reports every one: installed, already installed, skipped (with the reason) or
failed (with the reason).

NO CHECK IS DUPLICATED HERE. Each dependency goes through the two functions the main package uses,
:func:`~vam_mcp.hub_install.query_package` (the Hub's own answer for the name: its file name, size
and address) and :func:`~vam_mcp.hub_install.install_package` (the size gate, or the archive's CRCs
and names for an exact version of another size; the structure check, the download limit, never
overwriting, the atomic write). The dependency entry's own address and size are not used: the size
measured WRONG against `findPackages` for the same package (3,173,139 against 7,713,648), so
trusting it would be a second, weaker source of truth.

Not done here, by design: replacing a different installed file (a dependency already present by
name is left alone, so the caller's `replace` never reaches one), recursion (the Hub's list is
already the full set), and refreshing VaM (the caller refreshes once after everything).
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from vam_mcp.errors import ErrorCategory
from vam_mcp.hub_install import (
    HubDependency,
    HubInstallError,
    InstallClashError,
    Opener,
    install_package,
    query_package,
)
from vam_mcp.install_guard import InstallLedger

#: The most packages one call installs. Measured on 80 of the most downloaded free
#: resources: median 3 dependencies, p90 38, max 99, so 150 never cuts a real one short; the rest
#: of a longer list are reported as skipped, and calling again continues (the installed ones are
#: skipped).
MAX_DEPENDENCY_INSTALLS = 150
#: After this many failures no further download is started: a hub that is down, or a disk that is
#: full, would otherwise fail the remaining ones one slow request at a time.
MAX_DEPENDENCY_FAILURES = 5
#: The most bytes of dependencies one call installs: a file whose declared size is over what is
#: left is skipped. A download that is then refused is not counted; MAX_DEPENDENCY_FAILURES
#: bounds those. The measured worst case of 80 popular free resources was 3.7 GB of declared
#: dependency size, so 4 GiB never cuts a real one short, while one approval for one package
#: cannot become hundreds of 2 GiB downloads.
MAX_DEPENDENCY_BYTES = 4 * 1024**3

PAID_REASON = "paid content: buy it on the Hub, then install it yourself"
OFF_HUB_REASON = "not hosted on the Hub (the Hub lists no download for it); get it from its creator"
UNUSABLE_REASON = "the Hub listed an entry with an unusable name"
NOT_SERVED_REASON = (
    "the Hub does not serve it (a paid package you have not bought, a removed one, or one hosted "
    "elsewhere)"
)
OVER_LIMIT_REASON = (
    f"over the limit of {MAX_DEPENDENCY_INSTALLS} installs in one call; call again to continue"
)
STOPPED_REASON = f"not attempted: stopped after {MAX_DEPENDENCY_FAILURES} failures"
CANCELLED_REASON = "not attempted: the call was cancelled"
OVER_BYTES_REASON = (
    "over the byte limit for dependencies in one call; call again to continue (or install it by "
    "name)"
)

_INSTALLED_FILE = re.compile(r"(.+)\.([0-9]{1,9})\.var", re.IGNORECASE)


@dataclass(frozen=True)
class DependencyResult:
    """What happened to one dependency. ``status`` is installed, alreadyInstalled, skipped or
    failed; ``reason`` says why for the last two (and what met an alreadyInstalled one)."""

    package: str
    status: str
    reason: str = ""
    path: str = ""
    bytes: int = 0
    #: For a failure: the error category of its cause (the reply takes the first one's).
    category: str = ""


def installed_versions(addon_dir: Path) -> dict[str, set[int]]:
    """``Creator.Package`` (lower case) -> the versions with a ``.var`` under ``addon_dir``, however
    deep (VaM scans AddonPackages recursively). A folder that is not there has nothing."""
    found: dict[str, set[int]] = {}
    for _root, _dirs, files in os.walk(addon_dir):
        for name in files:
            match = _INSTALLED_FILE.fullmatch(name)
            if match:
                found.setdefault(match.group(1).casefold(), set()).add(int(match.group(2)))
    return found


def _met(have: set[int], version: str) -> bool:
    """Is a requirement met by these installed versions? `latest`: any; `min<N>`: N or newer;
    `<N>`: exactly N."""
    if not have:
        return False
    if version == "latest":
        return True
    if version.startswith("min"):
        return max(have) >= int(version[3:])
    return int(version) in have


def _label(dep: HubDependency) -> str:
    return f"{dep.name}.{dep.version}"


def install_dependencies(
    dependencies: Sequence[HubDependency],
    *,
    addon_dir: Path,
    opener: Opener,
    ledger: InstallLedger | None = None,
    cancel: threading.Event | None = None,
) -> list[DependencyResult]:
    """Install each dependency not already present; one result per distinct dependency, in order.

    Blocking (disk and network): run it in a worker thread.
    """
    have = installed_versions(addon_dir)
    results: list[DependencyResult] = []
    seen: set[tuple[str, str]] = set()
    installs = 0
    failures = 0
    spent = 0
    for position, dep in enumerate(dependencies, start=1):
        if not dep.name:
            results.append(DependencyResult(f"(entry {position})", "skipped", UNUSABLE_REASON))
            continue
        label = _label(dep)
        key = (dep.name.casefold(), dep.version)
        if key in seen:
            continue
        seen.add(key)
        if _met(have.get(dep.name.casefold(), set()), dep.version):
            results.append(
                DependencyResult(label, "alreadyInstalled", "an installed version meets it")
            )
            continue
        if dep.paid:
            results.append(DependencyResult(label, "skipped", PAID_REASON))
            continue
        if not dep.hub_hosted:
            results.append(DependencyResult(label, "skipped", OFF_HUB_REASON))
            continue
        if cancel is not None and cancel.is_set():
            results.append(DependencyResult(label, "skipped", CANCELLED_REASON))
            continue
        if failures >= MAX_DEPENDENCY_FAILURES:
            results.append(DependencyResult(label, "skipped", STOPPED_REASON))
            continue
        if installs >= MAX_DEPENDENCY_INSTALLS:
            results.append(DependencyResult(label, "skipped", OVER_LIMIT_REASON))
            continue
        result = _install_one(
            dep,
            label,
            addon_dir=addon_dir,
            opener=opener,
            ledger=ledger,
            budget=MAX_DEPENDENCY_BYTES - spent,
        )
        if result.status == "installed":
            installs += 1
            spent += result.bytes
            match = _INSTALLED_FILE.fullmatch(Path(result.path).name)
            if match:
                have.setdefault(match.group(1).casefold(), set()).add(int(match.group(2)))
        elif result.status == "failed":
            failures += 1
        results.append(result)
    return results


def _install_one(
    dep: HubDependency,
    label: str,
    *,
    addon_dir: Path,
    opener: Opener,
    ledger: InstallLedger | None,
    budget: int,
) -> DependencyResult:
    # `latest` and `min<N>` ask for the package's current file (what the Hub serves for a bare
    # name); an exact version asks for that one, as the main package's `Creator.Name.3` does.
    asked = f"{dep.name}.{dep.version}" if dep.version.isdigit() else dep.name
    try:
        found = query_package(asked, opener=opener)
        if found is None:
            return DependencyResult(label, "skipped", NOT_SERVED_REASON)
        if found.file_size > budget:
            return DependencyResult(label, "skipped", OVER_BYTES_REASON)
        outcome = install_package(found, addon_dir=addon_dir, opener=opener, ledger=ledger)
    except InstallClashError as exc:
        return DependencyResult(
            label, "failed", f"{exc}", category=ErrorCategory.PRECONDITION_FAILED.value
        )
    except HubInstallError as exc:
        return DependencyResult(
            label, "failed", f"{exc}", category=ErrorCategory.PROVIDER_ERROR.value
        )
    except Exception as exc:  # noqa: BLE001 - a Hub answer of an odd shape, a locked file: the
        # package itself is already on disk, so one dependency must not lose the whole reply
        return DependencyResult(
            label,
            "failed",
            f"unexpected {type(exc).__name__} while installing it",
            category=ErrorCategory.PROVIDER_ERROR.value,
        )
    if outcome.installed:
        return DependencyResult(
            label, "installed", path=outcome.path, bytes=outcome.downloaded_bytes
        )
    if outcome.already_installed:
        return DependencyResult(
            label, "alreadyInstalled", "the same file is already there", path=outcome.path
        )
    return DependencyResult(
        label,
        "failed",
        f"refused -- {outcome.decision.reason}",
        category=ErrorCategory.PERMISSION_DENIED.value,
    )
