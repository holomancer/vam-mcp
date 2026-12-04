// P3-36 checkpoint / restore: snapshot the live scene and roll it back.
//
// TWO MECHANISMS EXIST AND ONLY ONE IS A SCENE CHECKPOINT. P3-15 surfaced VaM's per-storable store
// slots (SaveToStore1 / RestoreAllFromStore1). They are cheap and already reachable through
// invoke_action, but they are PER-STORABLE with three slots and capture nothing about atoms ADDED
// OR REMOVED -- so they cannot express "the agent deleted a Person", which is exactly what a
// checkpoint has to survive. This op does the scene-level one by wrapping VaM's own serializer.
//
// The serialization details are ported from the sibling, which paid for each of them: GetSaveJSON
// (null, true, true), the ToString(prefix, StringBuilder) OVERLOAD (the no-arg one NREs on real
// nodes), System.IO rather than SuperController.SaveJSON (which silently no-ops when the
// secure-write registry is not ready), and never DoSaveScreenshot (a modal).
using System.IO;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class CheckpointTests
    {
        const string Dir = "Saves/vam_mcp/checkpoints";

        static string CheckpointRoot(VamWorld w)
        {
            return Path.Combine(w.Root, "Saves", "vam_mcp", "checkpoints");
        }

        static JSONClass SceneWith(params string[] atomIds)
        {
            var jc = new JSONClass();
            var atoms = new JSONArray();
            foreach (string id in atomIds)
            {
                var atom = new JSONClass();
                atom["id"] = id;
                atom["storables"] = new JSONArray();
                atoms.Add(atom);
            }
            jc["atoms"] = atoms;
            return jc;
        }

        [Fact]
        public void ACheckpointWRITESAFileAndReportsWhereItIs()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person", "Cube");

                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "before-edit"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                string rel = r["content"]["checkpoint"].Value;
                Assert.StartsWith(Dir + "/before-edit_", rel);
                // Verify BY EFFECT: the file is really on disk, not merely named in the reply.
                Assert.True(File.Exists(Path.Combine(w.Root, rel.Replace('/', Path.DirectorySeparatorChar))));
                Assert.Equal(2, r["content"]["atoms"].AsInt);
            }
        }

        [Fact]
        public void ItUsesVaMsOwnSerializerRatherThanBuildingJsonItself()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                w.Bridge.T_CheckpointOp(Args.Of("label", "x"));
                Assert.Equal(1, w.Controller.Stub_SaveJSONCalls);
            }
        }

        [Fact]
        public void ALabelCannotESCAPETheCheckpointDirectory()
        {
            // The label is caller-controlled, so it is stripped to letters/digits/-/_ rather than
            // sanitised by pattern-matching known-bad forms.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");

                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "../../evil/x"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                string rel = r["content"]["checkpoint"].Value;
                Assert.StartsWith(Dir + "/", rel);
                Assert.DoesNotContain("..", rel);
            }
        }

        [Fact]
        public void AnUnserializableStorableIsDROPPEDAndLOUDLYReported()
        {
            // The real case: a plugin writes a null node into its GetJSON, and SimpleJSON's
            // serializer throws on the whole tree. VaM's own save hits and SWALLOWS this. Dropping
            // the offender keeps a checkpoint possible, but a dropped storable may carry data --
            // so the checkpoint is an INCOMPLETE undo and has to say so.
            using (var w = new VamWorld())
            {
                var scene = new JSONClass();
                var atoms = new JSONArray();
                var atom = new JSONClass();
                atom["id"] = "Person";
                var storables = new JSONArray();
                var good = new JSONClass();
                good["id"] = "geometry";
                var bad = new JSONClass();
                bad["id"] = "FocusOnMe";
                bad.Stub_ToStringThrows = true;
                storables.Add(good);
                storables.Add(bad);
                atom["storables"] = storables;
                atoms.Add(atom);
                scene["atoms"] = atoms;
                w.Controller.Stub_SaveJSON = scene;

                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "partial"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Person/FocusOnMe", r["content"]["droppedStorables"][0].Value);
                Assert.Contains("INCOMPLETE CHECKPOINT", r["content"]["warning"].Value);
                // And the file still exists -- a partial undo beats no undo, as long as it is named.
                string rel = r["content"]["checkpoint"].Value;
                Assert.True(File.Exists(Path.Combine(w.Root, rel.Replace('/', Path.DirectorySeparatorChar))));
            }
        }

        [Fact]
        public void ACleanCheckpointCarriesNoDropWarning()
        {
            // The other direction: the warning must not be boilerplate present on every reply.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                JSONNode c = w.Bridge.T_CheckpointOp(Args.Of("label", "clean"))["content"];
                Assert.Equal("", c["warning"].Value);
                Assert.Equal(0, c["droppedStorables"].Count);
            }
        }

        [Fact]
        public void AScenceVaMCannotSerializeIsAnErrorNotAnEmptyCheckpoint()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSONReturnsNull = true;

                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "x"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("not serializable", r["error"].Value);
                Assert.False(Directory.Exists(CheckpointRoot(w)));
            }
        }

        [Fact]
        public void RestoreWithNoArgumentLISTSTheCheckpointsNewestFirst()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                w.Bridge.T_CheckpointOp(Args.Of("label", "aaa"));
                System.Threading.Thread.Sleep(5);   // distinct timestamps
                w.Bridge.T_CheckpointOp(Args.Of("label", "bbb"));

                JSONNode r = w.Bridge.T_RestoreOp(new JSONClass(), "req-1");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(2, r["content"]["checkpoints"].Count);
                // Newest first: the one a caller almost always wants.
                Assert.Contains("bbb", r["content"]["checkpoints"][0].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);   // a listing restores NOTHING
            }
        }

        [Fact]
        public void RestoringAMissingCheckpointREFUSESRatherThanSilentlyDoingNothing()
        {
            // Named directly in the acceptance clause: a restore with no checkpoint must REFUSE.
            using (var w = new VamWorld())
            {
                JSONNode r = w.Bridge.T_RestoreOp(
                    Args.Of("checkpoint", Dir + "/nope_20260101_000000_000.json"), "req-2");

                Assert.False(r["ok"].AsBool);
                Assert.Contains("Nothing was changed", r["error"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
                Assert.Null(w.Controller.Stub_LoadedPath);
            }
        }

        [Fact]
        public void RestoreREFUSESAPathOutsideItsOwnCheckpointDirectory()
        {
            // Otherwise restore becomes a second scene-load that skips load_scene's gating -- the
            // same reasoning that makes invoke_action refuse file-path actions.
            //
            // THE FILES HERE MUST REALLY EXIST, and the first version of this test did not create
            // them. A MUTATION SURVIVED because of it: deleting the directory check entirely still
            // passed, since File.Exists refused the non-existent paths a moment later. The test
            // asserted the right outcome for the wrong reason. With a real scene file on disk, the
            // ONLY thing that can refuse is the check under test.
            using (var w = new VamWorld())
            {
                string realScene = Path.Combine(w.Root, "Saves", "scene", "decoy.json");
                Directory.CreateDirectory(Path.GetDirectoryName(realScene));
                File.WriteAllText(realScene, "{\"atoms\":[]}");
                // And a real file reachable by traversal OUT of the checkpoint directory.
                string sibling = Path.Combine(w.Root, "Saves", "vam_mcp", "sneaky.json");
                Directory.CreateDirectory(Path.GetDirectoryName(sibling));
                File.WriteAllText(sibling, "{\"atoms\":[]}");

                foreach (string bad in new[]
                         {
                             "Saves/scene/decoy.json",
                             "Saves/vam_mcp/checkpoints/../sneaky.json",
                         })
                {
                    JSONNode r = w.Bridge.T_RestoreOp(Args.Of("checkpoint", bad), "req-3");
                    Assert.False(r["ok"].AsBool, bad + " was not refused");
                    Assert.Contains("not a checkpoint this tool wrote", r["error"].Value);
                }
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
                Assert.Null(w.Controller.Stub_LoadedPath);
            }
        }

        [Fact]
        public void RestoringARealCheckpointSTARTSTheSceneLoadCoroutine()
        {
            // Reuses load_scene's coroutine deliberately -- a restore IS a scene load, and that path
            // already carries the settle gate and content-drop recovery. The coroutine's own
            // behaviour is covered by the load_scene tests and the live run; what is asserted here
            // is that a valid restore REACHES it while every refusal above does not.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                string rel = w.Bridge.T_CheckpointOp(Args.Of("label", "real"))["content"]["checkpoint"].Value;

                JSONNode r = w.Bridge.T_RestoreOp(Args.Of("checkpoint", rel), "req-4");

                Assert.True(VamMcpBridge.T_IsAsyncPending(r));
                Assert.Single(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void ARestoreIsRecordedAsTheLastLoadWithOpRestore()
        {
            // 2026-11-20 scene-load progress: a restore IS a scene load, so the hub can follow it.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                string rel = w.Bridge.T_CheckpointOp(Args.Of("label", "real"))["content"]["checkpoint"].Value;

                w.Bridge.T_RestoreOp(Args.Of("checkpoint", rel, "loadId", "load-r"), "req-9");

                JSONNode rec = w.Bridge.T_LastLoadOp()["content"]["lastLoad"];
                Assert.Equal("restore", rec["op"].Value);
                Assert.Equal("load-r", rec["loadId"].Value);
                Assert.Equal("loading", rec["state"].Value);
            }
        }

        [Fact]
        public void ARestoreWhileVaMIsLoadingIsRefused()
        {
            // Review 2026-11-18: VaM ignores a load while one runs, so the restore would wait out
            // the other load and report it as the rollback.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                string rel = w.Bridge.T_CheckpointOp(Args.Of("label", "real"))["content"]["checkpoint"].Value;
                SuperController.singleton.isLoading = true;

                JSONNode r = w.Bridge.T_RestoreOp(Args.Of("checkpoint", rel), "req-5");

                Assert.False(VamMcpBridge.T_IsAsyncPending(r), r.ToString(""));
                Assert.Equal("indeterminate", r["category"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void TheListingIsNewestFirstBYTIMENotByLabel()
        {
            // Eval T09 (2026-11-15): names begin with the LABEL, so a name sort is not a time sort.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                w.Bridge.T_CheckpointOp(Args.Of("label", "zzz"));
                System.Threading.Thread.Sleep(5);
                w.Bridge.T_CheckpointOp(Args.Of("label", "aaa"));

                JSONNode r = w.Bridge.T_RestoreOp(new JSONClass(), "req-1");

                Assert.Contains("aaa", r["content"]["checkpoints"][0].Value);
            }
        }

        [Fact]
        public void PruningNEVERDeletesTheCheckpointItJustWrote()
        {
            // Eval T09 (2026-11-15): with 20 checkpoints kept, a new one whose label sorted early
            // ("before-move", "auto-before-restore") was the alphabetically first file and was
            // deleted the moment it was written, so a restore of it found nothing.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                for (int i = 0; i < 20; i++)
                {
                    w.Bridge.T_CheckpointOp(Args.Of("label", "auto-zz"));
                    System.Threading.Thread.Sleep(3);
                }
                string[] before = Directory.GetFiles(CheckpointRoot(w), "*.json");
                System.Array.Sort(before);

                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "auto-aa-newest"));

                string rel = r["content"]["checkpoint"].Value;
                Assert.True(File.Exists(Path.Combine(w.Root, rel.Replace('/', Path.DirectorySeparatorChar))),
                    "the checkpoint just written was pruned");
                Assert.Equal(20, Directory.GetFiles(CheckpointRoot(w), "*.json").Length);
                Assert.False(File.Exists(before[0]), "the OLDEST checkpoint should be the one pruned");
            }
        }

        static void WriteFakeCheckpoint(VamWorld w, string name)
        {
            Directory.CreateDirectory(CheckpointRoot(w));
            File.WriteAllText(Path.Combine(CheckpointRoot(w), name), "{}");
        }

        [Fact]
        public void APROTECTEDCheckpointIsNeverPruned()
        {
            // Review I1: a restore checkpoints first; restoring the OLDEST of 20 must not lose it.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                for (int i = 0; i < 20; i++)
                    WriteFakeCheckpoint(w, "ckpt_20260101_0000" + (10 + i).ToString() + "_000.json");
                string oldest = Dir + "/ckpt_20260101_000010_000.json";

                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "auto-before-restore", "protect", oldest));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(File.Exists(Path.Combine(CheckpointRoot(w), "ckpt_20260101_000010_000.json")),
                    "the protected (oldest) checkpoint was pruned");
                Assert.False(File.Exists(Path.Combine(CheckpointRoot(w), "ckpt_20260101_000011_000.json")),
                    "the next-oldest should have gone instead");
            }
        }

        [Fact]
        public void TheCheckpointJustWrittenSurvivesEvenIfItsClockIsBEHIND()
        {
            // Review I2: a clock stepped back (or DST fall-back) makes the new stamp the oldest.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                for (int i = 0; i < 20; i++)
                    WriteFakeCheckpoint(w, "auto-future_20991231_2359" + (10 + i).ToString() + "_000.json");

                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "auto-now"));

                string rel = r["content"]["checkpoint"].Value;
                Assert.True(File.Exists(Path.Combine(w.Root, rel.Replace('/', Path.DirectorySeparatorChar))),
                    "the checkpoint just written was pruned");
                Assert.Equal(20, Directory.GetFiles(CheckpointRoot(w), "*.json").Length);
            }
        }

        [Fact]
        public void AnUnstampedCheckpointIsOrderedByItsFileTime()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                for (int i = 0; i < 20; i++)
                    WriteFakeCheckpoint(w, "ckpt_20260101_0000" + (10 + i).ToString() + "_000.json");
                WriteFakeCheckpoint(w, "hand-made.json");
                File.SetLastWriteTime(Path.Combine(CheckpointRoot(w), "hand-made.json"),
                    new System.DateTime(2000, 1, 1));

                w.Bridge.T_CheckpointOp(Args.Of("label", "ckpt"));

                Assert.False(File.Exists(Path.Combine(CheckpointRoot(w), "hand-made.json")),
                    "the oldest by file time should be pruned first");
            }
        }

        [Fact]
        public void TheStampIsWrittenInTheInvariantCalendar()
        {
            // Review minor: under th-TH the year is Buddhist (2569); the parse is invariant.
            var saved = System.Threading.Thread.CurrentThread.CurrentCulture;
            try
            {
                System.Threading.Thread.CurrentThread.CurrentCulture =
                    new System.Globalization.CultureInfo("th-TH");
                using (var w = new VamWorld())
                {
                    w.Controller.Stub_SaveJSON = SceneWith("Person");
                    JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "x"));
                    string rel = r["content"]["checkpoint"].Value;
                    Assert.Contains("_" + System.DateTime.Now.Year.ToString(
                        System.Globalization.CultureInfo.InvariantCulture), rel);
                }
            }
            finally
            {
                System.Threading.Thread.CurrentThread.CurrentCulture = saved;
            }
        }
    }
}
