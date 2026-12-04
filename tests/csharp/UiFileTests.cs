// `ui file` -- the TYPED FileBrowser adapter. FileBrowser has NO listing API and its rows are
// VIRTUALISED (only the visible ones exist as objects at all), so this drives the dialog by
// NAVIGATING and CONFIRMING rather than scraping rows -- choosing a file is the content index's
// job. Every test here proves one of the two things the design is organised around: a call into a
// CLOSED dialog is refused, never a silent no-op; and `select` (which can OVERWRITE) is gated
// unconditionally, not by trusting the dialog's own button label.
using System.Collections.Generic;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class UiFileTests
    {
        static JSONNode Act(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiFileOp(args);
        }

        [Fact]
        public void GotoDrivesVaMsOwnDirectoryNavigationRatherThanClickingRows()
        {
            // FileBrowser has NO listing API and its rows are VIRTUALISED -- only visible ones exist
            // as objects. Scraping them would return a fraction of the files and report it as the
            // whole list. Choosing a file is the content index's job; this only drives the dialog.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);

                JSONNode r = Act(w, Args.Of("mode", "goto",
                                            "path", "Saves/scene"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Saves/scene", fb.Stub_LastGotoDirectory);
                Assert.Equal("Saves/scene", r["content"]["currentPath"].Value);
                Assert.True(r["content"]["navigated"].AsBool);
            }
        }

        [Fact]
        public void GotoToAPathVaMDoesNotRecogniseIsRefusedAsAReadbackMismatchNotASilentSuccess()
        {
            // Per the real IL, GotoDirectory on a path FileManager.DirectoryExists rejects LOGS AN
            // ERROR AND SILENTLY RESETS CurrentPath to empty rather than throwing or refusing the
            // call -- so `ok: true` alone would tell a caller nothing. This is the same "the call
            // was accepted, VaM declined the effect" shape NoEffectErr already treats as
            // readback_mismatch for a chooser/colour param; goto gets the same treatment rather than
            // a soft note, because a failed navigation did not partially land anywhere useful.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_KnownDirectories = new HashSet<string> { "Saves/scene" };

                JSONNode r = Act(w, Args.Of("mode", "goto",
                                            "path", "Saves/does-not-exist"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.False(r["content"]["navigated"].AsBool);
                Assert.Equal("", r["content"]["currentPath"].Value);
                Assert.Equal(1, fb.Stub_GotoDirectoryCalls);
            }
        }

        [Fact]
        public void FileOpsAreREFUSEDWhenNoBrowserIsOpen()
        {
            // Otherwise the call silently does nothing and reports success -- the failure this
            // whole design is organised against.
            using (var w = new VamWorld())
            {
                JSONNode r = Act(w, Args.Of("mode", "goto", "path", "Saves/scene"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("no file browser", r["error"].Value.ToLowerInvariant());
            }
        }

        [Fact]
        public void FileOpsAreREFUSEDWhenTheBrowserWasOpenedThenClosed()
        {
            // `gameObject.activeInHierarchy` is the real criterion (the design spec's own
            // definition of "open"), not merely "a FileBrowser instance has ever been created" --
            // VaM reuses the SAME instance across opens/closes, so a stale, closed one must be
            // refused exactly like never having had one at all. Distinct from
            // FileOpsAreREFUSEDWhenNoBrowserIsOpen, where the instance is null outright: this one
            // exercises the OTHER half of ActiveFileBrowser's guard.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_ShowFileBrowser(true);
                w.Controller.Stub_ShowFileBrowser(false);

                JSONNode r = Act(w, Args.Of("mode", "state"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
            }
        }

        [Fact]
        public void SelectIsREFUSEDWithoutConfirmBecauseTheDialogsOwnButtonLabelCannotBeTrusted()
        {
            // `select` is destructive by the ACTION it is (a save dialog's confirm OVERWRITES),
            // not by a label check -- the same SelectButtonClicked() call sits behind a button that
            // could be labelled "Select"/"Load"/"Open", none of which Task 6's word list would
            // catch. So this reuses the SAME `_TruthyOr(confirm, false)` gate unconditionally,
            // rather than trying (and failing) to read the button's text.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("Saves/scene/Demo.json");

                JSONNode r = Act(w, Args.Of("mode", "select"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void SelectConfirmsTheDialogAndReportsTheChosenPathWhenConfirmed()
        {
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("Saves/scene/Demo.json");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_SelectClickedCount);
                Assert.Equal("Saves/scene/Demo.json", r["content"]["selectedPath"].Value);
            }
        }

        // --- FINAL REVIEW C1/I6: the WRITE was scoped by nothing, and verified by nothing ---------

        // Refusal audit phase 3 (D-053, #25): a dialog VaM opened reads and writes inside its own
        // folder, so a confirm anywhere in the install goes ahead -- outside Saves only when the
        // caller names the file as 'target', which the user's client shows in its prompt. A save
        // that would write outside Saves and Custom, and anything outside the install, stays
        // refused.
        [Fact]
        public void SelectOutsideSavesNeedsTheTargetNamedSoTheClientShowsIt()
        {
            // CRITICAL C1. The hub added `vam_core_ui_file` to `_PATH_SCOPED`, but `_scope_path`
            // short-circuits on a MISSING `path` key and `select` takes NO path -- so the scope
            // check never ran on the one call that WRITES. A dialog already sitting outside Saves
            // (a plugin opened it there, or a human navigated there) could be confirmed straight
            // through, and on a SAVE dialog that OVERWRITES, with WriteScope never invoked anywhere
            // in the sequence. This was the only path-bearing writer in the repo with no
            // bridge-side guard; save_scene/overwrite_scene/restore all call ResolveUnderSaves.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("Custom/Atom/Person/Appearance/Mia.vap");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Contains("Custom/Atom/Person/Appearance/Mia.vap", r["error"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);   // refused BEFORE the click
            }
        }

        [Theory]
        [InlineData("Custom/Atom/Person/Appearance/Mia.vap")]
        [InlineData("custom\\atom\\person\\appearance\\mia.vap")]
        public void SelectOutsideSavesGoesAheadWithTheTargetNamed(string target)
        {
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.GotoDirectory("Custom/Atom/Person/Appearance", null, false, false);
                fb.Stub_SetSelectedPath("Custom/Atom/Person/Appearance/Mia.vap");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                                            "target", target));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void ALoadOutsideSavesAndCustomGoesAheadWithTheTargetNamed()
        {
            // Review minor 8: a read is not confined to Saves or Custom -- only a write is.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("AddonPackages/loose.json");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                                            "target", "AddonPackages/loose.json"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void AFileInTheHubsOwnFolderNeedsTheTargetNamed()
        {
            // Review I1: Saves/vam_mcp is not "inside Saves" for a dialog.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("Saves/vam_mcp/checkpoints/a.json");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void ATargetThatClimbsWithDotDotIsNotAccepted()
        {
            // Review minor 4: the prompt must show the file, not a path that only resolves to it.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("Custom/Atom/Person/Appearance/Mia.vap");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                    "target", "Saves/x/../../Custom/Atom/Person/Appearance/Mia.vap"));

                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void TheRefusalOnTheSelectionBranchSaysItMayAlsoOverwrite()
        {
            // Review minor 3: a plugin's save dialog can select on click.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("Custom/Atom/Person/Appearance/Mia.vap");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.Contains("overwrite", r["error"].Value);
            }
        }

        [Fact]
        public void ADifferentTargetIsNotTheFileOnTheDialog()
        {
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("Custom/Atom/Person/Appearance/Mia.vap");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                                            "target", "Custom/Atom/Person/Appearance/Other.vap"));

                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void SelectOutsideTheInstallIsRefusedWhateverTheTarget()
        {
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("C:/Windows/win.ini");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                                            "target", "C:/Windows/win.ini"));

                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void SelectIsREFUSEDWhenTheDIRECTORYIsOutsideScopeEvenIfTheSelectedFileIsNot()
        {
            // The SECOND write target, read off the real IL (dump_method_il.ps1 -Type
            // uFileBrowser.FileBrowser -Method SelectButtonClicked): one branch builds its path as
            // `currentPath + slash + fileEntryField.text` -- a save dialog where a name was TYPED --
            // so CurrentPath governs where that lands, not SelectedPath. Scoping only SelectedPath
            // would leave that branch unconfined.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.GotoDirectory("C:/Windows/System32", null, false, false);
                fb.Stub_SetSelectedPath("Saves/scene/Demo.json");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Contains("CurrentPath", r["error"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void SelectStillPROCEEDSForAPathInsideSavesSoTheScopeIsNotABlanketBlock()
        {
            // THE MUTANT THIS EXISTS TO KILL: "refuse every select". The two tests above pass
            // against that mutant. This one pins that an in-scope confirm still fires.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.GotoDirectory("Saves/scene", null, false, false);
                fb.Stub_SetSelectedPath("Saves/scene/Demo.json");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void SelectWithNOTHINGSelectedIsREFUSEDRatherThanReportedAsASuccessfulNoOp()
        {
            // IMPORTANT I6. `select` returned ok:true unconditionally, so with nothing selected it
            // answered `ok: true, selectedPath: ""` -- a no-op reported as success on the one
            // irreversible call in this surface. Per the real IL for get_SelectedPath, an empty
            // reading means no FileEntry is selected at all, so this op has no idea what confirming
            // would do.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.GotoDirectory("Saves/scene", null, false, false);
                // No Stub_SetSelectedPath -- SelectedPath is null.

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void SelectREPORTSWhetherTheDialogActuallyClosedAfterTheClick()
        {
            // I6, second half. VaM's own SelectButtonClicked calls Hide() on the branches where
            // _keepOpen is false, so a dialog still open afterwards means the click did not
            // complete the flow the caller expected -- worth knowing on an irreversible call. Both
            // outcomes are asserted, because a hardcoded `true` would satisfy either one alone.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.GotoDirectory("Saves/scene", null, false, false);
                fb.Stub_SetSelectedPath("Saves/scene/Demo.json");
                fb.Stub_HideOnSelect = true;

                JSONNode closed = Act(w, Args.Of("mode", "select",
                                                 "confirm", true));

                Assert.True(closed["ok"].AsBool, closed.ToString(""));
                Assert.True(closed["content"]["browserClosed"].AsBool);
            }

            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.GotoDirectory("Saves/scene", null, false, false);
                fb.Stub_SetSelectedPath("Saves/scene/Demo.json");
                fb.Stub_HideOnSelect = false;   // VaM's _keepOpen branch

                JSONNode stillOpen = Act(w, Args.Of("mode", "select",
                                                    "confirm", true));

                Assert.True(stillOpen["ok"].AsBool, stillOpen.ToString(""));
                Assert.False(stillOpen["content"]["browserClosed"].AsBool);
            }
        }

        [Fact]
        public void GotoThroughAPluginHOOKEDHandlerSaysItCannotConfirmEitherWay()
        {
            // IMPORTANT I5. `GotoDirectory`'s FIRST IL branch is
            // `ldfld gotoDirectoryHandler / brfalse / callvirt Invoke / ret` -- when a plugin has
            // registered a handler, VaM delegates and RETURNS WITHOUT WRITING currentPath. Our
            // read-back then compares against the PRE-CALL path and reports readback_mismatch even
            // on a navigation that succeeded inside the hook. The old refusal text asserted the ONE
            // cause it cannot actually distinguish (an unrecognised path resetting CurrentPath); it
            // now names both. Same hook class as the showHandler early-return that made the live
            // `goto` check FAIL.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.GotoDirectory("Saves/scene", null, false, false);   // a real pre-call path
                bool hookRan = false;
                fb.gotoDirectoryHandler =
                    delegate(string p, string pf, bool uf, bool ir) { hookRan = true; };

                JSONNode r = Act(w, Args.Of("mode", "goto",
                                            "path", "Saves/scene/sub"));

                Assert.True(hookRan);
                Assert.False(r["ok"].AsBool);
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Contains("gotoDirectoryHandler", r["error"].Value);
                // The pre-call path is echoed UNCHANGED -- which is the reading that points at the
                // hook rather than at an unrecognised path (that one resets CurrentPath to empty).
                Assert.Equal("Saves/scene", r["content"]["currentPath"].Value);
            }
        }

        [Fact]
        public void StateReportsCurrentAndSelectedPathWithoutActing()
        {
            // THE MUTANT THIS EXISTS TO KILL: `state` routed through `goto`/`select` instead of
            // just reading. Stub_GotoDirectoryCalls/Stub_SelectClickedCount after the ONE staged
            // GotoDirectory call is what tells "read-only" and "acted" apart -- the reported paths
            // alone would pass even if `state` had (wrongly) re-confirmed the dialog.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.GotoDirectory("Saves/scene", null, false, false);
                fb.Stub_SetSelectedPath("Saves/scene/Demo.json");

                JSONNode r = Act(w, Args.Of("mode", "state"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Saves/scene", r["content"]["currentPath"].Value);
                Assert.Equal("Saves/scene/Demo.json", r["content"]["selectedPath"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
                Assert.Equal(1, fb.Stub_GotoDirectoryCalls);
            }
        }

        [Fact]
        public void GotoWithoutPathIsRefusedAsABadRequest()
        {
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);

                JSONNode r = Act(w, Args.Of("mode", "goto"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, fb.Stub_GotoDirectoryCalls);
            }
        }

        [Fact]
        public void AnUnknownFileActionIsRefusedAsABadRequest()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_ShowFileBrowser(true);

                JSONNode r = Act(w, Args.Of("mode", "nonsense"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void TheModalBlockStillRidesOnAFileReplyLikeEveryOtherMode()
        {
            // `AttachModal` wraps every `ui` mode's result, not just tree/activate -- a caller
            // reading `ui file`'s reply must see the same `modal` block it would from any other
            // mode, without a special case.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_ShowFileBrowser(true);

                JSONNode r = Act(w, Args.Of("mode", "state"));

                Assert.True(r["content"]["modal"]["fileBrowserOpen"].AsBool);
            }
        }

        [Fact]
        public void AnOpenDialogIsDetectedByItsWINDOWNotByTheComponentsOwnGameObject()
        {
            // THE BUG THIS PINS, and it cost two live runs and a 17-plugin bisect.
            //
            // `FileBrowser.ShowInternal(bool)`'s IL ends with `overlay.SetActive(...)` then
            // `window.SetActive(...)`. It NEVER touches the FileBrowser component's own
            // gameObject -- but that is exactly what `ActiveFileBrowser` used to test. The check
            // therefore reflected whatever that object happened to be rather than whether a dialog
            // was up, and a genuinely open dialog could read as closed.
            //
            // It hid offline because the stub modelled "open" by activating the component's
            // gameObject -- the one thing VaM does not do -- so every unit test agreed with a
            // detector that was reading the wrong object. Two live runs then blamed a third-party
            // `showHandler` hook, which a Cecil scan later showed has no writers anywhere.
            //
            // This test stages the split explicitly: window UP, component object DOWN. It fails
            // against the old detector and passes against the new one.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.gameObject.SetActive(false);
                fb.gameObject.Stub_ActiveInHierarchy = false;

                JSONNode r = Act(w, Args.Of("mode", "state"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["modal"]["fileBrowserOpen"].AsBool);
            }
        }

        [Fact]
        public void AClosedDialogIsStillClosedEvenWhenTheComponentsGameObjectIsActive()
        {
            // The other half, and the reason the fix is not simply "check a different flag": the
            // component's gameObject DEFAULTS to active in the stub (and is routinely active in
            // VaM), so a detector that read it would call a closed dialog open. Only `window`
            // distinguishes the two states.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(false);
                fb.gameObject.SetActive(true);
                fb.gameObject.Stub_ActiveInHierarchy = true;

                JSONNode r = Act(w, Args.Of("mode", "state"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
            }
        }

    }
}
