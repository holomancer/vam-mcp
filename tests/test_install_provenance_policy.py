# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""P2-07 / D-021: what the install guard verifies, now that the hash requirement is gone.

WAS `test_install_provenance_gap.py`, which pinned a BLOCKER: `authorize_install` refused unless the
request carried a 64-character SHA-256 "as the Hub API declared", and the API declares no such
thing, so every real Hub install was refused `NO_PROVENANCE`. That file's own docstring said it was
"expected to FAIL the day the provenance model is amended, and that failure is the point". The model
was amended on 2026-07-29; this is the re-check it asked for, renamed because a file called `_gap`
that pins a policy is a name that no longer matches what it proves.

THE PREMISE IS UNCHANGED and still asserted below from the recorded probe: `findPackages` returns
exactly `downloadUrl, file_size, filename, licenseType, package_id, resource_id, username` -- a
size, a licence and a URL, and NO hash of any kind. If the API ever grows one, that test fails
loudly and the decision is worth revisiting.

WHAT CHANGED IS THE CONCLUSION DRAWN FROM IT. Requiring a hash the API cannot supply is not a strict
control, it is an unreachable one; SPEC sec 6 asks for "id/source/size vs API" and never mentioned a
hash; and VaM itself verifies NOTHING (read from IL: `DownloadComplete` writes the bytes straight to
`AddonPackages/` with no size, hash or scan check). Full reasoning in D-021.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.internal_files import internal
from vam_mcp.install_guard import InstallDenial, InstallRequest, authorize_install

EVIDENCE = (
    Path(__file__).resolve().parent.parent / "docs" / "evidence" / "hub-api-fields-2026-07-28.json"
)

#: The field names the Hub API actually returned, recorded from the live probe.
HUB_API_FIELDS = (
    "downloadUrl",
    "file_size",
    "filename",
    "licenseType",
    "package_id",
    "resource_id",
    "username",
)

#: A real package, sized from the recorded probe.
REAL_SIZE = 31977732


def _request_built_from_what_the_hub_api_gives() -> InstallRequest:
    """Everything a caller can honestly fill in from a findPackages response."""
    return InstallRequest(
        package_id="MacGruber.PostMagic.4",
        source="hub",
        expected_size=REAL_SIZE,  # file_size, the one verifiable value the API supplies
    )


def test_the_HUB_API_PUBLISHES_NO_HASH() -> None:
    # The premise, asserted against the recorded probe rather than from memory, so that if the API
    # ever grows a hash field this stops being true loudly and D-021 gets revisited.
    recorded = json.loads(internal(EVIDENCE).read_text(encoding="utf-8"))
    assert tuple(recorded["fieldsReturned"]) == HUB_API_FIELDS
    assert recorded["hashLikeFields"] == []


# INVERTED from `test_a_REAL_hub_install_is_refused_because_the_hash_CANNOT_be_supplied`, carrying
# the pre-fix behaviour in the name so the reversal is legible: this install used to be refused
# NO_PROVENANCE with everything else correct.
def test_a_REAL_hub_install_now_PROCEEDS_with_only_what_the_api_supplies() -> None:
    decision = authorize_install(
        _request_built_from_what_the_hub_api_gives(),
        actual_size=REAL_SIZE,
    )
    assert decision.allowed
    assert decision.denial is None


def test_the_size_check_still_catches_a_TRUNCATED_fetch() -> None:
    # The one thing size is actually good for, and the reason it was kept. Not tamper detection:
    # whoever can substitute the artifact can also make it the declared length.
    decision = authorize_install(
        _request_built_from_what_the_hub_api_gives(),
        actual_size=REAL_SIZE - 4096,
    )
    assert not decision.allowed
    assert decision.denial is InstallDenial.SIZE_MISMATCH


def test_it_still_fails_CLOSED_when_the_response_declares_NOTHING() -> None:
    # The property the old file asked to preserve "whatever replaces the model": a response with no
    # size at all is malformed (the API always sends file_size) and must not be waved through.
    decision = authorize_install(
        InstallRequest("Pkg.1", "hub", 0),
        actual_size=0,
    )
    assert not decision.allowed
    assert decision.denial is InstallDenial.NO_PROVENANCE
