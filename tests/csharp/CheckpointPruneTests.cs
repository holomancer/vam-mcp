// Refusal audit phase 6b (S1): checkpoint pruning kept the newest 20 of ANY label, so a checkpoint
// the user NAMED ("before-big-change") vanished after ~20 more operations, and the reply never
// said what was deleted. Now unnamed ("ckpt") and automatic ("auto-...") checkpoints go first, a
// named one only past a separate, larger ceiling, and every deletion is listed in the reply.
using System;
using System.Collections.Generic;
using System.IO;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class CheckpointPruneTests
    {
        static string Root(VamWorld w)
        {
            return Path.Combine(w.Root, "Saves", "vam_mcp", "checkpoints");
        }

        static void Seed(VamWorld w, string label, int count, DateTime start)
        {
            Directory.CreateDirectory(Root(w));
            for (int i = 0; i < count; i++)
            {
                string stamp = start.AddMinutes(i).ToString("yyyyMMdd_HHmmss_fff",
                    System.Globalization.CultureInfo.InvariantCulture);
                File.WriteAllText(Path.Combine(Root(w), label + "_" + stamp + ".json"), "{}");
            }
        }

        static JSONClass Scene()
        {
            var jc = new JSONClass();
            jc["atoms"] = new JSONArray();
            return jc;
        }

        static int Count(VamWorld w, string prefix)
        {
            return Directory.GetFiles(Root(w), prefix + "*.json").Length;
        }

        [Fact]
        public void ANamedCheckpointSurvivesTwentyMoreUnnamedOnes()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = Scene();
                Seed(w, "before-big-change", 1, new DateTime(2026, 1, 1));
                Seed(w, "ckpt", 25, new DateTime(2026, 1, 2));

                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "ckpt"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, Count(w, "before-big-change"));
                Assert.Equal(VamMcpBridge.T_MaxCheckpointsKept, Count(w, "ckpt"));
            }
        }

        [Fact]
        public void TheReplyListsWhatWasPruned()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = Scene();
                Seed(w, "auto-before-restore", 22, new DateTime(2026, 1, 1));

                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "ckpt"));

                JSONArray pruned = r["content"]["pruned"].AsArray;
                Assert.Equal(3, pruned.Count);  // 23 unnamed -> 20
                Assert.StartsWith("Saves/vam_mcp/checkpoints/auto-before-restore_20260101_000",
                    pruned[0].Value);
                Assert.Contains("named", r["content"]["prunedNote"].Value);
            }
        }

        [Fact]
        public void NothingPrunedSaysNothing()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = Scene();
                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "ckpt"));
                Assert.Null(r["content"]["pruned"] as JSONArray);
            }
        }

        [Fact]
        public void NamedCheckpointsStillHaveACeiling()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = Scene();
                Seed(w, "mine", VamMcpBridge.T_MaxNamedCheckpointsKept + 5, new DateTime(2026, 1, 1));

                JSONNode r = w.Bridge.T_CheckpointOp(Args.Of("label", "mine"));

                Assert.Equal(VamMcpBridge.T_MaxNamedCheckpointsKept, Count(w, "mine"));
                Assert.Equal(6, r["content"]["pruned"].AsArray.Count);
            }
        }
    }
}
