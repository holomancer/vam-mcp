"""The internal-reference check: each rule fires on its positive case and stays quiet on the
negatives, the CLI's exit codes, `--paths`, and the ALLOW table."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.hygiene_check import ALLOW, Hit, scan

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "hygiene_check.py"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def make_repo(root: Path, files: dict[str, str]) -> Path:
    _git(root, "init", "-q")
    for name, text in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    return root


def rules_of(hits: list[Hit]) -> list[str]:
    return [h.rule for h in hits]


def cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


POSITIVES = [
    ("# D-048", "internal-id"),
    ("see G-090", "internal-id"),
    ("backlog item P3-20b here", "internal-id"),
    ("# (owner, 2026-12-04)", "process-label"),
    ("the QA persona found it", "process-label"),
    ("as the user ruling says", "process-label"),
    ("found by Review B M-3", "process-label"),
    ("// Measured live: it drifts", "proof-note"),
    ("a pooled atom (seen live, twice)", "proof-note"),
    ("live-verified on a Person", "proof-note"),
    ("proven live on VaM 1.22", "proof-note"),
    ("[x](DECISIONS.md)", "dead-link"),
    ("path C:\\Users\\Someone2\\x", "home-path"),
    ("write to a@b.example", "email"),
]


@pytest.mark.parametrize(("line", "rule"), POSITIVES)
def test_each_rule_fires_on_its_positive_case(tmp_path: Path, line: str, rule: str) -> None:
    make_repo(tmp_path, {"doc.md": line + "\n"})
    hits = scan(root=tmp_path)
    assert rule in rules_of(hits)
    assert all(h.path == "doc.md" and h.line == 1 for h in hits)


@pytest.mark.parametrize(
    "line",
    [
        "the lease owner holds it",
        "an owner-only folder",
        "self.undo_ledger.record(owner, name, arguments)",
        "depth = self.undo_ledger.depth(owner)",
        "G-code is not an id",
        "version 1.2.0 is out",
        "sha256 D0A1",
        "[x](README.md)",
        "[x](https://example.com/x)",
        "https://example.com/x",
        "noreply@localhost",
        "git@github.com:holomancer/vam-mcp.git",
        "protocol revision 2026-07-28",
        "C:\\Users\\<you>\\x",
        "a personal scene, no personality",
        "a code review",
        "review 3 files",
        "review the diff",
        "a stalled peer is seen while live links stay up",
        "read it back live",
    ],
)
def test_legitimate_text_is_not_a_hit(tmp_path: Path, line: str) -> None:
    make_repo(tmp_path, {"README.md": "# r\n", "doc.md": line + "\n"})
    assert scan(root=tmp_path) == []


def test_a_date_in_a_markdown_file_is_found(tmp_path: Path) -> None:
    make_repo(tmp_path, {"docs/a.md": "Tested on 2026-10-08.\n", "a.json": '"2026-10-08"\n'})
    assert scan(root=tmp_path) == [Hit("docs/a.md", 1, "date", "Tested on 2026-10-08.")]


def test_a_changelog_release_heading_is_not_a_hit(tmp_path: Path) -> None:
    make_repo(tmp_path, {"CHANGELOG.md": "## 1.1.0 - 2026-12-13\n- added a thing\n"})
    assert scan(root=tmp_path) == []


def test_a_link_to_an_existing_folder_or_file_is_not_dead(tmp_path: Path) -> None:
    make_repo(
        tmp_path,
        {"docs/a.md": "[a](b.md) [d](../docs/) [e](../x.md#top)\n", "docs/b.md": "", "x.md": ""},
    )
    assert scan(root=tmp_path) == []


@pytest.mark.parametrize(
    "name",
    [
        "BACKLOG",
        "SPEC.md",
        "DECISIONS",
        "MCP-GAPS",
        "COVERAGE.md",
        "field-notes",
        "AGENTS-INTERNAL",
        "superpowers",
        "REVIEW-LOG",
        "AUTODRIVE",
        "docs/evidence",
        "docs/audit",
        "docs/eval",
    ],
)
def test_each_record_name_is_found(tmp_path: Path, name: str) -> None:
    make_repo(tmp_path, {"a.txt": f"see the {name} file\n"})
    assert rules_of(scan(root=tmp_path)) == ["internal-record"]


@pytest.mark.parametrize(
    "text",
    [
        "D-048",
        "G-090",
        "G090",
        "P1-03",
        "P3-20b",
        "P1-03b",
        "RA-1",
        "PM2",
        "PM12a",
        "PM-2",
        "PM-12b",
        "D-045a",
        "G-038d",
        "G038d",
    ],
)
def test_each_internal_id_shape_is_found(tmp_path: Path, text: str) -> None:
    make_repo(tmp_path, {"a.txt": f"cites {text} here\n"})
    assert rules_of(scan(root=tmp_path)) == ["internal-id"]


@pytest.mark.parametrize(
    "text",
    [
        "(owner, 2026-12-04)",
        "(owner)",
        "owner (2026-11-15)",
        "re-review",
        "wave 2",
        "1.2 spec",
        "pre-launch spec",
        "spec A3",
        "spec 4",
        "spec section 4",
        "Review B",
        "review I3",
        "review I3/C1",
        "Review B M-3",
        "review C-1",
        "persona",
        "personas",
        "user ruling",
        "owner ruling",
        "Phase 5 E-2",
        "Spec 9b",
        "Spec 2026-11-20",
        "Spec A3",
        "inventory S1",
        "inventory #11",
        "audit 06",
        "Round 1",
        "(D4)",
        "(A6)",
        "(S9)",
        "(M12)",
    ],
)
def test_each_process_label_is_found(tmp_path: Path, text: str) -> None:
    make_repo(tmp_path, {"a.txt": f"as the {text} says\n"})
    assert rules_of(scan(root=tmp_path)) == ["process-label"]


def test_a_percent_encoded_link_to_a_tracked_file_is_not_dead(tmp_path: Path) -> None:
    make_repo(tmp_path, {"doc.md": "[x](my%20file.md) [y](gone%20file.md)\n", "my file.md": ""})
    assert [(h.rule, h.line) for h in scan(root=tmp_path)] == [("dead-link", 1)]
    (tmp_path / "ok").mkdir()
    make_repo(tmp_path / "ok", {"doc.md": "[x](my%20file.md)\n", "my file.md": ""})
    assert scan(root=tmp_path / "ok") == []


def test_a_root_relative_link_resolves_from_the_repo_root(tmp_path: Path) -> None:
    make_repo(tmp_path, {"docs/a.md": "[x](/README.md)\n[y](/missing.md)\n", "README.md": ""})
    hits = scan(root=tmp_path)
    assert [(h.path, h.line, h.rule) for h in hits] == [("docs/a.md", 2, "dead-link")]


@pytest.mark.parametrize(
    "path",
    ["C:\\Users\\Public\\x", "c:/users/default/x", "C:\\Users\\All Users\\x", "/Users/<you>/x"],
)
def test_a_shared_or_placeholder_home_folder_is_not_a_hit(tmp_path: Path, path: str) -> None:
    make_repo(tmp_path, {"doc.txt": f"the folder {path}\n"})
    assert scan(root=tmp_path) == []


def test_a_macos_home_path_is_a_hit(tmp_path: Path) -> None:
    make_repo(tmp_path, {"doc.txt": "cd /Users/jane/work\n"})
    assert rules_of(scan(root=tmp_path)) == ["home-path"]


def test_a_binary_file_is_skipped(tmp_path: Path) -> None:
    make_repo(tmp_path, {"a.bin": "ok\0 D-048\n"})
    assert scan(root=tmp_path) == []


def test_exit_codes(tmp_path: Path) -> None:
    (tmp_path / "dirty").mkdir()
    (tmp_path / "clean").mkdir()
    dirty = make_repo(tmp_path / "dirty", {"a.py": "# D-048\n"})
    clean = make_repo(tmp_path / "clean", {"a.py": "x = 1\n"})
    found = cli(dirty)
    assert found.returncode == 1
    assert found.stdout.strip() == "a.py:1: internal-id: # D-048"
    assert cli(clean).returncode == 0
    report = cli(dirty, "--report")
    assert report.returncode == 0
    assert "internal-id: 1" in report.stdout and "a.py" in report.stdout


def test_paths_limits_the_scan(tmp_path: Path) -> None:
    make_repo(
        tmp_path, {"src/a.py": "# D-048\n", "docs/b.md": "# D-049\n", "docs/sub/c.md": "D-050\n"}
    )
    assert {h.path for h in scan(["src/*.py"], root=tmp_path)} == {"src/a.py"}
    assert {h.path for h in scan(["docs/*.md"], root=tmp_path)} == {"docs/b.md"}
    assert {h.path for h in scan(["docs/**"], root=tmp_path)} == {"docs/b.md", "docs/sub/c.md"}
    assert {h.path for h in scan(["src/*.py", "docs/*.md"], root=tmp_path)} == {
        "src/a.py",
        "docs/b.md",
    }
    assert cli(tmp_path, "--paths", "src/*.py", "docs/b.md").stdout.count("\n") == 2


def test_an_allow_entry_suppresses_exactly_its_path_and_rule(tmp_path: Path) -> None:
    make_repo(tmp_path, {"a.md": "D-048 and DECISIONS\n", "b.md": "D-048\n"})
    allow = {("a.md", "internal-id"): "reason"}
    hits = scan(root=tmp_path, allow=allow)
    assert [(h.path, h.rule) for h in hits] == [
        ("a.md", "internal-record"),
        ("b.md", "internal-id"),
    ]


def test_CI_checks_the_whole_repo_on_every_pull_request() -> None:
    # Without `--paths`, and without `--report`, which exits 0 with hits too.
    ci = SCRIPT.parents[1] / ".github" / "workflows" / "ci.yml"
    runs = [line.strip() for line in ci.read_text(encoding="utf-8").splitlines()]
    assert "run: python scripts/hygiene_check.py" in runs


def test_the_allow_table_gives_a_reason_for_every_entry() -> None:
    assert ALLOW and all(reason.strip() for reason in ALLOW.values())


@pytest.mark.parametrize("entry", sorted(ALLOW))
def test_every_allow_entry_still_suppresses_a_hit(entry: tuple[str, str]) -> None:
    path, rule = entry
    assert rule in {hit.rule for hit in scan([path], allow={})}, f"nothing in {path} needs it"


@pytest.mark.parametrize(
    "line",
    [
        "the audit log records it",
        "audit trail of 06 entries",
        "a phase change in the pipeline",
        "the inventory of installed packages",
        "inventory #",
        "in round trips",
        "Round the value to two places",
        "the spec describes it",
        "f(x) = (A) and (B)",
        "(1) first (2) second",
        "call foo(D) then bar(A, B)",
        "see (a4) below",
        "a unit (M) or (S)",
        "G-code and D-pad",
        "version 1.2.0a1",
        "Specification 9",
        "as Configuration Manager (F1) does",
        "press (F12) to open it",
        "Phase 1: at least one frame, until the panel shows",
    ],
)
def test_label_rules_leave_look_alikes_alone(tmp_path: Path, line: str) -> None:
    make_repo(tmp_path, {"README.md": "# r\n", "doc.md": line + "\n"})
    assert scan(root=tmp_path) == []


def test_the_public_lease_protocol_file_is_not_a_record_name(tmp_path: Path) -> None:
    make_repo(
        tmp_path,
        {
            "docs/lease/SPEC.md": "# Lease\nThis SPEC.md is the protocol.\n",
            "docs/other.md": "see [lease](lease/SPEC.md) and docs/lease/SPEC.md\n",
            "a.py": "# the protocol is in docs/lease/SPEC.md\n",
        },
    )
    assert [h for h in scan(root=tmp_path) if h.rule == "internal-record"] == []


def test_a_bare_spec_md_elsewhere_is_still_a_record_name(tmp_path: Path) -> None:
    make_repo(tmp_path, {"a.py": "# per SPEC.md\n", "docs/b.md": "see SPEC.md\n"})
    assert rules_of(scan(root=tmp_path)) == ["internal-record", "internal-record"]


def test_a_bracket_class_matches_one_character_and_never_a_slash(tmp_path: Path) -> None:
    make_repo(
        tmp_path,
        {
            "src/a1.py": "# D-048\n",
            "src/b1.py": "# D-049\n",
            "src/d1.py": "# D-050\n",
            "src/-x.py": "# D-051\n",
            "src/sub/a2.py": "# D-052\n",
        },
    )

    def found(glob: str) -> set[str]:
        return {h.path for h in scan([glob], root=tmp_path)}

    assert found("src/[a-c]*.py") == {"src/a1.py", "src/b1.py"}
    assert found("src/[abc]*.py") == {"src/a1.py", "src/b1.py"}
    assert found("src/[!a]*.py") == {"src/b1.py", "src/d1.py", "src/-x.py"}
    assert found("src[/]a1.py") == set()


def test_an_unclosed_bracket_is_a_literal(tmp_path: Path) -> None:
    make_repo(tmp_path, {"src/[x.py": "# D-048\n", "src/x.py": "# D-049\n"})
    assert {h.path for h in scan(["src/[x.py"], root=tmp_path)} == {"src/[x.py"}


def test_a_bracket_glob_finds_a_planted_hit_through_the_cli(tmp_path: Path) -> None:
    make_repo(tmp_path, {"src/m1.py": "# D-048\n", "src/z1.py": "x = 1\n"})
    result = cli(tmp_path, "--paths", "src/[l-t]*.py")
    assert result.returncode == 1
    assert result.stdout.strip() == "src/m1.py:1: internal-id: # D-048"


def test_a_glob_that_matches_no_tracked_file_is_an_error(tmp_path: Path) -> None:
    make_repo(tmp_path, {"src/a.py": "x = 1\n"})
    for args in (
        ["--paths", "src/no_such_file.py"],
        ["--paths", "src/a.py", "src/no_such_file.py"],
        ["--report", "--paths", "src/a.py", "nothing/*"],
    ):
        result = cli(tmp_path, *args)
        assert result.returncode == 2, args
        assert "matches no tracked file" in result.stderr, args
        assert "not tracked" in result.stderr, args
    assert "src/no_such_file.py" in cli(tmp_path, "--paths", "src/no_such_file.py").stderr
    assert cli(tmp_path, "--paths", "src/a.py").returncode == 0
