// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// `save_scene` and `overwrite_scene` run VaM's before- and after-save hooks around the
// serialization, as VaM's own save does (SuperController.SaveInternalFinish, from its IL: before
// hooks, GetSaveJSON, SaveJSONInternal, saved hooks). Plugins tidy live state there: one may
// re-enable something it had paused in `onBeforeSceneSaveHandlers` and pause it again in
// `onSceneSavedHandlers`, so a save without the hooks would write a file a player's save would not.
// A CHECKPOINT runs none: it is a snapshot of the live state, for restore.
using System.Collections.Generic;
using System.IO;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class SaveSceneHookTests
    {
        static JSONClass Scene(string enabled)
        {
            var jc = new JSONClass();
            var atoms = new JSONArray();
            var atom = new JSONClass();
            atom["id"] = "Person";
            atom["enabled"] = enabled;
            atom["storables"] = new JSONArray();
            atoms.Add(atom);
            jc["atoms"] = atoms;
            return jc;
        }

        static string Full(VamWorld w, string rel)
        {
            return Path.Combine(w.Root, rel.Replace('/', Path.DirectorySeparatorChar));
        }

        [Fact]
        public void TheHooksRunInVamsOrderAroundTheSerialization()
        {
            using (var w = new VamWorld())
            {
                var sc = w.Controller;
                var events = new List<string>();
                string path = Full(w, "Saves/scene/Hooked.json");
                sc.Stub_SaveJSON = Scene("false");
                // A plugin that tidies live state for the save: what it does BEFORE must be in
                // the file, and the file must exist by the time it undoes it AFTER.
                sc.onBeforeSceneSaveHandlers += () =>
                {
                    events.Add("before:calls=" + sc.Stub_SaveJSONCalls);
                    sc.Stub_SaveJSON = Scene("true");
                };
                sc.onSceneSavedHandlers += () =>
                {
                    events.Add("after:onDisk=" + File.Exists(path));
                    sc.Stub_SaveJSON = Scene("false");
                };

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Hooked.json"), false);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "before:calls=0", "after:onDisk=True" }, events.ToArray());
                Assert.Contains("\"enabled\":\"true\"", File.ReadAllText(path).Replace(" ", ""));
                Assert.Equal(1, r["content"]["saveHooks"]["before"].AsInt);
                Assert.Equal(1, r["content"]["saveHooks"]["after"].AsInt);
            }
        }

        [Fact]
        public void OverwriteSceneRunsTheHooksToo()
        {
            using (var w = new VamWorld())
            {
                var sc = w.Controller;
                string path = Full(w, "Saves/scene/Old.json");
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                File.WriteAllText(path, "{}");
                int before = 0, after = 0;
                sc.onBeforeSceneSaveHandlers += () => before++;
                sc.onSceneSavedHandlers += () => after++;

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Old.json"), true);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, before);
                Assert.Equal(1, after);
            }
        }

        [Fact]
        public void TheAfterHookRunsWhenTheSaveFails()
        {
            // A plugin that changed live state before the save must get to change it back, or a
            // failed save leaves the scene in the state meant only for the file.
            using (var w = new VamWorld())
            {
                var sc = w.Controller;
                sc.Stub_SaveJSONThrows = "boom";
                int after = 0;
                sc.onSceneSavedHandlers += () => after++;

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Fail.json"), false);

                Assert.False(r["ok"].AsBool);
                Assert.Equal(1, after);
                Assert.False(File.Exists(Full(w, "Saves/scene/Fail.json")));
            }
        }

        [Fact]
        public void ABeforeHookThatThrowsWritesNothingButRunsTheAfterHooks()
        {
            using (var w = new VamWorld())
            {
                var sc = w.Controller;
                int after = 0;
                sc.onBeforeSceneSaveHandlers += () => { throw new System.InvalidOperationException("nope"); };
                sc.onSceneSavedHandlers += () => after++;

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Thrown.json"), false);

                Assert.False(r["ok"].AsBool);
                Assert.Contains("before-save", r["error"].Value);
                Assert.Contains("nope", r["error"].Value);
                Assert.Equal(1, after);
                Assert.Equal(0, sc.Stub_SaveJSONCalls);
                Assert.False(File.Exists(Full(w, "Saves/scene/Thrown.json")));
            }
        }

        [Fact]
        public void AnAfterHookThatThrowsKeepsTheSavedFileAndSaysSo()
        {
            using (var w = new VamWorld())
            {
                var sc = w.Controller;
                sc.onSceneSavedHandlers += () => { throw new System.InvalidOperationException("late"); };

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Late.json"), false);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(File.Exists(Full(w, "Saves/scene/Late.json")));
                Assert.Contains("late", r["content"]["saveHooks"]["afterErrors"][0].Value);
            }
        }

        [Fact]
        public void ARefusedSaveRunsNoHooks()
        {
            // Nothing was going to be saved, so no plugin should tidy state for a save.
            using (var w = new VamWorld())
            {
                var sc = w.Controller;
                string path = Full(w, "Saves/scene/Exists.json");
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                File.WriteAllText(path, "{}");
                int calls = 0;
                sc.onBeforeSceneSaveHandlers += () => calls++;
                sc.onSceneSavedHandlers += () => calls++;

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Exists.json"), false);

                Assert.False(r["ok"].AsBool);
                Assert.Equal(0, calls);
            }
        }

        [Fact]
        public void ACheckpointRunsNoHooks()
        {
            // A checkpoint is a snapshot of the LIVE state, for restore: if a hook re-enabled a
            // paused plugin for the save, restore would re-enable it too.
            using (var w = new VamWorld())
            {
                var sc = w.Controller;
                int calls = 0;
                sc.onBeforeSceneSaveHandlers += () => calls++;
                sc.onSceneSavedHandlers += () => calls++;

                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "snap"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, calls);
            }
        }

        // ---- one plugin's hook that throws does not stop another's ----------------------------

        [Fact]
        public void OneThrowingAfterHookDoesNotStopAnotherPluginsRestore()
        {
            // Plugin A's saved-hook throws; plugin B's, registered after it, must run all the same,
            // or whatever B changed for the save stays changed.
            using (var w = new VamWorld())
            {
                var sc = w.Controller;
                var events = new List<string>();
                sc.onSceneSavedHandlers += () => { events.Add("A.after"); throw new System.Exception("A broke"); };
                sc.onSceneSavedHandlers += () => events.Add("B.after");

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Multi.json"), false);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "A.after", "B.after" }, events.ToArray());
                Assert.Contains("A broke", r["content"]["saveHooks"]["afterErrors"][0].Value);
            }
        }

        [Fact]
        public void EveryBeforeHookRunsThenAThrowAbortsTheWriteAndEveryAfterHookRuns()
        {
            // So no plugin's after-hook "undoes" a before-hook that had no chance to run.
            using (var w = new VamWorld())
            {
                var sc = w.Controller;
                var events = new List<string>();
                sc.onBeforeSceneSaveHandlers += () => { events.Add("A.before"); throw new System.Exception("A broke"); };
                sc.onBeforeSceneSaveHandlers += () => events.Add("B.before");
                sc.onSceneSavedHandlers += () => events.Add("A.after");
                sc.onSceneSavedHandlers += () => events.Add("B.after");

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Multi.json"), false);

                Assert.False(r["ok"].AsBool);
                Assert.Equal(new[] { "A.before", "B.before", "A.after", "B.after" }, events.ToArray());
                Assert.Equal(0, sc.Stub_SaveJSONCalls);
                Assert.False(File.Exists(Full(w, "Saves/scene/Multi.json")));
                Assert.Contains("A broke", r["content"]["saveHooks"]["beforeErrors"][0].Value);
            }
        }

        [Fact]
        public void AWriteFailureRunsTheAfterHooksForSaveAndOverwrite()
        {
            foreach (bool overwrite in new[] { false, true })
            {
                using (var w = new VamWorld())
                {
                    var sc = w.Controller;
                    // The target is a DIRECTORY, so File.WriteAllText throws.
                    Directory.CreateDirectory(Full(w, "Saves/scene/Blocked.json"));
                    int after = 0;
                    sc.onSceneSavedHandlers += () => after++;

                    JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Blocked.json"), overwrite);

                    Assert.False(r["ok"].AsBool);
                    Assert.Contains("could not write", r["error"].Value);
                    Assert.Equal(1, after);
                    Assert.Equal(1, r["content"]["saveHooks"]["after"].AsInt);
                }
            }
        }

        [Fact]
        public void TheCountsAreTakenBeforeTheHooksRun()
        {
            // A one-shot handler that unsubscribes itself must still be counted.
            using (var w = new VamWorld())
            {
                var sc = w.Controller;
                SuperController.OnSceneLoaded once = null;
                once = () => { sc.onSceneSavedHandlers -= once; };
                sc.onSceneSavedHandlers += once;

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Once.json"), false);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["saveHooks"]["after"].AsInt);
            }
        }
    }
}
