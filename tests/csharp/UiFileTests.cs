// `ui file` -- the TYPED FileBrowser adapter. FileBrowser has NO listing API and shows its rows a
// page at a time, so this drives the dialog by NAVIGATING and CONFIRMING rather than scraping rows
// -- choosing a file is the content index's job. Two rules matter most here: a call into a CLOSED
// dialog is refused, never a silent no-op; and `select` (which can OVERWRITE) is gated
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
            // Scraping the rows on screen would return a fraction of the files and report it as the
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
            // was accepted, the effect did not hold" shape that NoEffectErr reports as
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
            // Otherwise the call would silently do nothing and report success.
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
            // The criterion is whether the dialog's `window` is active, not whether a FileBrowser
            // instance exists: VaM reuses the SAME instance across opens and closes, so a closed one
            // must be refused exactly like having none at all. In
            // FileOpsAreREFUSEDWhenNoBrowserIsOpen the instance is null outright.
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
            // not by a label check -- the same SelectButtonClicked() call can sit behind a button
            // labelled "Select" or "Open", which the destructive word list does not catch. So the
            // SAME `_TruthyOr(confirm, false)` gate applies unconditionally.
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

        // --- where a confirm may read and write ---------------------------------------------------
        // A confirm inside Saves goes ahead, and so does loading a file inside a package. Elsewhere
        // in the install, Saves/vam_mcp (the hub's own folder) included, it goes ahead only when the
        // caller names the file as 'target', which the user's client shows in its prompt. Refused: a
        // save that would write outside Saves and Custom or into Saves/vam_mcp, and anything outside
        // the install.
        [Fact]
        public void SelectOutsideSavesNeedsTheTargetNamedSoTheClientShowsIt()
        {
            // This check is the only one there is: `select` takes NO path, so the hub's path scope
            // has nothing to judge on a call that can WRITE. A dialog already sitting outside Saves
            // (a plugin opened it there, or a human navigated there) would otherwise be confirmed
            // straight through, and on a SAVE dialog that OVERWRITES.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("Custom/Atom/Person/Appearance/Sample.vap");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Contains("Custom/Atom/Person/Appearance/Sample.vap", r["error"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);   // refused BEFORE the click
            }
        }

        [Theory]
        [InlineData("Custom/Atom/Person/Appearance/Sample.vap")]
        [InlineData("custom\\atom\\person\\appearance\\sample.vap")]
        public void SelectOutsideSavesGoesAheadWithTheTargetNamed(string target)
        {
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.GotoDirectory("Custom/Atom/Person/Appearance", null, false, false);
                fb.Stub_SetSelectedPath("Custom/Atom/Person/Appearance/Sample.vap");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                                            "target", target));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void ALoadOutsideSavesAndCustomGoesAheadWithTheTargetNamed()
        {
            // A read is not confined to Saves or Custom -- only a write is.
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
            // Saves/vam_mcp, the hub's own folder, does not count as "inside Saves" for a dialog.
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
            // The prompt must show the file, not a path that only resolves to it.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("Custom/Atom/Person/Appearance/Sample.vap");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                    "target", "Saves/x/../../Custom/Atom/Person/Appearance/Sample.vap"));

                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void TheRefusalOnTheSelectionBranchSaysItMayAlsoOverwrite()
        {
            // A plugin's save dialog can select on click, so this branch can overwrite too.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowFileBrowser(true);
                fb.Stub_SetSelectedPath("Custom/Atom/Person/Appearance/Sample.vap");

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
                fb.Stub_SetSelectedPath("Custom/Atom/Person/Appearance/Sample.vap");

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
            // The directory can be the write target too: one branch of SelectButtonClicked's IL
            // builds its path as `currentPath + slash + fileEntryField.text` -- a save dialog where
            // a name was TYPED. So `select` checks CurrentPath too (when it is not empty), not only
            // SelectedPath.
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
        public void SelectPROCEEDSForAPathInsideSavesSoTheScopeIsNotABlanketBlock()
        {
            // The refusals above would all pass if every select were refused. An in-scope confirm
            // must fire.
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
            // SelectedPath is null when no file is selected (get_SelectedPath's IL). On a dialog
            // that confirms the selection, as this one does, SelectButtonClicked then does nothing.
            // `ok: true, selectedPath: ""` would report that no-op as a success.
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
            // VaM's own SelectButtonClicked calls Hide() when _keepOpen is false, so a dialog still
            // open afterwards means the click did not complete the flow the caller expected -- worth
            // knowing on an irreversible call. Both outcomes are asserted, because a hardcoded value
            // would satisfy one of them.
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
            // `GotoDirectory`'s FIRST IL branch is
            // `ldfld gotoDirectoryHandler / brfalse / callvirt Invoke / ret` -- when a plugin has
            // registered a handler, VaM delegates and RETURNS WITHOUT WRITING currentPath. The
            // read-back then sees the PRE-CALL path and reports readback_mismatch even on a
            // navigation that succeeded inside the hook. An unrecognised path is the other cause,
            // and the two cannot be told apart, so the refusal names both.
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
            // `state` only reads. Stub_GotoDirectoryCalls/Stub_SelectClickedCount after the ONE
            // staged GotoDirectory call is what tells "read-only" and "acted" apart -- the reported
            // paths alone would pass even if `state` had (wrongly) re-confirmed the dialog.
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
        public void TheModalBlockRidesOnAFileReplyLikeEveryOtherMode()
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
            // `FileBrowser.ShowInternal(bool)`'s IL ends with `overlay.SetActive(...)` then
            // `window.SetActive(...)`. It NEVER touches the FileBrowser component's own gameObject,
            // so reading that object would let a genuinely open dialog read as closed.
            //
            // This stages the split explicitly: window UP, component object DOWN.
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
        public void AClosedDialogIsClosedEvenWhenTheComponentsGameObjectIsActive()
        {
            // The other half: the component's gameObject can be active while the dialog is closed,
            // so reading it would call a closed dialog open. Only `window` distinguishes the two
            // states.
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

        [Fact]
        public void WithoutTheMainBrowserTheOthersAreStillReported()
        {
            using (var w = new VamWorld())
            {
                w.Controller.fileBrowserUI = null;
                w.Controller.mediaFileBrowserUI = new uFileBrowser.FileBrowser();
                w.Controller.mediaFileBrowserUI.window.SetActive(false);

                JSONNode c = Act(w, Args.Of("mode", "state"))["content"];

                Assert.False(c["fileBrowserUIPresent"].AsBool);
                Assert.Equal("null", c["browsers"]["fileBrowserUI"].Value);
                Assert.Equal("closed", c["browsers"]["mediaFileBrowserUI"].Value);
                Assert.Contains("fileBrowserUI is NULL", c["means"].Value);
            }
        }
    }
}
