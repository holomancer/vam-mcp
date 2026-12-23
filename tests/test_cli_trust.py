"""The CLI's opt-in channel, and the property that exactly one client-gated tool can grant.

The security claim is that no MCP tool other than `vam_trust_plugin` can reach `trust.opt_in`,
and that a client can gate that one by its hints or by its name. A missing route is easy to gain by
accident, so this is asserted explicitly against the published surface rather than assumed.

The functional claim is asserted end to end: after the CLI writes a grant, a hub built from that
same file makes the plugin VISIBLE through the router's real gate. That is the whole point of the
command, and nothing short of it proves the grant reaches anything.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from vam_mcp.app import build_hub
from vam_mcp.cli import run_cli
from vam_mcp.models import PermissionClass, ProviderKind, ToolDeclaration
from vam_mcp.router import hub_tool_definitions
from vam_mcp.runtime import main
from vam_mcp.testing import MockVamTransport
from vam_mcp.trust import TrustStore
from vam_mcp.trust_persistence import ENV_TRUST_FILE, load_trust, save_trust

PLUGIN = "acme"


def decl(name: str = "do_thing") -> ToolDeclaration:
    return ToolDeclaration(
        local_name=name,
        title="A tool",
        description="a tool",
        input_schema={"type": "object"},
        declared_permission=PermissionClass.READ,
    )


def hub_at(path: Path) -> Any:
    app = build_hub(MockVamTransport(), env={ENV_TRUST_FILE: str(path)}, start_queue=False)
    app.registry.register("core", ProviderKind.CORE, [decl("noop")])
    app.registry.open_relay()
    app.registry.register(PLUGIN, ProviderKind.PLUGIN, [decl()])
    return app


def visible(app: Any) -> bool:
    return any(t.provider_id == PLUGIN for t in app.router.visible_tools())


class TestTheGrantActuallyReachesTheHub:
    def test_a_CLI_opt_in_makes_the_plugin_VISIBLE_on_the_next_start(self, tmp_path: Path) -> None:
        # END TO END, through the router's real visibility gate. The hash is the one the hub
        # derives; `trust pending` prints it and the hub log shows it, since nobody can compute
        # it from a file on disk.
        path = tmp_path / "trust.json"
        before = hub_at(path)
        assert before.dispatcher.provider_content_hash is not None
        digest = before.dispatcher.provider_content_hash(PLUGIN)
        assert visible(before) is False

        assert run_cli(["trust", "opt-in", PLUGIN, "--hash", digest, "--file", str(path)]) == 0

        assert visible(hub_at(path)) is True  # the "next start"

    def test_opt_OUT_takes_the_grant_away_again(self, tmp_path: Path) -> None:
        # The other direction. A revoke that did not stick would be the worst failure here.
        path = tmp_path / "trust.json"
        app = hub_at(path)
        assert app.dispatcher.provider_content_hash is not None
        digest = app.dispatcher.provider_content_hash(PLUGIN)
        run_cli(["trust", "opt-in", PLUGIN, "--hash", digest, "--file", str(path)])
        assert visible(hub_at(path)) is True

        assert run_cli(["trust", "opt-out", PLUGIN, "--file", str(path)]) == 0

        assert visible(hub_at(path)) is False

    def test_a_WRONG_hash_grants_nothing(self, tmp_path: Path) -> None:
        # The CLI must not become a way to grant trust to a set of tools nobody saw.
        path = tmp_path / "trust.json"
        assert run_cli(["trust", "opt-in", PLUGIN, "--hash", "0" * 64, "--file", str(path)]) == 0
        assert visible(hub_at(path)) is False


class TestTheAcknowledgementGateHoldsInTheCLI:
    def flagged_file(self, path: Path) -> None:
        store = TrustStore()
        store.note_quarantined(PLUGIN, ["do_thing"])
        save_trust(store, path)

    def test_a_flagged_plugin_is_REFUSED_without_acknowledgement(self, tmp_path: Path) -> None:
        path = tmp_path / "trust.json"
        self.flagged_file(path)

        assert run_cli(["trust", "opt-in", PLUGIN, "--hash", "a" * 64, "--file", str(path)]) == 1
        assert load_trust(path).is_opted_in(PLUGIN, "a" * 64) is False

    def test_acknowledging_lets_it_through(self, tmp_path: Path) -> None:
        # The gate must stay PASSABLE, or a flag would permanently brick a plugin.
        path = tmp_path / "trust.json"
        self.flagged_file(path)

        code = run_cli(
            [
                "trust",
                "opt-in",
                PLUGIN,
                "--hash",
                "a" * 64,
                "--file",
                str(path),
                "--acknowledge-flagged",
            ]
        )

        assert code == 0
        assert load_trust(path).is_opted_in(PLUGIN, "a" * 64) is True

    def test_list_shows_the_flag_so_the_human_can_read_it(
        self, tmp_path: Path, capsys: Any
    ) -> None:
        path = tmp_path / "trust.json"
        self.flagged_file(path)

        run_cli(["trust", "list", "--file", str(path)])

        out = capsys.readouterr().out
        assert "FLAGGED" in out and "do_thing" in out

    def test_list_shows_the_flag_EVEN_once_the_plugin_is_opted_in(
        self, tmp_path: Path, capsys: Any
    ) -> None:
        # The flag is what the human is asked to read twice, so an existing
        # grant must not hide it from `trust list`.
        path = tmp_path / "trust.json"
        store = TrustStore()
        store.note_quarantined(PLUGIN, ["do_thing"])
        store.opt_in(PLUGIN, "a" * 64, acknowledge_quarantined=True)
        save_trust(store, path)

        run_cli(["trust", "list", "--file", str(path)])

        out = capsys.readouterr().out
        assert f"opted-in  {PLUGIN}" in out
        assert "FLAGGED" in out and "do_thing" in out

    def test_an_opt_OUT_does_not_wash_out_the_flag(self, tmp_path: Path) -> None:
        # opt_out must not drop the flags: opt-out then opt-in would skip the acknowledgement.
        path = tmp_path / "trust.json"
        self.flagged_file(path)

        assert run_cli(["trust", "opt-out", PLUGIN, "--file", str(path)]) == 0

        assert run_cli(["trust", "opt-in", PLUGIN, "--hash", "a" * 64, "--file", str(path)]) == 1
        assert load_trust(path).is_opted_in(PLUGIN, "a" * 64) is False


class TestACorruptFileStopsTheCLI:
    @pytest.mark.parametrize(
        "command",
        [["list"], ["opt-in", PLUGIN, "--hash", "a" * 64], ["opt-out", PLUGIN]],
    )
    def test_it_refuses_rather_than_starting_empty(
        self, tmp_path: Path, command: list[str]
    ) -> None:
        # Starting empty over a corrupt (or tampered) file looks exactly like
        # a first run, so the human would re-approve everything -- and a write would replace the
        # damaged file, destroying the evidence.
        path = tmp_path / "trust.json"
        path.write_text("{ half a file", encoding="utf-8")

        with pytest.raises(SystemExit) as exit_info:
            run_cli(["trust", *command, "--file", str(path)])

        assert "refusing to continue" in str(exit_info.value.code)
        assert path.read_text(encoding="utf-8") == "{ half a file"


class TestOnlyTheClientGatedToolCanGrant:
    def test_exactly_one_published_tool_grants_and_it_is_client_gated(self) -> None:
        # The MCP client is the only human gate. Exactly ONE published tool grants. It is marked
        # destructive and open-world, so a client that goes by hints asks before it runs; a client
        # that goes by names can gate it, and vam_invoke refuses it, so allowing vam_invoke cannot
        # allow it.
        from vam_mcp.annotations import tool_annotations
        from vam_mcp.router import CLIENT_GATED_TOOLS

        defs = hub_tool_definitions()
        names = {d.name for d in defs}
        trust_tools = [d for d in defs if "trust" in d.name.lower() or "opt_in" in d.name.lower()]
        granting = [d for d in trust_tools if not tool_annotations(d, names).read_only_hint]
        assert sorted(d.name for d in trust_tools) == ["vam_trust_list", "vam_trust_plugin"]
        assert [d.name for d in granting] == ["vam_trust_plugin"]
        hints = tool_annotations(granting[0], names)
        assert hints.destructive_hint is True and hints.open_world_hint is True
        assert "vam_trust_plugin" in CLIENT_GATED_TOOLS

    def test_no_other_code_grants(self) -> None:
        # A tool of any name could grant by calling the store itself.
        source = Path(__file__).resolve().parents[1] / "src" / "vam_mcp"
        granting = [
            path.relative_to(source).as_posix()
            for path in sorted(source.rglob("*.py"))
            for _call in re.findall(r"\.opt_in\(", path.read_text(encoding="utf-8"))
        ]
        assert granting == ["cli.py", "plugin_trust.py"]

    def test_main_DISPATCHES_a_subcommand_instead_of_serving(self, tmp_path: Path) -> None:
        # Behaviour, not prose: main() with arguments must RETURN, having run the subcommand. If
        # argv dispatch were broken it would block in the server instead, and this would hang.
        # (The no-argument case -- which must still serve -- is covered by the subprocess test in
        # test_runtime.py, which speaks real MCP to it.)
        path = tmp_path / "trust.json"
        save_trust(TrustStore(), path)

        assert main(["trust", "list", "--file", str(path)]) == 0

    def test_an_unknown_command_does_not_silently_serve(self) -> None:
        # A typo must not start a server the human did not ask for. argparse exits non-zero on an
        # unrecognised subcommand; the point is that it never falls through to serving.
        with pytest.raises(SystemExit) as exit_info:
            run_cli(["nonsense-command"])
        assert exit_info.value.code != 0
