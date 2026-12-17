# Releasing

How the owner builds an attested release. Nothing in the repository runs this on its own: the
release workflow (`.github/workflows/release.yml`) starts only when the owner presses
**Run workflow**, and it uploads workflow artifacts without putting them anywhere else. Publishing
(a GitHub release, PyPI, the VaM Hub) is a separate step the owner takes deliberately.

## The release checklist

The workflow builds and attests the Python packages, the plugin and the two release zips.
Everything else here is the owner's to do, in order.

1. **Bump the version in all three places, to the same number.** `pyproject.toml` (`version`),
   `src/vam_mcp/__init__.py` (`__version__`) and the plugin's `[BepInPlugin(..., "<version>")]` in
   `bepinex/VamMcpBridge.cs`. `vam-mcp update` reads the version out of the INSTALLED plugin DLL
   and compares it with the release tag, so a plugin that lags tells every user an update is
   waiting, forever.
2. **Cut the CHANGELOG, and check the user docs against it.** Rename `## [Unreleased]` to
   `## [<version>] - <date>` and start a new, empty `## [Unreleased]` above it. Then read every
   entry of the cut section against the docs users read: `README.md` (install, "More info", the
   tool list and count), `bundle/README.txt`, `docs/PERMISSIONS.md` and `docs/SUPPORT.md`. Each
   change a user would notice (a default, a setting, a tool, something shown in VaM, something
   that goes online or changes files by itself) must be described there, not only in the
   CHANGELOG and `docs/DEVELOPMENT.md` (AGENTS.md, Conventions). Fix any gap before tagging.
3. **Run the checks.** `python scripts/release_check.py` (version agreement across all three,
   CHANGELOG section, SPDX headers, smoke-suite coverage, among others), then every gate in
   `.github/workflows/ci.yml`, each as its own command, all green. Before it builds anything, the
   workflow's test job runs pytest, the C# plugin tests (against the committed API stub, no VaM)
   and the release check again. `python scripts/release_check.py --release --tag v<version>` is
   the tag-time form: it also requires the cut `## [<version>]` section and a tag that names this
   version.

   **Then run CI on a runner before you tag.** While hosted CI is paused, the release run is
   otherwise the first time the release's tests meet a GitHub runner, and a runner is not this
   machine. 1.2.0's first two tag runs failed in tests that passed locally: on a runner the user
   is the built-in Administrator, `TEMP` is an 8.3 short path, and a folder made inside a private
   one keeps explicit access entries. After the public sync, run `gh workflow run ci.yml --repo
   holomancer/vam-mcp --ref main` and tag only once it is green.
4. **Merge to `main`, then tag it.** The tag is `v` plus the version, numbers only: `v0.0.1`.
   `src/vam_mcp/updater.py` reads `v1.2.3` as (1, 2, 3) and treats anything else (`v0.1-rc1`,
   `nightly`, a date) as "cannot compare". Every job of the workflow refuses to run from anything
   but `main` or a tag, and on a tag the test job refuses unless the tag is `v` + pyproject's
   version, the CHANGELOG section is cut, and the tagged commit is already on `main`.

5. **Run the workflow** (below) from the tag, and download its `release-files` artifact. It holds
   the release zip `vam-mcp-<version>-win64.zip` (both halves and python.org's embeddable Python,
   extracted into a VaM folder), the auto-update package `vam-mcp-autoupdate-<version>.zip` (what an update of
   the hub downloads), and the plugin. The bundle job built both zips from the attested wheel and
   DLL, started the release zip from a path with a space and an e-acute (`build_bundle.py
   --smoke`), and printed each zip's sha256 in its log before attesting it.
6. **Create the GitHub release on that tag, with these assets, each named exactly as built:**
   `vam-mcp-<version>-win64.zip`, `vam-mcp-autoupdate-<version>.zip` (`APP_ASSET` in
   `src/vam_mcp/update_apply.py`), and the plugin, named exactly `VamMcpBridge.dll` (`ASSET_NAME`
   in `src/vam_mcp/updater.py`), with its `.buildinfo.json` beside it. The workflow artifact is a
   zip of these files, so unzip it and upload the files themselves.
7. **Check every asset's digest before announcing.** On the release page each asset must show a
   sha256 digest (GitHub adds one on upload): an update refuses a file whose release lists none,
   so a missing one means nobody can update to this release. Compare each zip's digest with the
   sha256 the bundle job printed, and check every file with `gh attestation verify <file> --repo
   holomancer/vam-mcp`. A difference means the uploaded file is not the attested one: delete the
   release and upload again.
8. **The Claude Desktop bundle is inside the release zip** (`vam-mcp/vam-mcp-<version>.mcpb`,
   with `vam-mcp/README.txt` and `vam-mcp/LICENSE.txt`): the bundle job builds it with
   `scripts/build_mcpb.py`, which runs `uv lock` and so needs the network. That zip is also the
   Hub download. To attach the `.mcpb` to the GitHub release on its own
   too, take it from the zip rather than building it again. Upload the CI-built zip to the Hub as
   well, never a local rebuild: `uv lock` resolves against the live index, so a rebuild of the
   same commit can differ from the attested zip without anything being wrong.
