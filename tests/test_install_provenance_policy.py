# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""What the install guard verifies: the declared size, and no hash.

The Hub API publishes no hash: `findPackages` returns exactly `downloadUrl, file_size, filename,
licenseType, package_id, resource_id, username` -- a size, a licence and a URL. A guard that
required a hash would refuse every real Hub install (`NO_PROVENANCE`), so this one checks only
what the API can supply. Requiring a hash the API cannot supply is not a strict control, it is an
unreachable one; and VaM itself verifies NOTHING (`DownloadComplete` writes the bytes straight to
`AddonPackages/` with no size, hash or scan check). If the API ever grows a hash field, that
decision is worth revisiting.
"""

from __future__ import annotations

from vam_mcp.install_guard import InstallDenial, InstallRequest, authorize_install

#: A real package's size, as the Hub API declared it.
REAL_SIZE = 31977732


def _request_built_from_what_the_hub_api_gives() -> InstallRequest:
    """Everything a caller can honestly fill in from a findPackages response."""
    return InstallRequest(
        package_id="MacGruber.PostMagic.4",
        source="hub",
        expected_size=REAL_SIZE,  # file_size, the one verifiable value the API supplies
    )


# A real Hub install proceeds with only what the API supplies. A guard that demanded a hash would
# refuse it NO_PROVENANCE with everything else correct.
def test_a_REAL_hub_install_PROCEEDS_with_only_what_the_api_supplies() -> None:
    decision = authorize_install(
        _request_built_from_what_the_hub_api_gives(),
        actual_size=REAL_SIZE,
    )
    assert decision.allowed
    assert decision.denial is None


def test_the_size_check_still_catches_a_TRUNCATED_fetch() -> None:
    # The one thing size is actually good for. Not tamper detection:
    # whoever can substitute the artifact can also make it the declared length.
    decision = authorize_install(
        _request_built_from_what_the_hub_api_gives(),
        actual_size=REAL_SIZE - 4096,
    )
    assert not decision.allowed
    assert decision.denial is InstallDenial.SIZE_MISMATCH


def test_it_still_fails_CLOSED_when_the_response_declares_NOTHING() -> None:
    # A response with no size at all is malformed (the API always sends file_size) and must not be
    # waved through.
    decision = authorize_install(
        InstallRequest("Pkg.1", "hub", 0),
        actual_size=0,
    )
    assert not decision.allowed
    assert decision.denial is InstallDenial.NO_PROVENANCE
