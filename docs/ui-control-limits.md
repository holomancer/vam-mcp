<!-- SPDX-License-Identifier: LicenseRef-vam-mcp-1.0 -->

# UI control: what the `vam_core_ui_*` tools cannot do

The five UI tools (`vam_core_ui_tree` / `_activate` / `_click` / `_set` / `_file`) drive VaM's own
on-screen controls over one wire op, `ui`. This page records their **known limits** in one place.

It exists because, before it, the only user-facing documentation of this surface was five tool
descriptions of at most 400 characters each — and one of them asserted a verification the live run
could not exercise even once. Each limit below is either measured live, read out of VaM's own IL, or
verified against the real assemblies with `probe_api.ps1`. Nothing here is inferred from a comment.

This page is the honest list of edges.

---

## 1. The `file` lane works on a profile without BrowserAssist, and nowhere else

**Status (P4-27, 2026-08-23): PROVEN
live.** With the session-plugin default swapped for an empty preset and VaM restarted, `ui file goto`
opened VaM's native dialog and navigated, and `select` confirmed a target under `Saves/`. The limit is
environmental: `ui file` drives VaM's NATIVE dialog, and BrowserAssist REPLACES that dialog, so a
profile with BrowserAssist loaded has nothing native to drive. The history below is how that was
found; it is kept because the mechanism (a registered `showHandler`) is what you will meet on such a
profile.

The first live run (Task 10) graded **9 of 11 checks PASS and 2 FAIL, and both failures were
`ui file goto`.**

The cause is grounded in VaM's own IL, not guessed. `uFileBrowser.FileBrowser.Show(FileBrowserCallback,
bool)` — the overload `SuperController.LoadSceneDialog()` calls — checks a `showHandler` delegate
FIRST and, when one is registered, defers to it and returns **without ever calling `ShowInternal`**,
the method that actually activates the native panel's GameObjects. On the profile the run used, a
third-party session plugin (BrowserAssist and UIAssist are the likely candidates by function; which
one was not confirmed) had taken that hook, so `LoadSceneDialog()` reported `ok: true` while
`modal.fileBrowserOpen` stayed `false` and no native browser ever appeared. The second check
(`goto` a nonexistent directory should return `readback_mismatch`) then had nothing to test against
and is recorded FAIL for that reason rather than passed by default.

**Clean-profile bisect (2026-08-22): NEITHER
BrowserAssist NOR UIAssist is the cause, individually or together, and the hook survives runtime
removal of every session-scope plugin on the profile.** All 17 session plugins loaded at the time
(BrowserAssist and UIAssist first, then the remaining 15 one at a time) were removed via
`remove_plugin` — at RUNTIME only, nothing written to disk — and `ui file goto` was retried after
every single removal. `modal.fileBrowserOpen` stayed `false` on every one of the 18 attempts
(baseline + 17), with no change whatsoever as plugins were removed. The mechanism reason is exactly
what the IL above predicts: a delegate subscribed onto `fileBrowserUI`'s handler field is not
automatically cleared when the subscribing plugin's GameObject is destroyed unless that plugin
explicitly unsubscribes in `OnDestroy` — evidently none of these 17 do. **Not ruled out: this bisect
covered session-scope plugins only; scene-scope plugins (hosted on `CoreControl`) were never tried**,
so the true registrant could still be found there. Until a scene-scope bisect is run, `ui file goto`
remains unproven live on any profile carrying this hook, wherever it lives.

**What this means for you:** on a profile without a browser-replacing plugin, `ui file` works
(proven live, P4-27). On a profile with BrowserAssist, the native dialog never opens: check
`modal.fileBrowserOpen` in the reply, and expect `false` there.

### 1a. `goto`'s read-back cannot confirm a hooked navigation

The same class of hook applies one level down. `GotoDirectory`'s FIRST IL branch is
`ldfld gotoDirectoryHandler / brfalse / callvirt Invoke / ret` — with a handler registered, VaM
delegates and returns **without writing `currentPath`**. So the read-back compares against the
pre-call path and returns `readback_mismatch` even when the navigation succeeded inside the hook.

The refusal text names both possibilities and tells them apart by their reading: an **empty**
`currentPath` points at an unrecognised path (VaM logs `Directory doesn't exist` and resets it); an
**unchanged, non-empty** one points at the hook. This tool cannot distinguish them any further —
check VaM's log.

### 1b. `select` works anywhere in the install, names its file outside `Saves/`, and refuses when nothing is selected

`ui file select` confirms a dialog that may be a SAVE dialog, and a save dialog's confirm
OVERWRITES. Two guards therefore run bridge-side, before the click:

- **Scope (refusal audit phase 3, D-053).** VaM's dialogs read and write inside its own folder:
  presets live under `Custom/`, and plugins open their dialogs there. So a confirm goes ahead
  anywhere in the install. Inside `Saves/`, or on a package's file, nothing more is asked, except
  in `Saves/vam_mcp`, the server's own folder (checkpoints and install records), which counts as
  outside. `goto` may open any folder in the install, but one inside `Saves/` is held to the write
  scope: not the server's folder, not an excluded tree, and not out of `Saves/` through a junction.
  A package is opened with its `shortcut`.
  Elsewhere the caller names the file as `target`, exactly as the refusal gives it. That argument
  shows in the user's client prompt, so the person sees which file a load reads or a save
  overwrites before it runs.

  A SAVE (the dialog takes a typed name: `SelectButtonClicked`'s IL builds
  `currentPath + slash + fileEntryField.text`) must also land in `Saves/` or `Custom/`, never in
  `Saves/vam_mcp`. A `target` that climbs with `..` is not accepted: the prompt must show the file.
  A save into
  `AddonPackages`, `BepInEx` or `VaM_Data` corrupts what VaM loads, so it is refused even with a
  target. So is anything outside the install.

  The same rule covers a `pick` that confirms. A live probe (2026-11-18) showed VaM's own save
  dialog takes a typed name and does not select on click, and its load dialog is the reverse;
  `ui file state` reports both.
