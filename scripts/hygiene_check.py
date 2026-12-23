# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Find internal references in the tracked text files.

It looks for ids, private record names, process labels, notes on how a fact was proved, home
paths, email addresses, dates in documents and links to files that do not exist. It names those
patterns itself, so ALLOW exempts this file and its test.

Usage:  python scripts/hygiene_check.py [--report] [--paths GLOB ...]

Default: print `path:line: rule: excerpt` for each hit and exit 1 if there is any, else 0.
`--report` prints per-rule totals and the files with most hits instead, and exits 0 with hits too.
`--paths` limits the scan to tracked files whose repo-relative POSIX path matches any glob
(`*` stays inside a folder, `**` crosses folders, `?` is one character, `[a-c]`, `[abc]` and
`[!a]` are one character of a class, never a `/`; an unclosed `[` is a plain `[`).

Exit codes: 0 clean, or any `--report`; 1 hits found; 2 a `--paths` glob matches no tracked file
(also with `--report`). The glob is named on stderr: a deleted or untracked file is not scanned, so
it cannot be reported clean.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import urllib.parse
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import NamedTuple

MAX_BYTES = 2 * 1024 * 1024
SNIFF_BYTES = 8192

#: (path, rule) -> why that file may name the pattern. Suppresses exactly that path and rule.
_SELF = "the checker's own patterns and examples name what it looks for"
ALLOW: dict[tuple[str, str], str] = {
    ("docs/lease/SPEC.md", "date"): "the example lease file holds times",
    **{
        (path, rule): _SELF
        for path in ("scripts/hygiene_check.py", "tests/test_hygiene_check.py")
        for rule in ("internal-record", "process-label")
    },
    ("AGENTS.md", "proof-note"): "the writing rules quote one as an example",
    ("tests/test_hygiene_check.py", "proof-note"): "positive cases for the proof-note rule",
    ("tests/test_hygiene_check.py", "internal-id"): "positive cases for the internal-id rule",
    # The home-path and email rules need these literals to be tested at all.
    ("scripts/hygiene_check.py", "home-path"): "names the working-folder marker it looks for",
    ("tests/test_hygiene_check.py", "home-path"): "positive cases for the home-path rule",
    ("tests/test_hygiene_check.py", "email"): "the positive case for the email rule",
}


#: A date in a document says when something was done. The CHANGELOG is where that goes, and the MCP
#: protocol's revisions are names.
_DATE = re.compile(r"(?<!\d)20\d\d-\d\d-\d\d(?!\d)")
_PROTOCOL_REVISIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28")


def _has_date(line: str) -> bool:
    return any(d not in _PROTOCOL_REVISIONS for d in _DATE.findall(line))


class Hit(NamedTuple):
    path: str
    line: int
    rule: str
    excerpt: str


_LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")
#: A real home folder: a drive's Users folder or /home, followed by a name that is not a
#: placeholder (<you>, %USERNAME%, $USER, ...).
_HOME = re.compile(
    r"(?i)(?:\b[a-z]:[\\/]+users[\\/]+|(?<![\w.])/(?:home|users)/)(?![<%$({])([\w.-]+)"
)
#: The made-up users the path tests need, CI's runner, and the folders every user shares.
_PLACEHOLDER_USERS = {
    "someone", "someoneelse", "x", "alice", "bob", "john", "o", "runner", "...",
    "public", "default", "all", "shared",
}  # fmt: skip
#: Names of working folders that say nothing to a public reader.
_PRIVATE_MARKERS = ("vam claude session",)
#: An email address. A login inside a URL (`https://user@host/`) or an ssh remote
#: (`git@github.com`) is not one, and neither is a reserved example domain.
_EMAIL = re.compile(r"(?<![\w.%+-])([\w.%+-]+)@([\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,})\b")
_RESERVED = ("example.com", "example.org", "example.net", "test", "invalid", "localhost")

