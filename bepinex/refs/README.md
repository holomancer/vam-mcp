<!-- SPDX-License-Identifier: LicenseRef-vam-mcp-1.0 -->
# The stand-in for VaM's assemblies

The release builds `VamMcpBridge.dll` on a GitHub-hosted runner. VaM's, Unity's, BepInEx's and
VaM's Mono base class library DLLs cannot go there: the VaM EULA forbids redistributing them. So
the plugin is compiled against a **stand-in**: C# source we publish, one file per assembly the
plugin references, holding only the names, signatures and constants the plugin uses. Every body
is `throw null` or empty (property setters, event accessors, and the extra constructor stand-ins
chain to). Nothing here is VaM's, Unity's or BepInEx's code, and no DLL of theirs is in this
repository, in a download, or on a runner.

| Path | What it is |
|---|---|
| `src/<Assembly>.cs` | one stand-in per referenced assembly: `mscorlib`, `System`, `System.Core`, `Assembly-CSharp`, `BepInEx`, the `UnityEngine.*` modules, `UnityEngine.UI` |
| `references.txt` | the manifest: every AssemblyRef (name, version, public key token), TypeRef and MemberRef the plugin makes, recorded from the build against VaM's REAL assemblies |
| `stand-in.json` | what the proof used: the .NET SDK (`sdk`) and each `src/*.cs` file's SHA-256 (`sources`) |
| `vam-assemblies.json` | the VaM it was recorded from: each reference DLL's SHA-256, by its path under the VaM folder (hashes only, no VaM bytes) |

All four are GENERATED. Never edit them by hand: a hand edit fails the hosted check below. The
manifest alone would not catch every edit (a constant or enum value is inlined into the plugin, so
changing one changes no reference), which is why the check also compares each stand-in file with
`stand-in.json`.

## The proof

A DLL built against the stand-in must be one Mono, inside VaM, resolves exactly as it resolves the
DLL built against VaM's real assemblies. Three checks hold that:

1. **Recording compares the two builds whole.** `python scripts/plugin_refs.py record --vam-root
   <VaM>` builds against VaM, regenerates the stand-in from that build, builds against the
   stand-in, and writes the stand-in and the manifest ONLY when the two DLLs make the same
   references and disassemble the same: every type, member, attribute and IL body. For the
   committed stand-in the two are byte-identical.
2. **Any runner checks the manifest.** `tests/test_plugin_refs.py` builds with the committed
   stand-in (only a .NET SDK needed) and requires exactly the recorded references: an added,
   removed or changed reference is named. The same check (`plugin_refs.py check`) names every
   stand-in file that differs from `stand-in.json`. The release job runs it on the DLL it
   attests, after building with exactly the SDK `stand-in.json` names (`build_plugin.py
   --stand-in` refuses any other unless `--sdk` overrides it; the workflow installs that one, and
   a test keeps the two equal).
3. **`stub_freshness` keeps the stand-in honest locally.** With VaM installed it regenerates the
   stand-in to a temp folder and names any committed file that differs, then compares the two
   builds again. It grades against the assemblies in `vam-assemblies.json`, since the release
   builds for stock VaM. A community performance patch rewrites `Assembly-CSharp.dll` and keeps
   the original as `Assembly-CSharp.dll.bak`. When an installed assembly's hash differs, the
   check uses, in a scratch copy, the file with the recorded hash: the one of that name in
   `VAM_MCP_STOCK_DIR`, else a `<name>.bak*` beside it. If neither has that hash, it reports
   CANNOT GRADE (exit 2), not drift: from here, a patch and a VaM update look the same.

## When to re-record

After a plugin change that starts or stops using a VaM, Unity, BepInEx or BCL type or member (the
check is equality, so a dropped reference fails it too), the hosted check fails and names it.
Then, on a machine with VaM:

```
python scripts/plugin_refs.py record --vam-root C:/path/to/VaM
```

and commit `bepinex/refs/`. Record from STOCK VaM. On a patched install, set
`VAM_MCP_STOCK_DIR` to a folder holding the stock files: each DLL there is used in place of the
installed one of the same name. If `record` reports a difference, the generator is missing a rule:
find the root cause (the report shows where the two disassemblies part); never patch a stand-in.

## How the generator decides what to declare

`scripts/plugin_refs_tool` (`PluginRefs gen`, Mono.Cecil, metadata only) declares, per assembly:
every type the plugin names, with its nesting parents and base chain; every member the plugin
names, on its declaring type, and for a method every visible overload of that name that uses no
pointer (so a call has the same overloads to choose from; a constructor brings no overloads with
it); every visible constant and every enum value of a declared type (constants are inlined, so they
leave no reference); the virtuals a plugin type overrides and the members of the interfaces it
implements; the corlib types the compiler needs regardless; and one placeholder per private struct
field, so whether a struct "holds a reference" (which decides the IL an iterator emits) is as in
VaM. The corlib stand-in carries VaM's metadata version (`v2.0.50727`) and the BCL stand-ins its
public key, so the plugin's AssemblyRefs carry the same tokens.

To check a release DLL against your own VaM, see `docs/RELEASING.md`.
