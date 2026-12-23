"""The attested release workflow.

It builds the DLL, the Python packages and the release zips with build provenance (GitHub artifact
attestations), it runs ONLY when the maintainer starts it by hand, and it makes no release: the
maintainer decides which files to publish. These tests read the workflow file, because a release
workflow that CI never runs can drift into publishing, or into running on every push, without anyone
noticing.

ALLOWLISTS, not denylists: the actions it uses, the commands it runs and the permissions each job
holds are each compared with a fixed set, so a new way to publish or a wider token fails here
without anyone having thought to forbid it by name.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"

ALLOWED_ACTIONS = {
    "actions/checkout@v7",
    "actions/setup-python@v7",
    "actions/setup-dotnet@v6",
    "actions/attest-build-provenance@v4",
    "actions/upload-artifact@v7",
    # The bundle job takes the attested wheel and DLL as they are.
    "actions/download-artifact@v7",
}

ALLOWED_RUNS = {
    'python -m pip install -e ".[dev]"',
    "python -m pytest",
    "python scripts/release_check.py",
    'python scripts/release_check.py --release --tag "$TAG"',
    "git merge-base --is-ancestor HEAD origin/main",
    "dotnet test tests/csharp/VamMcp.Bridge.Tests.csproj -v q --nologo",
    "dotnet test tests/csharp-plugin/McpToolsSample.Tests.csproj -v q --nologo",
    'python -m pip install "uv==0.13.8"',
    "python scripts/package_check.py --install --keep dist",
    # The plugin is built on a hosted runner against the committed stand-in, with no VaM.
    "python scripts/build_plugin.py --stand-in dist/VamMcpBridge.dll bepinex/*.cs",
    "python scripts/build_plugin.py --verify dist/VamMcpBridge.dll.buildinfo.json",
    "python scripts/plugin_refs.py check dist/VamMcpBridge.dll",
    (
        "python scripts/build_bundle.py --plugin dist/VamMcpBridge.dll --wheel "
        "dist/vam_mcp-*.whl --out dist --smoke"
    ),
}

ATTESTING_JOB_PERMISSIONS = {"contents: read", "id-token: write", "attestations: write"}

#: Every job's guard: a release builds only from `main` or a tag, never from whatever branch the
#: "Run workflow" picker was left on.
REF_GUARD = "if: github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/tags/')"

BUILD_JOBS = ("python", "plugin", "bundle")


def _text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _code(text: str) -> str:
    """The workflow without its comments. YAML starts a comment only at a `#` that begins the line
    or follows whitespace, so `a#b` in a command is kept (cutting at any `#` hides the rest)."""
    return "\n".join(re.sub(r"(^|\s)#.*$", "", line) for line in text.splitlines())


def _trigger_block(code: str) -> str:
    match = re.search(r"^on:\n((?:[ \t]+.*\n|\n)*)", code, re.MULTILINE)
    assert match, "no top-level 'on:' block"
    return match.group(1)


def _jobs(code: str) -> dict[str, str]:
    body = code.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9_-]*):\n", body, flags=re.MULTILINE)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def _block(job: str, key: str) -> set[str]:
    match = re.search(rf"^    {key}:\n((?:      .*\n)+)", job, re.MULTILINE)
    assert match, f"no {key} block"
    return {line.strip() for line in match.group(1).splitlines() if line.strip()}


def test_it_runs_ONLY_on_a_manual_trigger() -> None:
    trigger = _trigger_block(_code(_text()))
    keys = re.findall(r"^  ([a-z_]+):", trigger, re.MULTILINE)
    assert keys == ["workflow_dispatch"]


def test_it_uses_ONLY_the_allowed_actions() -> None:
    uses = set(re.findall(r"uses:\s*(\S+)", _code(_text())))
    assert uses == ALLOWED_ACTIONS


def test_it_runs_ONLY_the_allowed_commands() -> None:
    # Every `run:` is a single line, so each command is compared whole; a block scalar is refused.
    runs = re.findall(r"run:\s*(.+)", _code(_text()))
    assert runs and set(r.strip() for r in runs) <= ALLOWED_RUNS, runs
    assert not re.search(r"run:\s*[|>]", _code(_text())), "multi-line run: list it explicitly"


def test_each_job_holds_EXACTLY_the_permissions_attestation_needs() -> None:
    code = _code(_text())
    assert re.search(r"^permissions:\n  contents: read\n\n", code, re.MULTILINE)
    jobs = _jobs(code)
    assert set(jobs) == {"test", *BUILD_JOBS}
    assert _block(jobs["test"], "permissions") == {"contents: read"}
    for name in BUILD_JOBS:
        assert _block(jobs[name], "permissions") == ATTESTING_JOB_PERMISSIONS, name


def test_every_job_runs_ONLY_from_main_or_a_tag() -> None:
    jobs = _jobs(_code(_text()))
    for name, job in jobs.items():
        guards = re.findall(r"^    if:.*$", job, re.MULTILINE)
        assert [g.strip() for g in guards] == [REF_GUARD], name


def _steps(job: str) -> list[str]:
    """A job's steps, each as its own text block (a step starts at `      - `)."""
    body = job.split("    steps:\n", 1)[1]
    return ["      - " + s for s in re.split(r"^      - ", body, flags=re.MULTILINE)[1:]]


