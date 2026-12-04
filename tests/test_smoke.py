"""Smoke test: proves the package imports and the CI rail runs end to end.

Replaced/expanded by the mock-transport + protocol tests on the Phase 1 spine
(SPEC section 9 test architecture). Deliberately depends on nothing but stdlib.
"""

from vam_mcp import __version__


def test_version_present() -> None:
    assert __version__
    assert isinstance(__version__, str)


def test_the_package_version_and_pyproject_AGREE() -> None:
    """P5-02: `vam-mcp update` compares THIS against the latest release tag; PyPI serves the OTHER.

    Nothing pinned them together until now. If they drift, the installed hub reports a version it
    does not have, so the update check either nags forever or never fires -- silently, on every
    user's machine, for a whole release cycle. The failure would surface as "the updater is broken",
    a long way from the one-character cause.
    """
    import re
    from pathlib import Path

    pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(
        encoding="utf-8"
    )
    match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, flags=re.MULTILINE)
    assert match is not None, "pyproject.toml declares no version"
    assert match.group(1) == __version__
