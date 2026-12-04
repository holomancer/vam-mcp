// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-5 (a) (audit 03 rank 2): merge-load -- VaM's LoadMerge, the one native way to drop a file's
// atoms (authored triggers, UIButtons, AnimationPatterns) into the RUNNING scene without replacing
// it. A mode of load_scene (D-039: a mode over a new tool), so it keeps load_scene's two-call flow,
// pre-flight and readiness wait. IL (2026-11-12): Load(path) and LoadMerge(path) both call
// LoadInternal(path, merge, editMode) -- the same load cycle, so the same readiness gate applies.
// Content recovery is SKIPPED for a merge: it maps the file's Persons to live Persons by ORDER, and
// a merged scene has extra Persons, so "recovery" could dress the wrong one.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class MergeLoadTests
    {
        const string ScenePath = "Saves/scene/Props.json";

        static JSONNode Load(VamWorld w, bool merge)
        {
            MVR.FileManagement.FileManager.Stub_FileText[ScenePath] = "{\"atoms\":[]}";
            SuperController.singleton.isLoading = false;
            SuperController.singleton.LoadedSceneName = "Env";
            var args = Args.Of("path", ScenePath, "timeout", "1.0");
            if (merge) args["merge"] = "true";
            var payload = new JSONClass();
            payload["tool"] = "load_scene";
            payload["arguments"] = args;
            w.Bridge.T_Dispatch(payload, "m-1");
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            return w.Bridge.LastReply;
        }

        [Fact]
        public void MergeCallsLoadMergeNotLoad()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Load(w, merge: true);
                Assert.Equal(ScenePath, w.Controller.Stub_MergedPath);
                Assert.Null(w.Controller.Stub_LoadedPath);   // the open scene was NOT replaced
                Assert.True(r["content"]["merged"].AsBool, r.ToString(""));
            }
        }

        static UnityEngine.GameObject AddWorldMarker(VamWorld w)
        {
            var add = new JSONClass();
            add["mode"] = "add";
            var pt = new JSONClass();
            var xyz = new JSONArray();
            xyz.Add(new JSONData(0f)); xyz.Add(new JSONData(1f)); xyz.Add(new JSONData(0f));
            pt["world"] = xyz;
            var pts = new JSONArray();
            pts.Add(pt);
            add["points"] = pts;
            w.Bridge.T_MarkersOp(add);
            return UnityEngine.GameObject.Stub_Created[UnityEngine.GameObject.Stub_Created.Count - 1];
        }

        [Fact]
        public void AMergeKeepsTheMarkersOfTheSceneItAddsTo()
        {
            // Review 2026-11-18: a merge-load runs VaM's same load path and its scene-loaded event;
            // the open scene stays, so its markers must too.
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                UnityEngine.GameObject marker = AddWorldMarker(w);
                MVR.FileManagement.FileManager.Stub_FileText[ScenePath] = "{\"atoms\":[]}";
                var args = Args.Of("path", ScenePath, "timeout", "1.0", "merge", "true");
                var payload = new JSONClass();
                payload["tool"] = "load_scene";
                payload["arguments"] = args;
                w.Bridge.T_Dispatch(payload, "m-2");
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1].MoveNext();   // reaches the load
                w.Controller.onSceneLoadedHandlers();   // VaM finishes the merge
                Assert.False(marker.Stub_Destroyed);
            }
        }

        [Fact]
        public void APlainLoadStillClearsThem()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                UnityEngine.GameObject marker = AddWorldMarker(w);
                MVR.FileManagement.FileManager.Stub_FileText[ScenePath] = "{\"atoms\":[]}";
                var payload = new JSONClass();
                payload["tool"] = "load_scene";
                payload["arguments"] = Args.Of("path", ScenePath, "timeout", "1.0");
                w.Bridge.T_Dispatch(payload, "m-3");
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1].MoveNext();   // reaches the load
                w.Controller.onSceneLoadedHandlers();
                Assert.True(marker.Stub_Destroyed);
            }
        }

        [Fact]
        public void APlainLoadStillReplaces()
        {
            using (var w = new VamWorld())
            {
                Load(w, merge: false);
                Assert.Equal(ScenePath, w.Controller.Stub_LoadedPath);
                Assert.Null(w.Controller.Stub_MergedPath);
            }
        }

        [Fact]
        public void AMergeSaysContentRecoveryWasSkippedAndWhy()
        {
            using (var w = new VamWorld())
            {
                JSONNode c = Load(w, merge: true)["content"];
                Assert.Contains("order", c["recoverySkipped"].Value);
            }
        }
    }
}