def _step_running(job: str, command: str) -> str:
    matches = [
        s for s in _steps(job) if re.search(r"run:\s*" + re.escape(command) + r"\s*$", s, re.M)
    ]
    assert len(matches) == 1, f"{command!r} is run by {len(matches)} steps"
    return matches[0]


def _step_if(step: str) -> str | None:
    match = re.search(r"^        if:\s*(.+)$", step, re.MULTILINE)
    return match.group(1).strip() if match else None


ON_A_TAG = "github.ref_type == 'tag'"
NOT_A_TAG = "github.ref_type != 'tag'"


def test_on_a_tag_the_tag_must_name_the_version_and_the_section_be_cut() -> None:
    # Without this, any tag on any tree would be built and attested, and a v0.0.2 tag on a 0.0.1
    # tree would tell every user, forever, that an update is waiting.
    test = _jobs(_code(_text()))["test"]
    step = _step_running(test, 'python scripts/release_check.py --release --tag "$TAG"')
    assert _step_if(step) == ON_A_TAG
    # The tag name reaches the shell through the environment, never spliced into the script.
    assert re.search(r"^          TAG: \$\{\{ github\.ref_name \}\}$", step, re.MULTILINE)
    plain = _step_running(test, "python scripts/release_check.py")
    assert _step_if(plain) == NOT_A_TAG


def test_on_a_tag_the_commit_must_already_be_on_main() -> None:
    test = _jobs(_code(_text()))["test"]
    step = _step_running(test, "git merge-base --is-ancestor HEAD origin/main")
    assert _step_if(step) == ON_A_TAG
    checkout = next(s for s in _steps(test) if "actions/checkout@" in s)
    assert re.search(r"^          fetch-depth: 0$", checkout, re.MULTILINE), "origin/main is needed"


def test_the_test_job_runs_the_plugin_tests_too() -> None:
    test = _jobs(_code(_text()))["test"]
    for command in (
        "dotnet test tests/csharp/VamMcp.Bridge.Tests.csproj -v q --nologo",
        "dotnet test tests/csharp-plugin/McpToolsSample.Tests.csproj -v q --nologo",
    ):
        assert _step_if(_step_running(test, command)) is None, command


def test_both_builds_wait_for_the_tests_and_the_release_checklist() -> None:
    jobs = _jobs(_code(_text()))
    for name in ("python", "plugin"):
        assert re.findall(r"^    needs:\s*(.+)$", jobs[name], re.MULTILINE) == ["test"], name
    # The bundle waits for both builds, and so for the tests through them.
    assert re.findall(r"^    needs:\s*(.+)$", jobs["bundle"], re.MULTILINE) == ["[python, plugin]"]
    runs = [r.strip() for r in re.findall(r"run:\s*(.+)", jobs["test"])]
    assert "python -m pytest" in runs
    assert "python scripts/release_check.py" in runs


def test_it_attests_the_plugin_its_record_and_BOTH_python_packages() -> None:
    jobs = _jobs(_code(_text()))
    python_subjects = re.findall(r"subject-path:\s*(\S+)", jobs["python"])
    assert python_subjects == ["dist/vam_mcp-*"]  # the wheel AND the sdist
    plugin = re.search(r"subject-path: \|\n((?:\s{12}.*\n)+)", jobs["plugin"])
    assert plugin, "the plugin attestation lists its subjects"
    assert {s.strip() for s in plugin.group(1).splitlines()} == {
        "dist/VamMcpBridge.dll",
        "dist/VamMcpBridge.dll.buildinfo.json",
    }