- **Something must be selected.** An empty `SelectedPath` is refused `precondition_failed`. It used
  to return `ok: true, selectedPath: ""` — a no-op reported as success on the one irreversible call
  in this surface.

**The scope check is lexical-only, and here that is the SOLE gate, not defence in depth.**
`ResolveUnderSaves` is `Path.GetFullPath`-based and does not resolve symlinks or directory
junctions — a junction planted under `Saves/` pointing outside it (e.g. `Saves\evil_link ->
C:\Windows`) passes the check and is followed by the OS when the click actually writes. Every other
path-bearing writer (`save_scene`, `overwrite_scene`, `restore`) is scoped *twice* —
the hub's Python `WriteScope`, which does follow links, runs first as the outer layer, and this is
only the inner backstop. `select` has no hub-side scope to compose with: it carries no `path`
argument, so the hub's scope check never runs for this call at all — so for `select` specifically,
this lexical check is the only gate there is. Not fixed here on purpose: .NET 3.5 has no realpath
equivalent, and the one real candidate to wrap — `MVR.FileManagement.FileManager.GetFullPath` —
turned out, on inspection of its IL, to be the identical `Path.GetFullPath` call wearing a different
name, not a filesystem-aware resolver, so there is nothing to wrap yet.

**Save names, picking and cancelling (G-023, 2026-11-13).** Read off the IL, not guessed:

- **`name`** types into the dialog's own filename box (`fileEntryField`), and only on a SAVE dialog
  (not select-on-click, with a name field) — the only kind whose confirm reads that box. The value
  must be a plain file name: no separators, no `..`, no characters Windows refuses. `select` on a
  save dialog then confirms `currentPath + slash + name`, and it is the **combined** target that is
  scope-checked, because a name typed by a human or a plugin is not validated by `name`. An empty
  name field is refused: VaM's own confirm does nothing then, even with a file selected.
- **`pick`** clicks ONE named file through VaM's own `OnFileClick`, and only a file the dialog is
  SHOWING: VaM keeps those in `displayedFileButtons`, minus hidden files, the favourites/templates
  and search filters, and other pages (IL: `SyncDisplayed`, `HideButton`). A file that is there but
  not shown is refused and the refusal says so, because a user could not click it either. It
  matches the file name (exact case first, then any case, as Windows does), or the shown label when
  no file name matches (refused if that label is ambiguous). On a select-on-click dialog the click
  *is* the confirm (VaM's `SelectFile` ends in `SelectButtonClicked`), so there it needs
  `confirm: true` and passes the same scope checks as `select`. A file outside the current folder
  and its subfolders (flatten mode lists those) is refused: VaM rebuilds the list synchronously, so
  that only happens when a third-party `gotoDirectoryHandler` took the navigation over.
  `name` may also be a path relative to the current folder (`sub/A.json`), which is how two
  same-named files in different subfolders (flatten mode) are told apart; the ambiguity refusal
  lists those paths.
- **Into a package: `shortcut` (G-025, 2026-11-14).** `goto` refuses a package address (its colon
  reads as an alternate data stream). The dialog's own PACKAGE shortcut buttons are the way in:
  `ui_file {mode: "shortcut", shortcut: "<text or package>"}` presses one.
  - **Finding it.** The button is found ON SCREEN by its text or package, so a creator filter or
    search can hide it from the agent as it would from a human. `state` lists the package shortcuts.
  - **Packages only.** A FOLDER shortcut (a favourite) is refused, with a pointer to `goto`. A
    folder could take the dialog somewhere the hub's junction-aware scope never validated, and a
    later typed save would land there. A package folder is read-only.
  - **Pressing it.** The press is VaM's own `ShortCutButton.OnClick` (IL: `OnShortCutClick(id)` ->
    `GotoDirectory(DeterminePathToGoTo(fullPath), packageFilter, flatten, ...)`), read back by
    where the dialog went.
  - **The reply.** It carries the button's `fullPath`, `packageFilter` and `flatten`, so a caller
    can judge a navigation the read-back cannot: a plugin's `gotoDirectoryHandler`, or VaM
    remapping the path. An unknown name lists what is on screen, and an ambiguous one is refused.

  **Confirming an existing file inside a package is a READ.** VaM cannot write inside a `.var`, so
  `pick` (confirming) and `select` (the selection branch) accept a package address. They take only
  VaM's two forms, `Creator.Package.Version:/inner` (Version digits or `latest`) and
  `AddonPackages|AllPackages/<name>.var:/inner`. The inner path must be relative, with no `:` and
  no `..`, and must start at a package content root (`Saves` or `Custom`). UNC, rooted,
  drive-relative and absolute-inner forms are refused. A SAVE dialog's TYPED target inside a
  package is still refused, because that one is a write.
  *Residuals:* the exact form `CurrentPath` takes inside a package is unconfirmed live, and the
  scope rule accepts both forms above. After a third-party hook
  navigates UP, a list left from a child folder still passes the folder check, but those rows are on
  screen and a confirm is scope-checked.
