"""P5-01: the README makes factual claims, so the claims are TESTED.

This file exists because of what was found when the docs were finally read: the status line still
said "Phase 0 - architecture grounding. No functional code yet" long after the hub could start,
serve MCP and gate a plugin opt-in. Prose rots silently, and a confidently wrong README is worse
than a thin one -- it sends a reader to a command that does not exist.

So every concrete claim the README makes about the interface is checked against the code here: the
environment variables it names, the CLI commands it tells a human to run, and the tool count it
quotes. A doc claim that no longer matches the code fails the suite instead of misleading someone.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from vam_mcp.cli import build_parser
from vam_mcp.config_file import ENV_CONFIG
from vam_mcp.configure import ENV_VAM_ROOT
from vam_mcp.lease_gate import ENV_LEASE_FILE
from vam_mcp.operator_config import (
    ENV_AUTO_UPDATE,
    ENV_SELF_PROVISION,
    ENV_UPDATE_CHECK,
)
from vam_mcp.router import hub_tool_definitions
from vam_mcp.runtime import ENV_PORT, ENV_TOKEN
from vam_mcp.shared_hub import ENV_LINGER, ENV_STATE_DIR
from vam_mcp.trust_persistence import ENV_TRUST_FILE

README = Path(__file__).resolve().parent.parent / "docs" / "DEVELOPMENT.md"


@pytest.fixture(scope="module")
def readme() -> str:
    return README.read_text(encoding="utf-8")


class TestTheEnvironmentVariablesItNamesAreReal:
    @pytest.mark.parametrize(
        "name",
        [
            ENV_PORT,
            ENV_TOKEN,
            ENV_TRUST_FILE,
            ENV_SELF_PROVISION,
            ENV_UPDATE_CHECK,
            ENV_AUTO_UPDATE,
            ENV_VAM_ROOT,
            ENV_LINGER,
            ENV_STATE_DIR,
            ENV_LEASE_FILE,
            ENV_CONFIG,
        ],
    )
    def test_each_documented_variable_exists_in_the_code(self, readme: str, name: str) -> None:
        # Reading the constant from the module rather than hard-coding the string: a rename then
        # fails HERE, which is the point -- otherwise the doc silently describes a dead variable.
        assert name in readme, (
            f"{name} is a real config variable but the README does not mention it"
        )

    @pytest.mark.parametrize(
        "name",
        [
            ENV_PORT,
            ENV_TOKEN,
            ENV_TRUST_FILE,
            ENV_SELF_PROVISION,
            ENV_UPDATE_CHECK,
            ENV_AUTO_UPDATE,
            ENV_VAM_ROOT,
            ENV_LINGER,
            ENV_STATE_DIR,
            ENV_LEASE_FILE,
            ENV_CONFIG,
        ],
    )
    def test_each_variable_has_a_row_in_the_configuration_table(
        self, readme: str, name: str
    ) -> None:
        # P3-6 review minor 12: a variable cited in Safety but missing from the table slipped past
        # the mention-anywhere check above.
        assert re.search(rf"^\| `{name}` \|", readme, re.MULTILINE), (
            f"{name} has no row in the README Configuration table"
        )

    def test_the_README_invents_no_VAM_MCP_variable(self, readme: str) -> None:
        # The direction that actually catches drift: a documented-but-nonexistent variable sends
        # an operator to set something that does nothing, and they would never find out.
        # A removed setting is not "known": the README must not send anyone to set something that
        # is ignored.
        known = {
            ENV_PORT,
            ENV_TOKEN,
            ENV_TRUST_FILE,
            ENV_SELF_PROVISION,
            ENV_UPDATE_CHECK,
            ENV_AUTO_UPDATE,
            ENV_VAM_ROOT,
            ENV_LINGER,
            ENV_STATE_DIR,
            ENV_LEASE_FILE,
            ENV_CONFIG,
        }
        mentioned = set(re.findall(r"\bVAM_MCP_[A-Z_]+\b", readme))
        assert mentioned <= known, f"README names variables that do not exist: {mentioned - known}"


class TestTheCommandsItTellsPeopleToRunActuallyParse:
    @pytest.mark.parametrize(
        "argv",
        [
            ["trust", "list"],
            ["connect", "claude-code"],
            ["connect", "cursor", "--via", "uvx", "--vam-root", "C:/VaM"],
            ["trust", "opt-in", "acme", "--hash", "a" * 64],
            ["trust", "opt-in", "acme", "--hash", "a" * 64, "--acknowledge-flagged"],
            ["trust", "opt-out", "acme"],
        ],
    )
    def test_the_documented_invocation_is_accepted(self, argv: list[str]) -> None:
        # Parsed, not executed: this asserts the SHAPE the README teaches is the shape the CLI
        # accepts. A renamed flag would leave the doc telling people to run something that errors.
        assert build_parser().parse_args(argv) is not None

    def test_each_documented_command_appears_in_the_README(self, readme: str) -> None:
        for command in ("vam-mcp trust list", "vam-mcp trust opt-in", "vam-mcp trust opt-out"):
            assert command in readme

    def test_it_documents_BOTH_launch_forms(self, readme: str) -> None:
        # The console script and `python -m` both exist on purpose -- a client config names a
        # command, while a checkout without an install needs the module form.
        assert "vam-mcp" in readme
        assert "python -m vam_mcp" in readme


class TestTheCountsItQuotesAreTrue:
    def test_the_tool_count_matches_the_published_surface(self, readme: str) -> None:
        # The README says "24 core tools". If the surface grows or shrinks, this fails rather than
        # letting the number quietly become fiction.
        # Task 14d: "73 tools (75 with VPB installed)" -- the VPB adapter's tools are published
        # only while VPB is present, so both numbers are checked against the code.
        from vam_mcp import vpb_adapter

        quoted = re.search(r"publishes (\d+) tools \((\d+) with VPB installed\)", readme)
        assert quoted is not None, "the README no longer states a tool count"
        assert int(quoted.group(1)) == len(hub_tool_definitions())
        with_vpb = len(hub_tool_definitions()) + len(vpb_adapter.tool_declarations())
        assert int(quoted.group(2)) == with_vpb


class TestItDoesNotUNDERSTATEWhatExists:
    def test_the_status_does_not_still_claim_there_is_no_code(self, readme: str) -> None:
        # The exact rot this file was written for. It stood long after the hub could start, serve
        # MCP and gate an opt-in.
        assert "No functional code yet" not in readme
        assert "Not yet available" not in readme

    def test_the_MISSING_license_is_disclosed_rather_than_implied(self, readme: str) -> None:
        # A licence the repository does not ship would be worse than an admitted gap.
        has_license_file = (README.parent.parent / "LICENSE").exists()
        if not has_license_file:
            assert "LICENSE` file is still missing" in readme


def test_the_plugin_setup_stays_within_the_NFR9_STEP_BUDGET() -> None:
    """NFR-9 budgets <=3 steps to first tool call. This pins the STEP half.

    P4-01's configurator removed the copy-paste step (4 -> 3) and this stops it silently growing
    back. It does NOT measure the TIME half: <=5 min to first tool call needs a from-zero run on a
    clean machine, which cannot be staged here -- that is a CANNOT, not a pass.
    """
    import re
    from pathlib import Path

    readme = (Path(__file__).resolve().parent.parent / "docs" / "DEVELOPMENT.md").read_text(
        encoding="utf-8"
    )
    section = readme.split("### The other half: the in-VaM plugin", 1)[1].split("###", 1)[0]
    steps = re.findall(r"^\d+\. \*\*", section, flags=re.MULTILINE)
    assert len(steps) <= 3, f"plugin setup is {len(steps)} steps; NFR-9 budgets 3"


class TestAudit20261112ReadmeAccuracy:
    """P0-8 (audit 05 I1/I2, 06 C1): claims a stranger would act on, pinned so they cannot rot."""

    def test_no_control_characters(self, readme: str) -> None:
        # README:176 carried a literal vertical tab: "%LOCALAPPDATA%\v" was read as an escape and
        # the default state dir rendered as "%LOCALAPPDATA%am-mcp".
        bad = [hex(ord(c)) for c in readme if ord(c) < 32 and c not in "\n\t"]
        assert not bad, f"control characters in README: {bad}"

    def test_the_token_is_not_said_to_be_logged(self, readme: str) -> None:
        # P0-12 stopped logging it; a README that says it is logged sends people hunting for it.
        assert "generates one per start and logs it" not in readme
        assert "never logged" in readme

    def test_ci_tiers_are_not_described_as_future(self, readme: str) -> None:
        assert "get wired when the in-VaM component lands" not in readme

    def test_the_license_section_names_the_vam_mcp_licence(self, readme: str) -> None:
        # D-068: the AGPL was replaced. A README still saying AGPL would offer terms the owner no
        # longer gives.
        section = readme.split("## License", 1)[1].split("\n## ", 1)[0]
        assert "vam-mcp Licence" in section
        assert "LicenseRef-vam-mcp-1.0" in section
        assert "VamMcpTools.cs" in section and "MIT" in section
        assert "AGPL" not in readme

    def test_it_says_source_available_and_never_open_source(self, readme: str) -> None:
        # Changed copies can't be shared, so by the OSI definition it isn't open source. The one
        # place the words may appear is the sentence saying so.
        assert "source-available rather than open source" in " ".join(readme.split())
        assert readme.lower().replace("-", " ").count("open source") == 1

    def test_the_third_party_path_is_described_as_it_is(self, readme: str) -> None:
        # Superseded 2026-11-15: this test used to REQUIRE the README to say the plugin path was
        # "not wired in production yet". That stopped being true on 2026-11-13 (discovery wired,
        # proven live), and the stale requirement kept the wrong claim in three docs. The README
        # now says the hub discovers plugins and shows them once a person approves the plugin.
        flat = " ".join(readme.split())
        assert "discovers them" in flat
        assert "approved that plugin" in flat

    def test_claude_code_setup_is_documented(self, readme: str) -> None:
        assert "claude mcp add" in readme

    def test_a_troubleshooting_section_names_every_link_cause(self, readme: str) -> None:
        from vam_mcp.link_diagnosis import LinkCause

        assert "## Troubleshooting" in readme
        section = readme.split("## Troubleshooting", 1)[1].split("\n## ", 1)[0]
        for cause in LinkCause:
            if cause is not LinkCause.CONNECTED:
                assert f"`{cause.value}`" in section, cause.value

    @pytest.mark.parametrize(
        "argv",
        [
            ["uninstall", "--dry-run"],
            ["vam", "status"],
            ["doctor"],
            ["doctor", "--json"],
            ["call", "vam_core_get_param", '{"atom": "Person"}'],
            ["call", "--stream"],
        ],
    )
    def test_the_other_subcommands_are_documented_and_parse(
        self, readme: str, argv: list[str]
    ) -> None:
        assert build_parser().parse_args(argv) is not None
        assert "vam-mcp " + " ".join(argv[:1]) in readme


def test_vam_mcp_VERSION_prints_the_package_version(capsys: pytest.CaptureFixture[str]) -> None:
    # P3-6: a bug report needs the version; SECURITY.md asks for it.
    from vam_mcp import __version__
    from vam_mcp.cli import run_cli

    with pytest.raises(SystemExit) as exc:
        run_cli(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_the_package_version_has_one_value() -> None:
    # P3-6 review minor 9: __version__ is written in two places; a release that bumps one would
    # report the wrong version in every bug report.
    import tomllib

    from vam_mcp import __version__

    pyproject = README.parent.parent / "pyproject.toml"
    declared = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    assert __version__ == declared


def test_there_is_no_arm_command() -> None:
    # The arm is gone (pre-launch spec section 2); `vam-mcp --help` is what strangers read.
    import argparse

    parser = build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    assert "arm" not in sub.choices


@pytest.mark.parametrize(
    "doc", ["docs/DEVELOPMENT.md", "SECURITY.md", "docs/PERMISSIONS.md", "examples/README.md"]
)
def test_no_doc_says_plugin_discovery_is_unwired(doc: str) -> None:
    # 2026-11-15: three docs still said the plugin sweep "is not wired in production" -- false
    # since 2026-11-13 (runtime.py wires PluginDiscovery with a periodic re-sweep), and the claim
    # was then repeated in a report as fact.
    root = Path(__file__).resolve().parents[1]
    text = " ".join((root / doc).read_text(encoding="utf-8").split()).lower()
    for stale in (
        "not wired",
        "never sweeps",
        "no third-party tool reaches",
        "proof is pending",
        "takes effect when the hub next starts",
    ):
        assert stale not in text, (doc, stale)
