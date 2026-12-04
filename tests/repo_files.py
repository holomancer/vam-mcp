# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Shared repo-file scanning for the gates that police the SOURCE TREE itself.

Two of them exist -- the licence header check (`test_licensing.py`) and the PowerShell ASCII check
(`test_source_encoding.py`) -- and they need the same answer to the same question: which files here
did a HUMAN write? `authored_sources` lived inside the licence test until the second consumer
arrived; sharing it now follows the project's own rule (share a check, never copy it), and the
reason is not hypothetical. The licence scan had three different exclusion lists across three
methods -- one for `__pycache__`, one for nothing at all -- and the one with nothing is how it came
to police MSBuild output and stayed red in CI for a month.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: Directories whose contents are GENERATED, not authored. A licence header is a claim about
#: authorship and an encoding rule is a claim about what a human typed; requiring either of MSBuild
#: or Python output is meaningless AND unenforceable, since the toolchain rewrites those files
#: whenever it likes. Matched by path SEGMENT, so `objects/` and `binding/` are not swallowed.
GENERATED_DIRS: frozenset[str] = frozenset({"obj", "bin", "__pycache__", ".venv", "node_modules"})


def authored_sources(base: Path, pattern: str) -> list[Path]:
    """Every file under `base` matching `pattern` that a human wrote.

    Generated output is excluded; see GENERATED_DIRS.
    """
    if not base.exists():
        return []
    return sorted(
        p for p in base.rglob(pattern) if not GENERATED_DIRS.intersection(p.relative_to(base).parts)
    )


def sources_matching(base: Path, patterns: Sequence[str]) -> list[Path]:
    """`authored_sources` over several patterns at once, deduplicated and ordered.

    Deliberately NOT named for PowerShell even though that is its first caller: the encoding gate
    also uses it to establish that python sources DO carry non-ASCII, which is what makes the
    narrowed rule load-bearing rather than vacuous.
    """
    found: set[Path] = set()
    for pattern in patterns:
        found.update(authored_sources(base, pattern))
    return sorted(found)


@dataclass(frozen=True)
class NonAscii:
    """One line carrying characters outside ASCII, and which ones they were."""

    path: Path
    line: int
    #: The offending characters themselves, in order of appearance -- or, when the file cannot be
    #: decoded at all, a sentence saying so. A caller printing this gets something actionable
    #: rather than a byte offset.
    characters: str


def non_ascii_offenders(paths: Iterable[Path]) -> list[NonAscii]:
    """Every non-ASCII character in `paths`, by line.

    A file that is not valid UTF-8 is reported as an OFFENDER rather than raised: a `.ps1` saved as
    ANSI is precisely the state this check exists to prevent, and a scanner that dies on the worst
    case takes the whole gate down instead of failing it.
    """
    offenders: list[NonAscii] = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            offenders.append(NonAscii(path, 0, "file is not valid UTF-8 (saved as ANSI?)"))
            continue
        except OSError:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            bad = "".join(ch for ch in line if ord(ch) > 127)
            if bad:
                offenders.append(NonAscii(path, number, bad))
    return offenders
