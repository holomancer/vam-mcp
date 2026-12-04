// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-24 (first clause): load_scene must not report success while VaM is still loading.
//
// `SuperController.Load` STARTS a load; it does not finish one. The op used to return
// {loaded: scene} the instant Load was called, so an agent that immediately asked for the atom
// list got the PREVIOUS scene, or a half-built one, with nothing in the reply hinting at it. VaM
// loads run tens of seconds with multi-second freezes, so this is not a narrow race.
//
// These drive the settle gate through the stub's now-settable engine state. The content
// verify-and-recover half of P1-24 is NOT covered here and the task stays open for it.
using MVR.FileManagement;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class LoadSceneTests
    {
        static JSONNode Dispatch(VamWorld w, string scene, string id = "ls-1")
        {
            var payload = new JSONClass();
            payload["tool"] = "load_scene";
            // A short timeout on the never-ready cases: the point is the VERDICT, not the wall
            // clock, and the default 300s is a hang bound rather than an expectation.
            payload["arguments"] = scene == null ? new JSONClass() : Args.Of("path", scene, "timeout", "1.0");
            return w.Bridge.T_Dispatch(payload, id);
        }

        static JSONNode Run(VamWorld w, string scene, string id = "ls-1")
        {
            FileManager.Stub_Files.Add(scene);  // a scene that exists: load_scene refuses one that does not
            JSONNode immediate = Dispatch(w, scene, id);
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate),
                "load_scene must defer -- a load takes tens of seconds; got " + immediate);
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            Assert.Equal(1, w.Bridge.ReplyCountFor(id));
            return w.Bridge.LastReply;
        }

        // A scene that is committed and settled: what "ready" actually means.
        static void Commit(VamWorld w, string name)
        {
            SuperController.singleton.isLoading = false;
            SuperController.singleton.LoadedSceneName = name;
        }

        [Fact]
        public void ItWaitsForTheSceneToCOMMITBeforeReportingReady()
        {
            using (var w = new VamWorld())
            {
                Commit(w, "MyScene");

                JSONNode c = Run(w, "Saves/scene/MyScene.json")["content"];

                Assert.True(c["ready"].AsBool, c.ToString(""));
                Assert.Equal("MyScene", c["sceneName"].Value);
                Assert.Equal("Saves/scene/MyScene.json", c["loaded"].Value);
            }
        }

        [Fact]
        public void AnUNCOMMITTEDSceneIsReportedNotReadyRatherThanAsSuccess()
        {
            // The defect, in the shape an agent would meet it: a scene launched by PATH has no name
            // until it commits, and the old op returned {loaded} regardless. Claiming success here
            // is what sent callers to a half-built scene.
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = false;
                SuperController.singleton.LoadedSceneName = "";  // never commits

                JSONNode r = Run(w, "Saves/scene/MyScene.json");

                Assert.False(r["content"]["ready"].AsBool);
                Assert.Contains("did not commit", r["content"]["note"].Value);
            }
        }

        [Fact]
        public void StillLoadingIsNotReady()
        {
            // isLoading true with a name already set -- the case a name-only check would pass.
            using (var w = new VamWorld())
            {
                SuperController.singleton.LoadedSceneName = "MyScene";
                FileManager.Stub_Files.Add("Saves/scene/MyScene.json");
                JSONNode immediate = Dispatch(w, "Saves/scene/MyScene.json");
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
                SuperController.singleton.isLoading = true;   // OUR load, now running
                Coro.RunToCompletion(
                    w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);

                Assert.False(w.Bridge.LastReply["content"]["ready"].AsBool);
            }
        }

        [Fact]
        public void ATimeoutIsOkFALSE_NotAnError()
        {
            // The load may genuinely still be running, so an error verdict would assert something
            // untrue. Report what was OBSERVED -- the same stance mount_package takes.
            using (var w = new VamWorld())
            {
                SuperController.singleton.LoadedSceneName = "";

                JSONNode r = Run(w, "Saves/scene/MyScene.json");

                Assert.True(r["ok"].AsBool, "a still-loading scene is not a failed call");
                Assert.False(r["content"]["ready"].AsBool);
            }
        }

        [Fact]
        public void AMissingSceneArgumentIsRefusedSYNCHRONOUSLY()
        {
            // A bad request must not cost a coroutine, and must not look like a deferred load.
            using (var w = new VamWorld())
            {
                JSONNode r = Dispatch(w, null);

                Assert.False(VamMcpBridge.T_IsAsyncPending(r));
                Assert.False(r["ok"].AsBool);
            }
        }

        [Fact]
        public void TheLoadItselfIsStillCALLED()
        {
            // Waiting is worthless if the op forgot to start the load. Asserted on the stub's
            // recorded call, not on the reply, because the reply would look identical either way.
            using (var w = new VamWorld())
            {
                Commit(w, "MyScene");

                Run(w, "Saves/scene/MyScene.json");

                Assert.Equal("Saves/scene/MyScene.json", SuperController.singleton.Stub_LoadedPath);
            }
        }

        [Fact]
        public void ALoadWhileAnotherIsRunningIsRefusedNotReportedAsItsOwn()
        {
            // Review 2026-11-18 (IL): LoadInternal returns at once while a load runs ("Already
            // loading file ... Can't load another until complete"), so the op used to wait out
            // the OTHER load and report it as this one.
            using (var w = new VamWorld())
            {
                Commit(w, "Saves/scene/A.json");
                FileManager.Stub_Files.Add("Saves/scene/B.json");
                SuperController.singleton.isLoading = true;

                JSONNode r = Dispatch(w, "Saves/scene/B.json");

                Assert.False(VamMcpBridge.T_IsAsyncPending(r), r.ToString(""));
                Assert.Equal("indeterminate", r["category"].Value);
                Assert.Contains("already loading", r["error"].Value);
                Assert.Null(SuperController.singleton.Stub_LoadedPath);
            }
        }

        [Fact]
        public void ASceneThatDoesNotExistIsRefusedAndNothingIsLoaded()
        {
            // Task eval 2026-11-18 (T12): an agent passed the bare name "GothTrad". VaM's Load fails
            // silently on a path it cannot find, the previous scene stays up with its name, and the
            // op reported {loaded: GothTrad, ready: true} for a reload that never happened.
            using (var w = new VamWorld())
            {
                Commit(w, "Saves/scene/GothTrad.json");
                FileManager.Stub_Files.Remove("GothTrad");

                JSONNode r = Dispatch(w, "GothTrad");

                Assert.False(VamMcpBridge.T_IsAsyncPending(r), r.ToString(""));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("Saves/scene/", r["error"].Value);
                Assert.Null(SuperController.singleton.Stub_LoadedPath);
            }
        }

        // --- 2026-11-20 scene-load progress (G-029): the ceiling, recoverySec, the last-load record --

        static JSONNode LastLoad(VamWorld w)
        {
            var payload = new JSONClass();
            payload["tool"] = "last_load";
            payload["arguments"] = new JSONClass();
            return w.Bridge.T_Dispatch(payload, "ll-1")["content"];
        }

        [Fact]
        public void TheSceneLoadTimeoutDefaultsToTheCeilingAndClampsToIt()
        {
            // A 13-min TGC load must not be "done" at the old 300s cap: the scene-load ops wait up
            // to their own ceiling. An explicit timeout still bounds the wait.
            Assert.Equal(3600f, VamMcpBridge.T_SceneLoadTimeout(new JSONClass()));
            Assert.Equal(5f, VamMcpBridge.T_SceneLoadTimeout(Args.Of("timeout", "5")));
            Assert.Equal(3600f, VamMcpBridge.T_SceneLoadTimeout(Args.Of("timeout", "99999")));
        }

        [Fact]
        public void TheReplyCarriesRecoverySecZeroWhenNoRecoveryRan()
        {
            using (var w = new VamWorld())
            {
                Commit(w, "MyScene");
                FileManager.Stub_Files.Add("Saves/scene/MyScene.json");
                var payload = new JSONClass();
                payload["tool"] = "load_scene";
                payload["arguments"] = Args.Of("path", "Saves/scene/MyScene.json", "recover", "false");
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(payload, "ls-0")));
                Coro.RunToCompletion(
                    w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("0", c["recoverySec"].Value);
            }
        }

        [Fact]
        public void LastLoadIsNullBeforeAnyLoad()
        {
            using (var w = new VamWorld())
            {
                JSONNode c = LastLoad(w);
                Assert.DoesNotContain("lastLoad", c.ToString(""));
                Assert.NotNull(c["isLoading"]);
                Assert.NotNull(c["loadsCompleted"]);
            }
        }

        [Fact]
        public void TheLastLoadIsRecordedLoadingThenDoneWithTheReply()
        {
            using (var w = new VamWorld())
            {
                Commit(w, "MyScene");
                FileManager.Stub_Files.Add("Saves/scene/MyScene.json");
                var payload = new JSONClass();
                payload["tool"] = "load_scene";
                payload["arguments"] = Args.Of("path", "Saves/scene/MyScene.json", "loadId", "load-x");
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(payload, "ls-9")));

                JSONNode during = LastLoad(w)["lastLoad"];
                Assert.Equal("loading", during["state"].Value);
                Assert.Equal("load-x", during["loadId"].Value);
                Assert.Equal("load_scene", during["op"].Value);
                Assert.Equal("Saves/scene/MyScene.json", during["scene"].Value);
                Assert.EndsWith("Z", during["startedUtc"].Value);

                Coro.RunToCompletion(
                    w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);

                JSONNode after = LastLoad(w)["lastLoad"];
                Assert.Equal("done", after["state"].Value);
                Assert.Equal("load-x", after["loadId"].Value);
                Assert.EndsWith("Z", after["finishedUtc"].Value);
                Assert.Equal(w.Bridge.LastReply["content"].ToString(""), after["result"].ToString(""));
                Assert.Equal(w.Bridge.LastReply["content"]["waitedSec"].Value, after["waitedSec"].Value);
            }
        }

        [Fact]
        public void ALoadThatFailsToStartIsRecordedFailed()
        {
            using (var w = new VamWorld())
            {
                Commit(w, "MyScene");
                SuperController.singleton.Stub_LoadThrows = true;
                JSONNode r = Run(w, "Saves/scene/MyScene.json");
                Assert.False(r["ok"].AsBool);
                JSONNode rec = LastLoad(w)["lastLoad"];
                Assert.Equal("failed", rec["state"].Value);
                Assert.Contains("stub load failure", rec["error"].Value);
            }
        }

        // --- final review (2026-11-20): a coroutine that throws or never starts is recorded ------

        static System.Collections.IEnumerator ThrowsAfterAFrame()
        {
            yield return null;
            throw new System.InvalidOperationException("verify blew up");
        }

        [Fact]
        public void ALoadCoroutineThatThrowsMidWayIsAnsweredAndRecordedFailed()
        {
            // Review I3: an exception after Load() used to end the coroutine with no reply, leaving
            // the hub's load "in flight" (every write waiting) for up to two hours.
            using (var w = new VamWorld())
            {
                Coro.RunToCompletion(w.Bridge.T_GuardLoad(ThrowsAfterAFrame(), "g-1"));
                Assert.Equal(1, w.Bridge.ReplyCountFor("g-1"));
                Assert.Equal("internal", w.Bridge.LastReply["category"].Value);
                Assert.Contains("verify blew up", w.Bridge.LastReply["error"].Value);
                JSONNode rec = LastLoad(w)["lastLoad"];
                Assert.Equal("failed", rec["state"].Value);
            }
        }

        [Fact]
        public void ALoadCoroutineThatCannotStartIsRecordedFailed()
        {
            // Review M11: the op answered "could not be started" but the record stayed "loading".
            using (var w = new VamWorld())
            {
                Commit(w, "MyScene");
                FileManager.Stub_Files.Add("Saves/scene/MyScene.json");
                w.Bridge.Stub_StartCoroutineReturnsNull = true;
                JSONNode r = Dispatch(w, "Saves/scene/MyScene.json");
                Assert.False(r["ok"].AsBool);
                Assert.Equal("failed", LastLoad(w)["lastLoad"]["state"].Value);
            }
        }

        // ---- B follow-up (perf validation 2026-11-20): the ceiling is for the COMMIT wait only ----
        // BoobieBeachBounce: VaM finished loading in 148 s, but the recovery pass (one dependency,
        // MR.FireworksV1.latest, that never resolves) ran on the same `timeout` -- now the 3600 s
        // ceiling -- and held the load, and every write behind it, for up to an hour.

        [Fact]
        public void UidSettleAndRecoveryHaveTheirOwnSmallBudgets()
        {
            Assert.Equal(60f, VamMcpBridge.T_UidSettleBudget(3600f));
            Assert.Equal(120f, VamMcpBridge.T_RecoveryBudget(3600f));
            // A smaller caller timeout still bounds them.
            Assert.Equal(5f, VamMcpBridge.T_UidSettleBudget(5f));
            Assert.Equal(5f, VamMcpBridge.T_RecoveryBudget(5f));
        }

        [Fact]
        public void ARecoveryThatNeverSucceedsEndsWithinItsBudgetNotTheCeiling()
        {
            using (var w = new VamWorld())
            {
                Commit(w, "Broken");
                var atom = new Atom { uid = "Person", type = "Person" };
                atom.Stub_Storables["geometry"] = new DAZCharacterSelector();
                w.Controller.Stub_Atoms["Person"] = atom;
                // Known packages whose items never arrive (not a fast "not installed"). Installed
                // under a CONCRETE version, as real packages are: the scene's '.latest' resolves to
                // it the way VaM's GetPackage does (the stub used to match ".latest" as a uid).
                for (int k = 0; k < 10; k++)
                    FileManager.Stub_Install("Absent.Pack" + k + ".1",
                        "C:/Games/VaMX/AllPackages/Absent.Pack" + k + ".1.var", true, 0);
                const string scene = "Saves/scene/Broken.json";
                FileManager.Stub_Files.Add(scene);
                // Ten items that never resolve: at the 20 s per-item cap they would take 200 s, so
                // only the 120 s recovery budget ends this (the cap alone would not).
                FileManager.Stub_FileText[scene] =
                    "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":["
                    + "{\"id\":\"geometry\",\"clothing\":[{\"id\":\"Absent.Pack0.latest:/Custom/Clothing/Female/x/y0.vam\"},{\"id\":\"Absent.Pack1.latest:/Custom/Clothing/Female/x/y1.vam\"},{\"id\":\"Absent.Pack2.latest:/Custom/Clothing/Female/x/y2.vam\"},{\"id\":\"Absent.Pack3.latest:/Custom/Clothing/Female/x/y3.vam\"},{\"id\":\"Absent.Pack4.latest:/Custom/Clothing/Female/x/y4.vam\"},{\"id\":\"Absent.Pack5.latest:/Custom/Clothing/Female/x/y5.vam\"},{\"id\":\"Absent.Pack6.latest:/Custom/Clothing/Female/x/y6.vam\"},{\"id\":\"Absent.Pack7.latest:/Custom/Clothing/Female/x/y7.vam\"},{\"id\":\"Absent.Pack8.latest:/Custom/Clothing/Female/x/y8.vam\"},{\"id\":\"Absent.Pack9.latest:/Custom/Clothing/Female/x/y9.vam\"}]}]}]}";
                var payload = new JSONClass();
                payload["tool"] = "load_scene";
                payload["arguments"] = Args.Of("path", scene);   // no timeout: the 3600 s ceiling
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(payload, "ls-rb")));

                int frames = Coro.RunToCompletion(
                    w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1], 30000);

                Assert.Equal(1, w.Bridge.ReplyCountFor("ls-rb"));
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(c["recoverySec"].AsFloat <= 121f, "recoverySec=" + c["recoverySec"].Value);
                Assert.True(frames < (60 + 120 + 10) * 60, "frames=" + frames);
            }
        }

        [Fact]
        public void TheLastLoadSaysWhichPhaseItIsIn()
        {
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = false;
                SuperController.singleton.LoadedSceneName = "";   // not committed yet
                FileManager.Stub_Files.Add("Saves/scene/MyScene.json");
                var payload = new JSONClass();
                payload["tool"] = "load_scene";
                payload["arguments"] = Args.Of("path", "Saves/scene/MyScene.json", "timeout", "1.0");
                w.Bridge.T_Dispatch(payload, "ls-ph");
                var co = (System.Collections.IEnumerator)
                    w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1];
                co.MoveNext();
                co.MoveNext();

                Assert.Equal("commit", LastLoad(w)["lastLoad"]["phase"].Value);

                Coro.RunToCompletion(co);
                JSONClass done = (JSONClass)LastLoad(w)["lastLoad"];
                Assert.Equal("done", done["state"].Value);
                Assert.False(done.HasKey("phase"));
            }
        }

        [Fact]
        public void AnAtomSetThatNeverSettlesEndsWithinTheUidBudgetAndSaysSo()
        {
            // Review Minor 3: the uid half of the budget fix, by effect -- the atom set keeps
            // changing, so only the 60 s budget ends the check (it ran on the 3600 s ceiling).
            using (var w = new VamWorld())
            {
                Commit(w, "Busy");
                var a = new Atom { uid = "Spawner", type = "Empty" };
                w.Controller.Stub_Atoms["Spawner"] = a;
                int n = 0;
                var phases = new System.Collections.Generic.List<string>();
                w.Controller.Stub_OnGetAtoms = () =>
                {
                    a.uid = "Spawner#" + (n++);
                    JSONNode rec = LastLoad(w)["lastLoad"];
                    if (rec != null && rec["phase"] != null) phases.Add(rec["phase"].Value);
                };
                FileManager.Stub_Files.Add("Saves/scene/Busy.json");
                var payload = new JSONClass();
                payload["tool"] = "load_scene";
                payload["arguments"] = Args.Of("path", "Saves/scene/Busy.json", "recover", "false");
                w.Bridge.T_Dispatch(payload, "ls-uid");

                int frames = Coro.RunToCompletion(
                    w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1], 30000);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("false", c["uidStable"].Value);
                Assert.True(c["uidSettleSec"].AsFloat <= 61f, "uidSettleSec=" + c["uidSettleSec"].Value);
                Assert.True(frames < 70 * 60, "frames=" + frames);
                Assert.Contains("uidSettle", phases);
            }
        }

        [Fact]
        public void RepairKeepsTheCallersRecoveryBudget()
        {
            // Review Important 1: repair_scene is not a scene load (no hub write-hold, the caller
            // bounds it, default 160 s); the 120 s load cap must not apply to it.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                atom.Stub_Storables["geometry"] = new DAZCharacterSelector();
                w.Controller.Stub_Atoms["Person"] = atom;
                for (int k = 0; k < 8; k++)   // known packages whose items never arrive (not a fast "not installed")
                    FileManager.Stub_Install("Absent.Pack" + k + ".1",
                        "C:/Games/VaMX/AllPackages/Absent.Pack" + k + ".1.var", true, 0);
                const string scene = "Saves/scene/Broken.json";
                FileManager.Stub_FileText[scene] =
                    "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\",\"storables\":["
                    + "{\"id\":\"geometry\",\"clothing\":[{\"id\":\"Absent.Pack0.1:/Custom/Clothing/Female/x/y0.vam\"},{\"id\":\"Absent.Pack1.1:/Custom/Clothing/Female/x/y1.vam\"},{\"id\":\"Absent.Pack2.1:/Custom/Clothing/Female/x/y2.vam\"},{\"id\":\"Absent.Pack3.1:/Custom/Clothing/Female/x/y3.vam\"},{\"id\":\"Absent.Pack4.1:/Custom/Clothing/Female/x/y4.vam\"},{\"id\":\"Absent.Pack5.1:/Custom/Clothing/Female/x/y5.vam\"},{\"id\":\"Absent.Pack6.1:/Custom/Clothing/Female/x/y6.vam\"},{\"id\":\"Absent.Pack7.1:/Custom/Clothing/Female/x/y7.vam\"}]}]}]}";
                // Eight items at the 20 s per-item cap want 160 s; repair's own budget (160 s less
                // its 10 s reserve) still runs well past the load's 120 s.
                w.Bridge.T_RepairSceneOp(Args.Of("path", scene, "timeout", "160"), "rep");

                int frames = Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0], 30000);

                Assert.True(frames > 125 * 60, "repair stopped at the load cap; frames=" + frames);
            }
        }

        [Fact]
        public void TheSkippedRecoveryDetailPointsAtRepairNotALongerTimeout()
        {
            // Review Minor 2: a longer load timeout no longer extends recovery past its budget.
            Assert.DoesNotContain("retry with a longer timeout", VamMcpBridge.T_SkippedDeadlineDetail);
            Assert.Contains("vam_core_repair_scene", VamMcpBridge.T_SkippedDeadlineDetail);
        }

        [Fact]
        public void ALoadThatDidNotRecoverSaysWhy()
        {
            // Validation of #266: a load-time A/B passes recover:false; its reply must say recovery was
            // not run (recoverySec 0 is otherwise ambiguous with "nothing was missing").
            using (var w = new VamWorld())
            {
                Commit(w, "MyScene");
                FileManager.Stub_Files.Add("Saves/scene/MyScene.json");
                var payload = new JSONClass();
                payload["tool"] = "load_scene";
                payload["arguments"] = Args.Of("path", "Saves/scene/MyScene.json", "recover", "false");
                w.Bridge.T_Dispatch(payload, "ls-nr");
                Coro.RunToCompletion(
                    w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
                Assert.Equal("recover:false", w.Bridge.LastReply["content"]["recoveryNotRun"].Value);
            }
        }

    }
}