_PATTERN_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "internal-id",
        re.compile(
            r"\bD-\d{3}[a-z]?\b|\bG-?\d{3}[a-z]?\b|\bP\d-\d{1,2}[a-z]?\b|\bRA-\d\b|\bPM-?\d+[a-z]?\b"
        ),
    ),
    (
        "internal-record",
        re.compile(
            r"BACKLOG|(?<!lease/)SPEC\.md|DECISIONS|MCP-GAPS|COVERAGE\.md|field-notes|AGENTS-INTERNAL"
            r"|superpowers|REVIEW-LOG|AUTODRIVE|docs/evidence|docs/audit|docs/eval"
        ),
    ),
    (
        "process-label",
        re.compile(
            r"user ruling|owner ruling|(?<![\w.])\(owner[,)]|owner \(20\d\d|\bReview [A-Z]\b"
            r"|\b[Rr]eview [A-Z]-?\d+\b|\bre-review\b|\bpersonas?\b|\bwave \d"
            r"|(1\.\d|pre-launch) spec\b|\b[Ss]pec (section )?[A-Z]?\d"
            r"|\bPhase \d+ [A-Z]-\d|\bPhase \d+[a-z]\b|\binventory (S\d|#\d)"
            r"|\baudit \d\d\b|\bRound \d\b"
            r"|(?<![\w.])\([A-EG-Z]\d{1,2}\)"
        ),
    ),
    (
        "proof-note",
        re.compile(
            r"(?i)\b(measured|seen|proven|proved|verified|observed|confirmed|probed)[ ,]+live\b"
            r"|\blive-(verified|proven|measured)\b"
        ),
    ),
)


def _is_address(match: re.Match[str], line: str) -> bool:
    domain = match.group(2).lower()
    if domain == "github.com" and match.group(1) == "git":
        return False  # an ssh remote
    if any(domain == d or domain.endswith("." + d) for d in _RESERVED):
        return False
    # A login inside a URL: the address is glued to a `scheme://` with no `/` between them.
    # (`mailto:` has no `//`, so a mailto link is still an address.)
    before = line[: match.start()]
    glued = before.split()[-1] if before and not before[-1].isspace() else ""
    return not ("://" in glued and "/" not in glued.rsplit("://", 1)[1])


def _has_home_path(line: str) -> bool:
    if any(marker in line.lower() for marker in _PRIVATE_MARKERS):
        return True
    users = {m.group(1).lower() for m in _HOME.finditer(line)}
    return bool(users - _PLACEHOLDER_USERS)


def _link_targets(line: str, doc: str) -> list[str]:
    """Repo-relative targets of the relative links on one markdown line."""
    out = []
    for target in _LINK.findall(line):
        target = target.strip("<>")
        if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
            continue  # a URL (https:, mailto:) or an in-page anchor
        target = urllib.parse.unquote(target.split("#", 1)[0].split("?", 1)[0])
        if not target:
            continue
        base = PurePosixPath() if target.startswith("/") else PurePosixPath(doc).parent
        parts: list[str] = []
        for part in (base / target.lstrip("/")).parts:
            if part == "..":
                if parts:
                    parts.pop()
            elif part != ".":
                parts.append(part)
        out.append("/".join(parts))
    return out


def _exists(target: str, tracked: set[str], folders: set[str]) -> bool:
    return target in tracked or target.rstrip("/") in folders or target == ""


def _bracket_end(glob: str, start: int) -> int | None:
    """Index of the `]` closing the class opened at `start`, or None when it is unclosed. A `]`
    right after the opening `[` (or `[!`) is a member, not the end."""
    i = start + 1
    if glob.startswith("!", i):
        i += 1
    if glob.startswith("]", i):
        i += 1
    close = glob.find("]", i)
    return None if close == -1 else close


def _bracket_class(body: str) -> str:
    """One character of the class `body` (`a-c`, `abc`, `!a`), never a `/`."""
    negate = body.startswith("!")
    members = "".join(c if c == "-" else re.escape(c) for c in body[1 if negate else 0 :])
    return f"(?!/)[{'^' if negate else ''}{members}]"