def test_the_plugin_is_built_reproducibly_VERIFIED_and_keeps_its_build_record() -> None:
    code = _code(_text())
    jobs = _jobs(code)
    assert (
        "python scripts/build_plugin.py --stand-in dist/VamMcpBridge.dll bepinex/*.cs"
        in jobs["plugin"]
    )
    assert (
        "python scripts/build_plugin.py --verify dist/VamMcpBridge.dll.buildinfo.json"
        in jobs["plugin"]
    )
    # The record is UPLOADED beside the DLL, so anyone can --verify it -- checked inside the
    # artifact's own block, since the verify step names the same file.
    upload = re.search(r"name: vam-plugin\n(.*?)if-no-files-found", code, re.DOTALL)
    assert upload, "no vam-plugin artifact upload"
    assert "dist/VamMcpBridge.dll.buildinfo.json" in upload.group(1)
    assert "dist/VamMcpBridge.dll\n" in upload.group(1)


def test_the_python_packages_attested_are_the_ones_that_were_checked() -> None:
    # One build, kept in dist/: a second `uv build` would attest files nothing had checked.
    code = _code(_text())
    assert "python scripts/package_check.py --install --keep dist" in code
    assert "uv build" not in code


def test_no_job_runs_on_a_self_hosted_runner() -> None:
    # On a public repository a fork's pull request can target any online self-hosted runner, and a
    # release must not wait for one person's machine. Every job is GitHub-hosted.
    code = _code(_text())
    assert "self-hosted" not in code
    for name, job in _jobs(code).items():
        assert re.findall(r"^    runs-on:\s*(.+)$", job, re.MULTILINE) == ["windows-latest"], name


