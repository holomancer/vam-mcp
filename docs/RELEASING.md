# Releasing

How the maintainer builds and publishes a release from this repository. Nothing here runs on its own:
the release workflow (`.github/workflows/release.yml`) starts only from **Run workflow** on the Actions
page, and it only uploads workflow artifacts. Creating the GitHub release from them is a separate step,
done by hand. VaM MCP is not published on PyPI.

## The release checklist

The workflow builds and attests the Python packages, the plugin and the two release zips. Everything
else here is done by hand, in order.

1. **Bump the version in all three places, to the same number.** `pyproject.toml` (`version`),
   `src/vam_mcp/__init__.py` (`__version__`) and the plugin's `[BepInPlugin(..., "<version>")]` in
   `bepinex/VamMcpBridge.cs`. `vam-mcp update` reads the version out of the installed plugin DLL and
   compares it with the release tag, so a plugin that lags tells every user, forever, that an update
   is waiting.
2. **Cut the CHANGELOG, and check the user docs against it.** Rename `## [Unreleased]` to
   `## [<version>] - <date>` and start a new, empty `## [Unreleased]` above it. Each entry is one
   short sentence that says what changed or was fixed, and the GitHub release uses the same list. Then
   read every entry of the cut section against the docs users read: `README.md` (install, "More
   info", the tool list and count), `bundle/README.txt`, `docs/PERMISSIONS.md` and
   `docs/SUPPORT.md`. Each change a user would notice (a default, a setting, a tool, something shown in VaM, something that goes online or
   changes files by itself) must be described there, not only in the CHANGELOG and
   `docs/DEVELOPMENT.md`. Fix any gap before tagging.
3. **Run the checks.** `python scripts/release_check.py` (version agreement across all three, the
   CHANGELOG section, SPDX headers and smoke-suite coverage, among others), then every gate in
   [AGENTS.md](../AGENTS.md#the-local-gates), each as its own command, all green on Python 3.11 and
   3.12. `python scripts/release_check.py --release --tag v<version>` is the tag-time form: it also
   requires the cut `## [<version>]` section and a tag that names this version.
4. **Merge to `main` with CI green, then tag it.** `.github/workflows/ci.yml` runs on the pull
   request. To run it on `main` itself, use `gh workflow run ci.yml --repo holomancer/vam-mcp --ref
   main`. Don't rely on local runs alone, because a hosted runner differs from a developer's machine:
   its user is the built-in Administrator, `TEMP` is an 8.3 short path, and a folder made inside a
   private one keeps explicit access entries.

   The tag is `v` plus the version, numbers only: `v0.0.1`. `src/vam_mcp/updater.py` reads `v1.2.3` as
   (1, 2, 3) and treats anything else (`v0.1-rc1`, `nightly`, a date) as "cannot compare".
5. **Run the workflow from the tag**, and download its `release-files` artifact. Every job refuses to
   run from anything but `main` or a tag. The test job runs pytest, the C# plugin tests (against the
   committed API stub, with no VaM) and the release check before anything is built. On a tag it also
   refuses unless the tag is `v` + pyproject's version, the CHANGELOG section is cut, and the tagged
   commit is already on `main`.

   The artifact holds the release zip `vam-mcp-<version>-win64.zip` (both halves and python.org's
   embeddable Python, to extract into a VaM folder), the auto-update package
   `vam-mcp-autoupdate-<version>.zip` (what an update of the hub downloads), and the plugin with its
   build record.
6. **Create the GitHub release on that tag, with these assets, each named exactly as built:**
   `vam-mcp-<version>-win64.zip`, `vam-mcp-autoupdate-<version>.zip` (`APP_ASSET` in
   `src/vam_mcp/update_apply.py`), and the plugin, named exactly `VamMcpBridge.dll` (`ASSET_NAME`
   in `src/vam_mcp/updater.py`), with its `.buildinfo.json` beside it. The workflow artifact is a
   zip of these files, so unzip it and upload the files themselves.
7. **Check every asset's digest before announcing.** On the release page each asset must show a
   sha256 digest (GitHub adds one on upload): an update refuses a file whose release lists none, so a
   missing one means nobody can update to this release. Compare each zip's digest with the sha256 the
   bundle job printed in its log, and check every file with `gh attestation verify <file> --repo
   holomancer/vam-mcp`. A difference means the uploaded file is not the attested one: delete the
   release and upload again.
8. **The Claude Desktop bundle is inside the release zip** (`vam-mcp/vam-mcp-<version>.mcpb`, with
   `vam-mcp/README.txt` and `vam-mcp/LICENSE.txt`). The bundle job builds it with
   `scripts/build_mcpb.py`, which runs `uv lock` and so needs the network. To attach the `.mcpb` to
   the release on its own too, take it from the zip. Don't build it again: `uv lock` resolves against
   the live index, so a rebuild of the same commit can differ from the attested one without anything
   being wrong.
9. **Build the sample VaM package if it changed:** `python scripts/package_sample.py` writes the next
   `Holomancer.MCPToolsSample.<n>.var`. The number must be above the one in
   `plugins/mcp-tools-sample/RELEASED`; set that file to the number you release. The workflow does not
   build this package.

## A run is public

- Each attestation is written to the public Sigstore transparency log. It cannot be removed.
- Any signed-in GitHub user can download a run's artifacts until they expire. The workflow keeps them
  for 7 days.
- In a private repository the attest steps need GitHub Enterprise Cloud, so a private fork on another
  plan cannot run the workflow to the end.

## The stand-in for VaM's assemblies

Every job runs on a GitHub-hosted runner, the plugin's included. The plugin compiles against VaM's,
Unity's and BepInEx's assemblies and the base class library of VaM's Mono, and none of those DLLs may
be put on a runner: the VaM EULA forbids redistributing them. So the plugin job compiles against the
**stand-in** committed in `bepinex/refs/src`: one C# file per assembly the plugin references, with
every body `throw null` or empty. It declares the names, signatures and constants the plugin uses, and
the others the compiler needs to make the same choices, such as unused overloads, every visible
constant of a declared type, and the types that signatures mention. It is generated from a local build
against VaM ([`bepinex/refs/README.md`](../bepinex/refs/README.md) says how). No VaM, Unity or BepInEx
DLL is in the repository, in a download, or on a runner.

The plugin job installs exactly the .NET SDK that `bepinex/refs/stand-in.json` names, and the build
refuses any other. The job then checks the DLL against `bepinex/refs/references.txt`, the manifest of
every assembly, type and member reference the build against VaM makes, and checks each stand-in file
against its recorded sha256 (an edited constant changes no reference). Only then does it attest
anything.

`tests/test_plugin_refs.py` makes the same check on every pull request (`ci.yml` installs the same SDK).
Locally it is skipped where that exact SDK is not installed. When the recorded SDK changes, change it
in both workflows.

**When the check fails** (a plugin change starts or stops using a VaM, Unity, BepInEx or BCL type or
member), record again on a machine with a stock VaM, then commit `bepinex/refs/`:

```
python scripts/plugin_refs.py record --vam-root C:/path/to/VaM --sdk <version>
```

`<version>` is the SDK in `bepinex/refs/stand-in.json`. Without `--sdk`, the newest installed stable SDK is
used, which moves the release to that SDK. The command builds against VaM, regenerates the stand-in,
builds against it, and writes the stand-in and the manifest only when the two DLLs are the same.
`python scripts/stub_freshness.py` (a local gate) makes the same comparison without writing, and names
a stale stand-in file.

## Check a release DLL against your own VaM

The release ships `VamMcpBridge.dll` with its `VamMcpBridge.dll.buildinfo.json`. With VaM installed,
the .NET SDK the record names, and a checkout of the release's tag:

```
python scripts/build_plugin.py --verify VamMcpBridge.dll.buildinfo.json --vam-root C:/path/to/VaM
```

It rebuilds the DLL from the tagged sources against the stand-in and against your VaM, and prints
`MATCH` for the first and `MATCH against <your VaM>` for the second when each is byte-identical to the
recorded DLL. The second MATCH means the attested DLL is exactly what your own VaM compiles from those
sources. Without `--vam-root`, `--verify` needs no VaM and checks the stand-in build only.
`gh attestation verify VamMcpBridge.dll --repo holomancer/vam-mcp` says the DLL came from this
repository's workflow.

## What the run proves

- The Python packages are built once, then checked, installed and run (`package_check.py --install
  --keep dist`). Those same files are attested.
- The plugin is built against the stand-in with the reproducible default. The workflow rebuilds it from
  its record on the same runner and compares the bytes (a self-consistency check: the build does not
  depend on its output folder or on anything nondeterministic), then checks its references against the
  manifest recorded from the build against VaM. Only then is it attested.
- The release zips are built from those attested files, never rebuilt. The release zip is started once
  from a path with a space and an e-acute (`build_bundle.py --smoke`: `initialize`, at least 80 tools,
  `vam_health`, `hub stop`, no process left, no user `.pth` run) before both zips are attested.
- **Cross-machine reproducibility** is what the uploaded `VamMcpBridge.dll.buildinfo.json` is for.
  Anyone with the recorded .NET SDK runs `python scripts/build_plugin.py --verify
  VamMcpBridge.dll.buildinfo.json` (no VaM needed) and gets MATCH or DIFFERENT; with `--vam-root` it
  also compares a build against their own VaM (see above). Another SDK may produce different bytes, so
  `--verify` uses the recorded one. Moving to a new SDK means recording the stand-in again with `--sdk
  <version>` and setting the workflow's `dotnet-version` to match (a test keeps the two equal).