- **Which dialog.** All five of VaM's file browsers are driven, not only `fileBrowserUI`. `state`
  says which one is open, whether it takes a typed name, the name already in the field (VaM's Save
  Scene dialog prefills one, and `select` writes it), and the resulting `targetPath`.
- **`cancel`** presses VaM's own Cancel. It is refused when the opener set `canCancel = false`,
  because VaM's Cancel silently does nothing then. `browserClosed` is read back: an opener can show
  the dialog again from its own callback.
- The junction residual above applies to `name` and `pick` exactly as to `select`.

**No listing action.** The on-screen rows are paged, so scraping them would return a fraction of the
files and report it as the whole list. VaM itself keeps the complete per-directory list (one
`FileButton` per file, built by `UpdateFileList`); `pick` searches the shown part of it, and its
"not found" refusal names what is shown, with the total. Finding content across the install is
`vam_find_content`'s job.

---

## 2. A text field is settable exactly ONCE through this surface

`ui set` on a `UIDynamicTextField` prefers the owning plugin's `JSONStorableString`, matched **by the
widget's label** — and a text field's label IS its displayed text (VaM's `UIDynamicTextField` has no
separate label member; probed, its whole surface is `text` / `UItext` / `backgroundColor` /
`textColor` / `backgroundImage`).

So the first `ui set` succeeds via `route: "storable"`, and in doing so **changes the text, hence the
label, hence the lookup key**. Every subsequent `ui set` on the same field finds no matching param and
is refused `readback_mismatch` — confirmed live, not theorised.

The refusal is deliberate. A direct `textField.text` write is a bare `UItext.text` assignment with no
callback (IL-confirmed), so it notifies no storable: the plugin never sees it and it is lost on the
next repaint. `JSONStorable` offers no reverse "which param used to equal this text" lookup, and
inventing one would mean guessing which param to trust.

