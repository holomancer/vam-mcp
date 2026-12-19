"""Smoke test: the package imports, and its version is one number.

Deliberately imports nothing but the package and the standard library.
"""

from vam_mcp import __version__


def test_version_present() -> None:
    assert __version__
    assert isinstance(__version__, str)


def test_the_package_version_and_pyproject_AGREE() -> None:
    """`vam-mcp update` compares `__version__` with the latest release to say whether the HUB is
    behind; pyproject.toml gives the installed package its version.

    If the two drift, the installed hub reports a version it does not have, so `update` can call it
    out of date when it isn't, or the other way round. That would look like a broken updater, a
    long way from the one-character cause.
    """
    import re
    from pathlib import Path

    pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(
        encoding="utf-8"
    )
    match = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, flags=re.MULTILINE)
    assert match is not None, "pyproject.toml declares no version"
    assert match.group(1) == __version__