def _glob_regex(glob: str) -> re.Pattern[str]:
    out = []
    i = 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        elif glob[i] == "[" and (close := _bracket_end(glob, i)) is not None:
            out.append(_bracket_class(glob[i + 1 : close]))
            i = close + 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def unmatched_globs(paths: Sequence[str], *, root: Path | None = None) -> list[str]:
    """The `paths` globs that match no tracked file."""
    tracked = _tracked(_repo_root() if root is None else root)
    return [g for g in paths if not any(_glob_regex(g).match(name) for name in tracked)]


def _repo_root() -> Path:
    out = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, check=True, text=True
    ).stdout
    return Path(out.strip())


def _tracked(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True
    ).stdout.decode("utf-8")
    return [n for n in out.split("\0") if n]


def _read_text(path: Path) -> str | None:
    """The file's text, or None for a missing, oversized or binary file."""
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:SNIFF_BYTES]:
        return None
    return data.decode("utf-8", errors="replace")


def _excerpt(line: str) -> str:
    text = line.strip()
    return text if len(text) <= 120 else text[:117] + "..."


def scan(
    paths: Sequence[str] | None = None,
    *,
    root: Path | None = None,
    allow: Mapping[tuple[str, str], str] | None = None,
) -> list[Hit]:
    """Every hit in the tracked text files, limited to files matching any of the `paths` globs."""
    root = _repo_root() if root is None else root
    allow = ALLOW if allow is None else allow
    tracked_list = _tracked(root)
    tracked = set(tracked_list)
    folders = {str(p) for name in tracked_list for p in PurePosixPath(name).parents}
    matchers = [_glob_regex(g) for g in paths] if paths else None
    hits: list[Hit] = []
    for name in tracked_list:
        if matchers is not None and not any(m.match(name) for m in matchers):
            continue
        text = _read_text(root / name)
        if text is None:
            continue
        is_markdown = name.lower().endswith(".md")
        for number, line in enumerate(text.splitlines(), 1):
            found: list[str] = []
            if _has_home_path(line):
                found.append("home-path")
            if any(_is_address(m, line) for m in _EMAIL.finditer(line)):
                found.append("email")
            if is_markdown and any(
                not _exists(t, tracked, folders) for t in _link_targets(line, name)
            ):
                found.append("dead-link")
            if is_markdown and name != "CHANGELOG.md" and _has_date(line):
                found.append("date")
            # The lease protocol's own folder may name its spec file.
            checked = line.replace("SPEC.md", "") if name.startswith("docs/lease/") else line
            found += [rule for rule, pattern in _PATTERN_RULES if pattern.search(checked)]
            hits += [
                Hit(name, number, rule, _excerpt(line))
                for rule in found
                if (name, rule) not in allow
            ]
    return sorted(hits)


def _report(hits: Sequence[Hit]) -> None:
    print(f"{len(hits)} hits")
    for rule, count in sorted(Counter(h.rule for h in hits).items()):
        print(f"  {rule}: {count}")
    print("top files:")
    for name, count in Counter(h.path for h in hits).most_common(25):
        print(f"  {count:5d}  {name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--report", action="store_true", help="print totals; hits do not fail")
    parser.add_argument("--paths", nargs="+", metavar="GLOB", help="limit the scan to these globs")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    if args.paths:
        missing = unmatched_globs(args.paths)
        for glob in missing:
            print(
                f"hygiene_check: {glob!r} matches no tracked file: the path is deleted, not "
                "tracked or mistyped, so nothing was scanned",
                file=sys.stderr,
            )
        if missing:
            return 2
    hits = scan(args.paths)
    if args.report:
        _report(hits)
        return 0
    for h in hits:
        print(f"{h.path}:{h.line}: {h.rule}: {h.excerpt}")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