**Do this instead:** set the backing param directly with `vam_core_set_param` once you know its name
(the first `ui set` reply's `route`/`label` tells you), rather than driving the widget repeatedly.

---

## 3. `ui tree` owner scoping (RESOLVED, P4-27 item 1)

`ui tree` now takes `scope` (`session`/`scene`/`atom`), `atom` (uid) and `storable` (plugin storable
id), alongside `keyword` (a label substring) and `limit` — the same trio `vam_core_ui_panel` (mode open) already
takes, so the two owner-facing tools read consistently. All three are optional and **AND together**
("combining them should narrow, not conflict" — the design brief's own phrase): each field given is
one more constraint every widget's resolved owner must satisfy. `scope` alone (e.g. `atom` with
neither `atom` nor `storable`) is a legitimate call on its own — "every atom-scoped plugin widget,
whichever atom owns it."

**Filtering happens on the CANDIDATE list, before the scan**, not on rows after: the bridge narrows
its per-call `WidgetOwnerCandidate` snapshot to the matching owner(s) first, so a scoped call on a
busy VaM (18 loaded session plugins on the profile this was validated against) walks a short ancestry
list per widget instead of the full one.

**Composes with `keyword`**: a widget must satisfy both the owner constraint and the label substring to
appear. `total` always reports the real count of the *narrowed* set (owner **and** label together),
never the unscoped total — and truncation still reports that narrowed total in-band, the same
`truncated: "showing N of total"` shape as before.

**Omitting all three keeps the pre-P4-27 default**: every on-screen widget, including one with no
resolvable owner at all (VaM's own menus — `TryResolveWidgetOwner` only ever matches a widget under a
*plugin's* customUI). The moment any owner field is given, an ownerless widget can no longer match it,
so it is excluded exactly like any other non-matching owner's widget — that is what "scoped to this
owner" means, not a separate carve-out. Requirement #2 of the design spec's four (operating VaM's own
UI) is why an owner filter must never become the *only* way to call this tool, and it is not: the
default call (`vam_core_ui_tree{}`) is unchanged.

**An owner that matches nothing is not a refusal.** `scope`'s three legal values are the only thing
validated as a caller mistake (`bad_request`, mirroring `ui activate`'s own validation); an
`atom`/`storable` naming something that does not currently exist, or currently owns no on-screen
widget, is a normal, *explainable* zero — the reply's `ownerFilterMeans` field says in-band that a
zero here does not mean the owner does not exist, only that nothing owned by it is on screen right
now (its panel may not be open; see `vam_core_ui_panel` mode open).

### 3a. A plugin that builds its UI outside `customUI` cannot be owner-filtered AT ALL (measured)

Owner resolution walks a widget's `transform.parent` chain looking for a plugin's `customUI`. A plugin
that builds its panel somewhere else has **no resolvable owner for any of its widgets**, so every
owner-scoped query returns zero no matter how the scope is spelt.

**BrowserAssist is exactly this case, and it was measured with its UI open (2026-08-23):**

| call | `total` | rows with a resolvable owner |
| --- | --- | --- |
| `ui tree{}` (unfiltered) | **205** | **0** |
| `ui tree{scope: "session"}` | 0 | -- |
| `ui tree{scope: "session", storable: "plugin#0_JayJayWon.BrowserAssist"}` | 0 | -- |

The unfiltered rows are unmistakably BA's own: `Close BA UI on Load`, `Load Random from current
Filter results`, `Merge Load`, `Delete
File...`, plus its whole result grid. So **BA is clickable --
it is not owner-filterable.** Use `keyword` on the label instead of `scope`/`storable`, or drive the
plugin through `vam_core_bindings`, which does not involve widgets at all.

`ownerFilterMeans` now names both causes of a scoped zero (panel not open **or** no resolvable owner)
rather than only the first, because the two need different fixes and the earlier text sent a caller
down the wrong one.

---

**Residual limitation, not fixed here:** a plugin storable id like `plugin#0_MyPlugin` is not globally
unique — VaM assigns it sequentially per atom, so two different Persons can each host a
`plugin#0_SomePlugin`. `storable` alone will match across every atom carrying that id; pair it with
`atom` to pick exactly one.

The `total` field always reports the real match count even when `widgets` is truncated to `limit`, so
a capped read is never mistaken for a complete one.

---

## The `file` lane: what is now RULED OUT, and what is left

The `file` lane has never been proven end to end. Two live runs failed to open a dialog. The
explanation carried in earlier notes — that a third-party plugin registers a `showHandler` and
`FileBrowser.Show()` early-returns — **is now definitively disproven**, and it is worth recording
how, because it was asserted confidently twice on the strength of reading one IL branch.

**The evidence that kills it:**

- A Cecil scan of `Assembly-CSharp` for `showHandler` finds **no writers at all** — one reader
  (`FileBrowser.Show`) and nothing that ever assigns it. The early-return branch is unreachable.
- `showHandler` appears in **zero of 2577 installed `.var` packages**, zero unpacked scripts under
  `Custom/Scripts`, and none of the three loaded BepInEx DLLs (VPB, an earlier prototype, VamMcpBridge).
- The bisect that "supported" the theory removed all 17 session plugins and found no culprit —
  which was read as "the hook survives removal" when the simpler reading was that there was never
  a hook. A negative result was interpreted as evidence for the hypothesis it failed to confirm.

**Also ruled out:** that we watch the wrong browser. VaM has FIVE `FileBrowser` instances
(`fileBrowserUI`, `fileBrowserWorldUI`, `templatesFileBrowserWorldUI`, `mediaFileBrowserUI`,
`directoryBrowserUI`; this list said four until the G-023 review), but
`SuperController.LoadSceneDialog`'s IL shows it drives `fileBrowserUI` — the same one the modal
block checked then. **Since G-023 every one of the five is checked**, because plugin dialogs use
the others: `GetMediaPathDialog` (Embody's "Load Profile...") drives `mediaFileBrowserUI`, and
`GetDirectoryPathDialog` drives `directoryBrowserUI`. `ui file state` names the open one in
`browser`. And a same-frame read is not the cause either: the driver now polls for up to 3s
after the click and the dialog still never appears.

**CONFIRMED 2026-08-23 on a profile with BrowserAssist absent: THE FILE LANE WORKS.** With the
session-plugin default swapped for an empty preset and VaM restarted, `ui file goto` opened a real
dialog and navigated (`opened=True navigated=True`), and `ui file select` confirmed a target under
`Saves/`. Both PASS. The
user's default preset was backed up three ways and restored byte-for-byte (SHA256 verified).

So `ui file` is PROVEN, and the qualifier is environmental: it drives VaM's native dialog, and
**BrowserAssist replaces that dialog**, so on a profile with BrowserAssist installed there is
nothing native to drive.

**A CORRECTION THIS RUN FORCED.** An earlier note said a bare `ui tree{}` returns ~40 rows of
"VaM's own chrome". That was wrong: on the bare profile the same call returns **ZERO** widgets
(1987 skipped as inactive). Those 40 rows were BrowserAssist's own always-on UI, not VaM's. The
practical lesson is unchanged and stronger -- a bare `ui tree` shows whatever happens to be on
screen, which may be nothing at all, so open a panel with `ui_panel` first.

**The original inference (2026-08-23), which the confirmation above upheld:** The native dialog is never shown
on this profile because **BrowserAssist replaces VaM's scene-load browser with its own UI**. Three
observations converge:

- Clicking VaM's OWN "Load Scene" button returns `ok: true`, and the very next widget ref then fails
  with *"the panel was rebuilt"* -- so the click genuinely did something.
- Across that click, `fileBrowserUI.window` never becomes active (`windowActiveSelf: false` before
  and after), while `componentObjectActive` is `true` the whole time.
- A BrowserAssist toggle sits in the same menu: *"Close BA UI on Load"*.

Something opens on click; it is not `fileBrowserUI`. Replacing the load browser is exactly what
BrowserAssist is for. Note it does NOT do this via `showHandler` -- that field has no writers
anywhere -- so it must rewire the flow itself, which also explains why removing the plugin at
runtime did not restore the native dialog: the rewiring is not undone by destroying the plugin.

**So `ui file` is not defective; it drives VaM's native dialog, and on this profile that dialog is
not what opens.** Confirming it needs a VaM profile without BrowserAssist installed -- a user
decision, since it means changing what is installed rather than what is running.

**Earlier hypotheses, all now eliminated:**

1. **The detection may be too strict.** The modal block requires `gameObject.activeInHierarchy`.
   If `Show()` activates the browser while an ANCESTOR is inactive — plausible when another UI root
   is up, and the driver calls `activate` immediately beforehand — the browser is "shown" and we
   report it closed. Cheap test: after clicking, call `ui tree` unfiltered and look for the file
   browser's own widgets. If they are listed, the dialog IS up and only the detection is wrong.
2. **The fixture's button may not be firing** `LoadSceneDialog` at all. The click returns `ok`, but
   `observedChange` cannot see a change with no owning storable, so "it fired" was never verified.

P4-27 (section 1) superseded both: the cause was BrowserAssist replacing the dialog, and on a
profile without it the dialog opens and navigates.

## 4. `interactable` is modelled for three widget types, not six

`ui tree`'s `interactable`, and the guard that refuses a `click`/`set` on a greyed-out control, read
the real flag for **Button, Toggle and Slider** — all three wrap a `UnityEngine.UI.Selectable`, which
declares `interactable` (verified: `probe_api.ps1 -Type UnityEngine.UI.Selectable -Filter
interactable -Asm UnityEngine.UI`).

**TextField, Popup and ColorPicker report `interactable: true` unconditionally.** Probing all three
shows none holds a `Selectable` DIRECTLY: `UIDynamicTextField` has only text and colours,
`UIDynamicPopup` holds VaM's own `UIPopup`, `UIDynamicColorPicker` holds VaM's own `HSVColorPicker`.

An earlier version of this section said "there is no flag to read", and that was wrong one hop
further in — `UIPopup` holds a `Button topButton` and `HSVColorPicker` holds four `Slider`s, all of
which carry `interactable`. The accurate statement: the flag is not reachable through the one-hop
path the modelled types use, and whether VaM actually greys a popup by disabling its `topButton` is
**unverified**. Reading it would be a guess about VaM's internal conventions, and guessing is what
this surface refuses to do elsewhere. TextField genuinely has nothing to read.

**This is a settled decision (P4-27 item 4), not an open gap.** The two-hop members are real, but
neither a type probe nor an IL read can show whether VaM's own UI code actually disables
`topButton`/a slider to grey a control out — that is a fact about a running instance's construction
code, and VaM stayed closed for this ruling. Reading a member because it exists, without evidence
for what disabling it *means*, would be the same "an API call is not evidence" mistake this project
keeps naming as its own root cause, one layer up. So the default stays `true`, on purpose, until a
live probe proves the convention — pinned against silent regression by `UiInteractableTests.cs`
(disabling the underlying `topButton`/slider must not flip either `ui tree`'s reported field or
`ui set`'s guard, which share one function and so cannot disagree with each other).

**Consequence:** a `set` on a disabled popup or colour picker will not be refused for that reason,
and the widget route will write to it.

---

## 5. `prefer` is a guess from a label, and `fuzzy` is not a route

Each `ui tree` row carries `prefer`: the storable action or param whose registered name matches the
widget's label. VaM does not record which action a button was built from, so this is a **match, never
an assertion**.

- `confidence: "exact"` — an ordinal, case-insensitive equality. Safe to take as a route.
- `confidence: "fuzzy"` — one name contains the other, at least 4 characters, on a word boundary.
  **A hint to verify, not a route.** Take it and `vam_core_invoke_action` will fire whatever it named.
- `confidence: "none"` — fall back to clicking the widget.

The length and boundary conditions exist because the earlier matcher had neither: the label `"Set"`
matched the action `"Reset"`, and `"X"` matched `"Export"`.

**A camelCase transition counts as a word boundary too** (P4-27 item 6), so `"Reset"` matches
`"ResetPose"` fuzzily — camelCase is the dominant MVRScript action-naming style, and lowering both
strings before the boundary check (the original implementation) erased the exact signal that marks
one. The two false positives above are unaffected: neither has a case transition at the relevant
edge, and both are still caught by the 4-character floor regardless.

---

## 6. `observedChange` says "unknown" for every widget in VaM's own menus

`ui click` diffs the owning storable's params around the invoke and reports what moved. Owner
resolution only matches widgets living under a **plugin's `customUI`** panel, so every widget in
VaM's own menus has no owner and nothing to diff.

Those replies say `observedChange: "unknown: no owning storable, nothing to diff"` and
`observable: false` — deliberately NOT `"none"`. A click whose effect was never observable is a
different state from one that produced no change, and reading the second as the first invites a
second click, which double-fires a handler that may not be idempotent.

Where an owner IS resolved, the diff covers float, bool, string-chooser, url, string and colour
params. It does not cover anything a plugin keeps in a plain C# field rather than a registered
`JSONStorable` param — that is invisible to any caller, including this one.

---

## 7. `ui activate` on session/scene reports a count, not a guarantee

Atom scope reads `activeInHierarchy` back and refuses honestly when the panel does not light up.
**Session and scene cannot do that** — VaM exposes no readable "this tab is showing" state after
`SetActiveUI`/`SetMainMenuTab`.

The live run showed why it matters: on that profile BrowserAssist occupies the whole
`TabSessionPlugins` panel, so a freshly-added session plugin's widgets stayed inactive while
`activate` returned `ok: true`.

So the reply reports the one observable thing: `activeWidgets`, the number of widgets currently
active and owner-resolvable in that scope. **Zero means the tab call returned and nothing came up.**
It is a report, not a refusal — a scope legitimately has no widgets when no plugin is loaded in it.
Confirm your own plugin came up with a follow-up `ui tree`.

`activate` also starts a fire-and-forget coroutine that keeps re-asserting the tab for ~0.5s **after
the reply**, because a fresh main-menu open runs its own default-tab initialisation a few frames
later and would clobber a single set. The reply discloses this as `reassertPendingSec` /
`reassertPendingMeans`. **Do not issue a second `ui activate` inside that window:** the two loops
compete, whichever ends last wins, and the earlier reply's tab can stop being true.

---

## 8. Immediate-mode (IMGUI / `OnGUI`) UI is out of scope entirely

These tools address retained-mode `UIDynamic*` widgets. Immediate-mode panels have no retained object
tree to enumerate, so they are invisible here — VPB's corner panel (*Compress Cache*, *Create
Gallery*) is the concrete example.

This is a deliberate exclusion, not an oversight. Reaching IMGUI would mean synthetic input at screen
coordinates, which has **no verification**: instead of a loud "I cannot reach that", you would get a
click at some coordinate and a confident report that it happened — an invisible wrong action in place
of a safe, visible failure. Both VPB buttons above are long, expensive operations over a large
database, which makes the trade concrete.

---

## 9. The destructive gate and the audio guard are KEYWORD HEURISTICS

Both match strings, and both have known evasions. They catch the overwhelmingly common case, where a
control's own label says what it does. Neither is a guarantee.

**Destructive gate** (bridge-side, `ui click` and `ui set`): a label containing `delete`, `remove`,
`overwrite`, `save`, `reset`, `clear`, `erase`, `quit`, `exit`, `new scene`, `new empty` or `load`,
case-insensitively and as a plain substring, requires `confirm: true`. For a dropdown, `ui set` also
reads the choice being made (its raw value and the text the list shows for it), so "Delete all" in a
dropdown labelled "Action" needs `confirm` too.
Two narrow exceptions (G-021, 2026-11-13), each pinned by tests both ways:
- `preset` is blanked before matching, so "Manage Presets..." is not read as `reset`. "Reset
  Presets" and "Delete Preset..." are still gated. *Trade, deliberate:* "Apply Preset" or "Random
  Preset" used to be gated only by accident (through the `reset` inside "Preset") and now fire
  without `confirm`.
- On a CLICK only, a label whose ONLY match is `load` as a word, and that ends in an ellipsis
  ("Load Profile...", "Merge Load Scene..."), passes. By convention such a button opens a picker,
  and a file picked through `ui_file` always needs `confirm`. `ui set` and Keybindings commands
  keep the gate: a value change or a command acts at once, with no picker. "Load Profile" (no
  ellipsis), "Reload...", "Save Profile As..." and "Load and Clear..." stay gated.
  The click reply reports `pickerOpened` (VaM's file browser is open afterwards), and a `warning`
  when it is not. *Residual:* a plugin whose "Load X..." loads at once, or opens its OWN list
  whose rows load on a click, now loads with no confirm. The warning says so, after the fact.
*Evasions:* a destructive control named anything else — `Wipe`, `Purge`, `Start over`, `Apply
defaults`, `X`, or an icon-only button — is NOT gated. *False positives:* `Save` is on the list, so
an ordinary save costs one extra `confirm: true`; that is the intended direction of the trade.

**Audio guard** (hub-side in `vam_core_ui_click` / `vam_core_ui_set`, **and bridge-side in `ui click` /
`ui set` themselves** since P4-27 item 3): a label naming `mute`, `volume`, `speaker`, `audio device`,
`audio output`, `output device` or `sound device` -- matched by WORD since refusal audit phase 4
(#49), so "Breast Volume" (a size), "Commute" and "Volumetric" pass -- is refused outright, before the wire on the hub
side and again inside the bridge itself. The bridge-side copy exists because a caller does not have
to go through the hub at all — `scripts/ui_live.py`, in this repo, talks to the bridge directly, and
would have had none of this protection otherwise. The two word lists are pinned together
(`UiAudioLabelPatternPinTests.cs` reads `src/vam_mcp/core_tools.py`'s
`_UI_AUDIO_STATE_LABEL_PATTERNS` directly) so they cannot silently drift apart. **Since D-048 both
apply ALWAYS, as a pointer rather than a block:** audio output state (mute, unmute, volume, an audio
device) changes only through `vam_core_audio_output`, so a user's MCP client can gate it on its own,
and a click/set/binding on a control that looks like it is refused with that pointer. The hub sends
`blockAudioOutput: true` (the wire name kept) with each guarded call so the bridge applies its copy
too, which reads what the hub cannot (an unlabelled dropdown's choices). A caller bypassing the hub
does not get that flag. (D-029's hard block and D-038's operator switch are gone.)
*Deliberately NOT caught:* "Play Ambient Audio" and similar. Firing a clip at the level the user
already chose is allowed; only output-state changes are pointed elsewhere. Widening toward the bare
word `audio` would ban it for no safety gain.
*Evasions:* an output-state control worded differently — `Sound level`, `Silence`, `Headphones`, an
unlabelled slider — is NOT caught. Use `vam_core_audio_info` to read audio state, and
`vam_core_audio_output` (the one tool that changes a mute, volume or audio-device param, so your
client can gate it on its own; D-048) for a provable, targeted audio output change.

Note the asymmetry, which is intentional: the destructive gate ESCALATES (asks for confirmation), the
audio guard REFUSES (nothing can turn it off).

---

## 10. Refs are self-invalidating, and that is on purpose

A `ref` is `ui_<GetInstanceID()>`. VaM pools and recycles UI GameObjects — a virtualised list reuses
one object to display a different row as it scrolls — so an id can resolve perfectly while the widget
now means something else entirely.

That is why `label` is REQUIRED on `click` and `set`: the widget's CURRENT label is re-read and
compared against the one you recorded, and a mismatch refuses (`stale_ref`) rather than pressing the
wrong thing. A ref that no longer resolves at all is likewise `stale_ref`, not a silent no-op.

**Re-read the tree rather than caching refs across UI changes.** A ref is valid for as long as the
panel it came from stays built, and no longer.

---

## 11. Registered actions are not the whole plugin: the Keybindings surface (P4-29)

`vam_core_invoke_action` reaches actions a plugin REGISTERS on its storable. A large part of the
ecosystem does not register its commands there at all -- it publishes them through acidbubbles'
Keybindings actions-provider protocol, announcing with
`BroadcastMessage("OnActionsProviderAvailable", this)` and answering
`OnBindingsListRequested(List<object>)` with freshly minted `JSONStorableAction`s that are never
registered anywhere.

**Measured on BrowserAssist, live:**

| surface | count |
| --- | --- |
| registered actions (`vam_core_invoke_action`, discovery call) | **16** -- fifteen of them `JSONStorable`'s inherited `SaveToStore*`/`Restore*` defaults, **one** of BA's own |
| published commands (`vam_core_bindings`) | **41** |

So a plugin surface built only on registered actions sees roughly one fortieth of what BrowserAssist
can do, and clicking is no substitute -- many of these commands have no widget.

`vam_core_bindings` lists them; `vam_core_invoke_binding` runs one. Both take the plugin vocabulary
(`scope`/`atom`/`storable`). Known edges:

* **`storable` is required to invoke.** Command names are not unique across plugins ("Open UI" is
  published by several), and resolving a bare name would fire the right plugin today and the wrong
  one the day a second plugin published it.
* **The list is rebuilt by the plugin on every request**, so it can change with the plugin's state.
  A name that listed a moment ago is not guaranteed to list now.
* **Nothing observes the effect.** A binding is a plain delegate with no backing param, so unlike
  `ui click` there is nothing to diff. The reply says so in `verifyMeans` instead of reporting a
  change it never measured -- verify with a screenshot or a read.
* **Not batchable.** The listing shares its wire op with the invoke, so admitting it to a batch
  would admit a call that runs a plugin's arbitrary code.
* **The guards are the same keyword heuristics as section 9**, and inherit its limits: an
  audio-output-state name is refused outright -- before the storable is resolved and before the
  command is looked up, so the refusal cannot vary with plugin state -- and a destructive-looking
  name needs `confirm`. A badly-named destructive command evades both, exactly as it would on a
  widget label.
* **`interactable` is honoured**, the same ground on which `ui click` refuses a greyed-out widget: a
  plugin that sets a command's `interactable` false has declared it invalid in the current state,
  and running its handler anyway reaches a state the author excluded. It defaults **true**, so a
  plugin that never touches it is unaffected.
* **Enumeration is a union of two sources, because neither is complete.** On the SESSION host,
  `Atom.GetStorableIDs()` returns EMPTY while `GetStorableByID(id)` returns the real script -- so a
  sweep that trusted the enumeration reported `probed: 0` for a plugin whose command it invoked
  successfully seconds later. A named `storable` is now resolved directly, and a sweep also asks the
  scripts hanging off the atom's `PluginManager`.

Proof: a recorded live run (10/10 checks, BrowserAssist ENABLED).
The first run of that driver is kept alongside it as
`browserassist-control-2026-08-23-run1-model-route-unreachable.json` -- it is the record of what was
unreachable before, and of the wrong assumption (a source grep counted action CONSTRUCTIONS and
called them REGISTRATIONS) that the running game corrected.

---

## 12. Dropdowns: finding an unlabelled one, and opening its list (G-021, 2026-11-13)

A plugin can leave a dropdown's caption blank (VaM's `UIDynamicPopup.label` is just the popup's
`labelText`), so `ui tree` lists it with `label: ""`. Two things make it reachable anyway:

- **Its row carries `value`** (the raw choice) **and `display`** (the text a chooser-backed popup
  shows, when that differs: VaM's `SyncPopup` turns on display values). For a dropdown with no
  label, `keyword` matches the value or the displayed text; a labelled widget is matched on its label
  only, as before G-021 (review #10). The label is still reported as `""`, because that is what VaM
  shows.
- **`ui click {open: true}`** shows the list (for a screenshot), and `open: false` hides it. This is
  VaM's own `UIPopup.visible` setter: on open it fires the plugin's `onOpenPopupHandlers` (how a
  plugin fills its list, the same code a human click runs), then shows the panel. It chooses
  nothing; `ui set` chooses. `open` takes a boolean only. **While the list is open its items appear
  in `ui tree` as plain Buttons** (live, 2026-11-13: a plugin's popup row), and
  `ui click` on one chooses that value exactly as a human click would. Prefer `ui set`, which reads
  the choice back through the plugin's chooser.

**What is checked, said plainly.** For an unlabelled dropdown only, the `value` the tree showed
stands in for the label in the recycled-row check (pass `label: ""` plus that `value`); an empty
value is no check, so it is refused like any other unlabelled widget. The later guards add little
for a popup: the security check covers toggles, the audio check has no label to match, and the
generic interactable check passes every popup. So `open` checks the popup's own dropdown button
instead, and refuses a greyed-out one. An open file dialog still blocks it. The panel, not VaM's
flag, is read back as "open": `set_visible` stores the flag before the plugin's handler runs, so a
handler that throws leaves the flag set with nothing on screen (reported as `indeterminate`, and a
later open as `readback_mismatch`). A handler that changes the value is a `readback_mismatch` that
says the list was left open. Any other unlabelled widget is still refused: pressing it could do
anything and there is nothing to re-check it against.


**Choosing in an unlabelled dropdown (2026-11-13).** `ui_set {ref, label: "", current: "<tree value>",
value: "<new choice>"}` sets it. `current` is re-checked in place of the missing label: a recycled
row or a moved value that SHOWS A DIFFERENT value is `stale_ref`, and nothing changes. *Residual:*
a value is a weaker identity than a label. A plugin that reuses one dropdown for another row showing
the SAME value cannot be told apart, and the new choice only has to be one of that row's choices.
Re-read the tree just before a set. With no label:
- the destructive check reads the CHOICE (its raw value plus the text the list shows for it), so
  choosing "Delete all" needs `confirm`;
- while the operator blocks audio output, the audio check reads the whole CONTROL, in the bridge:
  the current value and EVERY choice. A dropdown offering "Muted" is refused whichever way it moves,
  as a labelled "Volume" one is ("Muted" -> "Normal" un-mutes, and "Normal" names nothing). The hub
  cannot see the list, so it reads `current` and `value`.

A greyed-out dropdown is refused. Without `current` (or `row`, below), or for any other unlabelled
widget, the refusal stands.

**An unlabelled dropdown whose value is EMPTY: its `row` (G-026, 2026-11-14).** An empty value is
no re-check (`"" == ""`), and plugins leave dropdowns empty until something is chosen. Possession
Manager's device rows are a "Tracker 3" label button, then the atom and controller dropdowns, both
unlabelled and both empty.

So `ui tree` also reports a **row** for an unlabelled DROPDOWN (only dropdowns accept it). The row
is the label of the nearest PRECEDING labelled sibling under the same parent, plus the dropdown's
position among the unlabelled widgets after that label: `"Tracker 3 #1"` (atom),
`"Tracker 3 #2"` (controller), `"Your body #1"`. In a plain one-column plugin UI every widget
shares one parent, so the anchor is simply the nearest labelled widget ABOVE the dropdown,
whatever it is.

The position counts only what the tree lists. Inactive siblings and spacers (a bare `UIDynamic`)
are skipped. A text field is neither an anchor nor counted, because its text is content, and a
live status line would change the row every frame. Plain uGUI siblings (a bare `Button`/`Toggle`)
are never anchors either, even though the tree lists them.

How to use it:
- **Set:** `ui_set {ref, label: "", row: "Tracker 3 #2", value: "pelvisControl"}`.
- **Open its list:** `ui_click {ref, label: "", row: "...", open: true}`.
- **A dropdown that SHOWS a value** must also be given that value: `current` for a set, `value` for
  an open. Row plus value is strictly stronger than row alone, because a popup rebound in place
  under an unchanged anchor keeps its row but not its value. A row alone is accepted only for an
  EMPTY dropdown.

What is checked:
- **The row is recomputed and must be unchanged.** A different anchor or position is `stale_ref`
  with nothing changed. A ref that no longer resolves is `stale_ref` too.
- **The row is the control's only name, so the label-keyed checks read it.** A dropdown in a
  "Volume" row is refused while the operator blocks audio output, and one in a "Delete …" row
  needs `confirm`. The checks on the CHOICE still run as well, and so do the greyed-out and
  file-dialog checks.

*Residuals:*
- **Sibling ORDER, not geometry.** A recycled widget is caught only if its anchor or position
  changed. A popup rebound in place under the same anchor with the same EMPTY value cannot be told
  apart, which is why a non-empty value is required.
- **Two rows with the same anchor label are indistinguishable**, as they would be to a reader.
- **A dropdown with no labelled widget before it gets no row** and stays refused.
---

## 13. An atom plugin's own panel: Plugins tab, after one frame (G-021, 2026-11-13)

`ui_panel {mode: open, scope: atom, atom, storable}` opens a plugin's panel the way Embody's own `OpenUI`
does (AcidBubbles.Embody.61, `SelectAndOpenUI`/`WaitForUI`): VaM's `SelectController`, wait for the
atom's tab selector, set its **Plugins** tab, then activate the plugin's panel and verify it by effect.
Setting `mainController.selected = true` (the old way) leaves the atom's panel unbuilt.

**The tab is set after at least one frame, then held for 3 frames.** Live, the first show of a new
Person's panel returned `activeTab: "Plugins"` while the screen showed "Control & Physics 1". Cause,
from VaM's IL: `UITabSelector.Start()` calls `SetActiveTab(startingTabName)`, and Unity runs `Start`
on the frame AFTER the selector is first active, so a tab set in the same frame is overwritten one
frame later. A re-show worked because Start had already run. The same applies to the built-in panel
with `tab`. The reply's `tabReasserts` counts how often something changed the tab back and it was
set again; a tab that will not stay is refused as `readback_mismatch` within the 3 s budget.

Refused by name: Play mode (panels are hidden; switch to Edit), a panel with no Plugins tab
(`not_found`), a `tab` other than "Plugins" together with `storable` (`bad_request`), and a plugin
panel still not `activeInHierarchy` after every step (`readback_mismatch`; the atom is left selected).
