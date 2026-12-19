<!-- SPDX-License-Identifier: LicenseRef-vam-mcp-1.0 -->
# The stand-in for VaM's assemblies

The release builds `VamMcpBridge.dll` on a GitHub-hosted runner. VaM's, Unity's, BepInEx's and
VaM's Mono base class library DLLs cannot go there: the VaM EULA forbids redistributing them. So
the plugin is compiled against a **stand-in**: C# source we publish, one file per assembly the
plugin references. It holds only names, signatures and constants: those the plugin uses, and others
declared beside them so that the compiler builds the plugin the same way (the last section lists
them). Every body is `throw null` or empty (property setters, event accessors, and the extra
constructor stand-ins chain to). Nothing here is VaM's, Unity's or BepInEx's code, and no DLL of
theirs is in this repository, in a download, or on a runner.

| Path | What it is |
|---|---|
| `src/<Assembly>.cs` | one stand-in per referenced assembly: `mscorlib`, `System`, `System.Core`, `Assembly-CSharp`, `BepInEx`, the `UnityEngine.*` modules, `UnityEngine.UI` |
| `references.txt` | the manifest: every AssemblyRef (name, version, public key token), TypeRef and MemberRef the plugin makes, recorded from the build against VaM's REAL assemblies |
| `stand-in.json` | what the proof used: the .NET SDK (`sdk`) and each `src/*.cs` file's SHA-256 (`sources`) |
| `vam-assemblies.json` | the VaM it was recorded from: each reference DLL's SHA-256, by its path under the VaM folder (hashes only, no VaM bytes) |

All four are GENERATED. Never edit them by hand. An edited stand-in or reference fails
`plugin_refs.py check` (2 below). The manifest alone would not catch every edit (a constant or enum
value is inlined into the plugin, so changing one changes no reference), which is why the check also
compares each stand-in file with `stand-in.json`. It does not read `vam-assemblies.json`: only
`stub_freshness` (3 below) does, on a machine with VaM.

## The proof

A DLL built against the stand-in must be one Mono, inside VaM, resolves exactly as it resolves the
DLL built against VaM's real assemblies. Three checks hold that:

1. **Recording compares the two builds whole.** `python scripts/plugin_refs.py record --vam-root
   <VaM>` builds against VaM, regenerates the stand-in from that build, builds against the
   stand-in, and writes the stand-in and the manifest ONLY when the two DLLs make the same
   references and disassemble the same: every type, member, attribute and IL body. With the SDK
   `stand-in.json` names, the committed stand-in's two builds are also byte-identical; `record`
   prints that result but does not require it.
2. **The manifest is checked without VaM.** `tests/test_plugin_refs.py` builds with the committed
   stand-in and requires exactly the recorded references: an added, removed or changed reference is
   named. That test needs the .NET SDK `stand-in.json` names, and is skipped without it. The
   same check (`plugin_refs.py check`) names every stand-in file that differs from `stand-in.json`.
   The release job runs it on the DLL it attests, after building with exactly that SDK
   (`build_plugin.py --stand-in` refuses any other unless `--sdk` overrides it; the workflow
   installs that one, and a test keeps the two equal).
3. **`stub_freshness` keeps the stand-in honest locally.** With VaM installed it regenerates the
   stand-in to a temp folder and names any committed file that differs, then compares the two
   builds again. It grades against the assemblies in `vam-assemblies.json`, since the release
   builds for stock VaM. A community performance patch rewrites `Assembly-CSharp.dll` and keeps
   the original as `Assembly-CSharp.dll.bak`. When an installed assembly's hash differs, the
   check uses, in a scratch copy, the file with the recorded hash: the one of that name in
   `VAM_MCP_STOCK_DIR`, else a `<name>.bak*` beside it. If neither has that hash, it reports
   CANNOT GRADE (exit 2), not drift: from here, a patch and a VaM update look the same.

## When to re-record

After a plugin change that starts or stops using a VaM, Unity, BepInEx or BCL type or member, the
check in 2 fails and names it (it is equality, so a dropped reference fails it too): in the test,
where that SDK is installed, and in the release job. Then, on a machine with VaM:

```
python scripts/plugin_refs.py record --vam-root C:/path/to/VaM
```

and commit `bepinex/refs/`. Add `--sdk` with the version `stand-in.json` names, unless you mean to
move to a new SDK: without it, `record` builds with the newest stable SDK installed and writes that
version to `stand-in.json`. Record from STOCK VaM. On a patched install, set `VAM_MCP_STOCK_DIR` to
a folder holding the stock files: each DLL there is used in place of the installed one of the same
name. If `record` reports a difference, the generator is missing a rule: find the root cause (the
report shows where the two disassemblies part); never patch a stand-in.

## How the generator decides what to declare

`scripts/plugin_refs_tool` (`PluginRefs gen`, Mono.Cecil, metadata only) declares, per assembly:

- every type the plugin names and every type these declarations mention, each with its nesting
  parents and base chain;
- every member the plugin names, on its declaring type, and for a method every visible overload of
  that name that uses no pointer, so a call has the same overloads to choose from (a constructor or
  an indexer brings no overloads with it);
- the other half of a paired operator (`==` and `!=`), which C# requires;
- every visible constant and every enum value of a declared type (constants are inlined, so they
  leave no reference);
- every visible instance field of a declared struct, and one placeholder for each of its other
  instance fields (none in the primitive types), so whether the struct "holds a reference" (which
  decides the IL an iterator emits) is as in VaM;
- the virtual a plugin type or a declared member overrides;
- those of a declared type's public interfaces that are declared too, implemented explicitly;
- every member of an interface that a plugin type implements or a declared type lists;
- the core types and members the compiler needs whether or not the plugin names them;
- one extra constructor in each non-static class, for the stand-ins derived from it to chain to.

The corlib stand-in carries VaM's metadata version (`v2.0.50727`) and the BCL stand-ins its public
key, so the plugin's AssemblyRefs carry the same tokens.

To check a release DLL against your own VaM, see `docs/RELEASING.md`.
