// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// "Start a new scene" as `load_scene {new: true}` -- VaM's own NewScene().
//
// NOT A FILE TO POINT AT: NewScene (IL) loads an EMBEDDED scene (newJSONEmbedScene) when one is set,
// else savesDir + newSceneName, else newSceneAltName, and the newSceneName file need not exist. So the
// op calls VaM's NewScene() itself rather than guessing a path -- and as a MODE of load_scene it
// inherits the hub's two-call gate and automatic checkpoint, because it throws away the open scene
// exactly as a load does.
//
// When NewScene loads a file it ends by clearing the loaded name (IL; an embedded scene sets its own),
// so "ready" cannot wait for a committed name: it relies on the same `_loadPending` + onSceneLoaded
// gate a no-name launch uses. The caller named no file to verify content against, so content
// verification and recovery are skipped and SAID.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class NewSceneTests
    {
        static JSONNode Run(VamWorld w, JSONClass args)
        {
            SuperController.singleton.isLoading = false;
            SuperController.singleton.LoadedSceneName = "Env";
            if (args["timeout"] == null || args["timeout"].Value == "") args["timeout"] = "1.0";
            var payload = new JSONClass();
            payload["tool"] = "load_scene";
            payload["arguments"] = args;
            JSONNode direct = w.Bridge.T_Dispatch(payload, "n-1");
            if (w.Bridge.Stub_StartedCoroutines.Count == 0) return direct;
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            return w.Bridge.LastReply;
        }

        [Fact]
        public void NewCallsVaMsOwnNewSceneAndNotLoad()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Run(w, Args.Of("new", "true"));
                Assert.Equal(1, w.Controller.Stub_NewSceneCalls);
                Assert.Null(w.Controller.Stub_LoadedPath);
                Assert.True(r["content"]["new"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void ANewSceneSkipsFileVerificationAndSaysSo()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Run(w, Args.Of("new", "true"));
                Assert.True(r["content"]["contentCheck"] == null || r["content"]["contentCheck"].Value == "");
                Assert.Contains("no file", r["content"]["verificationSkipped"].Value);
            }
        }

        [Fact]
        public void NewTogetherWithAScenePathIsRefused()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Run(w, Args.Of("new", "true", "path", "Saves/scene/A.json"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, w.Controller.Stub_NewSceneCalls);
                Assert.Null(w.Controller.Stub_LoadedPath);
            }
        }

        [Fact]
        public void NewTogetherWithMergeIsRefused()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Run(w, Args.Of("new", "true", "merge", "true"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, w.Controller.Stub_NewSceneCalls);
            }
        }

        [Fact]
        public void NeitherAScenePathNorNewIsRefused()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Run(w, new JSONClass());
                Assert.False(r["ok"].AsBool);
                Assert.Equal(0, w.Controller.Stub_NewSceneCalls);
                Assert.Null(w.Controller.Stub_LoadedPath);
            }
        }
    }
}
