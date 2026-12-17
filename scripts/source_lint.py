# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""D-005 source-lint: fail if the in-VaM plugin source reaches a banned code-exec / native API.

The core generic surface (get/set/invoke on VaM's JSONStorable graph) is structurally allowlisted -
it CANNOT reach Process.Start / Assembly.Load / DllImport / reflection-invoke because those aren't
JSONStorable params. This lint is the defense-in-depth CI gate that FAILS the build if a plugin
handler ever references one of those APIs (SPEC sec 15 mechanism 1). It runs on the .cs source with
no compiler and no proprietary DLLs, so it works in hosted CI.

The transport (``TcpClient`` / ``NetworkStream`` / sockets), BepInEx ``Config``, ``SimpleJSON``,
and VaM's typed JSONStorable API are ALLOWED; only the code-exec / process / native / reflection
surface is banned.

Usage: python scripts/source_lint.py --check   (scan bepinex/*.cs; exit 1 on any violation)
"""

from __future__ import annotations

import glob
import os
import re
import sys
from dataclasses import dataclass

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BEPINEX = os.path.join(HERE, "bepinex")
EXAMPLES = os.path.join(HERE, "examples")
#: In-VaM MVRScript test fixtures -- same sandbox, so the same stricter rules apply.
VAM_FIXTURES = os.path.join(HERE, "tests", "fixtures", "vam")
#: Pre-launch Task 12: the plugin side (the helper library authors copy, the sample, its fixture).
SAMPLE = os.path.join(
    HERE, "plugins", "mcp-tools-sample", "Custom", "Scripts", "Holomancer", "MCPToolsSample"
)
SAMPLE_FIXTURES = os.path.join(HERE, "plugins", "mcp-tools-sample", "fixtures")
#: App scope: the BepInEx plugin sample. Not an MVRScript (BepInEx plugins are not sandboxed), so
#: it gets the bridge's rules, not MVRSCRIPT_BANNED.
APP_SAMPLE = os.path.join(HERE, "plugins", "app-tools-sample")

# (compiled regex, why it is banned). Kept narrow to avoid false-positives on the allowed surface.
#: VaM's audio playback/queue mutators (P3-43). One pattern, used by the ban below and by the
#: audio_import site's exemption (Task 13 item 2), so the two cannot drift apart.
_AUDIO_MUTATOR = re.compile(
    r"\.\s*(PlayNow|PlayNowLoop|PlayNowClearQueue|PlayNext|PlayNextClearQueue"
    r"|PlayIfClear|QueueClip|StopAndClearQueue|StopLoop|TestClip|UnPause|TogglePause)\s*\("
)

BANNED: list[tuple[re.Pattern[str], str]] = [
    # P3-40. `AsBool` on a WIRE ARGUMENT is a correctness bug, not a style preference. From the IL:
    # `Boolean.TryParse(Value, out b) ? b : !String.IsNullOrEmpty(Value)` -- correct for
    # "true"/"false", and TRUE for every other non-empty string, "0" and "no" included. So a caller
    # DISABLING something with "0" would enable it. Five call sites had this. Use `_Truthy`, or
    # `_TruthyOr` where the argument carries a default.
    #
    # Matched on `args[...]` specifically: AsBool on a node the plugin built itself is fine, and it
    # is the UNTRUSTED wire value that bites. A narrow rule that fires only on the real hazard beats
    # a broad one that trains people to ignore it.
    (
        re.compile(r'args\s*\[\s*"[^"]+"\s*\]\s*\.\s*AsBool'),
        'AsBool on a wire argument reads "0"/"no" as TRUE (P3-40) - use _Truthy/_TruthyOr',
    ),
    (
        re.compile(r'args\s*\[\s*"[^"]+"\s*\]\s*\.\s*Value\s*(==|!=)\s*"(true|false)"'),
        'comparing a wire argument against literal "true"/"false" ignores 1/yes (P3-40) '
        "- use _Truthy/_TruthyOr",
    ),
    (re.compile(r"\bnew\s+Process\b"), "process launch (new Process)"),
    (re.compile(r"\bProcess\s*\.\s*Start\b"), "process launch (Process.Start)"),
    (
        re.compile(r"System\s*\.\s*Diagnostics\s*\.\s*Process"),
        "process API (System.Diagnostics.Process)",
    ),
    (re.compile(r"\bAssembly\s*\.\s*Load(From|File)?\b"), "assembly loading (Assembly.Load*)"),
    (re.compile(r"\bAppDomain\b.*\bLoad\b"), "assembly loading (AppDomain load)"),
    (re.compile(r"\[\s*DllImport"), "native P/Invoke (DllImport)"),
    (
        re.compile(r"\bActivator\s*\.\s*CreateInstance\b"),
        "reflection instantiation (Activator.CreateInstance)",
    ),
    (re.compile(r"\bType\s*\.\s*GetType\s*\("), "dynamic type resolution (Type.GetType)"),
    # ANY receiver, not just the literal `Type`: `assembly.GetType("Some.Type")` resolves a type by
    # name just as dynamically, and the original pattern could not see it -- so ContentOps'
    # FindLoadedType lookup sat OUTSIDE this gate entirely, while the gate's own docstring claimed a
    # new reflective lookup "requires editing this security gate in a diff a reviewer sees"
    # (security review). The no-argument `obj.GetType()` is ordinary C# and stays allowed; only a
    # NAMED lookup matches.
    (
        re.compile(r"\.\s*GetType\s*\(\s*[^)\s]"),
        "dynamic type resolution by name (x.GetType(name))",
    ),
    (re.compile(r"\.\s*GetMethod\s*\("), "reflection method lookup (GetMethod -> Invoke)"),
    (re.compile(r"\.\s*GetConstructor\s*\("), "reflection ctor lookup"),
    (re.compile(r"\bMethodInfo\b"), "reflection method handle (MethodInfo)"),
    # P3-18. Everything above is singular-and-named; these reach the same place by another route,
    # and the security reviewer confirmed EVERY ONE of them scanned clean before this. They fall
    # into two groups, and the difference decides whether an exemption is even possible.
    #
    # GROUP 1 -- NO NAME TO REVIEW, so no exemption path exists. `GetMethods()` hands back every
    # method and `[i].Invoke(...)` picks one at runtime; `InvokeMember` is a complete one-line
    # dynamic invoke with a caller-supplied name; `CreateDelegate` binds a method by name into
    # something callable. None can be pinned to a reviewed literal, so they are banned outright and
    # `_exempt` never lets them through. Nothing in the plugin uses them.
    (
        re.compile(r"\.\s*GetMethods\s*\("),
        "reflection method enumeration (GetMethods -> Invoke)",
    ),
    (re.compile(r"\.\s*GetMembers\s*\("), "reflection member enumeration (GetMembers)"),
    (
        re.compile(r"\.\s*InvokeMember\s*\("),
        "dynamic invoke by name (InvokeMember) -- a complete code-exec primitive",
    ),
    (
        re.compile(r"\bDelegate\s*\.\s*CreateDelegate\b"),
        "reflection delegate binding (Delegate.CreateDelegate)",
    ),
    # GROUP 2 -- NAMED lookups, exemptible on a string literal exactly like GetMethod. A field or
    # property reached this way is a read or a write rather than a call, which is probably why they
    # were overlooked -- but `GetProperty(name).SetValue(...)` mutates arbitrary state chosen at
    # runtime, which is squarely what Tier-0 exists to prevent.
    (re.compile(r"\.\s*GetProperty\s*\("), "reflection property access (GetProperty)"),
    (re.compile(r"\.\s*GetField\s*\("), "reflection field access (GetField)"),
    (re.compile(r"\.\s*GetEvent\s*\("), "reflection event access (GetEvent)"),
    # P4-29. Unity's SendMessage / SendMessageUpwards / BroadcastMessage dispatch to a method BY
    # NAME. That is how the Keybindings actions-provider protocol works, and the `bindings` op is a
    # client of it -- so an outright ban would forbid speaking a protocol VaM's own plugins use.
    # What makes it safe is the same thing that makes the GetMethod exemption safe: THE NAME IS A
    # REVIEWED LITERAL, visible in the diff, never assembled or taken from the wire. So the rule is
    # inverted -- the call is allowed ONLY when its first argument is a whole double-quoted string,
    # and any variable, field, concatenation or wire value is a violation.
    #
    # THE RECEIVER IS OPTIONAL, and getting that wrong made the first version of this rule a
    # decoration (review seat, 2026-08-23). It required a leading `.`, but `VamMcpBridge` is a
    # MonoBehaviour, so DELETING `storable.` leaves legal C# that dispatches a caller-chosen name
    # on the bridge's own GameObject -- precisely the "one-character edit" the rule claims to
    # prevent, and it scanned clean. `(?<!\w)` is what covers both: a dot before the name is fine
    # (the dotted form still matches), while a preceding word character is not, so a method merely
    # NAMED `MySendMessage` is left alone.
    (
        re.compile(
            r"(?<!\w)(SendMessage|SendMessageUpwards|BroadcastMessage)\s*\(\s*"
            # The literal must be the WHOLE argument, not merely its start: `"On" + suffix` opens
            # with a quote and still resolves a caller-chosen name at runtime. This is the same
            # prefix-match trap that once let GetMethod("RegisterPackage" + suffix) through.
            r'(?!"(?:[^"\\]|\\.)*"\s*[,)])'
        ),
        "dispatch by name with a non-literal method name (SendMessage/BroadcastMessage) "
        "-- the name must be a reviewed string literal at the call site",
    ),
    # The same gadget under other names. `MonoBehaviour.Invoke(string, float)` and
    # `InvokeRepeating(string, ...)` call a method by name on the component, and the plugin uses
    # NEITHER, so banning them outright costs nothing. Only the BARE (or `this.`) form is matched:
    # the dotted form is an ordinary delegate call (`actionCallback.Invoke()`,
    # `onClick.Invoke()`) that this plugin relies on everywhere.
    (
        # `(?![)\s])` keeps a DECLARATION out of it: `void Invoke()` has empty parens, while a
        # by-name call always carries the name as its first argument.
        re.compile(r"(?<![.\w])(?:this\s*\.\s*)?(Invoke|InvokeRepeating)\s*\(\s*(?![)\s])"),
        "dispatch by name (MonoBehaviour.Invoke/InvokeRepeating) -- use a direct call",
    ),
    # `StartCoroutine` has a string overload with the same property. PARTIAL COVERAGE, stated
    # rather than implied: `StartCoroutine(x)` is indistinguishable by regex from
    # `StartCoroutine(SomeCo())` when `x` is a bare identifier, and the IEnumerator form is used
    # throughout this plugin -- a rule that fired on it would be turned off rather than obeyed. So
    # only the unambiguously by-NAME shapes are caught: a string literal, or a wire value.
    (
        re.compile(r"(?<![.\w])Start(?:Coroutine)\s*\(\s*(?:\"|args\s*\[)"),
        "coroutine started BY NAME (StartCoroutine's string overload) -- pass the IEnumerator",
    ),
    # ---- P3-43: VaM's AUDIO MUTATORS ---------------------------------------------------------
    #
    # THE STANDING HARD CONSTRAINT is that nothing this project does may ever become audible, and
    # that unmuting or raising the user's volume is refused permanently (D-029). `audio_info` reads
    # audio state, which makes the plugin the first place where a one-word edit -- `PlayNow` instead
    # of `playingClip` -- turns a read into sound coming out of the user's speakers.
    #
    # SO THE GUARANTEE IS STRUCTURAL RATHER THAN REVIEWED. Every one of these scanned CLEAN before
    # this rule existed (nothing in the plugin has ever touched VaM's audio API), so this bans
    # something that is not there -- which is the point: it is cheap now and it is the only thing
    # that makes "audio_info cannot reach a write path" a property of the build instead of a claim
    # in a comment.
    #
    # NARROW ON PURPOSE. Bare `Stop()` / `Pause()` are not here: they are ordinary words that appear
    # on queues, coroutines and watchdogs, and a rule that fires on those trains people to ignore
    # it. What is banned is either uniquely audio (PlayNowLoop, QueueClip, TestClip) or an
    # ASSIGNMENT to an audio field, which is what actually changes output state.
    (
        _AUDIO_MUTATOR,
        "VaM audio playback/queue mutator -- this project never makes sound (D-029)",
    ),
    (
        re.compile(r"\.\s*(mute|volume|pitch)\s*=[^=]"),
        "assignment to an audio mute/volume/pitch -- output state is never written (D-029)",
    ),
    # P1-13 (a): THE OLD RULE BANNED A METHOD THAT DOES NOT EXIST. JSONStorable has no
    # CallAudioClipAction (probe: Register/Deregister/GetNames/Is/Get); the real way to play a clip
    # action is GetAudioClipAction(name).actionCallback(clip), which was never banned -- so the
    # "audio_info cannot reach a write path" proof rested on nobody writing that line. Both are
    # banned now, and AUDIO_CLIP_ACTION_SITES names the ONE file allowed to fetch the action.
    (
        re.compile(r"\b(CallAudioClipAction|GetAudioClipAction)\s*\("),
        "VaM's audio-clip action registry plays sound -- only the reviewed invoke_action site may "
        "reach it (D-029/D-038)",
    ),
]

#: P1-13 (a). The ONE file allowed to fetch an audio-clip action: AtomOps.cs's invoke_action audio
#: branch, which plays a clip on purpose -- within D-029 (the rule is about output STATE, not sound)
#: (the D-038 refusal by registry KIND went with D-048: playback is an ordinary control). It is
#: LINE-BASED like every rule here, so the whole file is trusted, not one method -- a reviewer of
#: AtomOps.cs carries that. AudioOps.cs (audio_info) is deliberately NOT listed: its read-only proof
#: is unchanged. Only GetAudioClipAction is exemptible; the non-existent CallAudioClipAction stays
#: banned everywhere so a stub-only method can never be the way in.
AUDIO_CLIP_ACTION_SITES: frozenset[str] = frozenset({"bepinex/AtomOps.cs"})

#: Task 13 item 2. The ONE file allowed to call ``QueueClip``: the audio_import op, which adds a
#: clip to the scene's library on purpose (VaM's own Scene Audio route) and plays nothing. Only
#: QueueClip is exempt there, and only on a line with no other mutator on it.
AUDIO_IMPORT_SITES: frozenset[str] = frozenset({"bepinex/AudioImportOps.cs"})


#: EXTRA bans that apply only to ``examples/`` (P2-15). Those files are MVRScript plugins running
#: inside VaM's script SANDBOX, which prohibits System.Reflection outright -- incl. ``GetType()``.
#: The offline csc compile does NOT catch it: reflection compiles fine and only fails when VaM loads
#: the plugin. The template is the file the whole community copies, so a sandbox violation there
#: propagates. (The bepinex/ plugin is NOT sandboxed and legitimately reflects a private VaM field,
#: which is why this list is scoped rather than global.)
_STRING_OR_CHAR = re.compile(r"""@?"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'""")
_TRAILING_COMMENT = re.compile(r"//.*$")


class CodeOnly:
    """A rule matched against the CODE of a line: its string and char literals and its trailing
    ``//`` comment removed first (review of the Task 12 live fix: ``enum`` inside a comment or a
    string is not a declaration). Duck-types ``re.Pattern.search`` for ``scan``."""

    def __init__(self, pattern: str) -> None:
        self._pattern = re.compile(pattern)

    def search(self, line: str) -> re.Match[str] | None:
        code = _TRAILING_COMMENT.sub("", _STRING_OR_CHAR.sub('""', line))
        return self._pattern.search(code)


#: A rule's matcher: a compiled pattern, or a CodeOnly one.
Matcher = re.Pattern[str] | CodeOnly


MVRSCRIPT_BANNED: list[tuple[Matcher, str]] = [
    (re.compile(r"\bSystem\s*\.\s*Reflection\b"), "MVRScript sandbox bans System.Reflection"),
    (re.compile(r"\busing\s+System\.Reflection\b"), "MVRScript sandbox bans System.Reflection"),
    (re.compile(r"\.\s*GetType\s*\("), "MVRScript sandbox bans GetType()"),
    (re.compile(r"\btypeof\s*\([^)]*\)\s*\.\s*Get"), "reflection off typeof(...)"),
    (re.compile(r"\bBindingFlags\b"), "reflection (BindingFlags)"),
    (re.compile(r"\bFieldInfo\b"), "reflection (FieldInfo)"),
    # Task 12: csc accepts it, VaM's in-game Mono compiler cannot load
    # Dictionary.KeyCollection.Enumerator (Possession Manager's compile-check, CS584).
    (
        re.compile(r"\.\s*(?:Keys|Values)\b"),
        "VaM's Mono compiler rejects .Keys/.Values enumeration",
    ),
    # Task 12 live batch (2026-11-18), and Possession Manager's D23 before it: an enum DECLARATION
    # made VaM's own script compiler crash the whole game (native, TypeBuilder.CreateType). Use
    # int constants in a static class instead.
    # `enum` is a reserved word, legal only in a declaration, so any use of it in code is one.
    (CodeOnly(r"(?<![@\w])enum\b"), "an enum crashes VaM's script compiler"),
    # Possession Manager removed auto-properties in the same bisect as its enums and bans them
    # (its AGENTS.md); never tested alone, so banned with them. Write the property with a body.
    (
        CodeOnly(r"\{\s*get\s*;\s*(?:(?:private|protected|internal)\s+)?(?:set\s*;\s*)?\}"),
        "an auto-property: write it with a body (banned with enums for VaM's script compiler)",
    ),
]

#: NARROW, NAMED exemptions to the reflection-invoke ban, as ``(file, method name)``.
#:
#: WHY THIS EXISTS AT ALL. The ban keeps the Tier-0 no-code-exec guarantee: nothing a CALLER says
#: may decide what code runs. ``GetMethod`` is banned because ``GetMethod(x).Invoke(..)`` with a
#: caller-influenced ``x`` is a general code-exec primitive -- which is also why a
#: ``live-reflect``-style tool is permanently out of scope. That reasoning does not extend to a
#: lookup of a COMPILE-TIME CONSTANT name: no wire input reaches the choice of method, so it
#: executes exactly one predetermined call and adds no reachable surface.
#:
#: PRECISELY WHAT THIS DOES AND DOES NOT ENFORCE. It checks the method NAME and the FILE. It does
#: NOT check the receiver, and one of the two exempt sites deliberately has a runtime-resolved one:
#: `VPB.VamOnDemandLoader` is found by scanning loaded assemblies for a literal type name, because a
#: third-party assembly that is usually absent cannot be referenced at compile time. So the honest
#: guarantee is "a reviewed method name, in a reviewed file", not "a compile-time-known type" --
#: and it holds only while the receiver in those files stays literal. Any helper that resolves a
#: type from a non-literal string would sit outside what this gate can see (QA review, 2026-07-27).
#:
#: Two such lookups are unavoidable, and neither has a non-reflective alternative:
#:   * ``FileManager.RegisterPackage(string)`` is VaM-internal (non-public), and rebuilding a
#:     package's file entries is the only way to repair a registered-while-disabled package. The
#:     alternative is reimplementing VaM's package registration, which the never-reimplement rule
#:     exists to forbid and which would be far more dangerous than calling it.
#:   * ``VPB.VamOnDemandLoader.TryRegisterPackageOnDemand`` lives in a THIRD-PARTY assembly that is
#:     usually not installed; a hard reference would stop the plugin loading without VPB.
#:
#: The teeth are kept by construction: the name must be a STRING LITERAL at the call site, the pair
#: must be listed HERE, and anything dynamic stays banned. Adding a new reflective invoke therefore
#: requires editing this security gate in a diff a reviewer sees, which is the point.
REFLECTION_ALLOWLIST: frozenset[tuple[str, str]] = frozenset(
    {
        ("bepinex/ContentOps.cs", "RegisterPackage"),
        ("bepinex/ContentOps.cs", "TryRegisterPackageOnDemand"),
        # The VPB type lookup, under the same literal-only rule: FindLoadedType has ONE call site
        # and it passes a constant. A caller-influenced type name would not match and would fail.
        ("bepinex/ContentOps.cs", "VPB.VamOnDemandLoader"),
        # MVRPluginManager's private `plugins` list (P3-18). IL-confirmed a List, not a dict, and
        # there is no public accessor. This is a READ -- GetValue, never SetValue -- and the name
        # is a compile-time constant, so it is the same shape as the lookups above: one
        # predetermined access that no wire input can influence.
        # (The in-process `VamMcpIntegration` ABI's `Manifest`/`Invoke` entries were removed with
        # IntegrationOps.cs in P0-15: that path never ran in production; see audit 06 I6.)
        ("bepinex/VamMcpBridge.cs", "plugins"),
        # G-018 `command select_target`: answer the sphere pick VaM is showing (e.g. a plugin's
        # possess-and-align) the way a click does. All three members are PRIVATE in VaM with no
        # public alternative (IL, 2026-11-13); replicating the click (HeadPossess, rig alignment,
        # mode change) is what the never-reimplement rule forbids. The two fields are READS. The one
        # invoke is VaM's own click handler, called with a SelectTarget VaM itself created and that
        # is matched by exact name; the caller chooses only WHICH offered sphere, as a human click
        # does, never which code runs.
        ("bepinex/CommandOps.cs", "selectMode"),
        ("bepinex/CommandOps.cs", "selectionInstances"),
        ("bepinex/CommandOps.cs", "ProcessSelectDoSelect"),
        # G-023 `ui file pick`: click one named file in VaM's own file dialog. VaM keeps its
        # complete per-directory list (one FileButton per file, built by UpdateFileList) in the
        # PRIVATE `cachedFiles`; the type it holds and its `button` field are public (Cecil,
        # 2026-11-13). The on-screen rows are paged, so they are not a complete list. One READ; the
        # click itself is VaM's public OnFileClick, with a FileButton VaM created, matched by exact
        # name. The caller chooses which file, never which code runs.
        ("bepinex/UiFileOps.cs", "cachedFiles"),
        # G-023 review #6: the rows the dialog SHOWS (private HashSet<FileButton>).
        ("bepinex/UiFileOps.cs", "displayedFileButtons"),
        # P3-07, the VPB ADAPTER's single capability. VPB is a third-party assembly that is usually
        # ABSENT, so a hard reference would stop the plugin loading for everyone without it -- the
        # same unavoidable case as TryRegisterPackageOnDemand above. It is ONE entry because the
        # adapter is deliberately ONE tool: of VamOnDemandLoader's 27 public methods this is the
        # only one that is both genuinely additive (core mounts a single package; this activates a
        # package's DECLARED dependencies) and safe to expose. The refresh family was excluded on
        # purpose -- any refresh unregisters everything outside AddonPackages, so exposing it would
        # hand a caller the call that destroys its own mount.
        # (P3-07 was WITHDRAWN on live evidence: its entry is gone, this note is the record.)
        #
        # G-012 / D-037: VPB's gallery USER TAGS. Same unavoidable case: VPB is usually absent,
        # and the store is INTERNAL (`VPB.VpbLocalDatabase`), so there is no public surface to
        # call. Every name below is a literal at its single call site in VpbTagOps.cs, resolved
        # ONCE by the binder; the TOOL a caller picks only selects which of these fixed calls
        # runs, never a member name. The set is the smallest that covers read + per-item write:
        # no purge, rename or merge (vocabulary-wide, no per-item undo). Two type lookups, six
        # methods, three fields (`name` is read off each gallery category to list VPB's valid
        # category titles).
        ("bepinex/VpbTagOps.cs", "VPB.VpbLocalDatabase"),
        ("bepinex/VpbTagOps.cs", "VPB.VamHookPlugin"),
        ("bepinex/VpbTagOps.cs", "TryReadAllGalleryUserTagNames"),
        ("bepinex/VpbTagOps.cs", "TryLoadGalleryUserTagsForCategory"),
        ("bepinex/VpbTagOps.cs", "TryGetGalleryUserTagsForRow"),
        ("bepinex/VpbTagOps.cs", "TryAssignGalleryUserTagsToRow"),
        ("bepinex/VpbTagOps.cs", "TryRemoveGalleryUserTagsFromRow"),
        ("bepinex/VpbTagOps.cs", "IsGalleryAllVarPseudoCategory"),
        ("bepinex/VpbTagOps.cs", "singleton"),
        ("bepinex/VpbTagOps.cs", "m_GalleryCategories"),
        ("bepinex/VpbTagOps.cs", "name"),
        # G-090 / D-078: VPB's tag CATEGORIES, the same unavoidable case (VPB usually absent, the
        # store internal). Every name is a literal at its single call site in VpbTagCategoryOps.cs.
        # VPB's category calls (list, create, batch assign, the tag -> category read, and --
        # D-080 -- delete, rename, recolour) and the three fields of VPB's row struct, READ only.
        # (The list
        # call's argument is built by the bridge's own `VpbNewList<T>`, bound at compile time
        # through a delegate and closed over VPB's row struct: no name lookup, no VPB code.) Then
        # VPB's own gallery refresh, the call its Tag Editor makes after a category write: the
        # `VPB.Gallery` type, its `singleton` and private `panels` list (READS; the list its
        # public Panels property returns), and each panel's `AfterTagCategoryChange()`.
        ("bepinex/VpbTagCategoryOps.cs", "VPB.Gallery"),
        ("bepinex/VpbTagCategoryOps.cs", "TryListGalleryUserTagCategories"),
        ("bepinex/VpbTagCategoryOps.cs", "TryCreateGalleryUserTagCategory"),
        ("bepinex/VpbTagCategoryOps.cs", "TryAssignGalleryUserTagCategoryBatch"),
        ("bepinex/VpbTagCategoryOps.cs", "TryReadGalleryUserTagCategoryAssignments"),
        ("bepinex/VpbTagCategoryOps.cs", "TryDeleteGalleryUserTagCategory"),
        # D-080: the rest of VPB's own tag and category edits -- tag purge, merge, rename (with
        # VPB's merge-conflict preview), category rename and recolour. Same literal-only rule.
        ("bepinex/VpbTagCategoryOps.cs", "TryPurgeGalleryUserTagGlobally"),
        ("bepinex/VpbTagCategoryOps.cs", "TryMergeGalleryUserTagsInto"),
        ("bepinex/VpbTagCategoryOps.cs", "TryPreviewGalleryUserTagRenameMergeConflict"),
        ("bepinex/VpbTagCategoryOps.cs", "TryRenameGalleryUserTagPrefixWithChildren"),
        ("bepinex/VpbTagCategoryOps.cs", "TryRenameGalleryUserTagCategory"),
        ("bepinex/VpbTagCategoryOps.cs", "TrySetGalleryUserTagCategoryColor"),
        # #319 review: VPB's WHOLE item-link table (the rebuild data and read-back see every
        # category and loose file) and its row struct's four fields, READ only; and VPB's own
        # tag refresh -- what its rename / merge / purge handlers run on each panel -- plus a READ
        # of the panel's private filter, to REPORT a filter on a gone name (never written).
        ("bepinex/VpbTagCategoryOps.cs", "TryReadAllGalleryUserTagAssignments"),
        ("bepinex/VpbTagCategoryOps.cs", "TagName"),
        ("bepinex/VpbTagCategoryOps.cs", "Category"),
        ("bepinex/VpbTagCategoryOps.cs", "PkgUid"),
        ("bepinex/VpbTagCategoryOps.cs", "InternalPath"),
        ("bepinex/VpbTagCategoryOps.cs", "InvalidateTags"),
        ("bepinex/VpbTagCategoryOps.cs", "RefreshFilesThenUpdateTabs"),
        ("bepinex/VpbTagCategoryOps.cs", "activeUserTags"),
        ("bepinex/VpbTagCategoryOps.cs", "Id"),
        ("bepinex/VpbTagCategoryOps.cs", "Name"),
        ("bepinex/VpbTagCategoryOps.cs", "Color"),
        ("bepinex/VpbTagCategoryOps.cs", "singleton"),
        ("bepinex/VpbTagCategoryOps.cs", "panels"),
        ("bepinex/VpbTagCategoryOps.cs", "AfterTagCategoryChange"),
        # VaM's in-app Message Log / Error Log (owner, 2026-11-12; audit 03 rank 5). IL: Error and
        # Message append each line to SuperController's PRIVATE string fields `errorLog` / `msgLog`;
        # VaM has no public accessor (only the counts). READ-only -- GetValue, never SetValue -- of
        # two compile-time-constant names, resolved once; no wire input selects the field.
        ("bepinex/LogOps.cs", "errorLog"),
        ("bepinex/LogOps.cs", "msgLog"),
        # G-028: VaM's possession SLOTS -- which controller the head, hands, Leap hands and trackers
        # 1-8 hold. PRIVATE SuperController fields (IL of ClearPossess, 2026-11-14), no public
        # accessor. READ-only (GetValue, never SetValue) of thirteen compile-time literals resolved
        # once in a static table; no wire input selects a field.
        ("bepinex/StateOps.cs", "headPossessedController"),
        ("bepinex/StateOps.cs", "leftPossessedController"),
        ("bepinex/StateOps.cs", "rightPossessedController"),
        ("bepinex/StateOps.cs", "leapLeftPossessedController"),
        ("bepinex/StateOps.cs", "leapRightPossessedController"),
        ("bepinex/StateOps.cs", "tracker1PossessedController"),
        ("bepinex/StateOps.cs", "tracker2PossessedController"),
        ("bepinex/StateOps.cs", "tracker3PossessedController"),
        ("bepinex/StateOps.cs", "tracker4PossessedController"),
        ("bepinex/StateOps.cs", "tracker5PossessedController"),
        ("bepinex/StateOps.cs", "tracker6PossessedController"),
        ("bepinex/StateOps.cs", "tracker7PossessedController"),
        ("bepinex/StateOps.cs", "tracker8PossessedController"),
    }
)

#: ``GetType`` whose type-name argument is a string literal -- the only exemptible shape.
_GETTYPE_LITERAL = re.compile(r"\.\s*GetType\s*\(\s*\"([^\"]+)\"\s*[,)]")

#: ``GetMethod`` whose name argument is a string literal AND NOTHING ELSE -- the only exemptible
#: shape. The trailing ``[,)]`` is load-bearing and was missing in the first cut: without it the
#: pattern matched a mere PREFIX, so ``GetMethod("RegisterPackage" + suffix, ...)`` was accepted as
#: "a literal" while the name actually resolved at runtime was attacker- or caller-chosen. That is
#: precisely the shape the ban exists to stop, and it passed the gate. Requiring the literal to be
#: the whole argument closes it (security review, 2026-07-27).
_GETMETHOD_LITERAL = re.compile(r"\.\s*GetMethod\s*\(\s*\"([^\"]+)\"\s*[,)]")

#: Files permitted to name ``MethodInfo`` at all: exactly those with an allowlisted lookup. The
#: handle type is harmless on its own, but restricting it keeps the blast radius visible.
_METHODINFO_OK: frozenset[str] = frozenset(f for f, _ in REFLECTION_ALLOWLIST)


def _literal_arg(lookup: str) -> re.Pattern[str]:
    """``.<lookup>("Name"`` where the literal is the WHOLE argument.

    The trailing ``[,)]`` is the same load-bearing detail as in _GETMETHOD_LITERAL: without it the
    pattern matches a PREFIX, so ``GetField("plugins" + suffix, ...)`` would read as a reviewed
    literal while the name actually resolved at runtime.
    """
    return re.compile(r"\.\s*" + lookup + r"\s*\(\s*\"([^\"]+)\"\s*[,)]")


#: Named lookups that a string literal can exempt. Deliberately does NOT include GetMethods,
#: GetMembers, InvokeMember or CreateDelegate: those have no reviewable name, so there is no shape
#: of them that could ever be exempt, and leaving them out of this table is what enforces that.
_EXEMPTIBLE: dict[str, re.Pattern[str]] = {
    "GetProperty": _literal_arg("GetProperty"),
    "GetField": _literal_arg("GetField"),
    "GetEvent": _literal_arg("GetEvent"),
}


def _exempt(path: str, line: str, reason: str) -> bool:
    """Is this specific banned-API hit one of the narrow, reviewed exemptions?"""
    norm = path.replace("\\", "/")
    if "playback/queue mutator" in reason:
        # Task 13 item 2: only QueueClip, only in the import op, only alone on its line.
        names = _AUDIO_MUTATOR.findall(line)
        return norm in AUDIO_IMPORT_SITES and bool(names) and set(names) == {"QueueClip"}
    if "audio-clip action registry" in reason:
        # P1-13 (a): only the fetch, only in the reviewed file.
        return (
            norm in AUDIO_CLIP_ACTION_SITES
            and re.search(r"\bGetAudioClipAction\s*\(", line) is not None
            and re.search(r"\bCallAudioClipAction\s*\(", line) is None
        )
    if "MethodInfo" in reason:
        return norm in _METHODINFO_OK
    # "GetMethods" contains "GetMethod", so a reason-substring check in the wrong order would hand
    # the plural -- which must NEVER be exempt -- the singular's exemption.
    #
    # HONESTLY LABELLED: this guard is DEFENCE IN DEPTH and is redundant TODAY. A mutation removing
    # it changed no test result, because _GETMETHOD_LITERAL cannot match `.GetMethods(` anyway
    # (`GetMethod` must be followed by `(`, not `s`). It stays because otherwise the protection
    # rests entirely on that regex detail, and a later relaxation of the pattern would silently
    # re-open the plural. Recorded as redundant rather than dressed up as load-bearing.
    if "GetMethods" in reason or "GetMembers" in reason:
        return False
    if "InvokeMember" in reason or "CreateDelegate" in reason:
        return False
    if "GetType" in reason:
        typed = _GETTYPE_LITERAL.search(line)
        if typed is None:
            return False
        return (norm, typed.group(1)) in REFLECTION_ALLOWLIST
    if "GetMethod" in reason:
        match = _GETMETHOD_LITERAL.search(line)
        # A non-literal name is NEVER exempt, in any file -- that is the dangerous shape.
        if match is None:
            return False
        return (norm, match.group(1)) in REFLECTION_ALLOWLIST
    for lookup, pattern in _EXEMPTIBLE.items():
        if lookup in reason:
            found = pattern.search(line)
            if found is None:
                return False
            return (norm, found.group(1)) in REFLECTION_ALLOWLIST
    return False


# `extern`/`DllImport` false-positive guard: a `//`-commented line is ignored.
_COMMENT = re.compile(r"^\s*//")

# P2-23. THE SAME BAN, PAID FOR A SECOND TIME. P3-40's rule above is keyed to `args[...]`, and
# `set_param` read its bool through a LOCAL ALIAS -- `JSONNode value = args["value"];` then
# `value.AsBool` -- so the lint could not see it and an agent sending 0 for a bool param was turning
# it ON. A line-oriented rule cannot catch that, so this is a whole-file pass: collect the locals
# assigned from `args[...]`, then flag `.AsBool` READS on those names.
#
# Deliberately per-FILE rather than per-method: it will flag a same-named local in another method
# that never touched the wire. That is the fail-closed direction, the fix is `_Truthy` either way,
# and in this codebase a name bound from `args` is a wire value everywhere it appears.
_ARGS_ALIAS = re.compile(r"\b(?:var|JSONNode|JSONClass|JSONArray)\s+(\w+)\s*=\s*args\s*\[")
#: `.AsBool =` is a WRITE into a node we built (`content["x"].AsBool = true`), which is fine. Only a
#: READ misinterprets an incoming value, so `=` not followed by `=` is excluded.
_ASBOOL_READ = r"\b{name}\s*\.\s*AsBool\b(?!\s*=[^=])"

_ALIAS_REASON = (
    'AsBool on a local bound from args[...] reads "0"/"no" as TRUE (P3-40/P2-23) '
    "- use _Truthy/_TruthyOr"
)


def _wire_alias_violations(source: str, path: str) -> list[Violation]:
    """Flag `.AsBool` reads on locals assigned from `args[...]` anywhere in the same file."""
    aliases = set(_ARGS_ALIAS.findall(source))
    if not aliases:
        return []
    patterns = [re.compile(_ASBOOL_READ.format(name=re.escape(a))) for a in sorted(aliases)]
    out: list[Violation] = []
    for lineno, line in enumerate(source.splitlines(), start=1):
        if _COMMENT.match(line):
            continue
        for pattern in patterns:
            if pattern.search(line):
                out.append(Violation(path, lineno, _ALIAS_REASON, line.strip()))
                break
    return out


# Task 8 review: AN IMGUI LAYOUT CALL PASSES ITS OPTIONS ARRAY. GUILayout's Label, Button, Toggle,
# BeginHorizontal, Window and the rest end in `params GUILayoutOption[]`, and a call that leaves it
# out makes the COMPILER build the empty array. Against net10.0 (the C# test tier) that is the
# shared `Array.Empty<T>()`, so AllocProbe sees nothing; against VaM's mscorlib, which has no
# `Array.Empty` (it is not in bepinex/refs/references.txt), Roslyn emits `new GUILayoutOption[0]`
# for every such call, every frame, in the shipped DLL. So in the bridge every layout call passes
# an options array itself: `NoOptions`, or a cached `...Options` array, as its LAST argument.
#
# A whole-file pass, not a line rule: a call's options often sit on its next line (Window).
# GUILayoutUtility's GetRect and GetAspectRect end in the same params array, so they are held to
# the same rule. An alias (`using GL = UnityEngine.GUILayout;`) or a static import would hide every
# call from it, so both are refused outright: the bridge names the class at each call.
_LAYOUT_CALL = re.compile(
    r"(?<![\w.])(?:UnityEngine\s*\.\s*)?(GUILayout(?:Utility)?)\s*\.\s*(\w+)\s*\("
)
_LAYOUT_ALIAS = re.compile(
    r"\busing\s+(?:static\s+)?(?:\w+\s*=\s*)?(?:global\s*::\s*)?(?:UnityEngine\s*\.\s*)?"
    r"GUILayout(?:Utility)?\s*;"
)
_LAYOUT_ALIAS_REASON = (
    "alias or static import of GUILayout/GUILayoutUtility: it hides each call from the layout "
    "options rule - name the class at the call"
)
#: Members with no params array, per class: nothing to pass. Anything else must pass options.
_LAYOUT_NO_PARAMS: dict[str, frozenset[str]] = {
    "GUILayoutUtility": frozenset({"GetLastRect"}),
    "GUILayout": frozenset(
        {
            "Space",
            "FlexibleSpace",
            "EndHorizontal",
            "EndVertical",
            "EndScrollView",
            "BeginArea",
            "EndArea",
            "Width",
            "Height",
            "MinWidth",
            "MaxWidth",
            "MinHeight",
            "MaxHeight",
            "ExpandWidth",
            "ExpandHeight",
        }
    ),
}
#: The last argument names an options array: `NoOptions`, `this._copyOptions`, `_panelOptions`.
_OPTIONS_ARG = re.compile(r"(?:this\s*\.\s*)?\w*Options")
_LAYOUT_REASON = (
    "GUILayout(Utility) call without its GUILayoutOption[] argument: VaM's mscorlib builds a "
    "new empty array for it on every call - pass NoOptions (or a cached ...Options array) last"
)


def _layout_arguments(code: str, start: int) -> list[str] | None:
    """The top-level arguments of the call whose `(` is just before ``start``, in ``code`` whose
    strings are already blanked (`_STRING_OR_CHAR`); None when the call does not close."""
    args: list[str] = []
    depth = 0
    begin = start
    for i in range(start, len(code)):
        c = code[i]
        if c in "([{":
            depth += 1
        elif c in ")]}" and depth > 0:
            depth -= 1
        elif c == ")" or (c == "," and depth == 0):
            args.append(code[begin:i].strip())
            begin = i + 1
            if c == ")":
                return [a for a in args if a]
    return None


def _layout_option_violations(source: str, path: str) -> list[Violation]:
    """Every GUILayout or GUILayoutUtility call in ``source`` whose last argument is not an
    options array, and every alias or static import of either class."""
    lines = source.splitlines()
    # Strings blanked (a comma or paren in one is not code), then the line's `//` comment out,
    # which empties a whole comment line too, so a commented-out call is not a call. Line
    # numbers are kept.
    code = "\n".join(_TRAILING_COMMENT.sub("", _STRING_OR_CHAR.sub('""', line)) for line in lines)
    out: list[Violation] = []
    for match in _LAYOUT_ALIAS.finditer(code):
        lineno = code.count("\n", 0, match.start()) + 1
        out.append(Violation(path, lineno, _LAYOUT_ALIAS_REASON, lines[lineno - 1].strip()))
    for match in _LAYOUT_CALL.finditer(code):
        if match.group(2) in _LAYOUT_NO_PARAMS[match.group(1)]:
            continue
        args = _layout_arguments(code, match.end())
        if args and _OPTIONS_ARG.fullmatch(args[-1]):
            continue
        lineno = code.count("\n", 0, match.start()) + 1
        out.append(Violation(path, lineno, _LAYOUT_REASON, lines[lineno - 1].strip()))
    return out


@dataclass(frozen=True)
class Violation:
    file: str
    line: int
    reason: str
    text: str


def scan(
    source: str,
    *,
    path: str = "<str>",
    extra: list[tuple[Matcher, str]] | None = None,
    layout_options: bool = False,
) -> list[Violation]:
    """Return every banned-API violation in ``source`` (line comments are ignored).
    ``layout_options``: also refuse a GUILayout call without its options array (the bridge)."""
    out: list[Violation] = []
    rules: list[tuple[Matcher, str]] = [*BANNED, *(extra or [])]
    for lineno, line in enumerate(source.splitlines(), start=1):
        if _COMMENT.match(line):
            continue
        for pattern, reason in rules:
            if pattern.search(line) and not _exempt(path, line, reason):
                out.append(Violation(path, lineno, reason, line.strip()))
    out.extend(_wire_alias_violations(source, path))
    if layout_options:
        out.extend(_layout_option_violations(source, path))
    return out


def _shown(path: str) -> str:
    """`path` from the checkout, or in full on another drive (no relative path exists)."""
    try:
        return os.path.relpath(path, HERE)
    except ValueError:
        return path


def scan_dir(
    directory: str,
    *,
    extra: list[tuple[Matcher, str]] | None = None,
    layout_options: bool = False,
) -> list[Violation]:
    violations: list[Violation] = []
    for path in sorted(glob.glob(os.path.join(directory, "*.cs"))):
        with open(path, encoding="utf-8") as f:
            violations.extend(
                scan(f.read(), path=_shown(path), extra=extra, layout_options=layout_options)
            )
    return violations


def main() -> int:
    violations = (
        scan_dir(BEPINEX, layout_options=True)
        + scan_dir(EXAMPLES, extra=MVRSCRIPT_BANNED)
        + scan_dir(VAM_FIXTURES, extra=MVRSCRIPT_BANNED)
        + scan_dir(SAMPLE, extra=MVRSCRIPT_BANNED)
        + scan_dir(SAMPLE_FIXTURES, extra=MVRSCRIPT_BANNED)
        + scan_dir(APP_SAMPLE)
    )
    for v in violations:
        print(f"{v.file}:{v.line}: BANNED API - {v.reason}\n    {v.text}")
    if violations:
        print(f"--- source-lint FAILED: {len(violations)} banned-API reference(s) ---")
        return 1
    print("--- source-lint OK: no banned API in the plugin source ---")
    return 0


if __name__ == "__main__":
    sys.exit(main())
