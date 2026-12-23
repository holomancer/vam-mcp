# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Hub browse/download install guardrail.

* **user intent** - the user's MCP client can ask before the open-world install tool runs (the
  client is the only human gate); this module holds no grant of its own;
* **provenance** - the size the Hub API declared, compared with the bytes that arrived. Where they
  came from is checked by the caller (`hub_install`: HTTPS to the Hub, HTTPS on every redirect). The
  size check is a TRUNCATION/transfer sanity check, NOT a security control: TLS already covers
  integrity of a completed transfer, and a short ``.var`` would fail to load anyway. Labelled
  honestly so nobody later mistakes it for tamper-detection;
* **no licence classification here** - the Hub itself refuses to serve a paid package nobody bought,
  and that is reported plainly (dependencies the Hub marks as paid are skipped earlier, in
  `hub_dependencies`);
* **install is not trust** - installing a package grants its plugins' tools nothing: they stay off
  until the user approves the plugin (`trust.TrustStore`). :class:`InstallLedger` only records what
  this hub installed; nothing reads its enabled flag, so it does not keep a package inactive in VaM.

**NO HASH VERIFICATION, by design.** The Hub API publishes no hash: a ``findPackages``
response carries only ``downloadUrl, file_size, filename, licenseType, package_id, resource_id,
username``. Requiring a 64-char SHA-256 "as the Hub API declared" would refuse EVERY real Hub
install -- a control that could never permit the legitimate case. And a hash published by the
same origin that serves the bytes is a weak anchor regardless: whoever can substitute the
artifact can substitute its declared hash.

**No hash and no scan, like VaM itself, deliberately.** Read from VaM's IL:
``HubResourcePackage.Download()`` queues the fetch, and ``DownloadComplete(byte[], headers)`` writes
the bytes straight to ``AddonPackages/`` via ``FileManager.WriteAllBytes`` -- no size comparison
against its own ``FileSize`` property, no hash, no scan. Its only guard is ``IsSecureWritePath``,
which constrains WHERE bytes land, not WHAT they are. Being stricter than the platform on hash and
scan would not make users safer; it would route them to VaM's own downloader, which checks nothing.

Pure policy + an in-memory ledger; the actual network fetch / file write is `hub_install`'s job.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum, auto

from vam_mcp.errors import ErrorCategory

#: Runs on the downloaded artifact; returns True if it is CLEAN (passes the malware scan).
#:
#: OPTIONAL, AND WE SHIP NOTHING FOR IT. VaM performs no scan of Hub downloads, and malware
#: scanning is out of scope for this project. The SEAM is kept because it costs one optional
#: parameter and lets a downstream integrator plug a scanner in without forking the guard; it is
#: NOT kept as a pretend control. Omit it and no scan runs, which is the default and is documented
#: as such rather than dressed up. A hostile `.var` passes every check in this module -- that is
#: true of VaM too.
ScanHook = Callable[[], bool]


class InstallDenial(StrEnum):
    """Why an install was refused."""

    NO_PROVENANCE = auto()  # the Hub API declared no size at all -> nothing to check -> refuse
    SIZE_MISMATCH = auto()  # actual size != the Hub API's declared size (truncated/partial fetch)
    SCAN_FAILED = auto()  # a caller-supplied scan flagged it (optional hook; see ScanHook)
    TOO_LARGE = auto()  # the Hub declares more than the download limit


@dataclass(frozen=True)
class InstallRequest:
    """A requested Hub install, with the provenance the Hub API declared for the package."""

    package_id: str
    source: str
    expected_size: int


@dataclass(frozen=True)
class InstallDecision:
    """The guardrail outcome; ``denial`` is set (with an error category) when refused."""

    allowed: bool
    denial: InstallDenial | None = None
    category: ErrorCategory | None = None
    reason: str = ""


def _deny(denial: InstallDenial, reason: str) -> InstallDecision:
    return InstallDecision(False, denial, ErrorCategory.PERMISSION_DENIED, reason)


def authorize_install(
    request: InstallRequest,
    *,
    actual_size: int,
    scan: ScanHook | None = None,
) -> InstallDecision:
    """Gate a Hub install: the declared size, then the optional scan.

    Checks run in a deliberate order so a mis-sized artifact is refused before any
    optional scan and before anything is written. Returns an :class:`InstallDecision`; the caller
    only proceeds on ``allowed``.

    ``scan`` is OPTIONAL and defaults to None (no scan) -- see :data:`ScanHook` for why this project
    ships no scanner. Passing one is supported and still gates the install.
    """
    # Fail closed only on a response with NOTHING to check: the Hub API always declares file_size,
    # so a missing/zero one means the response is malformed or was not the API's, which is worth
    # refusing. This is the whole of "provenance", and it is a transfer check, not tamper
    # detection - see the module docstring.
    if request.expected_size <= 0:
        return _deny(InstallDenial.NO_PROVENANCE, "the Hub API declared no size to verify against")
    if actual_size != request.expected_size:
        return _deny(
            InstallDenial.SIZE_MISMATCH,
            f"size {actual_size} != Hub API {request.expected_size} (truncated or partial fetch?)",
        )
    if scan is not None and not scan():
        return _deny(InstallDenial.SCAN_FAILED, "the artifact failed the caller-supplied scan")
    return InstallDecision(True, reason=f"{request.package_id!r} passed the install checks")


class InstallLedger:
    """Records installed packages, with an enabled flag that nothing in the hub reads."""

    def __init__(self) -> None:
        self._installed: set[str] = set()
        self._enabled: set[str] = set()

    def record_installed(self, package_id: str) -> None:
        """Mark a package installed, its enabled flag unset."""
        self._installed.add(package_id)

    def enable(self, package_id: str) -> bool:
        """Explicitly enable an installed package. Returns False if it was never installed."""
        if package_id not in self._installed:
            return False
        self._enabled.add(package_id)
        return True

    def is_installed(self, package_id: str) -> bool:
        return package_id in self._installed

    def is_enabled(self, package_id: str) -> bool:
        return package_id in self._enabled