def test_the_plugin_job_builds_from_the_stand_in_on_a_hosted_runner() -> None:
    # VaM's, Unity's and BepInEx's DLLs may not be put on a runner (the VaM EULA), so the plugin
    # compiles against the committed stand-in (bepinex/refs/src). The DLL is checked against the
    # manifest recorded from the build against VaM BEFORE it can be attested.
    plugin = _jobs(_code(_text()))["plugin"]
    steps = _steps(plugin)

    def index(text: str) -> int:
        found = [i for i, s in enumerate(steps) if text in s]
        assert len(found) == 1, f"{text!r} is in {len(found)} steps"
        return found[0]

    python = index("actions/setup-python@")
    dotnet = index("actions/setup-dotnet@")
    build = index("python scripts/build_plugin.py --stand-in dist/VamMcpBridge.dll bepinex/*.cs")
    verify = index("python scripts/build_plugin.py --verify dist/VamMcpBridge.dll.buildinfo.json")
    check = index("python scripts/plugin_refs.py check dist/VamMcpBridge.dll")
    attest = index("actions/attest-build-provenance@")
    upload = index("actions/upload-artifact@")
    assert max(python, dotnet) < build < verify < check < attest < upload
    # Exactly the SDK the stand-in was proven with (bepinex/refs/stand-in.json), never "the newest
    # 10.0 on the image": build_plugin --stand-in compiles with that one.
    proven = json.loads((ROOT / "bepinex" / "refs" / "stand-in.json").read_text("utf-8"))["sdk"]
    assert re.search(rf'dotnet-version: "{re.escape(proven)}"', steps[dotnet]), proven
    assert re.search(r'python-version: "3\.12"', steps[python])
    # CI too: with another SDK, tests/test_plugin_refs.py skips its two stand-in builds.
    ci = _code((ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    assert f'dotnet-version: "{proven}"' in ci
    # No step of this job may let a failure through to the attestation.
    assert "continue-on-error" not in plugin
    assert not any(_step_if(s) for s in steps)


def test_checkouts_keep_no_credentials_and_artifacts_expire() -> None:
    code = _code(_text())
    assert code.count("persist-credentials: false") == code.count("actions/checkout@") == 4
    assert code.count("retention-days: 7") == code.count("actions/upload-artifact@") == 3


class TestTheMaintainersChecklistInReleasingMd:
    """docs/RELEASING.md names the steps that are done by hand, and what the workflow checks."""

    @staticmethod
    def _doc() -> str:
        return " ".join((ROOT / "docs" / "RELEASING.md").read_text(encoding="utf-8").split())

    def test_it_names_every_version_to_bump_and_the_changelog_cut(self) -> None:
        doc = self._doc()
        for needed in ("pyproject.toml", "__version__", "[BepInPlugin", "[Unreleased]"):
            assert needed in doc, needed

    def test_it_runs_the_release_check_and_the_gates(self) -> None:
        doc = self._doc()
        assert "python scripts/release_check.py" in doc
        assert ".github/workflows/ci.yml" in doc

    def test_the_tag_format_is_one_the_updater_parses(self) -> None:
        from vam_mcp.updater import parse_version

        tags = re.findall(r"`(v\d+\.\d+\.\d+)`", self._doc())
        assert tags, "no example tag"
        assert all(parse_version(t) is not None for t in tags)

    def test_it_names_the_asset_exactly_as_the_updater_looks_for_it(self) -> None:
        from vam_mcp.updater import ASSET_NAME

        doc = self._doc()
        assert f"named exactly `{ASSET_NAME}`" in doc
        assert "zip" in doc  # the workflow artifact is a zip, not the asset itself

    def test_it_says_what_the_workflow_checks_on_a_tag(self) -> None:
        doc = self._doc()
        assert "python scripts/release_check.py --release" in doc
        assert "already on `main`" in doc
        assert "C# plugin tests" in doc

    def test_it_says_the_mcpb_is_in_the_zip_and_the_sample_var_is_built_by_hand(self) -> None:
        # The bundle job puts the .mcpb into the release zip; no job builds the sample .var.
        doc = self._doc()
        assert "The Claude Desktop bundle is inside the release zip" in doc
        assert "`scripts/build_mcpb.py`" in doc
        assert "python scripts/package_sample.py" in doc


def test_the_jobs_that_run_vam_mcp_run_on_windows() -> None:
    # vam-mcp refuses to start off Windows, so a test or package check on another runner would
    # test nothing, or fail at the refusal.
    jobs = _jobs(_code(_text()))
    for name in ("test", "python", "plugin", "bundle"):
        assert re.search(r"^    runs-on: windows-latest$", jobs[name], re.MULTILINE), name


def test_a_step_that_reads_an_env_var_in_its_script_runs_in_bash() -> None:
    # On windows-latest a run step defaults to PowerShell, where "$TAG" is an unset PowerShell
    # variable: the tag check would be handed an empty string. Bash reads the environment.
    jobs = _jobs(_code(_text()))
    for name in ("test", "python"):
        for step in _steps(jobs[name]):
            if re.search(r"^        run: .*\$[A-Z_]", step, re.MULTILINE):
                assert re.search(r"^        shell: bash$", step, re.MULTILINE), step


def test_the_release_zips_are_built_from_the_attested_wheel_and_plugin() -> None:
    # The bundle is never a rebuild. It takes the wheel and the DLL the two jobs before it built,
    # checked and attested.
    bundle = _jobs(_code(_text()))["bundle"]
    needs = re.findall(r"^    needs:\s*(.+)$", bundle, re.MULTILINE)
    assert needs == ["[python, plugin]"]
    downloads = re.findall(r"uses: actions/download-artifact@\S+\n\s+with:\n\s+name: (\S+)", bundle)
    assert sorted(downloads) == ["python-packages", "vam-plugin"]
    assert "uv build" not in bundle and "build_plugin.py" not in bundle


def test_the_built_zip_is_smoke_tested_before_it_is_attested() -> None:
    bundle = _jobs(_code(_text()))["bundle"]
    steps = _steps(bundle)
    build = next(i for i, s in enumerate(steps) if "scripts/build_bundle.py" in s)
    attest = next(i for i, s in enumerate(steps) if "attest-build-provenance" in s)
    assert "--smoke" in steps[build] and build < attest
    # Bash, so the wheel's glob expands (PowerShell would pass it to Python as it is).
    assert re.search(r"^        shell: bash$", steps[build], re.MULTILINE)
    assert re.search(r"^    runs-on: windows-latest$", bundle, re.MULTILINE)


def test_both_zips_are_attested_and_uploaded_with_the_dll() -> None:
    code = _code(_text())
    bundle = _jobs(code)["bundle"]
    subjects = re.search(r"subject-path: \|\n((?:\s{12}.*\n)+)", bundle)
    assert subjects, "the bundle attestation lists its subjects"
    assert {s.strip() for s in subjects.group(1).splitlines()} == {
        "dist/vam-mcp-*-win64.zip",
        "dist/vam-mcp-autoupdate-*.zip",
    }
    upload = re.search(r"name: release-files\n(.*?)if-no-files-found", code, re.DOTALL)
    assert upload, "no release-files artifact upload"
    for path in (
        "dist/vam-mcp-*-win64.zip",
        "dist/vam-mcp-autoupdate-*.zip",
        "dist/VamMcpBridge.dll",
    ):
        assert path in upload.group(1), path


def test_releasing_md_names_every_asset_an_update_looks_for_and_the_digest_check() -> None:
    # The maintainer attaches the files by hand: each must carry the name the updater asks for, and
    # a digest (an asset without one is never downloaded), compared with the attested build.
    from vam_mcp.update_apply import APP_ASSET

    doc = " ".join((ROOT / "docs" / "RELEASING.md").read_text(encoding="utf-8").split())
    assert f"`{APP_ASSET.format(version='<version>')}`" in doc
    assert "`vam-mcp-<version>-win64.zip`" in doc
    assert "release-files" in doc
    assert "sha256" in doc and "digest" in doc
