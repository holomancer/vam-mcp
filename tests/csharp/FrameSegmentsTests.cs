// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Spec 2026-11-20 frame-stats, Task 3: segments bound to MacGruber's Benchmark storable. MacGruber does
// not set its callbacks once: each run ASSIGNS StartScene's setCallbackFunction and EndScene's
// actionCallback (Benchmark.cs 713-717) and its cleanup NULLS them (826-830). So the collector re-wraps
// whatever is there whenever the field is not ours, restores only what is still ours, and closes an
// open segment as `aborted` when the callbacks go from set to null (an ESC/HUD abort).
using System;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class FrameSegmentsTests
    {
        /// <summary>A stand-in for MacGruber's Benchmark plugin storable.</summary>
        sealed class FakeBenchmark
        {
            public readonly JSONStorableString StartScene = new JSONStorableString("StartScene", "");
            public readonly JSONStorableAction EndScene = new JSONStorableAction("EndScene", null);
            public int OwnStarts, OwnEnds;

            public FakeBenchmark(VamWorld w)
            {
                var atom = new Atom { uid = "Benchmark", type = "Empty" };
                var st = new MVRScript();
                st.Stub_SetStoreId("plugin#0_MacGruber.Benchmark");
                st.containingAtom = atom;
                st.RegisterString(StartScene);
                st.RegisterAction(EndScene);
                atom.Stub_Storables["plugin#0_MacGruber.Benchmark"] = st;
                w.Controller.Stub_Atoms["Benchmark"] = atom;
            }

            /// <summary>DoBenchmark(): the run assigns its callbacks.</summary>
            public void BeginRun()
            {
                StartScene.setCallbackFunction = v => { OwnStarts++; StartScene.valNoCallback = ""; };
                EndScene.actionCallback = () => OwnEnds++;
            }

            /// <summary>The run's cleanup nulls them.</summary>
            public void EndRun()
            {
                StartScene.setCallbackFunction = null;
                EndScene.actionCallback = null;
            }

            public void Scene(string name) { StartScene.val = name; }
            public void End() { EndScene.actionCallback(); }
        }

        static JSONNode Frames(VamWorld w, params string[] kv)
        {
            var payload = new JSONClass();
            payload["tool"] = "frames";
            payload["arguments"] = Args.Of(kv);
            return w.Bridge.T_Dispatch(payload, "fs-1");
        }

        static JSONNode StartBound(VamWorld w)
        {
            var args = Args.Of("mode", "start");
            var seg = new JSONClass();
            seg["atom"] = "Benchmark";
            seg["storable"] = "plugin#0_MacGruber.Benchmark";
            seg["startParam"] = "StartScene";
            seg["endAction"] = "EndScene";
            args["segments"] = seg;
            var payload = new JSONClass();
            payload["tool"] = "frames";
            payload["arguments"] = args;
            return w.Bridge.T_Dispatch(payload, "fs-start");
        }

        static void Tick(VamWorld w, int frames = 1)
        {
            Time.frameCount += frames;
            w.Bridge.T_FramesTick();
        }

        [Theory]
        [InlineData("atom", "Nope", "atom 'Nope'")]
        [InlineData("storable", "plugin#9_X", "storable 'plugin#9_X'")]
        [InlineData("startParam", "Nope", "string param 'Nope'")]
        [InlineData("endAction", "Nope", "action 'Nope'")]
        public void AMissingTargetIsRefusedByName(string key, string value, string named)
        {
            using (var w = new VamWorld())
            {
                new FakeBenchmark(w);
                var args = Args.Of("mode", "start");
                var seg = new JSONClass();
                seg["atom"] = "Benchmark";
                seg["storable"] = "plugin#0_MacGruber.Benchmark";
                seg["startParam"] = "StartScene";
                seg["endAction"] = "EndScene";
                seg[key] = value;
                args["segments"] = seg;
                var payload = new JSONClass();
                payload["tool"] = "frames";
                payload["arguments"] = args;
                JSONNode r = w.Bridge.T_Dispatch(payload, "fs-bad");
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains(named, r["error"].Value);
                Assert.True(Frames(w, "mode", "status")["content"]["noRun"].AsBool);
            }
        }

        [Fact]
        public void StartedBeforeTheRunTheSegmentsAreStillCaught()
        {
            using (var w = new VamWorld())
            {
                var mg = new FakeBenchmark(w);
                Assert.True(StartBound(w)["ok"].AsBool);
                Tick(w);
                mg.BeginRun();                 // MacGruber assigns AFTER the collector started
                Tick(w);                       // re-wrap
                mg.Scene("Baseline 1");
                Tick(w); Tick(w, 2);
                mg.End();
                Tick(w);
                JSONNode r = Frames(w, "mode", "stop")["content"];
                Assert.Equal(1, r["segments"].Count);
                Assert.Equal("Baseline 1", r["segments"][0]["name"].Value);
                Assert.Equal(2, r["segments"][0]["frames"].AsInt);
                Assert.Equal(1, mg.OwnStarts);  // the plugin's own callbacks still ran
                Assert.Equal(1, mg.OwnEnds);
                Assert.True(r["rewraps"].AsInt >= 1);
            }
        }

        [Fact]
        public void StartedDuringTheRunTheSegmentsAreCaught()
        {
            using (var w = new VamWorld())
            {
                var mg = new FakeBenchmark(w);
                mg.BeginRun();
                StartBound(w);
                Tick(w);
                mg.Scene("ClothSim");
                Tick(w);
                mg.Scene("Mirror");            // closes ClothSim
                Tick(w);
                mg.End();
                JSONNode r = Frames(w, "mode", "stop")["content"];
                Assert.Equal(2, r["segments"].Count);
                Assert.Equal("ClothSim", r["segments"][0]["name"].Value);
                Assert.Equal("Mirror", r["segments"][1]["name"].Value);
                Assert.False(r["aborted"].AsBool);
            }
        }

        [Fact]
        public void AnAbortClosesTheOpenSegmentAsAborted()
        {
            using (var w = new VamWorld())
            {
                var mg = new FakeBenchmark(w);
                mg.BeginRun();
                StartBound(w);
                Tick(w);
                mg.Scene("HairSim");
                Tick(w);
                mg.EndRun();                   // ESC: cleanup nulls the callbacks, no EndScene
                Tick(w);
                Tick(w); Tick(w); Tick(w);     // frames AFTER the abort are not the segment's
                JSONNode r = Frames(w, "mode", "stop")["content"];
                Assert.True(r["segments"][0]["aborted"].AsBool);
                Assert.Equal(1, r["segments"][0]["frames"].AsInt);
                Assert.Equal(1, r["abortedSegments"].AsInt);
                Assert.True(r["aborted"].AsBool);
            }
        }

        [Fact]
        public void StopRestoresOnlyWhatIsStillOurs()
        {
            using (var w = new VamWorld())
            {
                var mg = new FakeBenchmark(w);
                mg.BeginRun();
                JSONStorableString.SetStringCallback own = mg.StartScene.setCallbackFunction;
                StartBound(w);
                Tick(w);
                Assert.NotSame(own, mg.StartScene.setCallbackFunction);   // ours is in place
                Frames(w, "mode", "stop");
                Assert.Same(own, mg.StartScene.setCallbackFunction);      // given back
                // A field replaced since we hooked it is left alone.
                var mg2 = mg;
                StartBound(w);
                Tick(w);
                JSONStorableAction.ActionCallback other = () => { };
                mg2.EndScene.actionCallback = other;
                Frames(w, "mode", "stop");
                Assert.Same(other, mg2.EndScene.actionCallback);
            }
        }

        [Fact]
        public void ASelfStopRestoresTooAndAGoneStorableEndsTheRun()
        {
            using (var w = new VamWorld())
            {
                var mg = new FakeBenchmark(w);
                mg.BeginRun();
                JSONStorableAction.ActionCallback own = mg.EndScene.actionCallback;
                StartBound(w);
                Tick(w);
                w.Controller.Stub_Atoms.Remove("Benchmark");   // its scene was unloaded
                Tick(w);
                JSONNode s = Frames(w, "mode", "status")["content"];
                Assert.Equal("segments-gone", s["stopReason"].Value);
                Assert.Same(own, mg.EndScene.actionCallback);
            }
        }

        // ---- final review (frames) ----

        [Fact]
        public void APluginReloadedUnderTheSameIdEndsTheRun()
        {
            // I1: a reloaded plugin is a NEW storable under the same id; the old one is dead, and
            // re-wrapping it would record nothing of the new benchmark run.
            using (var w = new VamWorld())
            {
                var mg = new FakeBenchmark(w);
                mg.BeginRun();
                StartBound(w);
                Tick(w);
                var fresh = new MVRScript();
                fresh.Stub_SetStoreId("plugin#0_MacGruber.Benchmark");
                w.Controller.Stub_Atoms["Benchmark"].Stub_Storables["plugin#0_MacGruber.Benchmark"] = fresh;
                Tick(w);
                Assert.Equal("segments-gone", Frames(w, "mode", "status")["content"]["stopReason"].Value);
            }
        }

        [Fact]
        public void AStopInsideASegmentMarksItAborted()
        {
            // I3: MacGruber's full run (~671 s) under the default 300 s stops mid-subscene; that
            // truncated segment must never pass as a full one.
            using (var w = new VamWorld())
            {
                var mg = new FakeBenchmark(w);
                mg.BeginRun();
                StartBound(w);
                Tick(w);
                mg.Scene("ClothSim");
                Tick(w);
                JSONNode r = Frames(w, "mode", "stop")["content"];
                Assert.True(r["segments"][0]["aborted"].AsBool);
                Assert.True(r["aborted"].AsBool);
            }
        }

        [Fact]
        public void ThePluginClearingItsCallbacksIsCounted()
        {
            // Minor: an abort BETWEEN subscenes leaves no segment open; the report counts the
            // plugin's cleanups so a short set is visible.
            using (var w = new VamWorld())
            {
                var mg = new FakeBenchmark(w);
                mg.BeginRun();
                StartBound(w);
                Tick(w);
                mg.Scene("Baseline 1");
                Tick(w);
                mg.End();
                Tick(w);
                mg.EndRun();
                Tick(w);
                JSONNode r = Frames(w, "mode", "stop")["content"];
                Assert.Equal(1, r["callbacksCleared"].AsInt);
                Assert.False(r["aborted"].AsBool);
            }
        }

        [Fact]
        public void AFullTickAllocatesNothing()
        {
            // Minor: the whole per-frame path (clock, GC count, PerfMon, segment checks), not only Add.
            // G-041: measured by AllocProbe, which other threads allocating cannot move (the plain
            // per-thread counter read up to ~8 KB here under machine load with nothing allocated).
            using (var w = new VamWorld())
            {
                var mg = new FakeBenchmark(w);
                mg.BeginRun();
                StartBound(w);
                Tick(w); Tick(w);   // the first calls of every path in the tick (JIT, statics)
                Action thousand = () => { for (int i = 0; i < 1000; i++) Tick(w); };
                Assert.Equal(0, AllocProbe.Measure(thousand));
            }
        }

    }
}
