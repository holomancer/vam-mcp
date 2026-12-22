# Contributing to VaM MCP

Thanks for wanting to help. VaM MCP has two halves: a Python MCP server (the hub, `src/vam_mcp/`)
and a BepInEx plugin that runs inside Virt-A-Mate (the bridge, `bepinex/`). Most changes touch one
of them; some touch both, and then the wire fixtures pin the two together.

## Before you start

- **Working with an AI agent?** Point it at [AGENTS.md](AGENTS.md) (Claude Code reads it through
  `CLAUDE.md`): the gates, the test rules, how to write
  comments and docs here, and the known traps.
- **Security problems are not issues.** Report them privately, as [SECURITY.md](SECURITY.md) says.
- **Bigger changes start with an issue.** A new tool, a change to what a tool does, or anything
  touching permissions or the write scope: open an issue first, so the design is agreed before the
  code. A comment often gives the reason for a design; a change that reverses one says so in the
  pull request.

## Sign your commits off

Every commit in a pull request must carry a `Signed-off-by:` line with your real name and email:

```bash
git commit -s
```

By signing off you certify the [Developer Certificate of Origin 1.1](https://developercertificate.org/):
that you wrote the change, or otherwise have the right to submit it under this project's licence.
The certificate's own text speaks of an "open source license"; here it is the vam-mcp Licence, and
term 6 of that licence is what licenses your contribution (see below).
The sign-off is checked by the maintainer before merging a pull request; there is no automated
check yet. `git commit --amend -s` (or `git rebase --signoff`) adds it to commits that lack it.

## Licence of your contribution

VaM MCP is source-available under the vam-mcp Licence (see [LICENSE](LICENSE)), not open source:
anyone may share unchanged copies free of charge, but changed copies go back to the author rather
than out as separate versions. So a pull request is the way a change reaches other people.

You keep the copyright on what you write. By sending a contribution (a pull request, a patch, an
issue or a message) you license it to the author to ship and relicense, on any terms, including
later versions of the licence; term 6 of [LICENSE](LICENSE) has the exact wording. You may push your
change to a public fork for as long as its pull request is open; that fork is for the pull
request, not a version for other people to use.

The files marked `SPDX-License-Identifier: MIT` (the plugin-author template in `examples/`, the
helper library and sample plugin in `plugins/mcp-tools-sample/`, and a few in-VaM test fixtures)
are MIT, so plugin authors can copy them and keep their own plugin's licence. A change to one of
those is MIT too. The header at the top of a file is what says which licence it is under, and a
file without one is under the vam-mcp Licence like the rest. Put an `SPDX-License-Identifier`
header (`LicenseRef-vam-mcp-1.0` or `MIT`) at the top of every source file you add.

## Making a change

1. Fork, then branch from `main`.
2. Write the test first and watch it fail, then make it pass. A bug fix comes with the test that
   would have caught it.
3. Run all the gates, exactly as CI runs them. You need Python 3.11 or 3.12 and a .NET 10 SDK. CI
   runs 3.12 only, so if you have 3.11, run them there too. You do not need VaM: the C# tests run the
   plugin against a committed stub of VaM's API.

   ```bash
   python -m venv .venv
   .venv/Scripts/activate            # vam-mcp runs on Windows only
   python -m pip install -e ".[dev]"
   ruff check .
   ruff format --check .
   mypy
   pytest
   python scripts/source_lint.py --check
   python scripts/budget_check.py
   dotnet build bepinex/PluginCompileCheck.csproj
   dotnet test tests/csharp/VamMcp.Bridge.Tests.csproj
   dotnet test tests/csharp-plugin/McpToolsSample.Tests.csproj
   ```

   CI also runs `pip-audit -r requirements.lock` and `python scripts/package_check.py --install`
   (which needs `uv`); run them when you change dependencies or packaging.

   With VaM installed, also run `python scripts/build_plugin.py --check`, which compiles against
   your VaM's own assemblies and needs a .NET SDK (or `--framework-csc`).
   `python scripts/stub_freshness.py` checks the stub against VaM; without VaM and a Cecil probe
   script (`VAM_MCP_PROBE_API`) it reports SKIPPED.

   Check the files you changed with `python scripts/hygiene_check.py --paths <files>`. It finds
   internal reference numbers and similar notes that mean nothing to a reader of the repo.
4. A change to a tool's surface regenerates what is generated from it (`docs/TOOLS.md`, the surface
   snapshot, the wire fixtures); the tests say which. A change users notice also updates the user docs
   ([AGENTS.md](AGENTS.md), Conventions).
5. Open the pull request with what changed, why, and how you checked it. If you checked it live in
   VaM, say what you saw.

## Style

- Python: typed, formatted by ruff, 100 columns.
- The bridge: C# 5 (VaM runs an old Mono), ASCII source files, no reflection that the source lint
  forbids.
- Error messages and docs: plain words, and say what to do next.
