// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-025 (Possession Manager session, 2026-11-14): VaM's file dialog could not be steered into a
// PACKAGE. `goto` refuses a package address (its colon reads as an alternate data stream), `pick`
// only picks in the current directory, and `ui_click` on the dialog's package SHORTCUT button is
// blocked by the open modal. So a player importing a profile straight from an installed .var was
// untestable.
//
// Two changes, each wrapping VaM's own behaviour:
//  * `ui file shortcut {shortcut}` presses one of the dialog's own shortcut buttons (packages,
//    favourites) -- found on screen by its text or package, clicked through VaM's ShortCutButton
//    .OnClick (IL: OnShortCutClick(id) -> GotoDirectory(DeterminePathToGoTo(fullPath),
//    packageFilter, flatten, ...)) -- and reads back where the dialog went; `state` lists them.
//  * confirming an EXISTING file inside a package (`pick`, `select`) is a READ: VaM cannot write
//    inside a .var, so a package address passes the scope check there. A SAVE dialog's typed target
//    inside a package is still refused.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class UiFileShortcutTests
    {
        const string PmPackage = "Holomancer.PossessionManager.1";
        const string PmRoot = "Holomancer.PossessionManager.1:/";

        static JSONNode Act(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiFileOp(args);
        }

        static uFileBrowser.FileBrowser LoadDialog(VamWorld w)
        {
            var fb = w.Controller.Stub_ShowFileBrowser(true);
            fb.GotoDirectory("Saves/PluginData/JayJayWon/UIAssist", null, false, false);
            fb.selectOnClick = true;
            fb.fileEntryField = null;
            fb.Stub_AddShortCut("Saves", "", "Saves");
            fb.Stub_AddShortCut(PmPackage, PmPackage, PmRoot);
            return fb;
        }

        static JSONNode Shortcut(VamWorld w, string name)
        {
            return Act(w, Args.Of("mode", "shortcut", "shortcut", name));
        }

        [Fact]
        public void AShortcutIsPressedByItsTextAndTheDialogGoesThere()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);

                JSONNode r = Shortcut(w, PmPackage);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(PmRoot, fb.CurrentPath);
                Assert.Equal(PmRoot, r["content"]["currentPath"].Value);
                Assert.True(r["content"]["navigated"].AsBool);
            }
        }

        [Fact]
        public void AShortcutIsAlsoFoundByItsPackage()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                fb.Stub_AddShortCut("Possession Manager (Holomancer)", "Holomancer.PM.2", "Holomancer.PM.2:/");

                JSONNode r = Shortcut(w, "Holomancer.PM.2");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Holomancer.PM.2:/", fb.CurrentPath);
            }
        }

        [Fact]
        public void AnUnknownShortcutIsRefusedAndListsWhatIsOnScreen()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                string before = fb.CurrentPath;

                JSONNode r = Shortcut(w, "Nope.Package.1");

                Assert.False(r["ok"].AsBool);
                Assert.Contains(PmPackage, r.ToString(""));
                Assert.Equal(before, fb.CurrentPath);
            }
        }

        [Fact]
        public void TwoShortcutsWithTheSameNameAreRefusedAsAmbiguous()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                fb.Stub_AddShortCut(PmPackage, "Other.Pkg.1", "Other.Pkg.1:/");
                string before = fb.CurrentPath;

                JSONNode r = Shortcut(w, PmPackage);

                Assert.False(r["ok"].AsBool);
                Assert.Contains("ambiguous", r["error"].Value);
                Assert.Equal(before, fb.CurrentPath);
            }
        }

        [Fact]
        public void AHiddenShortcutIsNotPressed()
        {
            // A shortcut filtered out by the dialog's creator filter or search is not on screen; a
            // human could not press it either.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                fb.Stub_AddShortCut("Hidden.Pkg.1", "Hidden.Pkg.1", "Hidden.Pkg.1:/")
                  .gameObject.Stub_ActiveInHierarchy = false;

                JSONNode r = Shortcut(w, "Hidden.Pkg.1");

                Assert.False(r["ok"].AsBool);
            }
        }

        [Fact]
        public void StateListsTheShortcutsOnScreen()
        {
            using (var w = new VamWorld())
            {
                LoadDialog(w);

                JSONNode r = Act(w, Args.Of("mode", "state"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                string listed = r["content"]["shortcuts"].ToString("");
                Assert.Contains(PmPackage, listed);
                Assert.DoesNotContain("\"Saves\"", listed);   // only PACKAGE shortcuts can be pressed
            }
        }

        [Fact]
        public void APluginHookOnNavigationIsReportedAsUnconfirmedNotAsSuccess()
        {
            // As for goto: a registered gotoDirectoryHandler takes the navigation and VaM never
            // writes CurrentPath, so the read-back cannot confirm it.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                fb.gotoDirectoryHandler = (a, b, c, d) => { };

                JSONNode r = Shortcut(w, PmPackage);

                Assert.False(r["ok"].AsBool);
                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        // ---------------------------------------------------- confirming a file INSIDE a package

        [Fact]
        public void PickingAnExistingFileInsideAPackageIsAReadAndIsAllowed()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                Shortcut(w, PmPackage);
                string file = PmRoot + "Saves/PluginData/JayJayWon/UIAssist/PM.uiap";
                fb.Stub_SetFiles(file);

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "PM.uiap",
                                            "confirm", "true"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(file, fb.Stub_LastCallbackPath);
            }
        }

        [Fact]
        public void ASaveDialogsTypedTargetInsideAPackageIsStillRefused()
        {
            // That one would be a WRITE.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                Shortcut(w, PmPackage);
                fb.selectOnClick = false;
                fb.fileEntryField = new UnityEngine.UI.InputField { text = "Evil.json" };

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", "true"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Equal(0, fb.Stub_SelectClickedCount);
            }
        }

        [Fact]
        public void APackageLookalikeThatClimbsOutIsNotAPackageAddress()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                string file = "Holomancer.PM.1:/../../BepInEx/plugins/x.dll";
                fb.GotoDirectory("Holomancer.PM.1:/../../BepInEx/plugins", null, false, false);
                fb.Stub_SetFiles(file);

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "x.dll",
                                            "confirm", "true"));

                Assert.False(r["ok"].AsBool);
                Assert.Null(fb.Stub_LastCallbackPath);
            }
        }

        // ------------------------------------------------------------ review of 8014477

        [Fact]
        public void I1_SelectConfirmsAnExistingFileInsideAPackage()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                Shortcut(w, PmPackage);
                fb.selectOnClick = false;
                fb.fileEntryField = null;     // no typed name: VaM confirms the SELECTION
                string file = PmRoot + "Saves/PluginData/JayJayWon/UIAssist/PM.uiap";
                fb.Stub_SetSelectedPath(file);

                JSONNode r = Act(w, Args.Of("mode", "select", "confirm", "true"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(file, fb.Stub_LastCallbackPath);
            }
        }

        [Theory]
        [InlineData("Holomancer.PossessionManager.1:/Saves/PluginData/x.uiap")]
        [InlineData("Holomancer.PossessionManager.latest:/Custom/Atom/Person/Pose/p.json")]
        [InlineData("AddonPackages/Holomancer.PossessionManager.1.var:/Saves/x.json")]
        [InlineData("AllPackages/Holomancer.PossessionManager.1.VAR:/Saves/x.json")]
        [InlineData("Holomancer.PossessionManager.1:\\Saves\\x.json")]
        public void I2_VamsTwoPackageAddressFormsAreAccepted(string path)
        {
            Assert.True(VamMcp.VamMcpBridge.T_IsPackageAddress(path, false), path);
        }

        [Theory]
        [InlineData("//server/share/evil.var:/Saves/x.json")]       // UNC
        [InlineData("/abs/evil.var:/Saves/x.json")]                 // rooted
        [InlineData("a.b.1:/C:/Windows/x.json")]                    // absolute inner path
        [InlineData("a.b.1://server/share/x.json")]                 // UNC inner path
        [InlineData("a.b.+1:/Saves/x.json")]                        // a signed version
        [InlineData("a.. 1:/Saves/x.json")]                         // empty segment, padded version
        [InlineData("D:evil.var:/Saves/x.json")]                    // drive-relative
        [InlineData("C:a.b.1:/Saves/x.json")]
        [InlineData("X.1:/Saves/x.json")]                           // not Creator.Package.Version
        [InlineData("a.b.1:/BepInEx/plugins/x.dll")]                // inner outside Saves/Custom
        [InlineData("a.b.1:/Saves/../BepInEx/x.dll")]
        [InlineData("AddonPackages/sub/x.var:/Saves/x.json")]       // not one segment
        [InlineData("Saves/scene/x.json")]                          // no package at all
        [InlineData("a.b.1:/")]                                     // the package root is not a FILE
        [InlineData("a.b.1:/Saves/x.json:evil")]                   // a stream after the inner path
        [InlineData("a..1:/Saves/x.json")]                          // an empty Package segment
        [InlineData("x/a.b.1:/Saves/x.json")]                       // a folder before the uid
        [InlineData("a b.c.1:/Saves/x.json")]                       // whitespace in the uid
        public void I2_EverythingElseIsNotAPackageAddress(string path)
        {
            Assert.False(VamMcp.VamMcpBridge.T_IsPackageAddress(path, false), path);
        }

        [Fact]
        public void I2_ThePackageRootIsAPackageDIRECTORY()
        {
            Assert.True(VamMcp.VamMcpBridge.T_IsPackageAddress("a.b.1:/", true));
            Assert.True(VamMcp.VamMcpBridge.T_IsPackageAddress(PmRoot, true));
        }

        [Fact]
        public void I3_OnlyAPackageShortcutCanBePressed()
        {
            // A favourite folder could take the dialog somewhere the hub's junction-aware scope
            // never validated, and a later typed save would land there. Package folders are
            // read-only; other folders stay reachable through the hub-scoped `goto`.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                string before = fb.CurrentPath;

                JSONNode r = Shortcut(w, "Saves");

                Assert.False(r["ok"].AsBool);
                Assert.Contains("goto", r["error"].Value);
                Assert.Equal(before, fb.CurrentPath);
            }
        }

        [Fact]
        public void AHiddenShortcutIsNeverClickedNorListed()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                var hidden = fb.Stub_AddShortCut("Hidden.Pkg.1", "Hidden.Pkg.1", "Hidden.Pkg.1:/");
                hidden.gameObject.Stub_ActiveInHierarchy = false;

                Shortcut(w, "Hidden.Pkg.1");
                JSONNode state = Act(w, Args.Of("mode", "state"));

                Assert.Equal(0, hidden.Stub_ClickCount);
                Assert.DoesNotContain("Hidden.Pkg.1", state["content"]["shortcuts"].ToString(""));
            }
        }

        [Fact]
        public void TheReplyCarriesWhatTheShortcutAskedFor()
        {
            // So a caller can judge a navigation the read-back cannot (a plugin hook, VaM remapping).
            using (var w = new VamWorld())
            {
                LoadDialog(w);

                JSONNode r = Shortcut(w, PmPackage);

                Assert.Equal(PmRoot, r["content"]["fullPath"].Value);
                Assert.True(((JSONClass)r["content"]).HasKey("flatten"));
            }
        }

        [Fact]
        public void PressingTheShortcutOfTheFolderTheDialogIsAlreadyInIsSuccess()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                Shortcut(w, PmPackage);

                JSONNode r = Shortcut(w, PmPackage);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(PmRoot, fb.CurrentPath);
            }
        }

        // ------------------------------------------------ G-025 reopened (PM session, 2026-11-15)
        // Live: after a package shortcut VaM's dialog says CurrentPath =
        // "AddonPackages/<pkg>.var:/Saves/...", while its file buttons carry "<pkg>:/Saves/...".
        // The same folder in VaM's two package forms; pick refused it as a third-party move.

        const string VarDir = "AddonPackages/Holomancer.PossessionManager.1.var:/Saves/PluginData/JayJayWon/UIAssist";

        [Theory]
        [InlineData("AddonPackages/Holomancer.PossessionManager.1.var:/Saves/PluginData/JayJayWon/UIAssist")]
        [InlineData("AllPackages/Holomancer.PossessionManager.1.var:/Saves/PluginData/JayJayWon/UIAssist")]
        [InlineData(@"AddonPackages\Holomancer.PossessionManager.1.VAR:\Saves\PluginData\JayJayWon\UIAssist\")]
        public void G025_PickInsideAPackageWhenTheDialogNamesItsFolderTheVarWay(string current)
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                fb.GotoDirectory(current, null, false, false);
                string file = PmRoot + "Saves/PluginData/JayJayWon/UIAssist/Possession Manager.uiap";
                fb.Stub_SetFiles(file);

                JSONNode r = Act(w, Args.Of("mode", "pick",
                                            "name", "Possession Manager.uiap", "confirm", "true"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(file, fb.Stub_LastCallbackPath);
            }
        }

        [Fact]
        public void G025_APathRelativeToAPackageFolderWorksAcrossTheTwoForms()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                fb.GotoDirectory(VarDir, null, true, false);   // flatten: files from subfolders
                string a = PmRoot + "Saves/PluginData/JayJayWon/UIAssist/a/Same.uiap";
                string b = PmRoot + "Saves/PluginData/JayJayWon/UIAssist/b/Same.uiap";
                fb.Stub_SetFiles(a, b);

                JSONNode r = Act(w, Args.Of("mode", "pick",
                                            "name", "b/Same.uiap", "confirm", "true"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(b, fb.Stub_LastCallbackPath);
            }
        }

        [Fact]
        public void G025_ANOTHER_PackagesFileIsStillRefused()
        {
            // The two forms are equal only for the SAME package: a list from another one is the
            // third-party move the guard is for.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                fb.GotoDirectory(VarDir, null, false, false);
                fb.Stub_SetFiles("Someone.Else.1:/Saves/PluginData/JayJayWon/UIAssist/X.uiap");

                JSONNode r = Act(w, Args.Of("mode", "pick",
                                            "name", "X.uiap", "confirm", "true"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Null(fb.Stub_LastCallbackPath);
                // goto cannot reach a package folder (its colon is refused), so the advice must
                // point at the dialog's own package shortcut instead.
                Assert.Contains("shortcut", r["error"].Value);
            }
        }

        [Theory]
        [InlineData("AddonPackages/A.B.1.var:/Saves/x", "A.B.1:/Saves/x")]
        [InlineData("AllPackages/A.B.1.VAR:/Saves/x/", "A.B.1:/Saves/x")]
        [InlineData(@"A.B.1:\Saves\x", "A.B.1:/Saves/x")]
        [InlineData("Saves/scene", "Saves/scene")]
        // A package in a SUBFOLDER of AddonPackages is not a package address anywhere in this
        // file (IsPackageHead), so it is left alone: refused, never wrongly matched. Unverified
        // live: what CurrentPath reads after a shortcut into such a package.
        [InlineData("AddonPackages/Sub/A.B.1.var:/Saves/x", "AddonPackages/Sub/A.B.1.var:/Saves/x")]
        [InlineData("AddonPackages/A.B.1.zip:/Saves/x", "AddonPackages/A.B.1.zip:/Saves/x")]
        // Review I1: a package ROOT -- the trailing '/' must not hide the ':/'.
        [InlineData("AddonPackages/A.B.1.var:/", "A.B.1:")]
        [InlineData("A.B.1:/", "A.B.1:")]
        // Review I2: only a REAL package name is rewritten -- "C.var" would become drive "C:".
        [InlineData("AddonPackages/C.var:/Saves", "AddonPackages/C.var:/Saves")]
        [InlineData("AddonPackages/a b.1.var:/Saves", "AddonPackages/a b.1.var:/Saves")]
        [InlineData("AddonPackages/A.B.x.var:/Saves", "AddonPackages/A.B.x.var:/Saves")]
        // Review M4: the store name is matched exactly, as IsPackageHead matches it.
        [InlineData("addonpackages/A.B.1.var:/Saves/x", "addonpackages/A.B.1.var:/Saves/x")]
        [InlineData("C:/Games/VaMX/Saves", "C:/Games/VaMX/Saves")]
        public void G025_TheCanonicalFormOfAFolder(string path, string canonical)
        {
            Assert.Equal(canonical, VamMcp.VamMcpBridge.T_UiFileCanonical(path));
        }

        [Fact]
        public void G025_ADriveCLookalikePackageNeverMatchesADriveList()
        {
            // Review I2: "AddonPackages/C.var:/Saves" must not equal a desynced "C:/Saves" list.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                fb.selectOnClick = false;      // a plain selection, not a confirm
                fb.GotoDirectory("AddonPackages/C.var:/Saves", null, false, false);
                fb.Stub_SetFiles("C:/Saves/X.json");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "X.json"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
            }
        }

        [Fact]
        public void G025_APickAtThePackageRootWorks()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                fb.GotoDirectory("AddonPackages/Holomancer.PossessionManager.1.var:/", null, true, false);
                string file = PmRoot + "Saves/PluginData/JayJayWon/UIAssist/PM.uiap";
                fb.Stub_SetFiles(file);

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "PM.uiap",
                                            "confirm", "true"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(file, fb.Stub_LastCallbackPath);
            }
        }

        [Fact]
        public void G025_TheReverseDirectionAndTheOtherStoreMatchToo()
        {
            // CurrentPath in the colon form, the list in the AllPackages .var form: one package.
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                fb.GotoDirectory(PmRoot + "Saves/PluginData", null, false, false);
                string file = "AllPackages/Holomancer.PossessionManager.1.var:/Saves/PluginData/P.uiap";
                fb.Stub_SetFiles(file);

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "P.uiap",
                                            "confirm", "true"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void G025_TheAmbiguityMessageNamesFilesRelativeAcrossTheTwoForms()
        {
            using (var w = new VamWorld())
            {
                var fb = LoadDialog(w);
                fb.GotoDirectory(VarDir, null, true, false);
                fb.Stub_SetFiles(PmRoot + "Saves/PluginData/JayJayWon/UIAssist/a/Same.uiap",
                                 PmRoot + "Saves/PluginData/JayJayWon/UIAssist/b/Same.uiap");

                JSONNode r = Act(w, Args.Of("mode", "pick", "name", "Same.uiap",
                                            "confirm", "true"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("a/Same.uiap", r["error"].Value);
                Assert.Contains("b/Same.uiap", r["error"].Value);
            }
        }
    }
}
