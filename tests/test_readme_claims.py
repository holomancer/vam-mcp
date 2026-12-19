"""docs/DEVELOPMENT.md makes factual claims, so the claims are TESTED.

In this file "the README" (`README`, the `readme` fixture) means docs/DEVELOPMENT.md, the
developer's README, not the one at the repo root.

Prose goes stale silently, and a confidently wrong README is worse than a thin one: it sends a
reader to a command that does not exist. So its claims about the interface are checked against the
code: the environment variables it names, CLI commands it tells a human to run, and the tool
counts it quotes. A claim that doesn't match the code fails here instead of misleading someone.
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
        # A variable that the text mentions but the table lacks passes the mention-anywhere check
        # above.
        assert re.search(rf"^\| `{name}` \|", readme, re.MULTILINE), (
            f"{name} has no row in the README Configuration table"
        )

    def test_the_README_invents_no_VAM_MCP_variable(self, readme: str) -> None:
        # The other direction: a documented variable that doesn't exist sends an operator to set
        # something that does nothing.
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
        # If the surface grows or shrinks, this fails rather than letting the number go stale. The
        # VPB adapter's tools are published only while VPB is present, so the README gives a count
        # without them and one with them, and both are checked.
        from vam_mcp import vpb_adapter

        quoted = re.search(r"publishes (\d+) tools \((\d+) with VPB installed\)", readme)
        assert quoted is not None, "the README no longer states a tool count"
        assert int(quoted.group(1)) == len(hub_tool_definitions())
        with_vpb = len(hub_tool_definitions()) + len(vpb_adapter.tool_declarations())
        assert int(quoted.group(2)) == with_vpb


class TestItDoesNotUNDERSTATEWhatExists:
    def test_it_does_not_claim_there_is_no_code(self, readme: str) -> None:
        assert "No functional code yet" not in readme
        assert "Not yet available" not in readme

    def test_the_MISSING_license_is_disclosed_rather_than_implied(self, readme: str) -> None:
        # A licence the repository does not ship would be worse than an admitted gap.
        has_license_file = (README.parent.parent / "LICENSE").exists()
        if not has_license_file:
            assert "LICENSE` file is still missing" in readme


def test_the_plugin_setup_takes_at_most_THREE_STEPS() -> None:
    """Setting up the plugin stays short: at most 3 numbered steps. The hub or the configurator
    writes the link token, so no step is a copy and paste.

    This counts steps. It doesn't measure how long they take, which needs a run on a clean machine.
    """
    import re
    from pathlib import Path

    readme = (Path(__file__).resolve().parent.parent / "docs" / "DEVELOPMENT.md").read_text(
        encoding="utf-8"
    )
    section = readme.split("### The other half: the in-VaM plugin", 1)[1].split("###", 1)[0]
    steps = re.findall(r"^\d+\. \*\*", section, flags=re.MULTILINE)
    assert len(steps) <= 3, f"plugin setup is {len(steps)} steps; at most 3 are allowed"


class TestClaimsAStrangerWouldActOn:
    """Claims a stranger would act on, pinned so they cannot go stale."""

    def test_no_control_characters(self, readme: str) -> None:
        # A Windows path written through an escape loses a letter: the `\v` of
        # "%LOCALAPPDATA%\vam-mcp" becomes a vertical tab, and the folder reads
        # "%LOCALAPPDATA%am-mcp".
        bad = [hex(ord(c)) for c in readme if ord(c) < 32 and c not in "\n\t"]
        assert not bad, f"control characters in README: {bad}"

    def test_the_token_is_not_said_to_be_logged(self, readme: str) -> None:
        # The hub never logs the token; a README that says it does sends people hunting for it.
        assert "generates one per start and logs it" not in readme
        assert "never logged" in readme

    def test_ci_tiers_are_not_described_as_future(self, readme: str) -> None:
        assert "get wired when the in-VaM component lands" not in readme

    def test_the_license_section_names_the_vam_mcp_licence(self, readme: str) -> None:
        # A README naming another licence, such as the AGPL, would offer terms nobody has given.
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
        # The hub discovers plugins' tools, and publishes them once a person approves the plugin.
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
    # A bug report needs the version; SECURITY.md asks for it.
    from vam_mcp import __version__
    from vam_mcp.cli import run_cli

    with pytest.raises(SystemExit) as exc:
        run_cli(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_the_package_version_has_one_value() -> None:
    # The version is written in two places, `__version__` and pyproject.toml. A release that bumps
    # only one of them reports two versions.
    import tomllib

    from vam_mcp import __version__

    pyproject = README.parent.parent / "pyproject.toml"
    declared = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    assert __version__ == declared


def test_there_is_no_arm_command() -> None:
    # The MCP client is the only human gate, so no command "arms" anything, and `vam-mcp --help`,
    # which is what strangers read, must not offer one.
    import argparse

    parser = build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    assert "arm" not in sub.choices


@pytest.mark.parametrize(
    "doc", ["docs/DEVELOPMENT.md", "SECURITY.md", "docs/PERMISSIONS.md", "examples/README.md"]
)
def test_no_doc_says_plugin_discovery_is_unwired(doc: str) -> None:
    # runtime.py wires PluginDiscovery with a periodic re-sweep, so a doc that says plugin
    # discovery isn't wired, or needs a hub restart, is wrong.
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
