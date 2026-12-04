// G-023: `ui file` gains `cancel`, `name` and `pick` -- the three things an agent needed to finish
// VaM's own file dialog (a peer session testing Embody's "Save Profile As..." / "Load Profile..."
// left one open until it closed VaM).
//
// Every expectation here is read off the real IL (dump_method_il.ps1 -Type uFileBrowser.FileBrowser,
// 2026-11-13), and the stub models those branches rather than a kinder version of them:
//   CancelButtonClicked: if canCancel -> Hide(); callback(""); else NOTHING.
//   SelectButtonClicked: if !selectOnClick && fileEntryField != null:
//                          text != ""      -> callback(currentPath + slash + text)   (a SAVE dialog)
//                          selectDirectory -> callback(currentPath)
//                          else            -> NOTHING
//                        else selected (a FileButton) -> callback(selected.fullPath)
//   OnFileClick(file):   SelectFile -> selected = it; fileEntryField.text = its label minus
//                        .json/.vac; and if selectOnClick -> SelectButtonClicked() (a click LOADS).
//   UpdateFileList:      builds a FileButton for EVERY cached file (inactive until displayed), so
//                        the private `cachedFiles` list is complete even though the on-screen rows
//                        are paged.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class UiFileNamePickCancelTests
    {
        // VaM's `slash` (set in FileBrowser.Awake) is Path.DirectorySeparatorChar.
        static readonly string Sep = System.IO.Path.DirectorySeparatorChar.ToString();

        static JSONNode Act(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiFileOp(args);
        }

        static uFileBrowser.FileBrowser SaveDialog(VamWorld w, string dir)
        {
            var fb = w.Controller.Stub_ShowFileBrowser(true);
            fb.GotoDirectory(dir, null, false, false);
            fb.selectOnClick = false;
            fb.fileEntryField = new UnityEngine.UI.InputField { text = "" };
            return fb;
        }

        static uFileBrowser.FileBrowser LoadDialog(VamWorld w, string dir)
        {
            var fb = w.Controller.Stub_ShowFileBrowser(true);
            fb.GotoDirectory(dir, null, false, false);
            fb.selectOnClick = true;
            fb.fileEntryField = null;
            return fb;
        }

        // --- cancel ------------------------------------------------------------------------------

        [Fact]
        public void CancelPressesVaMsOwnCancelAndTheDialogCloses()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w, "Saves/PluginData");
                fb.canCancel = true;

                JSONNode r = Act(w, Args.Of("mode", "cancel"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_CancelClickedCount);
                Assert.Equal("", fb.Stub_LastCallbackPath);   // VaM's own "no choice" answer
                Assert.True(r["content"]["browserClosed"].AsBool);
                Assert.True(r["content"]["cancelled"].AsBool);
            }
        }

        [Fact]
        public void CancelIsREFUSEDWhenVaMSaysThisDialogCannotBeCancelled()
        {
            // CancelButtonClicked's IL is `if (canCancel) {...}` and nothing else: on a dialog its
            // opener made un-cancellable the press is a silent no-op. Refused instead of ok:true.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w, "Saves/PluginData");
                fb.canCancel = false;

                JSONNode r = Act(w, Args.Of("mode", "cancel"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("canCancel", r["error"].Value);
                Assert.Equal(0, fb.Stub_CancelClickedCount);
                Assert.Null(fb.Stub_LastCallbackPath);
                Assert.True(fb.window.activeInHierarchy);   // still open: nothing was pressed
            }
        }

        [Fact]
        public void CancelReportsADialogItsOpenerReopenedAsStillOpen()
        {
            // The callback runs AFTER Hide(), so an opener can show the dialog again from it.
            // `browserClosed` is read back, never assumed -- both values are asserted across this
            // test and CancelPressesVaMsOwnCancelAndTheDialogCloses.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w, "Saves/PluginData");
                fb.canCancel = true;
                fb.Stub_OnCallback = delegate(string p) { w.Controller.Stub_ShowFileBrowser(true); };

                JSONNode r = Act(w, Args.Of("mode", "cancel"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(r["content"]["browserClosed"].AsBool);
            }
        }

        // --- name --------------------------------------------------------------------------------

        [Fact]
        public void NameTypesIntoASaveDialogsFileNameFieldAndConfirmsNothing()
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData/Embody");

                JSONNode r = Act(w, Args.Of("mode", "name", "name", "MyProfile"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("MyProfile", fb.fileEntryField.text);
                Assert.Equal("MyProfile", r["content"]["name"].Value);
                Assert.Equal("Saves/PluginData/Embody" + Sep + "MyProfile", r["content"]["targetPath"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
                Assert.Null(fb.Stub_LastCallbackPath);
            }
        }

        [Fact]
        public void NameIsREFUSEDOnADialogThatTakesNoTypedName()
        {
            // A load dialog: VaM's SelectButtonClicked never reads the field when selectOnClick is
            // set or the field is absent, so a typed name would silently do nothing.
            using (var w = new VamWorld())
            {
                LoadDialog(w, "Saves/PluginData");

                JSONNode r = Act(w, Args.Of("mode", "name", "name", "X"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
            }

            using (var w = new VamWorld())
            {
                // The field exists but VaM's select-on-click branch wins -- still not a save dialog.
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.selectOnClick = true;

                JSONNode r = Act(w, Args.Of("mode", "name", "name", "X"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Equal("", fb.fileEntryField.text);
            }
        }

        [Theory]
        [InlineData("")]
        [InlineData("..")]
        [InlineData(".")]
        [InlineData("../evil")]
        [InlineData("..\\evil")]
        [InlineData("sub/name")]
        [InlineData("sub\\name")]
        [InlineData("C:evil")]
        [InlineData("bad*name")]
        public void NameIsAFileNameNotAPathAndAnythingElseIsABadRequest(string bad)
        {
            // VaM builds the save target as currentPath + slash + name, so a separator or `..` in the
            // name would walk the write out of the directory `goto` put it in.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");

                JSONNode r = Act(w, Args.Of("mode", "name", "name", bad));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal("", fb.fileEntryField.text);
            }
        }

        // --- select on a SAVE dialog (VaM's typed-name branch) ----------------------------------

        [Fact]
        public void SelectOnASaveDialogConfirmsTheTypedNameInTheCurrentDirectory()
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData/Embody");
                Act(w, Args.Of("mode", "name", "name", "MyProfile"));

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_SelectClickedCount);
                Assert.Equal("Saves/PluginData/Embody" + Sep + "MyProfile", fb.Stub_LastCallbackPath);
                Assert.Equal("Saves/PluginData/Embody" + Sep + "MyProfile", r["content"]["targetPath"].Value);
                Assert.True(r["content"]["browserClosed"].AsBool);
            }
        }

        [Fact]
        public void SelectOnASaveDialogWithNoTypedNameIsREFUSEDBecauseVaMWouldDoNothing()
        {
            // The IL's empty-text, not-a-directory-dialog branch returns without a callback or a
            // Hide() -- even when a file is selected. ok:true there would be a no-op called success.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.Stub_SetSelectedPath("Saves/PluginData/Old.json");

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("name", r["error"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void SelectOnASaveDialogScopesTheTYPEDTargetNotJustTheDirectory()
        {
            // THE SECURITY CASE. A name typed by a human (or a plugin) is not validated by `name`;
            // VaM writes currentPath + slash + text. The directory is inside Saves, the combined
            // target is not -- so checking CurrentPath alone would confirm a write into BepInEx.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.fileEntryField.text = "..\\..\\BepInEx\\plugins\\evil";

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
                Assert.Null(fb.Stub_LastCallbackPath);
            }
        }

        [Fact]
        public void ASaveIntoCustomGoesAheadWithTheTargetNamed()
        {
            // Refusal audit phase 3: VaM keeps presets under Custom/, and a plugin's save dialog
            // opens there. The target shows in the user's client prompt.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Custom/Atom/Person/Pose");
                fb.fileEntryField.text = "kneel.vap";

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                                            "target", "Custom/Atom/Person/Pose/kneel.vap"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void ASaveIntoCustomWithoutTheTargetSaysWhichFile()
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Custom/Atom/Person/Pose");
                fb.fileEntryField.text = "kneel.vap";

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Contains("kneel.vap", r["error"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void ASaveOutsideSavesAndCustomIsRefusedEvenWithTheTarget()
        {
            // A save into AddonPackages or BepInEx corrupts what VaM loads; no user asks for that.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "BepInEx/plugins");
                fb.fileEntryField.text = "x.json";

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                                            "target", "BepInEx/plugins/x.json"));

                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        // Review of phase 3, I1: Saves/vam_mcp is the hub's own folder (checkpoints restore loads,
        // install records uninstall acts on). A dialog save there is not "inside Saves".
        [Theory]
        [InlineData("Saves/vam_mcp/checkpoints")]
        [InlineData("Saves/VAM_MCP./checkpoints")]
        public void ASaveIntoTheHubsOwnFolderIsRefusedEvenWithTheTarget(string dir)
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, dir);
                fb.fileEntryField.text = "x.json";

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                                            "target", dir + "/x.json"));

                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Theory]
        // Mono may keep a trailing dot or space that .NET drops; Windows drops it on open, so
        // "vam_mcp." IS the hub's folder whatever GetFullPath did with it.
        [InlineData("vam_mcp.", true)]
        [InlineData("vam_mcp ", true)]
        [InlineData("VAM_MCP", true)]
        [InlineData("vam_mcpx", false)]
        public void TheHubsFolderIsRecognisedWithATrailingDotOrSpace(string seg, bool hub)
        {
            using (var w = new VamWorld())
            {
                string full = System.IO.Path.Combine(w.Bridge.T_ResolveUnderVamRoot("Saves"),
                    seg + System.IO.Path.DirectorySeparatorChar + "x.json");
                Assert.Equal(hub, w.Bridge.T_InHubFolder(full));
            }
        }

        [Theory]
        // Review minor 5 and 8: a save into Custom still refuses a device name, and Custom means
        // the folder, not a sibling sharing its prefix.
        [InlineData("Custom", "CON.json")]
        [InlineData("CustomX", "x.json")]
        [InlineData("Custom.bak", "x.json")]
        public void ASaveOutsideTheRealCustomFolderIsRefused(string dir, string name)
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, dir);
                fb.fileEntryField.text = name;

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                                            "target", dir + "/" + name));

                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void ATypedNameCannotWalkASaveBackIntoSavesFromADirectoryOutsideIt()
        {
            // Review minor 8: the directory is checked too, not only the combined target.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "BepInEx/plugins");
                fb.fileEntryField.text = "..\\..\\Saves\\x.json";

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Contains("CurrentPath", r["error"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void AFolderSaveDialogInCustomConfirmsItsDirectoryWithTheTargetNamed()
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Custom/Atom/Person/Pose");
                fb.selectDirectory = true;

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true,
                                            "target", "Custom/Atom/Person/Pose"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_SelectClickedCount);
            }
        }

        // --- pick --------------------------------------------------------------------------------

        [Fact]
        public void PickSelectsTheNamedFileThroughVaMsOwnClickWithoutConfirmingIt()
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData/Embody");
                fb.Stub_SetFiles("Saves/PluginData/Embody/A.json", "Saves/PluginData/Embody/B.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "B.json"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_FileClickCount);
                Assert.Equal("Saves/PluginData/Embody/B.json", fb.SelectedPath);
                Assert.Equal("Saves/PluginData/Embody/B.json", r["content"]["selectedPath"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
                Assert.Null(fb.Stub_LastCallbackPath);
                // VaM's own SelectFile copies the label, minus .json, into the save field.
                Assert.Equal("B", fb.fileEntryField.text);
                Assert.False(r["content"]["confirmed"].AsBool);
            }
        }

        [Fact]
        public void PickThenSelectOnASaveDialogOverwritesThatFileTheWayVaMWould()
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData/Embody");
                fb.Stub_SetFiles("Saves/PluginData/Embody/Old.json");
                Act(w, Args.Of("mode", "pick", "name", "Old.json"));

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Saves/PluginData/Embody" + Sep + "Old", fb.Stub_LastCallbackPath);
            }
        }

        [Fact]
        public void PickMatchesTheDisplayedLabelWhenTheFileNameDoesNotMatch()
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.Stub_SetFiles("Saves/PluginData/Profile.json");
                fb.Stub_HideExtensionLabels();

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "Profile"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Saves/PluginData/Profile.json", fb.SelectedPath);
            }
        }

        [Fact]
        public void PickOfAnAmbiguousLabelIsREFUSEDAndNamesTheCandidates()
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.Stub_SetFiles("Saves/PluginData/P.json", "Saves/PluginData/P.vap");
                fb.Stub_HideExtensionLabels();

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "P"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("P.json", r["error"].Value);
                Assert.Contains("P.vap", r["error"].Value);
                Assert.Equal(0, fb.Stub_FileClickCount);
            }
        }

        [Fact]
        public void PickOfANameNotInTheDirectoryIsNotFoundAndSaysWhatIsThere()
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.Stub_SetFiles("Saves/PluginData/A.json", "Saves/PluginData/B.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "C.json"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("A.json", r["error"].Value);
                Assert.Contains("(2 files", r["error"].Value);
                Assert.Equal(0, fb.Stub_FileClickCount);
            }
        }

        // --- G-023 review minors #6, #7, #12 (2026-11-13) ---------------------------------------

        [Fact]
        public void PickRefusesAFileTheDialogIsNotShowing()
        {
            // #6: cachedFiles holds EVERY file; VaM's SyncDisplayed hides rows (hidden files, the
            // favourites/templates filters, the search text, other pages) by taking them out of
            // displayedFileButtons. A pick reaches only what a human could click.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.Stub_SetFiles("Saves/PluginData/A.json", "Saves/PluginData/Secret.json");
                fb.Stub_HideRow("Saves/PluginData/Secret.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "Secret.json"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("not showing", r["error"].Value);
                Assert.Equal(0, fb.Stub_FileClickCount);
            }
        }

        [Fact]
        public void PickReachesAFileInASUBFOLDERInFlattenMode()
        {
            // #7: flatten lists files from subfolders of the current directory; the stale-list guard
            // refused them because their folder is not the current one.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/scene");
                fb.Stub_SetFiles("Saves/scene/sub/Deep.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "Deep.json"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_FileClickCount);
            }
        }

        [Fact]
        public void ASIBLINGFolderSharingThePrefixIsNotASubfolder()
        {
            // "Saves/scene2" starts with "Saves/scene" but is not beneath it.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/scene");
                fb.Stub_SetFiles("Saves/scene2/A.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "A.json"));

                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Equal(0, fb.Stub_FileClickCount);
            }
        }

        [Fact]
        public void InFlattenModeTwoSameNamedFilesArePickedByTheirRELATIVEPath()
        {
            // Review M7: two subfolders with the same file name were always "ambiguous", and the
            // advice to "pick by the full file name" could not be followed. A path relative to the
            // current folder tells them apart.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/scene");
                fb.Stub_SetFiles("Saves/scene/a/Same.json", "Saves/scene/b/Same.json");

                JSONNode ambiguous = Act(w, Args.Of("mode", "pick", "name", "Same.json"));
                Assert.Equal("bad_request", ambiguous["category"].Value);
                Assert.Contains("b/Same.json", ambiguous["error"].Value);   // names the relative paths

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "b/Same.json"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Saves/scene/b/Same.json", r["content"]["pickedPath"].Value);
            }
        }

        [Fact]
        public void PickMatchesAFileNameWhoseCASEDiffers()
        {
            // #12: Windows file names are case-insensitive.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.Stub_SetFiles("Saves/PluginData/Profile.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "profile.JSON"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Saves/PluginData/Profile.json", r["content"]["pickedPath"].Value);
            }
        }

        [Fact]
        public void AnEXACTCaseMatchWinsOverACaseInsensitiveOne()
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.Stub_SetFiles("Saves/PluginData/A.json", "Saves/PluginData/a.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "a.json"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Saves/PluginData/a.json", r["content"]["pickedPath"].Value);
            }
        }

        [Fact]
        public void PickFromAListBuiltForADIFFERENTDirectoryIsREFUSED()
        {
            // VaM rebuilds the list synchronously in GotoDirectory (IL), so the two disagree only
            // when a third-party gotoDirectoryHandler took the navigation over; a file outside the
            // current directory and its subfolders is still refused then.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.Stub_SetFiles("Saves/scene/A.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "A.json"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Equal(0, fb.Stub_FileClickCount);
            }
        }

        [Fact]
        public void PickInASelectOnClickDialogIsTheConfirmItselfSoItNeedsConfirm()
        {
            // On a dialog with selectOnClick, VaM's SelectFile ends in SelectButtonClicked: the
            // click LOADS. So pick there carries select's gate.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w, "Saves/PluginData");
                fb.Stub_SetFiles("Saves/PluginData/Prof.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "Prof.json"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Equal(0, fb.Stub_FileClickCount);
            }

            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w, "Saves/PluginData");
                fb.Stub_SetFiles("Saves/PluginData/Prof.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "Prof.json",
                                            "confirm", true));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Saves/PluginData/Prof.json", fb.Stub_LastCallbackPath);
                Assert.True(r["content"]["confirmed"].AsBool);
                Assert.True(r["content"]["browserClosed"].AsBool);
            }
        }

        [Fact]
        public void PickThatWouldConfirmOutsideSavesNeedsTheTargetNamed()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w, "Custom/Scripts");
                fb.Stub_SetFiles("Custom/Scripts/x.cs");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "x.cs",
                                            "confirm", true));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Equal(0, fb.Stub_FileClickCount);
                Assert.Null(fb.Stub_LastCallbackPath);
            }
        }

        [Fact]
        public void PickThatConfirmsInTheInstallGoesAheadWithTheTargetNamed()
        {
            // "Load the plugin .cs from Custom/Scripts through the dialog" (inventory #25).
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w, "Custom/Scripts");
                fb.Stub_SetFiles("Custom/Scripts/x.cs");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "x.cs",
                                            "confirm", true, "target", "Custom/Scripts/x.cs"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, fb.Stub_FileClickCount);
            }
        }

        [Fact]
        public void PickThatWouldConfirmOutsideTheInstallIsRefused()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w, "C:/Windows");
                fb.Stub_SetFiles("C:/Windows/x.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "x.json",
                                            "confirm", true, "target", "C:/Windows/x.json"));

                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Equal(0, fb.Stub_FileClickCount);
            }
        }

        [Fact]
        public void PickByTheFULLFileNameWorksWhenVaMShowsAShortenedLabel()
        {
            // A preset dialog strips its prefix and extension from the label (CreateFileButton's
            // fileRemovePrefix + hideExtension): "Preset_Mia.vap" shows as "Mia". The file name
            // must still find it -- the label is only a fallback.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/Person/Appearance");
                fb.Stub_SetFiles("Saves/Person/Appearance/Preset_Mia.vap");
                fb.Stub_SetLabel("Saves/Person/Appearance/Preset_Mia.vap", "Mia");

                JSONNode byFile = Act(w, Args.Of("mode", "pick",
                                                 "name", "Preset_Mia.vap"));

                Assert.True(byFile["ok"].AsBool, byFile.ToString(""));
                Assert.Equal("Saves/Person/Appearance/Preset_Mia.vap", fb.SelectedPath);
            }
        }

        [Fact]
        public void SelectOnAFolderSaveDialogWithNoNameConfirmsTheCurrentDirectory()
        {
            // The IL's middle branch: a name-field dialog that picks FOLDERS, with the field
            // empty, answers with currentPath itself.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData/Out");
                fb.selectDirectory = true;

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Saves/PluginData/Out", fb.Stub_LastCallbackPath);
                Assert.Equal("Saves/PluginData/Out", r["content"]["targetPath"].Value);
            }
        }

        [Fact]
        public void PickOfAFileOnAFolderPickingDialogIsAReadbackMismatchNotASuccess()
        {
            // SelectFile's IL opens with `if (!isDir && selectDirectory) return;`: on a dialog that
            // picks FOLDERS, VaM ignores a file click. The selection is read back, so this is caught.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.selectDirectory = true;
                fb.Stub_SetFiles("Saves/PluginData/A.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "A.json"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Equal(1, fb.Stub_FileClickCount);
            }
        }

        [Fact]
        public void NameThatTheFieldTruncatesIsAReadbackMismatch()
        {
            // Unity's InputField cuts `text` to `characterLimit`. A save under a shortened name is
            // not the save the caller asked for, so the field is read back.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.fileEntryField.characterLimit = 4;

                JSONNode r = Act(w, Args.Of("mode", "name", "name", "LongName"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Equal("Long", r["content"]["name"].Value);
            }
        }

        // --- G-023 review fixes ------------------------------------------------------------------

        [Fact]
        public void TheMEDIABrowserIsDrivableBecausePluginLoadDialogsOpenThere()
        {
            // Important 2. GetMediaPathDialog (Embody's "Load Profile...", and most plugin load
            // dialogs) drives SuperController.mediaFileBrowserUI, NOT fileBrowserUI. A detector that
            // read only fileBrowserUI answered "no file browser is open" with the dialog on screen.
            using (var w = new VamWorld())
            {
                var fb = w.Controller.Stub_ShowBrowser("mediaFileBrowserUI", true);
                fb.GotoDirectory("Saves/PluginData/EmbodyProfiles", null, false, false);
                fb.canCancel = true;

                JSONNode state = Act(w, Args.Of("mode", "state"));
                JSONNode cancel = Act(w, Args.Of("mode", "cancel"));

                Assert.True(state["ok"].AsBool, state.ToString(""));
                Assert.Equal("mediaFileBrowserUI", state["content"]["browser"].Value);
                Assert.True(state["content"]["modal"]["fileBrowserOpen"].AsBool);
                Assert.True(cancel["ok"].AsBool, cancel.ToString(""));
                Assert.Equal(1, fb.Stub_CancelClickedCount);
                Assert.True(cancel["content"]["browserClosed"].AsBool);
            }
        }

        [Theory]
        [InlineData("fileBrowserWorldUI")]
        [InlineData("templatesFileBrowserWorldUI")]
        [InlineData("directoryBrowserUI")]
        public void EveryOneOfVaMsFileBrowsersIsDetected(string which)
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_ShowBrowser(which, true);

                JSONNode r = Act(w, Args.Of("mode", "state"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(which, r["content"]["browser"].Value);
            }
        }

        [Fact]
        public void APickConfirmThatVaMIgnoredIsAReadbackMismatchNotConfirmed()
        {
            // Important 3. selectOnClick + selectDirectory: SelectFile returns at once for a file, so
            // nothing was confirmed. `confirmed` must be read back, not copied from the flag.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w, "Saves/PluginData");
                fb.selectDirectory = true;
                fb.Stub_SetFiles("Saves/PluginData/A.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "A.json",
                                            "confirm", true));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.False(r["content"]["confirmed"].AsBool);
                Assert.Null(fb.Stub_LastCallbackPath);
            }
        }

        [Fact]
        public void APickConfirmOnAKeepOpenDialogIsStillReportedConfirmed()
        {
            // With VaM's keepOpen the confirm runs but Hide() does not, so the dialog stays up with
            // the file selected. That is a real confirm, not the no-op above.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w, "Saves/PluginData");
                fb.Stub_HideOnSelect = false;
                fb.Stub_SetFiles("Saves/PluginData/A.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "A.json",
                                            "confirm", true));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["confirmed"].AsBool);
                Assert.False(r["content"]["browserClosed"].AsBool);
                Assert.Equal("Saves/PluginData/A.json", fb.Stub_LastCallbackPath);
            }
        }

        [Fact]
        public void NameRestoresTheFieldWhenItsReadbackDoesNotMatch()
        {
            // Minor 8: a truncated name left in the field would be saved by a later select.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.fileEntryField.text = "Before";
                fb.fileEntryField.characterLimit = 6;

                JSONNode r = Act(w, Args.Of("mode", "name", "name", "LongerName"));

                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Equal("Before", fb.fileEntryField.text);
            }
        }

        [Fact]
        public void StateSaysWhatKindOfDialogItIsAndWhatSelectWouldWrite()
        {
            // Minor 10: VaM's Save Scene dialog PREFILLS a name, so select would write it. An agent
            // must be able to see that before confirming.
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/scene");
                fb.fileEntryField.text = "2026-11-13 prefilled";
                fb.canCancel = false;

                JSONNode r = Act(w, Args.Of("mode", "state"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["takesTypedName"].AsBool);
                Assert.Equal("2026-11-13 prefilled", r["content"]["typedName"].Value);
                Assert.False(r["content"]["selectOnClick"].AsBool);
                Assert.False(r["content"]["canCancel"].AsBool);
                Assert.Equal("Saves/scene" + System.IO.Path.DirectorySeparatorChar
                             + "2026-11-13 prefilled", r["content"]["targetPath"].Value);
            }
        }

        [Fact]
        public void GotoDropsTheSelectionSoAnOldPickCannotBeConfirmedFromANewDirectory()
        {
            // Minor 5: VaM's GotoDirectory sets `selected = null` and rebuilds the list.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w, "Saves/PluginData");
                fb.selectOnClick = false;
                fb.Stub_SetFiles("Saves/PluginData/A.json");
                Act(w, Args.Of("mode", "pick", "name", "A.json"));
                Assert.Equal("Saves/PluginData/A.json", fb.SelectedPath);

                fb.GotoDirectory("Saves/scene", null, false, false);
                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", true));

                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Null(fb.Stub_LastCallbackPath);
            }
        }

        [Fact]
        public void PickAndNameWithoutANameAreBadRequests()
        {
            using (var w = new VamWorld())
            {
                var fb = SaveDialog(w, "Saves/PluginData");
                fb.Stub_SetFiles("Saves/PluginData/A.json");

                JSONNode p = Act(w, Args.Of("mode", "pick"));
                JSONNode n = Act(w, Args.Of("mode", "name"));

                Assert.Equal("bad_request", p["category"].Value);
                Assert.Equal("bad_request", n["category"].Value);
                Assert.Equal(0, fb.Stub_FileClickCount);
            }
        }
    }
}