9. **Build the sample VaM package if it changed:** `python scripts/package_sample.py` writes the
   next `Holomancer.MCPToolsSample.<n>.var` (the number must be above the one committed in
   `plugins/mcp-tools-sample/RELEASED`; bump that file to the number you release). It is not built
   by the workflow either.

## Before the first run

**The repository must be public.** GitHub artifact attestations on a private repository need
GitHub Enterprise Cloud. On a personal-account private repository the attest steps fail.

**Running it is public, and permanent in part.**
- Each attestation is written to the public Sigstore transparency log. It cannot be removed.
- On a public repository, any signed-in GitHub user can download a run's artifacts until they
  expire. The workflow keeps them for 7 days.

## The stand-in for VaM's assemblies (D-081)

Every job runs on a GitHub-hosted runner, the plugin's included. The plugin compiles against
VaM's, Unity's, BepInEx's and VaM's Mono base class library assemblies, and none of those DLLs
may be put on a runner: the VaM EULA forbids redistributing them. So the plugin job compiles
against the **stand-in** committed in `bepinex/refs/src`: one C# file per assembly the plugin
references, holding only the names, signatures and constants the plugin uses, every body
`throw null` or empty. It is generated from a local build against VaM (`bepinex/refs/README.md` says how and
what it declares). No VaM, Unity or BepInEx DLL is in the repository, in a download, or on a runner.

It builds with exactly the .NET SDK the stand-in was proven with (`bepinex/refs/stand-in.json`;
the job installs that version). It then checks the DLL against `bepinex/refs/references.txt`, the
manifest of every assembly, type and member reference the build against VaM makes, and checks each
stand-in file against its recorded sha256 (an edited constant changes no reference), before it
attests anything. The pytest suite runs the same check on every pull request
(`tests/test_plugin_refs.py`).

**When the check fails** (a plugin change starts or stops using a VaM, Unity, BepInEx or BCL
type or member), re-record on a machine with
VaM, then commit `bepinex/refs/`:

```
python scripts/plugin_refs.py record --vam-root C:/path/to/VaM
```

It builds against VaM, regenerates the stand-in, builds against it, and writes the stand-in and
the manifest only when the two DLLs are the same. `python scripts/stub_freshness.py` (a local gate)
does the same comparison without writing, and names a stale stand-in file.

This was decided on 2026-12-03 (D-081); if VaM's developer objects to the stand-in, the plugin job
can go back to a self-hosted runner with VaM installed (`DECISIONS.md`, D-081, says how).

## Check a release DLL against your own VaM

The release ships `VamMcpBridge.dll` with its `VamMcpBridge.dll.buildinfo.json`. With VaM installed,
the .NET SDK the record names, and a checkout of the release's tag:

```
python scripts/build_plugin.py --verify VamMcpBridge.dll.buildinfo.json --vam-root C:/path/to/VaM
```

It rebuilds the DLL from the tagged sources against the stand-in AND against your VaM, and prints
`MATCH` for the first and `MATCH against <your VaM>` for the second when each is byte-identical to
the recorded DLL. The second MATCH means the attested DLL is exactly what your own VaM compiles from
those sources. Without `--vam-root`, `--verify` needs no VaM and checks the stand-in build only.
`gh attestation verify VamMcpBridge.dll --repo holomancer/vam-mcp` says the DLL came from this
repository's workflow.

## What the run proves

- The Python packages are built once, then checked, installed and run (`package_check.py
  --install --keep dist`). Those same files are attested.
- The plugin is built against the stand-in with the reproducible default. The workflow rebuilds it
  from its record on the same runner and compares the bytes (a self-consistency check: the build
  does not depend on its output folder or on anything nondeterministic), then checks its references
  against the manifest recorded from the build against VaM. Only then is it attested.
- The release zips are built from those attested files, never rebuilt, and the release zip is
  started once (`initialize`, at least 80 tools, `vam_health`, `hub stop`, no process left, no
  user `.pth` run) from a path with a space and an e-acute before both zips are attested.
- **Cross-machine reproducibility** is what the uploaded `VamMcpBridge.dll.buildinfo.json` is for.
  Anyone with the recorded .NET SDK runs
  `python scripts/build_plugin.py --verify VamMcpBridge.dll.buildinfo.json` (no VaM needed) and
  gets MATCH or DIFFERENT; with `--vam-root` it also compares a build against their own VaM (see
  above). The release builds with the SDK `bepinex/refs/stand-in.json` names, and the record says
  which SDK it was; another SDK may produce different bytes, so `--verify` uses the recorded one.
  Moving to a new SDK is a re-record (`plugin_refs.py record --sdk <version>`), then the
  workflow's `dotnet-version` (a test keeps the two equal).
