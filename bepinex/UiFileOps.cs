// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp: `ui file` -- the TYPED FileBrowser adapter (design:
// docs/superpowers/specs/2026-08-20-vam-ui-control-design.md, "File dialogs use a typed adapter,
// and never scrape rows").
//
// WHY A SEPARATE FILE, AND A SEPARATE MECHANISM FROM WIDGET TRAVERSAL (UiOps.cs): every other `ui`
// mode addresses a `UIDynamic*` widget found by `Resources.FindObjectsOfTypeAll` and read/pressed
// through its own live control. `uFileBrowser.FileBrowser` cannot be driven that way at all --
// verified real via probe_api.ps1 -Type uFileBrowser.FileBrowser: it exposes `GotoDirectory(...)`,
// `CurrentPath`, `SelectedPath`, `SelectButtonClicked()` and `OnFileClick(...)`, but NO listing API,
// and its rows live in a VIRTUALISED `filesScrollRect` -- only the currently-visible ones exist as
// GameObjects at all. Scraping them the way `ui tree` scrapes an ordinary panel would return a
// FRACTION of the files and report it as the whole list -- the exact silent-truncation failure this
// project has already been bitten by once (the morph-list cap). So the division is fixed on
// purpose: CHOOSING a file is the content index's job (`vam_find_content`, which is complete and
// unvirtualised); this adapter only DRIVES the dialog -- navigate to a directory, then confirm.
//
// DO NOT enumerate rows here. DO NOT add a listing action. If a future change wants one, that is
// the trap this file exists to name.
//
// G-023 (2026-11-13) CORRECTS ONE PREMISE ABOVE, and adds `cancel`, `name` and `pick`. The ON-SCREEN
// rows are paged, but VaM itself keeps a COMPLETE per-directory list: UpdateFileList's IL builds a
// FileButton for EVERY cached file (inactive until displayed) and keeps them in the private
// `cachedFiles`. So `pick` can click ONE NAMED FILE through VaM's own OnFileClick without scraping
// rows. It is still not a listing action: it takes a name and clicks that file, and only a refusal
// ("no file named X") names what is there, with the total, so nothing is silently truncated.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections.Generic;
using System.Reflection;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        /// <summary>
        /// `ui file`: `goto` (navigate), `select` (confirm the dialog and report the chosen path),
        /// `state` (read `CurrentPath`/`SelectedPath` without acting). Every action first asks
        /// whether a browser is even open -- REFUSED, not a silent no-op that reports `ok: true`,
        /// which is the exact failure this whole design is organised against (see the design spec's
        /// "Modals": silent input-swallowing is how UI automation appears to work while doing
        /// nothing).
        /// </summary>
        JSONNode UiFile(JSONNode args)
        {
            uFileBrowser.FileBrowser fb = ActiveFileBrowser();
            if (fb == null)
            {
                // THE REFUSAL NOW CARRIES ITS OWN DIAGNOSIS. A refusal that cannot say WHICH link is missing is the
                // thing this project keeps auditing out, and it cost real time here: the file lane
                // failed live four times and each diagnosis was a guess, because the only reply
                // available was "nothing is open" with no way to ask why.
                //
                // The chain is: SuperController -> fileBrowserUI -> its `window` child -> active.
                // Reporting each link turns "it did not work" into "link N is the broken one".
                return Err("precondition_failed",
                    "no file browser is open -- vam_core_ui_file drives VaM's own file dialog and "
                    + "there is nothing open to drive right now. Call it with mode 'state' for a "
                    + "link-by-link report of why nothing was detected.",
                    UiFileDiagnostics());
            }

            string action = args["mode"].Value;
            switch (action)
            {
                case "goto": return UiFileGoto(args, fb);
                case "select": return UiFileSelect(args, fb);
                case "state": return UiFileState(fb);
                case "cancel": return UiFileCancel(fb);
                case "name": return UiFileName(args, fb);
                case "pick": return UiFilePick(args, fb);
                case "shortcut": return UiFileShortcut(args, fb);
                default:
                    return Err("bad_request",
                        "mode '" + action + "' is unknown -- use 'goto', 'select', "
                        + "'state', 'cancel', 'name', 'pick' or 'shortcut'");
            }
        }

        /// <summary>
        /// The one open <see cref="uFileBrowser.FileBrowser"/>, or null. Reuses the SAME "is a
        /// browser open" test <see cref="UiModalBlock"/> already reports on every `ui` reply
        /// (`SuperController.fileBrowserUI`, checked for `activeInHierarchy`) rather than a second
        /// detector built from its own `Resources.FindObjectsOfTypeAll` sweep that could disagree
        /// with it -- there is exactly one file dialog VaM can have open at a time, and
        /// `SuperController` already tracks it.
        /// </summary>
        /// <summary>Every link in the "is a dialog open" chain, reported separately.
        ///
        /// Built after the file lane failed live FOUR times with four different explanations, each
        /// a guess, because the reply could only say "nothing is open". A diagnostic that names the
        /// broken link would have ended it on the first run.</summary>
        static JSONClass UiFileDiagnostics()
        {
            var d = new JSONClass();
            var sc = SuperController.singleton;
            d["superControllerPresent"].AsBool = sc != null;
            if (sc == null) { d["means"] = "SuperController is null -- VaM is not up yet"; return d; }

            var fb = sc.fileBrowserUI;
            d["fileBrowserUIPresent"].AsBool = fb != null;
            if (fb == null)
            {
                d["means"] = "SuperController.fileBrowserUI is NULL: VaM never wired a desktop file "
                    + "browser in this configuration, so nothing can open one";
                return d;
            }

            d["componentObjectActive"].AsBool = fb.gameObject != null
                && fb.gameObject.activeInHierarchy;
            d["windowPresent"].AsBool = fb.window != null;
            d["windowActiveSelf"].AsBool = fb.window != null && fb.window.activeSelf;
            d["windowActiveInHierarchy"].AsBool = fb.window != null && fb.window.activeInHierarchy;
            d["overlayPresent"].AsBool = fb.overlay != null;
            d["overlayActiveInHierarchy"].AsBool = fb.overlay != null
                && fb.overlay.activeInHierarchy;
            d["currentPath"] = fb.CurrentPath ?? "";
            // G-023 review: the chain above is fileBrowserUI's; the other four are checked too.
            var others = new JSONClass();
            foreach (string field in FileBrowserFields)
            {
                var other = FileBrowserNamed(sc, field);
                others[field] = other == null ? "null"
                    : (IsBrowserOpen(other) ? "open" : "closed");
            }
            d["browsers"] = others;

            if (fb.window == null)
                d["means"] = "the browser exists but its `window` child is null -- ShowInternal "
                    + "activates `window`, so there is nothing for it to activate";
            else if (fb.window.activeSelf && !fb.window.activeInHierarchy)
                d["means"] = "the window is active BUT AN ANCESTOR IS NOT, so it cannot be seen: "
                    + "Show() ran and something above it in the hierarchy is switched off";
            else if (!fb.window.activeSelf)
                d["means"] = "the window is inactive -- Show() either never ran or was undone";
            else
                d["means"] = "the window is active and visible; a dialog IS open";
            return d;
        }

        /// <summary>G-023 review: VaM has FIVE FileBrowser instances (probe_api.ps1 -Type
        /// SuperController), and reading only fileBrowserUI missed most of the dialogs plugins
        /// open: GetMediaPathDialog (Embody's "Load Profile...") drives mediaFileBrowserUI, and
        /// GetDirectoryPathDialog drives directoryBrowserUI. Names are the real field names.
        /// </summary>
        static readonly string[] FileBrowserFields =
        {
            "fileBrowserUI", "mediaFileBrowserUI", "directoryBrowserUI", "fileBrowserWorldUI",
            "templatesFileBrowserWorldUI",
        };

        static uFileBrowser.FileBrowser FileBrowserNamed(SuperController sc, string field)
        {
            switch (field)
            {
                case "fileBrowserUI": return sc.fileBrowserUI;
                case "mediaFileBrowserUI": return sc.mediaFileBrowserUI;
                case "directoryBrowserUI": return sc.directoryBrowserUI;
                case "fileBrowserWorldUI": return sc.fileBrowserWorldUI;
                case "templatesFileBrowserWorldUI": return sc.templatesFileBrowserWorldUI;
                default: return null;
            }
        }

        /// <summary>The real field name of the open browser, or null. Every reader (the modal
        /// block, get_state, `ui file`) goes through ActiveFileBrowser, so they cannot
        /// disagree.</summary>
        static string ActiveFileBrowserName()
        {
            var sc = SuperController.singleton;
            if (sc == null) return null;
            foreach (string field in FileBrowserFields)
                if (IsBrowserOpen(FileBrowserNamed(sc, field))) return field;
            return null;
        }

        static uFileBrowser.FileBrowser ActiveFileBrowser()
        {
            string field = ActiveFileBrowserName();
            return field == null ? null : FileBrowserNamed(SuperController.singleton, field);
        }

        static bool IsBrowserOpen(uFileBrowser.FileBrowser fb)
        {
            if (fb == null) return false;

            // TEST THE `window`, NOT THE COMPONENT'S OWN GameObject.
            //
            // MEASURED 2026-08-21, after two live runs failed to see a dialog that may well have
            // been open the whole time. `FileBrowser.ShowInternal(bool)`'s IL ends with
            // `overlay.SetActive(...)` then `window.SetActive(...)`, and NEVER touches the
            // FileBrowser component's own gameObject. So the thing we were checking is not the
            // thing `Show()` changes: it reflects whatever the object happened to be, and a
            // genuinely open dialog could read as closed.
            //
            // `Hide()` deactivates the same two objects, so `window` is the honest signal in both
            // directions. `overlay` is not required -- VaM leaves it null in some configurations,
            // per its own `op_Implicit` null-guard before setting it in ShowInternal.
            var window = fb.window;
            return window != null && window.activeInHierarchy;
        }

        JSONNode UiFileGoto(JSONNode args, uFileBrowser.FileBrowser fb)
        {
            string path = args["path"].Value;
            if (string.IsNullOrEmpty(path))
                return Err("bad_request", "mode 'goto' requires 'path'");

            // Real signature confirmed via probe_api.ps1 (Cecil, not guessed):
            // GotoDirectory(String,String,Boolean,Boolean) -- (path, packageFilter, useFlatten,
            // includeRegularDirsInFlatten). null/false/false is VaM's own plain-directory
            // navigation; the package-filter/flatten parameters exist for the Hub-package browse
            // mode, which 'ui file goto' never sets.
            fb.GotoDirectory(path, null, false, false);

            // VERIFY BY EFFECT, not the absence of a thrown exception. Per the real IL
            // (dump_method_il.ps1 -Type uFileBrowser.FileBrowser -Method GotoDirectory), a path
            // VaM's FileManager does not recognise LOGS AN ERROR AND SILENTLY RESETS CurrentPath to
            // empty rather than throwing or refusing the call -- the exact "silently clamped value
            // returned as fact" shape UiSetSlider's clamp note already guards against, one call
            // away from becoming a caller believing it is looking at directory X while VaM is still
            // sitting wherever it was before.
            //
            // FINAL REVIEW I5: THAT IS NOT THE ONLY WAY THIS READ-BACK CAN DISAGREE, and the old
            // refusal text named only the one. The SAME IL dump's very FIRST instructions are
            // `ldfld gotoDirectoryHandler / brfalse.s / callvirt GotoDirectoryHandler::Invoke / ret`
            // -- when a plugin has registered a handler, VaM DELEGATES AND RETURNS WITHOUT EVER
            // WRITING `currentPath`. So the read-back below compares against the PRE-CALL path and
            // reports a mismatch even on a navigation that succeeded inside the hook. This is the
            // same hook class as the `showHandler` early-return that made the live `goto` check
            // FAIL, so the refusal now names it as a possibility rather than asserting the one cause
            // it cannot actually distinguish.
            string actual = fb.CurrentPath ?? "";
            bool navigated = actual == path;

            if (!navigated)
            {
                // AN ERROR, not a soft note: unlike a slider clamp (still lands somewhere inside the
                // valid range, so the requested INTENT partially succeeded), "go to X" that did not
                // go to X did not partially succeed at all -- the browser is still wherever it was.
                // This is the same "the call was accepted, VaM declined the effect" shape
                // NoEffectErr already treats as readback_mismatch for a chooser/colour param that
                // silently ignores an out-of-list value, so it gets the same category: a caller (or
                // a later 'select' in the same session) proceeding on the belief this landed would
                // be acting on the wrong directory, which is worse than a refusal that stops here.
                string note = "requested '" + path + "' did not land -- the browser's directory "
                    + "reads '" + actual + "' instead (nothing was thrown). TWO CAUSES ARE "
                    + "POSSIBLE AND THIS CANNOT TELL THEM APART: either VaM's FileManager does not "
                    + "recognise the path, in which case GotoDirectory logs an error and silently "
                    + "resets CurrentPath to empty (an empty reading above points here); or a "
                    + "plugin has hooked gotoDirectoryHandler, in which case VaM delegates to it "
                    + "and RETURNS WITHOUT UPDATING CurrentPath at all, so the navigation may well "
                    + "have succeeded inside the hook and this read-back cannot confirm it either "
                    + "way (an UNCHANGED, non-empty reading points here). Check VaM's log for "
                    + "\"Directory doesn't exist\" to separate the two";
                var failContent = new JSONClass();
                failContent["path"] = path;
                failContent["currentPath"] = actual;
                failContent["navigated"] = BoolNode(false);
                failContent["note"] = note;
                return Err("readback_mismatch", "goto " + note, failContent);
            }

            var content = new JSONClass();
            content["path"] = path;
            content["currentPath"] = actual;
            content["navigated"] = BoolNode(true);
            return Ok(content);
        }

        /// <summary>
        /// `select`: DESTRUCTIVE BY THE ACTION ITSELF, not by a label check. Task 6's
        /// <see cref="UiLooksDestructive"/> matches a widget's LABEL against a word list
        /// (delete/remove/overwrite/...), which works for an ordinary button because the author
        /// wrote the word. A file dialog's own confirm control carries no such guarantee -- the same
        /// `SelectButtonClicked()` call sits behind a button labelled "Select", "Save", "Load" or
        /// "Open" depending on who opened the dialog and why, and a SAVE dialog's confirm OVERWRITES
        /// whatever is at `SelectedPath`. A label check would miss exactly the case that matters
        /// most (a plain "Select" on a save dialog), so this gates the ACTION unconditionally
        /// instead, reusing the SAME `_TruthyOr(args["confirm"], false)` check Task 6 already built
        /// rather than a second, possibly-drifting copy of it.
        /// </summary>
        JSONNode UiFileSelect(JSONNode args, uFileBrowser.FileBrowser fb)
        {
            if (!_TruthyOr(args["confirm"], false))
                return Err("confirm_required",
                    "mode 'select' confirms VaM's file dialog, which can OVERWRITE (a "
                    + "save dialog) or discard unsaved state (a load dialog) regardless of what its "
                    + "own button is labelled -- resend with confirm: true to proceed (nothing was "
                    + "clicked)");

            string selected = fb.SelectedPath ?? "";
            string current = fb.CurrentPath ?? "";

            // G-023: A SAVE DIALOG CONFIRMS THE TYPED NAME, NOT THE SELECTION. SelectButtonClicked's
            // IL checks `!selectOnClick && fileEntryField != null` FIRST: then a non-empty name field
            // means `currentPath + slash + text`, an empty one on a directory dialog means
            // `currentPath`, and an empty one otherwise means NOTHING HAPPENS -- even when a file is
            // selected. Only when that first test fails does the selection branch below apply.
            if (UiFileTakesTypedName(fb))
            {
                string typed = fb.fileEntryField.text ?? "";
                string target;
                if (typed.Length > 0) target = UiFileTypedTarget(fb);
                else if (fb.selectDirectory) target = current;
                else
                    return Err("precondition_failed",
                        "mode 'select' refused -- this is a SAVE dialog (VaM confirms "
                        + "the typed file name, not the selection) and its name field is empty, "
                        + "so VaM's own select would do nothing. Type a name with 'name', or "
                        + "'pick' an existing file to overwrite it; nothing was clicked.");

                // The COMBINED target, not just the directory: a name a human or plugin typed is
                // not validated by `name`, and `..\..\BepInEx\x` in a Saves directory is outside.
                JSONNode typedErr = UiFileScopeError(args, "target (CurrentPath + typed name)",
                    "targetPath", target, true, false);
                if (typedErr != null) return typedErr;
                if (current.Length > 0)
                {
                    typedErr = UiFileScopeError(args, "CurrentPath", "currentPath", current, true,
                        true);
                    if (typedErr != null) return typedErr;
                }

                fb.SelectButtonClicked();

                var typedContent = new JSONClass();
                typedContent["targetPath"] = target;
                typedContent["currentPath"] = current;
                typedContent["browserClosed"] = BoolNode(ActiveFileBrowser() == null);
                return Ok(typedContent);
            }

            // FINAL REVIEW I6. `ok: true, selectedPath: ""` was a NO-OP REPORTED AS SUCCESS on the
            // one irreversible call in this whole surface. Per the real IL
            // (`dump_method_il.ps1 -Type uFileBrowser.FileBrowser -Method get_SelectedPath`),
            // SelectedPath is the CURRENTLY SELECTED FileEntry's fullPath, or null when nothing is
            // selected -- so an empty one means the caller confirmed a dialog with no chosen file
            // and this op has no idea what, if anything, VaM did with it. Refused BEFORE the click.
            //
            // G-023: the typed-name branch this comment used to call unreachable is handled
            // ABOVE (UiFileTakesTypedName); from here on it is VaM's selection branch only.
            if (selected.Length == 0)
                return Err("precondition_failed",
                    "mode 'select' has nothing selected -- the dialog's SelectedPath is "
                    + "empty, so confirming it now would fire VaM's select handler with no chosen "
                    + "file and this op could not tell you what it did. Choose a file first ('ui "
                    + "file goto' its directory, then 'ui file pick' it by name); nothing was "
                    + "clicked.");

            // FINAL REVIEW C1 -- THE WRITE THIS SURFACE WAS SCOPED BY NOTHING.
            // The hub added `vam_core_ui_file` to `_PATH_SCOPED`, but `_scope_path` short-circuits
            // on a MISSING `path` key, and `select` takes no `path` -- so the scope check never ran
            // on the one call that WRITES. A dialog already sitting outside Saves (a plugin opened
            // it there, or a human navigated there) could be confirmed straight through, with
            // `WriteScope` never invoked anywhere in the sequence. This was the only path-bearing
            // writer in the repo with no bridge-side guard; `save_scene`, `overwrite_scene` and
            // `restore` all call `ResolveUnderSaves` here. Now so does this.
            //
            // BOTH paths are checked, not just SelectedPath, because the IL shows BOTH can become
            // the write target: the selected entry's own fullPath in the ordinary branch, and
            // `currentPath + slash + <typed name>` in the save-with-a-typed-filename branch. Since
            // refusal audit phase 3 the hub lets `goto` open any folder in the install, but holds a
            // goto INTO Saves to its WriteScope (no hub folder, no excluded tree, no junction out),
            // so a dialog the agent navigated into Saves is somewhere a typed save may go without a
            // `target`. This is the check positioned where `SelectedPath`/`CurrentPath` are readable.
            //
            // P4-27 ITEM 5 -- FOR `select`, THIS IS THE SOLE GATE, NOT DEFENCE IN DEPTH. Every other
            // path-bearing writer in this repo (`save_scene`, `overwrite_scene`, `restore`) is
            // scoped TWICE: the hub's Python `WriteScope` (which uses
            // `Path.resolve()`, and DOES follow symlinks/junctions) runs first as the outer layer,
            // and `ResolveUnderSaves` here is the inner, lexical-only backstop for the case the hub
            // is bypassed entirely. `select` has no hub-side scope to compose with -- C1 above is
            // exactly why: it carries no `path` key, so the hub's `_scope_path` check never even
            // runs for this call. So `ResolveUnderSaves`'s own documented limit (it is
            // `Path.GetFullPath`-based, does NOT resolve symlinks or directory junctions -- see its
            // definition in CaptureOps.cs) is not backstopped by anything else here: a junction
            // planted under `Saves/` pointing OUTSIDE it (e.g. `Saves\evil_link -> C:\Windows`) would
            // pass this check and be followed by the OS at the moment `SelectButtonClicked()` writes
            // or overwrites through it. NOT FIXED HERE: .NET 3.5 has no realpath equivalent, and
            // hand-rolling reparse-point resolution to close this one path is exactly how a WORSE bug
            // gets introduced while closing a narrower one -- see this method's own header comment on
            // the project's wrap-don't-reimplement rule. CHECKED FOR A HELPER TO WRAP: VaM's own
            // `MVR.FileManagement.FileManager.GetFullPath(string)` looked promising by name but its
            // IL (dump_method_il.ps1 -Type MVR.FileManagement.FileManager -Method GetFullPath) is a
            // regex strip of a `file:///` prefix followed by a bare `System.IO.Path.GetFullPath` call
            // -- the SAME lexical-only mechanism as here, not a filesystem-aware resolver. No helper
            // that actually follows reparse points was found on this type. If one turns up on another
            // `MVR.FileManagement` type later, that is the thing to wrap, not a hand-rolled walk.
            // G-025: confirming an EXISTING file inside a package is a READ (VaM cannot write in a
            // .var), so a package address passes here -- unlike the typed target above.
            JSONNode selErr = UiFileScopeError(args, "SelectedPath", "selectedPath", selected,
                false, false);
            if (selErr != null) return selErr;
            // A dialog can legitimately sit at "" before any navigation. G-025 review I1: this is
            // the SELECTION branch (the typed-name branch returned above), so a dialog sitting
            // inside a package -- where `shortcut` leaves it -- is a read here.
            if (current.Length > 0)
            {
                selErr = UiFileScopeError(args, "CurrentPath", "currentPath", current, false, true);
                if (selErr != null) return selErr;
            }

            fb.SelectButtonClicked();

            var content = new JSONClass();
            content["selectedPath"] = selected;
            content["targetPath"] = selected;
            content["currentPath"] = current;
            // FINAL REVIEW I6, second half: report what actually happened. VaM's own
            // `SelectButtonClicked` calls `Hide()` on the branches where `_keepOpen` is false, so a
            // dialog that is STILL open afterwards means the click did not complete the flow the
            // caller expected -- which is worth knowing on an irreversible call. Read through the
            // SAME `ActiveFileBrowser()` test every other check in this file uses, so it cannot
            // disagree with the `modal.fileBrowserOpen` AttachModal puts on this very reply.
            content["browserClosed"] = BoolNode(ActiveFileBrowser() == null);
            return Ok(content);
        }

        /// <summary>Why confirming `path` (the dialog's `which`) may not go ahead, or null: the
        /// one scope rule for select and a confirming pick (refusal audit phase 3, D-053, #25).
        /// Inside Saves, or a package's file (a read: VaM cannot write in a .var), it goes ahead.
        /// Elsewhere in the install it goes ahead when the caller names the file as `target`:
        /// the user's client shows that argument in its prompt, so the person sees which file a
        /// load reads or a save overwrites (VaM keeps presets under Custom/, and plugins open
        /// their dialogs there). A WRITE -- a save dialog's typed target -- must also stay in
        /// Saves or Custom: a save into AddonPackages, BepInEx or VaM_Data corrupts what VaM
        /// loads. Outside the install is refused. A DIRECTORY (`directory`) needs no target: it
        /// is where a file lands, and that file is checked on its own.</summary>
        JSONNode UiFileScopeError(JSONNode args, string which, string key, string path, bool writes,
            bool directory)
        {
            string full = ResolveUnderVamRoot(path);
            // Saves/vam_mcp is the hub's own folder (checkpoints that restore loads, install records
            // that uninstall acts on): not "inside Saves" for a dialog, and never a save target
            // (review of phase 3, I1).
            bool hubOwned = full != null && InHubFolder(full);
            if (!hubOwned && ResolveUnderSaves(path) != null) return null;
            if (!writes && IsPackageAddress(path, directory)) return null;
            // (A save into the hub's folder fails here too: it is not under Custom.)
            if (full == null || (writes && !UnderCustom(full)))
                return UiFileOutOfScope(which, key, path, writes);
            if (directory) return null;
            string target = args["target"] != null ? (args["target"].Value ?? "") : "";
            // The prompt must show the file, not a path that only resolves to it (review minor 4).
            bool climbs = false;
            foreach (string seg in target.Replace('\\', '/').Split('/'))
                if (seg.Trim().TrimEnd('.').Length == 0 && seg.IndexOf('.') >= 0) climbs = true;
            string named = target.Length > 0 && !climbs ? ResolveUnderVamRoot(target) : null;
            if (named != null && string.Equals(named, full, StringComparison.OrdinalIgnoreCase))
                return null;
            var content = new JSONClass();
            content[key] = path;
            return Err("confirm_required",
                "the dialog's " + which + " is '" + path + "', outside Saves/; "
                + (writes ? "confirming it WRITES that file"
                    : "confirming it loads that file, or overwrites it if a plugin opened this "
                        + "dialog to save")
                + ". Resend with target: '" + path + "' so your client shows which file before it "
                + "runs. Nothing was clicked.",
                content);
        }

        /// <summary>Whether the install-resolved `full` is in Saves/vam_mcp, the hub's own folder
        /// (a trailing dot or space is dropped, as Windows drops it).</summary>
        bool InHubFolder(string full)
        {
            string saves = System.IO.Path.Combine(VamRoot(), "Saves");
            if (!full.StartsWith(saves + System.IO.Path.DirectorySeparatorChar,
                                 StringComparison.OrdinalIgnoreCase)) return false;
            string first = full.Substring(saves.Length + 1).Split(
                System.IO.Path.DirectorySeparatorChar, System.IO.Path.AltDirectorySeparatorChar)[0];
            return first.TrimEnd('.', ' ').Equals("vam_mcp", StringComparison.OrdinalIgnoreCase);
        }

        /// <summary>Whether the install-resolved `full` is under the install's Custom/ folder.</summary>
        bool UnderCustom(string full)
        {
            string custom = System.IO.Path.Combine(VamRoot(), "Custom");
            return full.StartsWith(custom + System.IO.Path.DirectorySeparatorChar,
                StringComparison.OrdinalIgnoreCase);
        }

        /// <summary>The refusal for a confirm `UiFileScopeError` cannot allow.</summary>
        JSONNode UiFileOutOfScope(string which, string key, string path, bool writes)
        {
            var content = new JSONClass();
            content[key] = path;
            return Err("permission_denied",
                "refused -- the dialog's " + which + " is '" + path + "', "
                + (writes
                    ? "and a save there would write outside Saves/ and Custom/, into files VaM "
                        + "itself loads (AddonPackages, BepInEx, VaM_Data) or outside the install"
                    : "outside the VaM install; VaM's own dialogs read inside its folder")
                + ". Nothing was clicked. 'ui file goto' a folder under Saves/ or Custom/ first.",
                content);
        }

        // ---------------------------------------------------------------------------------------
        // G-023: cancel / name / pick
        // ---------------------------------------------------------------------------------------

        /// <summary>VaM's own complete per-directory file list (private; see the header and
        /// source_lint's allowlist entry). Null on a build without it -- `pick` then refuses.
        /// </summary>
        static readonly FieldInfo CachedFilesField = typeof(uFileBrowser.FileBrowser).GetField("cachedFiles", BindingFlags.Instance | BindingFlags.NonPublic);
        //: G-023 review #6: the rows the dialog actually SHOWS (IL: SyncDisplayed adds each shown row,
        //: HideButton removes one; paging adds only the current page). Private, like cachedFiles.
        static readonly FieldInfo DisplayedFilesField = typeof(uFileBrowser.FileBrowser).GetField("displayedFileButtons", BindingFlags.Instance | BindingFlags.NonPublic);

        /// <summary>The first test of SelectButtonClicked's IL: when it holds, VaM confirms the
        /// TYPED name (a save dialog); otherwise it confirms the selected file.</summary>
        static bool UiFileTakesTypedName(uFileBrowser.FileBrowser fb)
        {
            return !fb.selectOnClick && fb.fileEntryField != null;
        }

        /// <summary>Where a save dialog writes: `currentPath + slash + text` in VaM's IL. VaM's
        /// private `slash` is Path.DirectorySeparatorChar (set in Awake, G-023 review), so this is
        /// the exact string the opener receives.</summary>
        static string UiFileTypedTarget(uFileBrowser.FileBrowser fb)
        {
            return (fb.CurrentPath ?? "") + System.IO.Path.DirectorySeparatorChar
                + (fb.fileEntryField.text ?? "");
        }

        /// <summary>`cancel`: VaM's own CancelButtonClicked. Not gated: its IL hides the dialog
        /// and answers the opener with "" (no choice); it never writes.</summary>
        JSONNode UiFileCancel(uFileBrowser.FileBrowser fb)
        {
            // CancelButtonClicked's IL is `if (canCancel) { Hide(); callback(""); }` and nothing
            // else, so on an un-cancellable dialog the press is a silent no-op. Refuse instead.
            if (!fb.canCancel)
                return Err("precondition_failed",
                    "mode 'cancel' refused -- this dialog's opener set canCancel=false, "
                    + "and VaM's own Cancel does nothing then, so the press would be a silent "
                    + "no-op. Finish the dialog with 'select' or 'pick' instead; nothing was "
                    + "pressed.");

            fb.CancelButtonClicked();

            var content = new JSONClass();
            content["cancelled"] = BoolNode(true);
            // Read back, never assumed: the opener's callback runs AFTER Hide() and can show the
            // dialog again.
            content["browserClosed"] = BoolNode(ActiveFileBrowser() == null);
            return Ok(content);
        }

        /// <summary>Why `name` is not a plain file name, or null when it is. VaM writes
        /// `currentPath + slash + name`, so a separator or `..` would walk out of the directory.
        /// </summary>
        static string UiFileBadName(string name)
        {
            if (name == "." || name == "..") return "it is '" + name + "', a directory reference";
            if (name.IndexOfAny(new[] { '/', '\\' }) >= 0) return "it contains a path separator";
            if (name.IndexOfAny(new[] { ':', '*', '?', '"', '<', '>', '|' }) >= 0
                || name.IndexOfAny(System.IO.Path.GetInvalidFileNameChars()) >= 0)
                return "it contains a character Windows does not allow in a file name";
            return null;
        }

        /// <summary>`name`: type a file name into a SAVE dialog's name field (VaM's own
        /// `fileEntryField`). Confirms nothing; `select` does that, scoped.</summary>
        JSONNode UiFileName(JSONNode args, uFileBrowser.FileBrowser fb)
        {
            string name = args["name"].Value;
            if (string.IsNullOrEmpty(name))
                return Err("bad_request", "mode 'name' requires 'name' (a file name)");
            string bad = UiFileBadName(name);
            if (bad != null)
                return Err("bad_request",
                    "mode 'name' refused '" + name + "' -- " + bad + ". It is a file "
                    + "NAME in the dialog's current directory; use 'goto' to change directory. "
                    + "Nothing was typed.");
            if (!UiFileTakesTypedName(fb))
                return Err("precondition_failed",
                    "mode 'name' refused -- this dialog takes no typed name: VaM's own "
                    + "select reads the name field only on a SAVE dialog (one that is not "
                    + "select-on-click and has a name field). Choose a file with 'pick' instead; "
                    + "nothing was typed.");

            string previous = fb.fileEntryField.text;
            fb.fileEntryField.text = name;
            string actual = fb.fileEntryField.text ?? "";

            var content = new JSONClass();
            content["name"] = actual;
            content["currentPath"] = fb.CurrentPath ?? "";
            content["targetPath"] = UiFileTypedTarget(fb);
            if (actual != name)
            {
                // Put the old text back: a later select would otherwise save under the altered
                // name (Unity truncates to characterLimit and applies its content type).
                fb.fileEntryField.text = previous;
                return Err("readback_mismatch",
                    "mode 'name' typed '" + name + "' but the field read '" + actual
                    + "', so the previous text was put back", content);
            }
            return Ok(content);
        }

        static string UiFileFileName(string path)
        {
            int cut = path.LastIndexOfAny(new[] { '/', '\\' });
            return cut < 0 ? path : path.Substring(cut + 1);
        }

        /// <summary>A dialog path in ONE form: '/' separators, no trailing '/', and a package
        /// folder as "Creator.Package.Version:/...". G-025 reopened (live, 2026-11-15): after a
        /// package shortcut VaM's CurrentPath reads "AddonPackages/X.var:/Saves/..." while its file
        /// buttons carry "X:/Saves/..." -- the same folder in VaM's two package forms. Only a
        /// .var directly in AddonPackages/ or AllPackages/ (IsPackageHead's exact rule) whose
        /// name is itself a valid package id is rewritten -- never "C.var" into drive "C:"
        /// (review I2). AddonPackages/X.var and AllPackages/X.var are deliberately one folder:
        /// the same package id. The ':/' is found BEFORE the trailing '/' is trimmed, so a
        /// package ROOT ("X.var:/") is rewritten too (review I1).</summary>
        static string UiFileCanonical(string path)
        {
            string p = (path ?? "").Replace('\\', '/');
            int sep = p.IndexOf(":/", StringComparison.Ordinal);
            if (sep > 0)
            {
                string head = p.Substring(0, sep);
                int slash = head.LastIndexOf('/');
                if (slash >= 0 && IsPackageHead(head)
                    && head.EndsWith(".var", StringComparison.OrdinalIgnoreCase))
                {
                    string id = head.Substring(slash + 1, head.Length - slash - 1 - 4);
                    if (IsPackageHead(id)) p = id + p.Substring(sep);
                }
            }
            return p.TrimEnd('/');
        }

        static string UiFileDirKey(string path)
        {
            return UiFileCanonical(path).ToLowerInvariant();
        }

        /// <summary>Whether `dir` is `current` or a folder beneath it (flatten mode), compared the
        /// way UiFileDirKey compares two directories.</summary>
        static bool UiFileDirIsUnder(string dir, string current)
        {
            string d = UiFileDirKey(dir), c = UiFileDirKey(current);
            if (d == c) return true;
            if (c.Length == 0) return false;
            return d.Length > c.Length && d.StartsWith(c, StringComparison.Ordinal)
                && d[c.Length] == '/';   // UiFileDirKey already turned backslashes into '/'
        }

        /// <summary>A file's path relative to `current` with '/' separators ("sub/A.json"), or its
        /// bare name when it is not beneath `current`. Review M7: in flatten mode two subfolders
        /// can hold files of the same name, and this is what tells them apart.</summary>
        static string UiFileRelativeTo(string fullPath, string current)
        {
            string f = UiFileCanonical(fullPath);
            string c = UiFileCanonical(current);
            if (c.Length > 0 && f.Length > c.Length + 1
                && f.StartsWith(c + "/", StringComparison.OrdinalIgnoreCase))
                return f.Substring(c.Length + 1);
            return UiFileFileName(fullPath ?? "");
        }

        /// <summary>`pick`: click ONE named file through VaM's own OnFileClick. On a
        /// select-on-click dialog that click IS the confirm (SelectFile ends in
        /// SelectButtonClicked), so it then carries select's gate: confirm + scope.</summary>
        JSONNode UiFilePick(JSONNode args, uFileBrowser.FileBrowser fb)
        {
            string name = args["name"].Value;
            if (string.IsNullOrEmpty(name))
                return Err("bad_request",
                    "mode 'pick' requires 'name' (a file in the current directory)");

            var files = CachedFilesField == null
                ? null
                : CachedFilesField.GetValue(fb) as List<uFileBrowser.FileBrowser.FileAndDirInfo>;
            if (files == null)
                return Err("precondition_failed",
                    "mode 'pick' cannot read VaM's file list (FileBrowser.cachedFiles is "
                    + "missing or empty-typed on this VaM build); nothing was clicked.");

            // G-023 review #6: only rows the dialog SHOWS can be picked -- what a human could
            // click. cachedFiles also holds hidden, filtered-out and other-page files.
            var displayed = DisplayedFilesField == null
                ? null
                : DisplayedFilesField.GetValue(fb) as HashSet<uFileBrowser.FileButton>;
            if (displayed == null)
                return Err("precondition_failed",
                    "mode 'pick' cannot read which files VaM's dialog is showing "
                    + "(FileBrowser.displayedFileButtons is missing on this VaM build); nothing was "
                    + "clicked.");

            // The file NAME first: exact case, then (#12, Windows names are case-insensitive) any
            // case; the displayed label only if no file name matched, so a label VaM shortened
            // (hideExtension) can still be used when it is unambiguous.
            var byName = new List<uFileBrowser.FileButton>();
            var byNameAnyCase = new List<uFileBrowser.FileButton>();
            var byLabel = new List<uFileBrowser.FileButton>();
            var names = new List<string>();
            bool hiddenMatch = false;
            string currentDir = fb.CurrentPath ?? "";
            // Review M7: a name with a folder in it is a path RELATIVE to the current folder.
            bool byRelative = name.IndexOf('/') >= 0 || name.IndexOf('\\') >= 0;
            string wanted = name.Replace('\\', '/');
            foreach (var info in files)
            {
                var b = info == null ? null : info.button;
                if (b == null || b.isDir) continue;
                string fileName = byRelative
                    ? UiFileRelativeTo(b.fullPath ?? "", currentDir)
                    : UiFileFileName(b.fullPath ?? "");
                if (!displayed.Contains(b))
                {
                    if (string.Equals(fileName, wanted, StringComparison.OrdinalIgnoreCase)
                        || b.text == name)
                        hiddenMatch = true;
                    continue;
                }
                names.Add(fileName);
                if (fileName == wanted) byName.Add(b);
                else if (string.Equals(fileName, wanted, StringComparison.OrdinalIgnoreCase))
                    byNameAnyCase.Add(b);
                else if (!byRelative && b.text == name) byLabel.Add(b);
            }
            string current = fb.CurrentPath ?? "";
            var matches = byName.Count > 0 ? byName
                : byNameAnyCase.Count > 0 ? byNameAnyCase : byLabel;
            if (matches.Count == 0 && hiddenMatch)
                return Err("not_found",
                    "mode 'pick' -- '" + name + "' is in '" + current + "' but the "
                    + "dialog is not showing it (hidden, filtered out, or on another page), so a "
                    + "user could not click it either; nothing was clicked.");
            if (matches.Count == 0)
            {
                int shown = names.Count < 20 ? names.Count : 20;
                string listed = string.Join(", ", names.GetRange(0, shown).ToArray());
                return Err("not_found",
                    "mode 'pick' found no file named '" + name + "' in '" + current
                    + "' (" + names.Count + " files" + (shown < names.Count ? ", first 20" : "")
                    + ": " + listed + "); nothing was clicked.");
            }
            if (matches.Count > 1)
            {
                var both = new List<string>();
                foreach (var m in matches) both.Add(UiFileRelativeTo(m.fullPath ?? "", current));
                return Err("bad_request",
                    "mode 'pick' -- '" + name + "' matches " + matches.Count
                    + " files (" + string.Join(", ", both.ToArray()) + "); pick by one of those "
                    + "names (a path relative to '" + current + "'). Nothing was clicked.");
            }

            var target = matches[0];
            string path = target.fullPath ?? "";
            int cut = path.LastIndexOfAny(new[] { '/', '\\' });
            string dir = cut < 0 ? "" : path.Substring(0, cut);
            // VaM rebuilds the list synchronously in GotoDirectory (IL), so the list and
            // CurrentPath disagree only when a third-party gotoDirectoryHandler took the navigation
            // over. G-023 review #7: flatten mode lists files from SUBFOLDERS of the current
            // directory, so those pass; anything else outside it is refused.
            if (!UiFileDirIsUnder(dir, current))
                return Err("precondition_failed",
                    "mode 'pick' refused -- VaM's file list is for '" + dir + "', not "
                    + "the dialog's current directory '" + current + "' (a third-party navigation "
                    + "hook moved the dialog without VaM's own list). Nothing was clicked; "
                    + (IsPackageAddress(current, true)
                        ? "press the package's 'shortcut' again (goto cannot reach a package) "
                        : "'goto' the directory again ")
                    + "and retry.");

            bool confirms = fb.selectOnClick;
            if (confirms)
            {
                if (!_TruthyOr(args["confirm"], false))
                    return Err("confirm_required",
                        "mode 'pick' on this dialog CONFIRMS it -- VaM's selectOnClick "
                        + "makes a file click load or save straight away, like 'select'. Resend "
                        + "with confirm: true to proceed; nothing was clicked.");
                // The picked file's OWN path is the target. CurrentPath needs no second check here:
                // the guard above already made this file's folder the current one or beneath it.
                // G-025: an existing file inside a package is a READ; see IsPackageAddress.
                JSONNode pickErr = UiFileScopeError(args, "picked file", "pickedPath", path, false,
                    false);
                if (pickErr != null) return pickErr;
            }

            fb.OnFileClick(target);

            bool closed = ActiveFileBrowser() == null;
            string selectedAfter = fb.SelectedPath ?? "";
            var content = new JSONClass();
            content["pickedPath"] = path;
            content["selectedPath"] = selectedAfter;
            content["currentPath"] = current;
            // G-023 review: READ BACK, not copied from selectOnClick. VaM's confirm hides the
            // dialog (or, with keepOpen, leaves this file selected); SelectFile can also return at
            // once (a file on a folder-picking dialog), and then nothing was confirmed.
            bool confirmed = confirms && (closed || selectedAfter == path);
            content["confirmed"] = BoolNode(confirmed);
            content["browserClosed"] = BoolNode(closed);
            if (fb.fileEntryField != null) content["name"] = fb.fileEntryField.text ?? "";
            // Verify by effect where the effect is readable: a plain pick must leave the file
            // selected. (After a confirm VaM's Hide() clears the selection, so there it is the
            // closed dialog that is reported.)
            if (confirms && !confirmed)
                return Err("readback_mismatch",
                    "mode 'pick' clicked '" + path + "' on a dialog where a click "
                    + "confirms, but the dialog is still open and nothing is selected, so VaM "
                    + "did not confirm it (a folder-picking dialog ignores a file click)", content);
            if (!confirms && selectedAfter != path)
                return Err("readback_mismatch",
                    "mode 'pick' clicked '" + path + "' but VaM's selection reads '"
                    + selectedAfter + "'", content);
            return Ok(content);
        }

        /// <summary>G-025: the dialog's shortcut buttons a human could press right now -- active
        /// ones only (a creator filter or search hides the rest).</summary>
        static List<uFileBrowser.ShortCutButton> OnScreenShortCuts(uFileBrowser.FileBrowser fb)
        {
            // G-025 review I3: PACKAGE shortcuts only. A favourite FOLDER could take the dialog
            // somewhere the hub's junction-aware scope never validated, and a later typed save would
            // land there; a package folder is read-only. Other folders: `goto` (hub-scoped).
            var found = new List<uFileBrowser.ShortCutButton>();
            foreach (var b in fb.GetComponentsInChildren<uFileBrowser.ShortCutButton>())
                if (!string.IsNullOrEmpty(b.package)) found.Add(b);
            return found;
        }

        /// <summary>G-025: press one of the dialog's own SHORTCUT buttons (a package, a favourite),
        /// found on screen by its text or package, through VaM's ShortCutButton.OnClick -- the same
        /// call a click makes (IL: OnShortCutClick(id) -> GotoDirectory(DeterminePathToGoTo(fullPath),
        /// packageFilter, flatten, ...)). This is how a dialog gets INTO a package: `goto` refuses
        /// a package address. Read back like `goto`: by where the dialog now is.</summary>
        JSONNode UiFileShortcut(JSONNode args, uFileBrowser.FileBrowser fb)
        {
            string name = args["shortcut"].Value;
            if (string.IsNullOrEmpty(name))
                return Err("bad_request",
                    "mode 'shortcut' requires 'shortcut' (its text or package, from "
                    + "mode 'state')");
            var onScreen = OnScreenShortCuts(fb);
            bool aFolder = false;
            foreach (var b in fb.GetComponentsInChildren<uFileBrowser.ShortCutButton>())
                if (string.IsNullOrEmpty(b.package) && b.text == name) aFolder = true;
            if (aFolder)
                return Err("bad_request",
                    "'" + name + "' is a FOLDER shortcut, not a package -- only package "
                    + "shortcuts are pressed here (a package is read-only); use mode 'goto' with "
                    + "its path, which the hub scope-checks; nothing was clicked");
            var matches = new List<uFileBrowser.ShortCutButton>();
            foreach (var b in onScreen)
                if (b.text == name || (!string.IsNullOrEmpty(b.package) && b.package == name))
                    matches.Add(b);
            if (matches.Count != 1)
            {
                var names = new JSONArray();
                int shown = 0;
                foreach (var b in onScreen)
                {
                    if (shown++ >= 40) break;
                    names.Add(new JSONData(string.IsNullOrEmpty(b.package) || b.package == b.text
                        ? (b.text ?? "") : (b.text ?? "") + " (" + b.package + ")"));
                }
                var listed = new JSONClass();
                listed["shortcuts"] = names;
                listed["total"].AsInt = onScreen.Count;
                return Err("bad_request", matches.Count == 0
                    ? "no shortcut on screen is named '" + name + "' (by text or package) "
                      + "-- 'shortcuts' lists those a human could press now; nothing was clicked"
                    : "shortcut '" + name + "' is ambiguous -- " + matches.Count
                      + " on-screen shortcuts match; nothing was clicked", listed);
            }

            uFileBrowser.ShortCutButton chosen = matches[0];
            string before = fb.CurrentPath ?? "";
            chosen.OnClick();
            string actual = fb.CurrentPath ?? "";
            // VaM may adjust the path it goes to (DeterminePathToGoTo), so "it moved, to somewhere
            // real" is the success read; "it moved nowhere" or "it emptied" is the failure, as for
            // goto (an unrecognised path, or a plugin's gotoDirectoryHandler that took it).
            bool navigated = actual.Length > 0 && (actual != before || actual == chosen.fullPath);
            var content = new JSONClass();
            content["shortcut"] = chosen.text ?? "";
            if (!string.IsNullOrEmpty(chosen.package)) content["package"] = chosen.package;
            // What the press ASKED for, so a caller can judge a navigation the read-back cannot
            // (a plugin's gotoDirectoryHandler, or VaM remapping the path in DeterminePathToGoTo).
            content["fullPath"] = chosen.fullPath ?? "";
            content["packageFilter"] = chosen.packageFilter ?? "";
            content["flatten"] = BoolNode(chosen.flatten);
            content["currentPath"] = actual;
            content["navigated"] = BoolNode(navigated);
            if (!navigated)
                return Err("readback_mismatch",
                    "shortcut '" + name + "' was pressed but the dialog reads '" + actual
                    + "' (it was '" + before + "') -- either VaM did not recognise its path (an "
                    + "empty reading) or a plugin's gotoDirectoryHandler took the navigation and VaM "
                    + "never updated CurrentPath (an unchanged reading); this cannot tell which",
                    content);
            return Ok(content);
        }

        /// <summary>G-025: a VaM PACKAGE address, and ONLY VaM's two forms (review I2):
        /// "Creator.Package.Version:/inner" (Version digits or "latest", every segment non-empty, no
        /// whitespace) or "AddonPackages|AllPackages/&lt;name&gt;.var:/inner" (one segment). The inner
        /// path is RELATIVE, has no ':' and no '..', and starts at a package content root ("Saves" or
        /// "Custom"). VaM cannot write inside a package, so confirming an existing file there is a
        /// read -- and nothing else (UNC, rooted, drive-relative, an absolute inner path) passes.
        /// `directory` accepts the package root itself (an empty inner path), for CurrentPath.</summary>
        static bool IsPackageAddress(string path, bool directory)
        {
            if (string.IsNullOrEmpty(path)) return false;
            string norm = path.Replace('\\', '/');
            int sep = norm.IndexOf(":/", StringComparison.Ordinal);
            if (sep <= 0) return false;
            return IsPackageHead(norm.Substring(0, sep))
                && IsPackageInner(norm.Substring(sep + 2), directory);
        }

        static bool IsPackageHead(string head)
        {
            foreach (string store in new[] { "AddonPackages/", "AllPackages/" })
            {
                if (!head.StartsWith(store, StringComparison.Ordinal)) continue;
                string file = head.Substring(store.Length);
                return file.Length > 4 && file.IndexOf('/') < 0 && file.IndexOf(':') < 0
                    && !HasWhitespace(file)
                    && file.EndsWith(".var", StringComparison.OrdinalIgnoreCase);
            }
            if (head.IndexOf('/') >= 0 || head.IndexOf(':') >= 0 || HasWhitespace(head)) return false;
            string[] parts = head.Split('.');
            if (parts.Length < 3) return false;
            foreach (string part in parts) if (part.Length == 0) return false;
            string version = parts[parts.Length - 1];
            if (version == "latest") return true;
            foreach (char c in version) if (c < '0' || c > '9') return false;
            return true;
        }

        static bool IsPackageInner(string inner, bool directory)
        {
            if (inner.Length == 0) return directory;
            if (inner[0] == '/' || inner.IndexOf(':') >= 0) return false;
            string[] parts = inner.Split('/');
            foreach (string part in parts) if (part == "..") return false;
            return string.Equals(parts[0], "Saves", StringComparison.OrdinalIgnoreCase)
                || string.Equals(parts[0], "Custom", StringComparison.OrdinalIgnoreCase);
        }

        static bool HasWhitespace(string s)
        {
            foreach (char c in s) if (char.IsWhiteSpace(c)) return true;
            return false;
        }

        JSONNode UiFileState(uFileBrowser.FileBrowser fb)
        {
            var content = new JSONClass();
            content["browser"] = ActiveFileBrowserName() ?? "";
            content["currentPath"] = fb.CurrentPath ?? "";
            content["selectedPath"] = fb.SelectedPath ?? "";
            // G-023 review: enough to know what `select` will do BEFORE confirming. VaM's Save
            // Scene dialog prefills a name, and select writes it.
            content["selectOnClick"] = BoolNode(fb.selectOnClick);
            content["selectDirectory"] = BoolNode(fb.selectDirectory);
            content["canCancel"] = BoolNode(fb.canCancel);
            // G-025: the dialog's shortcut buttons on screen (packages, favourites), for `shortcut`.
            var shortcuts = new JSONArray();
            foreach (var b in OnScreenShortCuts(fb))
            {
                var row = new JSONClass();
                row["text"] = b.text ?? "";
                if (!string.IsNullOrEmpty(b.package)) row["package"] = b.package;
                shortcuts.Add(row);
            }
            content["shortcuts"] = shortcuts;
            bool typed = UiFileTakesTypedName(fb);
            content["takesTypedName"] = BoolNode(typed);
            if (typed)
            {
                content["typedName"] = fb.fileEntryField.text ?? "";
                if ((fb.fileEntryField.text ?? "").Length > 0)
                    content["targetPath"] = UiFileTypedTarget(fb);
            }
            return Ok(content);
        }
    }
}
