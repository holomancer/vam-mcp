// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Recovery puts back ONLY what the content check found missing.
//
// The distinction that matters most here is between "we could not put it back" and "you do not
// have this package". No retry produces content the machine lacks: it needs an install, so calling
// that a failure would send a caller to debug the wrong thing.
//
// Recovery reuses MountCoreCo and TryActivate rather than re-implementing either, so it cannot
// drift from what wear_item does.
using MVR.FileManagement;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class SceneRecoveryTests
    {
        const string ScenePath = "Saves/scene/MyScene.json";
        const string Pkg = "Creator.Pack.1";
        const string Dress = Pkg + ":/Custom/Clothing/Female/Creator/Dress/dress.vam";
        const string OnDemandPath = "C:/Games/VaMX/AllPackages/Creator.Pack.1.var";

        static string SceneWanting(string item)
        {
            return "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":[{"
                + "\"id\":\"geometry\",\"clothing\":[{\"id\":\"" + item + "\",\"enabled\":\"true\"}],"
                + "\"hair\":[]}]}]}";
        }

        /// <summary>An item that ARRIVED: catalogued AND worn.</summary>
        /// <remarks>
        /// `active = true` matters: the stub defaults it to FALSE, which is a catalogued item that
        /// is NOT worn, and a scene with one is not complete.
        /// </remarks>
        static DAZClothingItem Wearable(string path)
        {
            return new DAZClothingItem
            {
                uid = path,
                dynamicRuntimeLoadPath = path,
                displayName = "dress",
                active = true,
            };
        }

        static JSONNode Load(VamWorld w, string recover = null)
        {
            FileManager.Stub_FileText[ScenePath] = SceneWanting(Dress);
            SuperController.singleton.isLoading = false;
            SuperController.singleton.LoadedSceneName = "MyScene";

            var args = Args.Of("path", ScenePath, "timeout", "1.0");
            if (recover != null) args["recover"] = recover;
            var payload = new JSONClass();
            payload["tool"] = "load_scene";
            payload["arguments"] = args;

            w.Bridge.T_Dispatch(payload, "r-1");
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            return w.Bridge.LastReply["content"];
        }

        [Fact]
        public void AMissingItemIsPUTBACK()
        {
            // The package IS installed and the item surfaces on a catalog rebuild -- exactly the
            // silent-drop case, which is recoverable and should simply be fixed.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];
                geo.Stub_PendingClothing.Add(Wearable(Dress));

                JSONNode content = Load(w);

                Assert.False(content["contentCheck"]["complete"].AsBool, "the drop must be seen");
                Assert.Equal(1, content["recovery"]["attempted"].AsInt);
                Assert.Equal(1, content["recovery"]["recovered"].AsInt);
                Assert.True(content["recovery"]["complete"].AsBool);
                Assert.Equal("recovered", content["recovery"]["items"][0]["outcome"].Value);
                // Recovery time is reported apart from the settle wait, so that two load times can
                // be compared without it.
                Assert.True(content["recoverySec"].AsFloat > 0f, content.ToString(""));
            }
        }

        [Fact]
        public void AnUNINSTALLEDPackageIsReportedAsSuchNotAsAFailure()
        {
            // Retrying cannot help, so labelling it a failure would send the caller to debug the
            // hub instead of installing the package.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];   // package never installed

                JSONNode content = Load(w);

                JSONNode row = content["recovery"]["items"][0];
                Assert.Equal("package_not_installed", row["outcome"].Value);
                Assert.Equal(Pkg, row["package"].Value);
                Assert.Contains("not installed", row["detail"].Value);
                Assert.Equal(1, content["recovery"]["packageNotInstalled"].AsInt);
            }
        }

        [Fact]
        public void AnItemItsInstalledPackageLacksIsReportedAsSuch()
        {
            // The scene names a path the installed package does not contain. Not "mounted but did
            // not appear": the package's own file list says why.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, OnDemandPath, true, 0);
                vp.FileEntries.Add(FileManager.Stub_Entry("Custom/Clothing/Female/Creator/Dress/other.vam"));
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];

                JSONNode content = Load(w);

                JSONNode row = content["recovery"]["items"][0];
                Assert.Equal("not_in_package", row["outcome"].Value);
                Assert.Contains("does not contain", row["detail"].Value);
            }
        }

        [Fact]
        public void AnUninstalledPackageLeavesRecoveryINCOMPLETE()
        {
            // Nothing FAILED, but the scene is still not what the file asked for. Reporting
            // complete here would tell the caller everything is fine while an item is absent.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");

                JSONNode content = Load(w);

                Assert.False(content["recovery"]["complete"].AsBool);
                Assert.Equal(0, content["recovery"]["recovered"].AsInt);
            }
        }

        [Fact]
        public void NothingIsRecoveredWhenTheSceneIsALREADYCOMPLETE()
        {
            // Recovery must not run on a healthy load: re-mounting content that arrived fine is
            // slower and touches state nobody asked it to touch.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[] { Wearable(Dress) };

                JSONNode content = Load(w);

                Assert.True(content["contentCheck"]["complete"].AsBool);
                // Asserted on the SERIALISED form: SimpleJSON hands back a DEFAULT node for a
                // missing key, so a null/empty check cannot tell "absent" from "present but empty".
                Assert.DoesNotContain("\"recovery\"", content.ToString(""));
            }
        }

        [Fact]
        public void RECOVERFalseOptsOutAndLeavesTheOBSERVATIONIntact()
        {
            // A caller who wants the raw measurement must be able to get it -- and must still get
            // the verification, because opting out of the fix is not opting out of the diagnosis.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];
                geo.Stub_PendingClothing.Add(Wearable(Dress));

                JSONNode content = Load(w, recover: "false");

                Assert.False(content["contentCheck"]["complete"].AsBool);
                Assert.DoesNotContain("\"recovery\"", content.ToString(""));
            }
        }

        [Fact]
        public void RecoveryIsON_BY_DEFAULT()
        {
            // A scene that silently lost items is not what the caller asked for; leaving it broken
            // by default would make the verification a report nobody can act on.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];
                geo.Stub_PendingClothing.Add(Wearable(Dress));

                JSONNode content = Load(w);   // no `recover` argument at all

                Assert.Equal(1, content["recovery"]["recovered"].AsInt);
            }
        }

        // ---- the time budget ------------------------------------------------------------------

        static JSONNode Repair(VamWorld w, string timeout)
        {
            FileManager.Stub_FileText[ScenePath] = SceneWanting(Dress);
            SuperController.singleton.isLoading = false;
            SuperController.singleton.LoadedSceneName = "MyScene";
            w.Bridge.T_RepairSceneOp(Args.Of("path", ScenePath, "timeout", timeout), "rp-1");
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1], 40000);
            return w.Bridge.LastReply["content"];
        }

        [Fact]
        public void ASlowItemGetsTheLeftoverBudgetAfterThePerItemCap()
        {
            // A slow mount (~30 s) must be recovered by a repair with its longest budget (a longer
            // `timeout` is capped at 160 s): the 20 s cap per item is a FIRST pass, and what
            // remains goes to the items that timed out in it.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];
                int appearAt = UnityEngine.Time.frameCount + 30 * 60;
                UnityEngine.Time.Stub_FrameAdvanced = () =>
                {
                    if (UnityEngine.Time.frameCount == appearAt) geo.Stub_PendingClothing.Add(Wearable(Dress));
                };
                try
                {
                    JSONNode content = Repair(w, "300");
                    Assert.Equal("recovered", content["recovery"]["items"][0]["outcome"].Value);
                }
                finally { UnityEngine.Time.Stub_FrameAdvanced = null; }
            }
        }

        [Fact]
        public void AnItemThatRunsOutOfTimeSaysSoNotNotInstalled()
        {
            // A step that ran out of time is "timed_out" with how long it waited -- never
            // "package_not_installed ... no amount of retrying will produce the item".
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 0);   // registered, entries never arrive
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];
                JSONNode content = Repair(w, "30");
                JSONNode row = content["recovery"]["items"][0];
                Assert.Equal("timed_out", row["outcome"].Value);
                Assert.True(row["waitedSec"].AsFloat > 0f, row.ToString(""));
                Assert.Contains("vam_core_repair_scene", row["detail"].Value);
                Assert.Equal(1, content["recovery"]["timedOut"].AsInt);
            }
        }

        [Fact]
        public void APackageNobodyCanFindFailsFast()
        {
            // Neither VPB nor VaM knows the package. Polling for it would spend the whole 20 s item
            // budget, and six such items would use up the 120 s of a load's recovery.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];
                FileManager.Stub_FileText[ScenePath] = SceneWanting(Dress);
                SuperController.singleton.isLoading = false;
                SuperController.singleton.LoadedSceneName = "MyScene";
                w.Bridge.T_RepairSceneOp(Args.Of("path", ScenePath, "timeout", "120"), "rp-ff");
                int frames = Coro.RunToCompletion(
                    w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1], 40000);
                JSONNode row = w.Bridge.LastReply["content"]["recovery"]["items"][0];
                Assert.Equal("package_not_installed", row["outcome"].Value);
                Assert.True(frames < 5 * 60, "frames=" + frames);
            }
        }

        [Fact]
        public void ANewSceneOrAMergeSaysWhyRecoveryDidNotRun()
        {
            // Both force recovery off; the caller never passed recover:false. A load that never
            // finishes says that first.
            foreach (bool finishes in new[] { false, true })
            {
                using (var w = new VamWorld())
                {
                    var payload = new JSONClass();
                    payload["tool"] = "load_scene";
                    payload["arguments"] = Args.Of("new", "true", "timeout", "1.0");
                    SuperController.singleton.isLoading = false;
                    w.Bridge.T_ObserveFrame();   // subscribes to VaM's scene-loaded event
                    w.Bridge.T_Dispatch(payload, "r-new");
                    System.Collections.IEnumerator routine =
                        w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1];
                    Assert.True(routine.MoveNext());
                    if (finishes) w.Controller.onSceneLoadedHandlers();
                    Coro.RunToCompletion(routine);
                    Assert.Equal(finishes ? "a new scene" : "the scene did not commit",
                        w.Bridge.LastReply["content"]["recoveryNotRun"].Value);
                }
            }
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = false;

                FileManager.Stub_FileText[ScenePath] = SceneWanting(Dress);
                SuperController.singleton.LoadedSceneName = "MyScene";
                var merge = new JSONClass();
                merge["tool"] = "load_scene";
                merge["arguments"] = Args.Of("path", ScenePath, "merge", "true", "timeout", "1.0");
                w.Bridge.T_Dispatch(merge, "r-merge");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
                Assert.Equal("a merge-load", w.Bridge.LastReply["content"]["recoveryNotRun"].Value);
            }
        }

        [Fact]
        public void AnUncheckedSceneIsNotReportedAsACompleteRecovery()
        {
            // An unreadable scene file leaves contentCheck.checked=false. A recovery would run over
            // nothing and report complete=true, so none runs.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");
                SuperController.singleton.isLoading = false;
                SuperController.singleton.LoadedSceneName = "MyScene";
                FileManager.Stub_Files.Add(ScenePath);
                FileManager.Stub_FileText.Remove(ScenePath);
                var payload = new JSONClass();
                payload["tool"] = "load_scene";
                payload["arguments"] = Args.Of("path", ScenePath, "timeout", "1.0");
                w.Bridge.T_Dispatch(payload, "r-unread");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
                JSONClass c = (JSONClass)w.Bridge.LastReply["content"];
                Assert.False(c.HasKey("recovery"), c.ToString(""));
                Assert.Equal("the content check could not run", c["recoveryNotRun"].Value);
            }
        }

    }
}
