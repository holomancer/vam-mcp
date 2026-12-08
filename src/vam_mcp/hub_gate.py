# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""VaM's own two Hub switches gate vam-mcp's Hub features (owner decision 2026-12-08, D-086).

VaM > Preferences > Security has "Enable Hub" (`enableHub`) and "Enable Package Downloader"
(`enableHubDownloader`). When the user has one off, the matching vam-mcp Hub feature refuses and
says which setting to turn on. There is NO override: vam-mcp never loosens a VaM security setting.

Which switch guards what mirrors VaM's own code (Assembly-CSharp, stock, read with Mono.Cecil):

* `MVR.Hub.HubBrowse` (RefreshResources, OpenDetail, OpenMissingPackagesPanel, OpenUpdatesPanel)
  checks `_hubEnabled`, which `UserPreferences.SyncEnableHub` copies from `enableHub`.
  Reading the Hub (`vam_hub_resources`) needs `enableHub`.
* `MVR.Hub.HubDownloader` (DownloadPackages, DownloadAllMissingPackages) checks
  `_hubDownloaderEnabled`, copied from `enableHubDownloader` by `SyncEnableHubDownloader`. It does
  not look at `enableHub`. Installing from the Hub (`vam_core_install_package`, by package name or
  resource id) needs `enableHubDownloader`.

The value is read from the running VaM when it is connected (the bridge's read-only
`security_pref` op), otherwise from VaM's saved `prefs.json` in the VaM root: a flat JSON object
whose values VaM writes as strings ("true"/"false"). A missing file or key means VaM's default:
`UserPreferences`'s constructor sets neither field, so it is false. A file that cannot be read or
parsed refuses (never a silent allow).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from vam_mcp.transport import VamTransport

log = logging.getLogger(__name__)

#: VaM's pref for reading the Hub, and for downloading from it.
READ_HUB = "enableHub"
DOWNLOAD_HUB = "enableHubDownloader"

_LABELS = {READ_HUB: "Enable Hub", DOWNLOAD_HUB: "Enable Package Downloader"}
_WHAT = {READ_HUB: "read the Hub", DOWNLOAD_HUB: "download from the Hub"}

#: The default when VaM's saved prefs have no such key (no `prefs.json` at all, or an older one).
VAM_DEFAULT = False

PREFS_FILE = "prefs.json"
_LIVE_TIMEOUT = 5.0


class PrefsUnreadable(Exception):
    """VaM's saved preferences could not be read or understood."""


def parse_vam_bool(value: Any) -> bool:
    """VaM's `JSONNode.AsBool`: `Boolean.TryParse` of the text, else "is the text non-empty".

    A JSON null, list or object has no such text; it is refused rather than guessed at."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return True  # its text ("0", "1.5") is non-empty, and neither parses as a Boolean
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "true":
            return True
        if text == "false":
            return False
        return value != ""
    raise PrefsUnreadable(f"a value of type {type(value).__name__}")


def read_saved(vam_root: Path, pref: str) -> bool:
    """The saved value of `pref`; VaM's default when the file or the key is absent."""
    path = vam_root / PREFS_FILE
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return VAM_DEFAULT
    except OSError as exc:
        raise PrefsUnreadable(f"{path} could not be read ({exc.strerror or exc})") from exc
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except ValueError as exc:
        raise PrefsUnreadable(f"{path} is not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise PrefsUnreadable(f"{path} is not a JSON object")
    if pref not in data:
        return VAM_DEFAULT
    try:
        return parse_vam_bool(data[pref])
    except PrefsUnreadable as exc:
        raise PrefsUnreadable(f"{path}: '{pref}' holds {exc}") from exc


async def _read_live(transport: VamTransport, pref: str) -> bool | None:
    """The running VaM's value, or None when VaM is not connected or would not say."""
    try:
        if not transport.connected:
            return None
        reply = await transport.call("security_pref", {"pref": pref}, timeout=_LIVE_TIMEOUT)
        prefs = reply.content.get("prefs") if isinstance(reply.content, dict) else None
        if not reply.ok or not isinstance(prefs, dict) or pref not in prefs:
            log.warning("hub gate: VaM would not report %s; using the saved prefs file", pref)
            return None
        return parse_vam_bool(prefs[pref])
    except Exception as exc:  # noqa: BLE001 -- any failure falls back to the saved file
        log.warning("hub gate: live read of %s failed (%s); using the saved prefs file", pref, exc)
        return None


def refusal_text(pref: str) -> str:
    return (
        f"VaM's '{_LABELS[pref]}' setting ({pref}) is off, so vam-mcp will not {_WHAT[pref]}. "
        "Turn it on in VaM > Preferences > Security, then try again. vam-mcp never changes a "
        "VaM security setting."
    )


async def refusal(transport: VamTransport, vam_root: Path | None, pref: str) -> str | None:
    """The refusal message when VaM has `pref` off (or it cannot be told); None to go ahead."""
    live = await _read_live(transport, pref)
    if live is not None:
        return None if live else refusal_text(pref)
    if vam_root is None:
        return (
            f"vam-mcp could not tell whether VaM's '{_LABELS[pref]}' setting ({pref}) is on: "
            "VaM is not connected and no VaM install is known. Check it in VaM > Preferences > "
            "Security, and connect VaM or set the VaM root, then try again."
        )
    try:
        saved = read_saved(vam_root, pref)
    except PrefsUnreadable as exc:
        return (
            f"vam-mcp could not tell whether VaM's '{_LABELS[pref]}' setting ({pref}) is on: "
            f"{exc}. Check it in VaM > Preferences > Security, then try again."
        )
    return None if saved else refusal_text(pref)
