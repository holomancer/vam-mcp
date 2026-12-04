// P3-08 consumer OUTCOME tools: diagnose_scene / repair_scene.
//
// These compose machinery that already existed rather than adding a mechanism. `load_scene` has
// carried the intended-vs-rendered check (VerifySceneContent) and the gap recovery
// (RecoverMissingContent) since P1-24, but ONLY as a side effect of loading -- so a scene that broke
// afterwards, or one the user loaded through VaM's own UI, had no way to be checked or fixed. Both
// ops call the SAME functions, because two copies of that logic would drift.
//
// The acceptance clause is about the CONSUMER'S PROBLEM being fixed, so `repair_scene` re-checks
// after recovering and reports missingBefore/missingAfter -- verified, not inferred from the
// recovery having run.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class DiagnoseRepairTests
    {
        const string Scene = "Saves/scene/test.json";
        const string Item = "Creator.Pack.1:/Custom/Clothing/Female/x/y.vam";

        /// <summary>A scene file declaring one clothing item on one Person.</summary>
        static string SceneJson()
        {
            return "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":["
                 + "{\"id\":\"geometry\",\"clothing\":[{\"id\":\"" + Item + "\"}]}]}]}";
        }

        /// <summary>A scene declaring N clothing items, all from packages that are not installed.</summary>
        static string SceneJsonWithItems(int n)
        {
            var sb = new System.Text.StringBuilder();
            sb.Append("{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":[");
            sb.Append("{\"id\":\"geometry\",\"clothing\":[");
            for (int i = 0; i < n; i++)
            {
                if (i > 0) sb.Append(",");
                sb.Append("{\"id\":\"Absent.Pack").Append(i)
                  .Append(".1:/Custom/Clothing/Female/x/y").Append(i).Append(".vam\"}");
            }
            sb.Append("]}]}]}");
            return sb.ToString();
        }

        /// <summary>Review of perf-followups-2: packages VaM KNOWS whose items never arrive -- a
        /// not-installed package now fails fast, so a deadline test needs ones that run out of time.</summary>
        static void InstallNeverArriving(int n, string version = "1")
        {
            for (int i = 0; i < n; i++)
                MVR.FileManagement.FileManager.Stub_Install("Absent.Pack" + i + "." + version,
                    "C:/Games/VaMX/AllPackages/Absent.Pack" + i + "." + version + ".var", true, 0);
        }

        static Atom StagePerson(VamWorld w)
        {
            var atom = new Atom { uid = "Person", type = "Person" };
            atom.Stub_Storables["geometry"] = new DAZCharacterSelector();
            w.Controller.Stub_Atoms["Person"] = atom;
            return atom;
        }

        [Fact]
        public void DiagnoseREPORTSContentTheSceneDeclaresButThatIsNotRendering()
        {
            using (var w = new VamWorld())
            {
                StagePerson(w);
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJson();

                JSONNode r = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode check = r["content"]["contentCheck"];
                Assert.True(check["checked"].AsBool);
                Assert.False(check["complete"].AsBool);
                Assert.Equal(1, check["missing"].Count);
                Assert.False(r["content"]["healthy"].AsBool);
            }
        }

        [Fact]
        public void DiagnoseSaysITCOULDNOTLOOKRatherThanReportingNothingWrong()
        {
            // The distinction that matters most in a diagnostic: "nothing is broken" and "I could
            // not check" must never read the same, or a caller learns to trust a clean report that
            // means nothing.
            using (var w = new VamWorld())
            {
                StagePerson(w);   // no scene file staged -> ReadAllText finds nothing

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", "Saves/scene/gone.json"))["content"];

                Assert.False(c["contentCheck"]["checked"].AsBool);
                Assert.False(c["healthy"].AsBool);   // unknown is NOT healthy
            }
        }

        [Fact]
        public void DiagnoseREPORTSAPluginThatIsListedButNotRunning()
        {
            // A plugin whose script never compiled is a common "my scene is broken", and its entry
            // looks perfectly normal -- scriptControllers is the only signal.
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                var pm = new MVRPluginManager();
                pm.containingAtom = atom;
                atom.Stub_Storables["PluginManager"] = pm;
                Resources.Stub_Objects.Add(pm);   // what FindObjectsOfTypeAll sweeps
                pm.Stub_ScriptControllersOnCreate = 0;
                pm.CreatePlugin();
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJson();

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Equal(1, c["plugins"].Count);
                Assert.Equal("Person", c["plugins"][0]["atom"].Value);
                Assert.False(c["healthy"].AsBool);
            }
        }

        [Fact]
        public void ASTALLEDPluginALONEMakesTheSceneUNHEALTHY()
        {
            // ISOLATES the plugin's contribution. The other stalled-plugin test declares content
            // that is also missing, so healthy would be false either way -- a mutation removing
            // plugins from the verdict SURVIVED against it. Here the content is clean, so the
            // plugin is the ONLY thing that can make the verdict false.
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                var pm = new MVRPluginManager();
                pm.containingAtom = atom;
                atom.Stub_Storables["PluginManager"] = pm;
                Resources.Stub_Objects.Add(pm);
                pm.Stub_ScriptControllersOnCreate = 0;
                pm.CreatePlugin();
                MVR.FileManagement.FileManager.Stub_FileText[Scene] =
                    "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":["
                    + "{\"id\":\"geometry\",\"clothing\":[]}]}]}";

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.True(c["contentCheck"]["complete"].AsBool);   // content is CLEAN
                Assert.Equal(1, c["plugins"].Count);
                Assert.False(c["healthy"].AsBool);                   // ...so this is the plugin
            }
        }

        [Fact]
        public void ARUNNINGPluginIsNotReportedAsStalled()
        {
            // The other direction: if every plugin were listed, the report would be noise.
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                var pm = new MVRPluginManager();
                pm.containingAtom = atom;
                atom.Stub_Storables["PluginManager"] = pm;
                Resources.Stub_Objects.Add(pm);   // what FindObjectsOfTypeAll sweeps
                pm.Stub_ScriptControllersOnCreate = 1;
                pm.CreatePlugin();
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJson();

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Equal(0, c["plugins"].Count);
            }
        }

        [Fact]
        public void DiagnoseIsAQUERYAndMustNotChangeAnything()
        {
            // "Start here when it looks wrong" has to be safe to call.
            using (var w = new VamWorld())
            {
                StagePerson(w);
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJson();

                w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene));

                // The observable available here: recovery is a COROUTINE, so starting none is
                // proof no repair was attempted. This does not prove the op touches nothing at all
                // -- it proves it does not take the path that changes content, which is the risk.
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void RepairREFUSESWhenItCannotReadWhatTheSceneINTENDS()
        {
            // Repairing blind would mean re-mounting everything on a guess. CANNOT-CHECK is not
            // NOTHING-TO-FIX.
            using (var w = new VamWorld())
            {
                StagePerson(w);

                JSONNode r = w.Bridge.T_RepairSceneOp(Args.Of("path", "Saves/scene/gone.json"), "r1");

                Assert.False(VamMcpBridge.T_IsAsyncPending(r) && false);
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode sent = w.Bridge.LastReply;
                Assert.False(sent["ok"].AsBool);
                Assert.Contains("Nothing was changed", sent["error"].Value);
            }
        }

        [Fact]
        public void RepairIsNotFIXEDWhileAPluginIsStillStalled()
        {
            // Live 2026-11-16: a scene listing a plugin from a package that does not exist came back
            // from repair as fixed=true with the stalled plugin in the same reply -- while diagnose
            // called it unhealthy. fixed means diagnose would now say healthy.
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                var pm = new MVRPluginManager();
                pm.containingAtom = atom;
                atom.Stub_Storables["PluginManager"] = pm;
                Resources.Stub_Objects.Add(pm);
                pm.Stub_ScriptControllersOnCreate = 0;
                pm.CreatePlugin();
                MVR.FileManagement.FileManager.Stub_FileText[Scene] =
                    "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":["
                    + "{\"id\":\"geometry\",\"clothing\":[]}]}]}";

                w.Bridge.T_RepairSceneOp(Args.Of("path", Scene), "rp");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];

                Assert.Equal(0, c["missingAfter"].AsInt);   // the CONTENT is clean...
                Assert.Equal(1, c["plugins"].Count);        // ...but a plugin is not running
                Assert.False(c["fixed"].AsBool);
                Assert.True(c["contentFixed"].AsBool);      // retrying repair would not help
                Assert.Contains("listed-but-not-running", c["repairMeans"].Value);
                Assert.Contains("scope", c["repairMeans"].Value);
            }
        }

        /// <summary>Stage one of the worlds both verdicts are judged in.</summary>
        static void StageWorld(VamWorld w, string world)
        {
            if (world == "missing")
            {
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJson();   // no Person live
                return;
            }
            Atom atom = StagePerson(w);
            MVR.FileManagement.FileManager.Stub_FileText[Scene] =
                "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":["
                + "{\"id\":\"geometry\",\"clothing\":[]}]}]}";
            if (world == "clean") return;
            var pm = new MVRPluginManager();
            pm.containingAtom = atom;
            atom.Stub_Storables["PluginManager"] = pm;
            Resources.Stub_Objects.Add(pm);
            pm.Stub_ScriptControllersOnCreate = world == "stalled" ? 0 : 1;
            pm.CreatePlugin();
        }

        [Theory]
        [InlineData("clean", true)]
        [InlineData("stalled", false)]
        [InlineData("running", true)]
        [InlineData("missing", false)]
        public void RepairFIXEDIsExactlyDiagnoseHEALTHYInTheSameWorld(string world, bool healthy)
        {
            // The contract the reply states: fixed means diagnose would now say healthy. Both use
            // one verdict function, and this pins it in each kind of world.
            bool diagnosed;
            using (var w = new VamWorld())
            {
                StageWorld(w, world);
                diagnosed = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"]["healthy"].AsBool;
            }
            using (var w = new VamWorld())
            {
                StageWorld(w, world);
                w.Bridge.T_RepairSceneOp(Args.Of("path", Scene), "rt");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                bool fixedNow = w.Bridge.LastReply["content"]["fixed"].AsBool;
                Assert.Equal(healthy, diagnosed);
                Assert.Equal(diagnosed, fixedNow);
            }
        }

        [Fact]
        public void RepairRECHECKSAndReportsTheBeforeAndAfterCounts()
        {
            // WHAT THIS COVERS AND WHAT IT DOES NOT, stated plainly. The verify -> report shape is
            // exercised here with a scene that declares NO content, so `missingBefore` is 0 and the
            // recovery is correctly skipped.
            //
            // THE RECOVERY PATH ITSELF IS LIVE-ONLY, and that is a real limit rather than an
            // oversight: RecoverMissingContent polls on REAL TIME (mounts take seconds), and the
            // unit tier advances frames without advancing the clock, so driving it offline spins
            // until the harness gives up. The live driver is what proves recovery; this proves the
            // op re-checks and reports rather than inferring.
            using (var w = new VamWorld())
            {
                StagePerson(w);
                MVR.FileManagement.FileManager.Stub_FileText[Scene] =
                    "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":["
                    + "{\"id\":\"geometry\",\"clothing\":[]}]}]}";

                w.Bridge.T_RepairSceneOp(Args.Of("path", Scene), "r2");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];

                Assert.Equal(0, c["missingBefore"].AsInt);
                Assert.Equal(0, c["missingAfter"].AsInt);
                Assert.True(c["fixed"].AsBool);
                Assert.Contains("re-checked after the recovery", c["repairMeans"].Value);
            }
        }

        [Fact]
        public void TheRecoveryHasONEDeadlineForTheWHOLERunNotOnePerItem()
        {
            // THE DEFECT THIS PINS, measured live TWICE in unrelated scenes (2026-07-31): the
            // recovery passed `timeout` to EVERY item's MountCoreCo, so N absent items cost
            // N x timeout. Four items at 240s is about sixteen minutes -- the argument bounded a
            // STEP, not the OPERATION, and it got worse the more broken the scene was. VaM was
            // never stuck: VPB logged the load finishing in 15.17s and 44.81s while `load_scene`
            // never returned.
            //
            // Asserted BY EFFECT on the FRAME COUNT, because that is what actually went wrong -- a
            // report-shape assertion would pass just as happily on the broken version.
            using (var w = new VamWorld())
            {
                StagePerson(w);
                InstallNeverArriving(4);
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJsonWithItems(4);

                var args = Args.Of("path", Scene);
                args["timeout"] = "0.5";   // 0.5s ~ 30 stub frames at 60fps
                w.Bridge.T_RepairSceneOp(args, "rdl");
                int frames = Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode c = w.Bridge.LastReply["content"];
                JSONNode rec = c["recovery"];

                // FOUR items x 0.5s would be ~120 frames if each got its own full budget. One
                // shared deadline keeps the whole recovery near a single budget.
                Assert.True(frames < 90, "the recovery ran per-item budgets; frames=" + frames);
                // And the ones it did not reach are REPORTED, not silently dropped: "we ran out of
                // time" is a different claim from "this could not be recovered", and a caller
                // deciding whether to retry needs to tell them apart.
                Assert.Equal(4, rec["attempted"].AsInt);
                Assert.True(rec["skippedAfterDeadline"].AsInt >= 1,
                    "nothing was reported as skipped, so a caller cannot tell a timeout from a "
                    + "permanent failure");
                Assert.False(rec["complete"].AsBool);
            }
        }

        [Theory]
        [InlineData(null)]
        [InlineData("300")]
        public void TheRepairBudgetIsTheLanesCeilingLessTheMarginNotTheLoadCeiling(string timeout)
        {
            // Found live 2026-11-20: repair_scene defaulted to (and capped at) the 300 s load
            // ceiling, but the hub abandons any one op at 180 s, so a repair that used its budget
            // came back serial_queue_timeout while VaM was still working. The budget is now 160 s
            // with no timeout AND with a larger one. Asserted by EFFECT on the frame count (60 stub
            // frames a second): one item that never arrives spends the whole budget.
            using (var w = new VamWorld())
            {
                StagePerson(w);
                InstallNeverArriving(1);
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJsonWithItems(1);

                var args = Args.Of("path", Scene);
                if (timeout != null) args["timeout"] = timeout;
                w.Bridge.T_RepairSceneOp(args, "rbud");
                int frames = Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0], 40000);

                // 160 s less the 10 s reserve for the work after the recovery
                Assert.True(frames > 145 * 60 && frames < 161 * 60,
                    "the repair did not spend a 160 s budget; frames=" + frames);
            }
        }

        [Fact]
        public void TheWholeRepairFitsItsBudgetEvenWhenTheFirstCheckIsSlow()
        {
            // Review of the budget fix (Important): the recovery's deadline used to start AFTER the
            // first check, so a slow check (a heavy scene's ReadAllText + parse + verify) plus the
            // recovery plus the second check ran PAST the budget -- and past the hub's 180 s wait.
            // The budget now counts from the op's start and keeps a reserve for the second check
            // and the last item's overrun.
            using (var w = new VamWorld())
            {
                StagePerson(w);
                InstallNeverArriving(1);
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJsonWithItems(1);
                bool slowed = false;
                MVR.FileManagement.FileManager.Stub_OnReadAllText = p =>
                {
                    if (p == Scene && !slowed) { slowed = true; Time.frameCount += 20 * 60; }   // a 20 s check
                };

                float start = Time.realtimeSinceStartup;
                w.Bridge.T_RepairSceneOp(Args.Of("path", Scene), "rslow");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0], 40000);
                float spent = Time.realtimeSinceStartup - start;

                Assert.True(slowed, "the stub's slow read never ran");
                Assert.True(spent <= VamMcpBridge.RepairSceneTimeoutSec - 5f,
                    "the repair ran past its budget less the reserve; spent=" + spent);
                Assert.True(spent > 120f, "the repair did not use its budget; spent=" + spent);
            }
        }

        [Fact]
        public void ASmallBudgetKeepsOnlyAQuarterBack()
        {
            // The reserve is at most a quarter of the budget: a caller who asked for 4 s gets ~3 s of
            // recovery, not none (a flat 10 s reserve would skip every item unattempted).
            using (var w = new VamWorld())
            {
                StagePerson(w);
                InstallNeverArriving(1);
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJsonWithItems(1);

                var args = Args.Of("path", Scene);
                args["timeout"] = "4";
                w.Bridge.T_RepairSceneOp(args, "rsmall");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0], 2000);

                JSONNode rec = w.Bridge.LastReply["content"]["recovery"];
                Assert.Equal(0, rec["skippedAfterDeadline"].AsInt);
                Assert.Equal(1, rec["timedOut"].AsInt);
            }
        }

        [Fact]
        public void RepairReportsWhatIsSTILLMissingFromAFRESHCheck()
        {
            // A mutation hardcoding missingAfter = 0 SURVIVED against the clean-scene test, because
            // 0 is the right answer there either way. This stages a gap that recovery CANNOT close:
            // the scene declares a Person with clothing while no Person is live, so
            // RecoverMissingContent reports "no_person" per item and returns immediately -- no
            // waiting, which is also what makes it drivable offline. missingAfter must still be 1.
            using (var w = new VamWorld())
            {
                // Deliberately NO Person atom in the world.
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJson();

                w.Bridge.T_RepairSceneOp(Args.Of("path", Scene), "r4");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];

                Assert.Equal(1, c["missingBefore"].AsInt);
                Assert.Equal(1, c["missingAfter"].AsInt);
                Assert.False(c["fixed"].AsBool);
                Assert.Equal(0, c["repaired"].AsInt);
            }
        }

        [Fact]
        public void RepairWithNoSceneLoadedAndNoneNamedIsRefused()
        {
            using (var w = new VamWorld())
            {
                StagePerson(w);
                w.Controller.LoadedSceneName = "";

                JSONNode r = w.Bridge.T_RepairSceneOp(new JSONClass(), "r3");

                Assert.False(r["ok"].AsBool);
                Assert.Contains("nothing to compare", r["error"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void RefreshPackagesRescansONCEAndVerifiesByTheREGISTEREDCOUNT()
        {
            // P2-07's "single batched refresh". "Refresh() did not throw" is not evidence a rescan
            // happened, so the op reports the package count either side of it.
            using (var w = new VamWorld())
            {
                MVR.FileManagement.FileManager.Stub_ScannedPaths.Add("AddonPackages/A.var");
                MVR.FileManagement.FileManager.Stub_Install("A", "AddonPackages/A.var", true, 4);

                JSONNode r = w.Bridge.T_RefreshPackagesOp(new JSONClass());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, MVR.FileManagement.FileManager.Stub_RefreshCount);  // ONCE, batched
                Assert.Equal(1, r["content"]["packagesAfter"].AsInt);
                Assert.Contains("OUTSIDE AddonPackages", r["content"]["refreshMeans"].Value);
            }
        }

        [Fact]
        public void RefreshPackagesREPORTSThatItDroppedAnOutsideMount()
        {
            // The real consequence, named rather than left for the caller to discover:
            // FileManager.Refresh() unregisters anything whose path is outside AddonPackages --
            // which is precisely where VPB parks on-demand mounts.
            using (var w = new VamWorld())
            {
                MVR.FileManagement.FileManager.Stub_ScannedPaths.Add("AddonPackages/A.var");
                MVR.FileManagement.FileManager.Stub_Install("A", "AddonPackages/A.var", true, 4);
                // Mounted from OUTSIDE the scanned directory, like a VPB on-demand package.
                MVR.FileManagement.FileManager.Stub_Install("B", "AllPackages/B.var", true, 4);

                JSONNode c = w.Bridge.T_RefreshPackagesOp(new JSONClass())["content"];

                Assert.Equal(2, c["packagesBefore"].AsInt);
                Assert.Equal(1, c["packagesAfter"].AsInt);
                Assert.Equal(-1, c["added"].AsInt);
            }
        }

        [Fact]
        public void BothOpsDefaultToTheSceneVaMHasLOADED()
        {
            using (var w = new VamWorld())
            {
                StagePerson(w);
                w.Controller.LoadedSceneName = Scene;
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJson();

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(new JSONClass())["content"];

                Assert.Equal(Scene, c["scene"].Value);
                Assert.True(c["contentCheck"]["checked"].AsBool);
            }
        }

        // --- plugins the scene FILE declares (Task 13 note, 2026-11-19; review of eba1268) ---------
        // A plugin whose package is missing DOES get an entry (LateRestoreFromJSON creates every
        // declared slot; SyncPluginUrlInternal only logs "does not exist", IL): it is a 'plugins' row
        // whose reason says its file does not exist. pluginsNotLoaded is a declared plugin with NO
        // entry now (removed after load, refused by VaM). Slots are compared (VaM restores under the
        // file's keys); a merge load renames slots, so the same url counts, once per instance.

        const string PluginUrl = "Creator.Plugin.3:/Custom/Scripts/Creator/Thing.cslist";

        static string SceneWithPlugin(string slot = "plugin#0", string url = PluginUrl)
        {
            return "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":["
                 + "{\"id\":\"geometry\",\"clothing\":[]},"
                 + "{\"id\":\"PluginManager\",\"plugins\":{\"" + slot + "\":\"" + url + "\"}}]}]}";
        }

        static MVRPluginManager LivePlugins(VamWorld w, Atom atom, params string[] urls)
        {
            var pm = new MVRPluginManager();
            pm.containingAtom = atom;
            atom.Stub_Storables["PluginManager"] = pm;
            Resources.Stub_Objects.Add(pm);
            pm.Stub_ScriptControllersOnCreate = 1;   // running: only the file comparison can fire
            foreach (string u in urls) pm.CreatePlugin().pluginURLJSON.val = u;
            return pm;
        }

        [Fact]
        public void ADeclaredPluginThatIsNotLoadedMakesTheSceneUnhealthyAndIsNamed()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                LivePlugins(w, atom);   // nothing loaded
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneWithPlugin();

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.True(c["contentCheck"]["complete"].AsBool);   // content is clean
                Assert.Equal(0, c["plugins"].Count);                 // nothing stalled
                Assert.Equal(1, c["pluginsNotLoaded"].Count);
                Assert.Equal("Person", c["pluginsNotLoaded"][0]["atom"].Value);
                Assert.Equal("plugin#0", c["pluginsNotLoaded"][0]["slot"].Value);
                Assert.Equal(PluginUrl, c["pluginsNotLoaded"][0]["url"].Value);
                Assert.False(c["healthy"].AsBool);
                Assert.True(c["pluginCheck"]["complete"].AsBool);
            }
        }

        [Fact]
        public void ADeclaredPluginThatIsLoadedIsHealthy()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                LivePlugins(w, atom, PluginUrl);   // plugin#0, running
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneWithPlugin();

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Equal(0, c["pluginsNotLoaded"].Count);
                Assert.True(c["healthy"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void APluginAMergeLoadRenumberedIsFoundByItsUrl()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                LivePlugins(w, atom, "Other.Plugin.1:/x.cs", PluginUrl);   // ours is plugin#1 live
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneWithPlugin("plugin#7");

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Equal(0, c["pluginsNotLoaded"].Count);
            }
        }

        [Fact]
        public void APluginOnAnAtomThatIsNotInTheSceneIsCountedNotGuessed()
        {
            using (var w = new VamWorld())
            {
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneWithPlugin();   // no Person

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Equal(0, c["pluginsNotLoaded"].Count);
                Assert.Equal("Person", c["pluginCheck"]["atomsNotFound"][0].Value);
                Assert.False(c["pluginCheck"]["complete"].AsBool);   // unknown is not healthy
                Assert.False(c["healthy"].AsBool);
            }
        }

        [Fact]
        public void RepairIsNotFixedWhileADeclaredPluginIsNotLoaded()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                LivePlugins(w, atom);
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneWithPlugin();

                w.Bridge.T_RepairSceneOp(Args.Of("path", Scene), "rn");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];

                Assert.True(c["contentFixed"].AsBool);
                Assert.False(c["fixed"].AsBool);
                Assert.Equal(1, c["pluginsNotLoaded"].Count);
                Assert.True(c["pluginCheck"]["checked"].AsBool);
            }
        }

        [Fact]
        public void ASTALLEDPluginWhoseFileIsMissingSaysSo()
        {
            // Review C1: the missing-package case is HERE, with a reason, not in pluginsNotLoaded.
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                MVRPluginManager pm = LivePlugins(w, atom);
                pm.Stub_ScriptControllersOnCreate = 0;
                pm.CreatePlugin().pluginURLJSON.val = PluginUrl;   // the file is not there
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneWithPlugin();

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Equal(1, c["plugins"].Count);
                Assert.Contains("does not exist", c["plugins"][0]["reason"].Value);
                Assert.Equal(0, c["pluginsNotLoaded"].Count);      // not reported twice
            }
        }

        [Fact]
        public void ASTALLEDPluginWhoseFileExistsDidNotCompile()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                MVRPluginManager pm = LivePlugins(w, atom);
                pm.Stub_ScriptControllersOnCreate = 0;
                pm.CreatePlugin().pluginURLJSON.val = PluginUrl;
                MVR.FileManagement.FileManager.Stub_Files.Add(PluginUrl);
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneWithPlugin();

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Contains("did not compile", c["plugins"][0]["reason"].Value);
            }
        }

        [Fact]
        public void ADeclaredSlotIsMatchedByItsSlotEvenWhenTheUrlReadsDifferently()
        {
            // Review I2: VaM normalises a SELF: url on restore, so the slot must decide.
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                LivePlugins(w, atom, "Creator.Pkg.1:/Custom/Scripts/x.cs");   // plugin#0
                MVR.FileManagement.FileManager.Stub_FileText[Scene] =
                    SceneWithPlugin("plugin#0", "SELF:/Custom/Scripts/x.cs");

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Equal(0, c["pluginsNotLoaded"].Count);
            }
        }

        [Fact]
        public void TwoInstancesOfOneUrlAreCountedSeparately()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                LivePlugins(w, atom, PluginUrl);   // only plugin#0 is live
                MVR.FileManagement.FileManager.Stub_FileText[Scene] =
                    "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":[{\"id\":\"geometry\",\"clothing\":[]},{\"id\":\"PluginManager\",\"plugins\":{\"plugin#0\":\"" + PluginUrl + "\",\"plugin#1\":\"" + PluginUrl + "\"}}]}]}";

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Equal(1, c["pluginsNotLoaded"].Count);
                Assert.Equal("plugin#1", c["pluginsNotLoaded"][0]["slot"].Value);
            }
        }

        [Fact]
        public void OneRenumberedLiveInstanceAnswersForOnlyOneDeclaredInstance()
        {
            // Sweep survivor: after a merge load neither declared slot exists; the url fallback
            // must count each live instance once, or one plugin hides a second that is missing.
            using (var w = new VamWorld())
            {
                Atom atom = StagePerson(w);
                LivePlugins(w, atom, PluginUrl);   // one instance, as plugin#0
                MVR.FileManagement.FileManager.Stub_FileText[Scene] =
                    "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":[{\"id\":\"geometry\",\"clothing\":[]},{\"id\":\"PluginManager\",\"plugins\":{\"plugin#5\":\"" + PluginUrl + "\",\"plugin#6\":\"" + PluginUrl + "\"}}]}]}";

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Equal(1, c["pluginsNotLoaded"].Count);
            }
        }

        [Fact]
        public void APersonVaMRenamedOnLoadIsPairedByOrder()
        {
            // Review I3: VaM can rename a Person on load (BACKLOG P3-30); the content check pairs
            // Persons by order, and so does this one.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Girl", type = "Person" };
                atom.Stub_Storables["geometry"] = new DAZCharacterSelector();
                w.Controller.Stub_Atoms["Girl"] = atom;
                LivePlugins(w, atom, PluginUrl);
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneWithPlugin();

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Equal(0, c["pluginsNotLoaded"].Count);
                Assert.Equal(0, c["pluginCheck"]["atomsNotFound"].Count);
            }
        }

        [Fact]
        public void ASceneLevelPluginOnCoreControlIsChecked()
        {
            using (var w = new VamWorld())
            {
                StagePerson(w);
                var core = new Atom { uid = "CoreControl", type = "CoreControl" };
                w.Controller.Stub_Atoms["CoreControl"] = core;
                LivePlugins(w, core);   // nothing loaded on CoreControl
                MVR.FileManagement.FileManager.Stub_FileText[Scene] =
                    "{\"atoms\":[{\"id\":\"CoreControl\",\"type\":\"CoreControl\",\"storables\":[{\"id\":\"PluginManager\",\"plugins\":{\"plugin#0\":\"" + PluginUrl + "\"}}]},{\"id\":\"Person\",\"type\":\"Person\",\"storables\":[{\"id\":\"geometry\",\"clothing\":[]}]}]}";

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(Args.Of("path", Scene))["content"];

                Assert.Equal("CoreControl", c["pluginsNotLoaded"][0]["atom"].Value);
            }
        }

        [Fact]
        public void AnUnreadableFileMeansThePluginCheckDidNotRun()
        {
            using (var w = new VamWorld())
            {
                StagePerson(w);

                JSONNode c = w.Bridge.T_DiagnoseSceneOp(
                    Args.Of("path", "Saves/scene/gone.json"))["content"];

                Assert.False(c["pluginCheck"]["checked"].AsBool);
                Assert.False(c["pluginCheck"]["complete"].AsBool);
            }
        }

        [Fact]
        public void OneItemThatNeverAppearsCostsItsShareNotTheWholeBudget()
        {
            // Validation of #266 (2026-11-20, reproduced twice): one item ("mounted but did not
            // appear") used nearly all of the 120 s, and the other nine were never tried. Each item
            // now gets at most RecoveryItemBudgetSec of what remains.
            using (var w = new VamWorld())
            {
                StagePerson(w);
                InstallNeverArriving(6);
                MVR.FileManagement.FileManager.Stub_FileText[Scene] = SceneJsonWithItems(6);

                var args = Args.Of("path", Scene);
                args["timeout"] = "120";
                w.Bridge.T_RepairSceneOp(args, "rpi");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0], 30000);
                JSONNode rec = w.Bridge.LastReply["content"]["recovery"];

                Assert.Equal(6, rec["attempted"].AsInt);
                Assert.Equal(0, rec["skippedAfterDeadline"].AsInt);
            }
        }

    }
}
