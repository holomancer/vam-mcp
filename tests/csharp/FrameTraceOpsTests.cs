// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-036 (spec 2026-11-27 frame-trace), Task 2: `frames start {trace: {source, target, path}}`.
// Endpoints resolve through VaM's own RigidbodyNameToRigidbody first (the lookup Possession
// Manager's links use), then Atom:controller, then an atom's main controller. A row is taken at END
// OF FRAME (after LateUpdate and SteamVR's before-render pose update), and the CSV is written when
// the run ends, whatever ended it.
using System.Collections;
using System.IO;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class FrameTraceOpsTests
    {
        const string GoodPath = "Saves/vam_mcp/traces/trace-test.csv";

        static Rigidbody Body(string name, float x, float y, float z)
        {
            var rb = new Rigidbody { name = name, transform = new Transform() };
            rb.transform.position = new Vector3(x, y, z);
            return rb;
        }

        sealed class Stage
        {
            public Atom Person;
            public Rigidbody Hip, Hand;
            public FreeControllerV3 HipCtl;
        }

        static Stage Build(VamWorld w)
        {
            var st = new Stage();
            st.Person = w.AddPerson("Person", "control", "hipControl", "lHandControl");
            st.HipCtl = VamWorld.Ctrl(st.Person, "hipControl");
            VamWorld.SetPos(st.HipCtl, 0f, 1f, 0f);
            VamWorld.SetPos(VamWorld.Ctrl(st.Person, "lHandControl"), 0.4f, 1f, 0f);
            st.Hip = Body("hip", 0f, 0.9f, 0f);
            // The controller's own kinematic body: linkable, and its GameObject carries the controller.
            var kin = new Rigidbody { name = "hipControl", transform = st.HipCtl.transform };
            kin.gameObject.Stub_AddComponent(st.HipCtl);
            st.Person.linkableRigidbodies = new[] { st.Hip, kin };
            st.Hand = Body("LeftHand", 0.2f, 1.2f, 0.3f);
            w.Controller.Stub_ExtraRigidbodies["[CameraRig]:LeftHand"] = st.Hand;
            return st;
        }

        static JSONNode Start(VamWorld w, string source, string target, string path = GoodPath,
                              string maxSeconds = null)
        {
            var args = new JSONClass();
            args["mode"] = "start";
            if (maxSeconds != null) args["maxSeconds"] = maxSeconds;
            var trace = new JSONClass();
            if (source != null) trace["source"] = source;
            if (target != null) trace["target"] = target;
            if (path != null) trace["path"] = path;
            args["trace"] = trace;
            var payload = new JSONClass();
            payload["tool"] = "frames";
            payload["arguments"] = args;
            return w.Bridge.T_Dispatch(payload, "tr-1");
        }

        static JSONNode Frames(VamWorld w, params string[] kv)
        {
            var payload = new JSONClass();
            payload["tool"] = "frames";
            payload["arguments"] = Args.Of(kv);
            return w.Bridge.T_Dispatch(payload, "tr-2");
        }

        static void Sample(VamWorld w, int frames = 1)
        {
            Time.frameCount += frames;
            w.Bridge.T_TraceSample();
        }

        static string Full(VamWorld w) { return Path.Combine(w.Root, GoodPath.Replace('/', Path.DirectorySeparatorChar)); }

        [Fact]
        public void EndpointsResolveRigidbodyFirstThenController()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                JSONNode t = Start(w, "Person:hip", "Person:hipControl")["content"]["trace"];
                Assert.Equal("body", t["sourceKind"].Value);
                Assert.Equal("hip", t["sourceName"].Value);
                Assert.Equal("controller", t["targetKind"].Value);
                Assert.Equal("hipControl", t["targetName"].Value);
                Assert.Equal(0.9f, t["sourceStart"]["y"].AsFloat, 4);
                Frames(w, "mode", "stop");

                t = Start(w, "[CameraRig]:LeftHand", "Person:lHand")["content"]["trace"];
                Assert.Equal("device", t["sourceKind"].Value);
                Assert.Equal("controller", t["targetKind"].Value);   // no rigidbody 'lHand': the bare controller name
                Assert.Equal("lHandControl", t["targetName"].Value);
                Frames(w, "mode", "stop");

                t = Start(w, "Person", "Person:lHandControl")["content"]["trace"];
                Assert.Equal("controller", t["sourceKind"].Value);
                Assert.Equal("control", t["sourceName"].Value);       // the atom's main controller
                Frames(w, "mode", "stop");
            }
        }

        [Fact]
        public void AnUnresolvableEndpointIsRefusedNamingTheDevicesVaMHas()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                JSONNode r = Start(w, "[CameraRig]:Tracker3", "Person:hipControl");
                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("[CameraRig]:Tracker3", r["error"].Value);
                Assert.Contains("[CameraRig]:LeftHand", r["error"].Value);
                Assert.Equal("not_found", Start(w, "Person:hip", "Ghost:hipControl")["category"].Value);
                Assert.True(Frames(w, "mode", "status")["content"]["noRun"].AsBool);
            }
        }

        [Fact]
        public void TraceNeedsSourceTargetAndAPathUnderTraces()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                Assert.Equal("bad_request", Start(w, "Person:hip", null)["category"].Value);
                Assert.Equal("bad_request", Start(w, "", "Person:hip")["category"].Value);
                Assert.Equal("permission_denied", Start(w, "Person:hip", "Person:hip", null)["category"].Value);
                Assert.Equal("permission_denied",
                    Start(w, "Person:hip", "Person:hip", "Saves/scene/x.csv")["category"].Value);
                Assert.Equal("permission_denied",
                    Start(w, "Person:hip", "Person:hip", "Saves/vam_mcp/traces/x.json")["category"].Value);
                Assert.Equal("permission_denied",
                    Start(w, "Person:hip", "Person:hip", "Saves/vam_mcp/traces/../x.csv")["category"].Value);
                Assert.Equal("permission_denied",   // lesson G-21: a shared prefix is not the folder
                    Start(w, "Person:hip", "Person:hip", "Saves/vam_mcp/traces_evil/x.csv")["category"].Value);
                Assert.Equal("permission_denied",
                    Start(w, "Person:hip", "Person:hip", "Saves_evil/vam_mcp/traces/x.csv")["category"].Value);
                Assert.Equal("permission_denied",
                    Start(w, "Person:hip", "Person:hip", Path.Combine(Path.GetTempPath(), "x.csv"))["category"].Value);
                Assert.True(Frames(w, "mode", "status")["content"]["noRun"].AsBool);
            }
        }

        [Fact]
        public void TraceCapsMaxSecondsAt300()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                Assert.Equal("bad_request",
                    Start(w, "Person:hip", "Person:hipControl", GoodPath, "301")["category"].Value);
                Assert.True(Start(w, "Person:hip", "Person:hipControl", GoodPath, "300")["ok"].AsBool);
                Frames(w, "mode", "stop");
                Assert.True(Frames(w, "mode", "start", "maxSeconds", "301")["ok"].AsBool);
            }
        }

        [Fact]
        public void TheCoroutineSamplesAfterEndOfFrame()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                int before = w.Bridge.Stub_StartedCoroutines.Count;
                Start(w, "Person:hip", "Person:hipControl");
                Assert.Equal(before + 1, w.Bridge.Stub_StartedCoroutines.Count);
                IEnumerator loop = w.Bridge.Stub_StartedCoroutines[before];
                Assert.True(loop.MoveNext());
                Assert.IsType<WaitForEndOfFrame>(loop.Current);
                Assert.Equal(0, Frames(w, "mode", "status")["content"]["trace"]["rows"].AsInt);
                Assert.True(loop.MoveNext());   // resumed at end of frame: one row, then waits again
                Assert.IsType<WaitForEndOfFrame>(loop.Current);
                Assert.Equal(1, Frames(w, "mode", "status")["content"]["trace"]["rows"].AsInt);
                Frames(w, "mode", "stop");
                Assert.False(loop.MoveNext());  // the run is over: the loop ends, no row taken
                Assert.Equal(1, Frames(w, "mode", "status")["content"]["trace"]["rows"].AsInt);
            }
        }

        [Fact]
        public void ARowHoldsFrameTAndBothPoses()
        {
            using (var w = new VamWorld())
            {
                Stage st = Build(w);
                Start(w, "Person:hip", "Person:hipControl");
                w.Bridge.Stub_FramesClock = 10.0;
                Sample(w);
                st.Hip.transform.position = new Vector3(0.3f, 0.9f, 0.4f);   // 0.5 m
                w.Bridge.Stub_FramesClock = 10.5;                             // 0.5 s later
                Sample(w, 30);
                JSONNode t = Frames(w, "mode", "status")["content"]["trace"];
                Assert.Equal(2, t["rows"].AsInt);
                Assert.Equal(0.5f, t["seconds"].AsFloat, 3);
                Assert.Equal(0.5f, t["sourcePathM"].AsFloat, 4);
                Assert.Equal(0f, t["targetPathM"].AsFloat, 6);
                Frames(w, "mode", "stop");
                string[] lines = File.ReadAllText(Full(w)).Split('\n');
                Assert.StartsWith((Time.frameCount - 30) + ",0,0,0,0.9,0,", lines[1]);
                Assert.StartsWith(Time.frameCount + ",0.5,0.5,0.3,0.9,0.4,", lines[2]);
            }
        }

        [Fact]
        public void AnEndpointThatNeverMovedIsNamed()
        {
            // Archived ledger, "log every plausible handle and report which one MOVED": a trace of
            // the handle while the body moved (or of a still device) must say so, not pass as a lag.
            using (var w = new VamWorld())
            {
                Stage st = Build(w);
                Start(w, "Person:hip", "Person:hipControl");
                Sample(w);
                st.Hip.transform.position = new Vector3(0.1f, 0.9f, 0f);
                Sample(w);
                JSONNode t = Frames(w, "mode", "stop")["content"]["trace"];
                Assert.Equal(1, t["notes"].Count);
                Assert.Contains("target 'Person:hipControl' never moved", t["notes"][0].Value);
                Assert.Contains("controller", t["notes"][0].Value);
            }
        }

        [Fact]
        public void ASingleRowNamesNothing()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                Start(w, "Person:hip", "Person:hipControl");
                Sample(w);
                JSONClass t = (JSONClass)Frames(w, "mode", "stop")["content"]["trace"];
                Assert.False(t.HasKey("notes"));
            }
        }

        [Fact]
        public void StopWritesTheCsvAndReportsIt()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                Start(w, "Person:hip", "Person:hipControl");
                Sample(w);
                Sample(w);
                Assert.False(File.Exists(Full(w)));
                JSONNode r = Frames(w, "mode", "stop")["content"];
                Assert.Equal("stopped", r["stopReason"].Value);
                Assert.True(r["trace"]["written"].AsBool);
                Assert.Equal(GoodPath, r["trace"]["path"].Value);
                Assert.Equal(FrameTrace.Columns, r["trace"]["columns"].Value);
                Assert.Contains("END of frame", r["trace"]["meansWhat"].Value);
                string[] lines = File.ReadAllText(Full(w)).Split('\n');
                Assert.Equal(FrameTrace.Columns, lines[0]);
                Assert.Equal(4, lines.Length);   // header, two rows, the final newline
            }
        }

        [Fact]
        public void StatusWhileRunningCountsRowsAndIsNotWritten()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                Start(w, "Person:hip", "Person:hipControl");
                Sample(w);
                JSONNode t = Frames(w, "mode", "status")["content"]["trace"];
                Assert.Equal(1, t["rows"].AsInt);
                Assert.False(t["written"].AsBool);
                Assert.False(File.Exists(Full(w)));
            }
        }

        [Fact]
        public void AGoneEndpointStopsTheRunAndTheFileKeepsTheRows()
        {
            using (var w = new VamWorld())
            {
                Stage st = Build(w);
                Start(w, "[CameraRig]:LeftHand", "Person:hip");
                Sample(w);
                Sample(w);
                st.Person.destroyed = true;   // a scene load removed the atom
                Sample(w);
                JSONNode r = Frames(w, "mode", "status")["content"];
                Assert.False(r["running"].AsBool);
                Assert.Equal("trace-gone", r["stopReason"].Value);
                Assert.Equal(2, r["trace"]["rows"].AsInt);
                Assert.Equal("target", r["trace"]["lost"].Value);
                Assert.True(r["trace"]["written"].AsBool);
                Assert.Equal(4, File.ReadAllText(Full(w)).Split('\n').Length);
            }
        }

        [Fact]
        public void AnInactiveEndpointIsFlaggedNotStopped()
        {
            using (var w = new VamWorld())
            {
                Stage st = Build(w);
                Start(w, "[CameraRig]:LeftHand", "Person:hip");
                st.Person.SetOn(false);
                Sample(w);
                st.Person.SetOn(true);
                st.Hand.transform.gameObject.Stub_ActiveInHierarchy = false;
                Sample(w);
                JSONNode r = Frames(w, "mode", "status")["content"];
                Assert.True(r["running"].AsBool);
                Assert.Equal(1, r["trace"]["targetInactiveRows"].AsInt);
                Assert.Equal(1, r["trace"]["sourceInactiveRows"].AsInt);
                Frames(w, "mode", "stop");
                string[] lines = File.ReadAllText(Full(w)).Split('\n');
                Assert.EndsWith(",1,0", lines[1]);
                Assert.EndsWith(",0,1", lines[2]);
            }
        }

        [Theory]
        [InlineData("max-seconds")]
        [InlineData("link-lost")]
        [InlineData("lease-released")]
        [InlineData("error")]
        [InlineData("capacity")]
        public void SelfStopsWriteToo(string cause)
        {
            using (var w = new VamWorld())
            {
                Application.targetFrameRate = 0;
                Build(w);
                Start(w, "Person:hip", "Person:hipControl", GoodPath, cause == "max-seconds" ? "1" : "2");
                Sample(w);
                Time.frameCount += 1;
                w.Bridge.T_FramesTick();
                if (cause == "max-seconds") for (int i = 0; i < 80; i++) { Time.frameCount += 1; w.Bridge.T_FramesTick(); }
                if (cause == "link-lost") { w.Bridge.Stub_HubConnected = false; w.Bridge.T_FramesTick(); }
                if (cause == "lease-released") Frames(w, "mode", "stop", "reason", "lease-released");
                if (cause == "error") { w.Bridge.T_FramesBreak(); w.Bridge.T_FramesTick(); }
                if (cause == "capacity") for (int i = 0; i < 1200; i++) Sample(w, 0);
                JSONNode r = Frames(w, "mode", "status")["content"];
                Assert.False(r["running"].AsBool);
                Assert.StartsWith(cause, r["stopReason"].Value);
                Assert.True(r["trace"]["written"].AsBool);
                Assert.True(File.Exists(Full(w)));
            }
        }

        [Fact]
        public void TeardownWritesTheFile()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                Start(w, "Person:hip", "Person:hipControl");
                Sample(w);
                w.Bridge.T_OnDestroy();
                Assert.True(File.Exists(Full(w)));
            }
        }

        [Fact]
        public void AWriteFailureIsReported()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                // A FILE where the traces folder should be: the directory cannot be created.
                Directory.CreateDirectory(Path.Combine(w.Root, "Saves", "vam_mcp"));
                File.WriteAllText(Path.Combine(w.Root, "Saves", "vam_mcp", "traces"), "x");
                Start(w, "Person:hip", "Person:hipControl");
                Sample(w);
                JSONNode t = Frames(w, "mode", "stop")["content"]["trace"];
                Assert.False(t["written"].AsBool);
                Assert.False(string.IsNullOrEmpty(t["writeError"].Value));
            }
        }

        [Fact]
        public void ANewTraceRunReusesTheBuffer()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                Start(w, "Person:hip", "Person:hipControl", GoodPath, "10");
                Sample(w);
                object first = w.Bridge.T_TraceBuffer();
                Frames(w, "mode", "stop");
                Start(w, "Person:hip", "Person:hipControl", GoodPath, "5");
                Assert.Same(first, w.Bridge.T_TraceBuffer());
                JSONNode reused = Frames(w, "mode", "status")["content"]["trace"];
                Assert.Equal(0, reused["rows"].AsInt);
                Assert.Equal(2751, reused["capacity"].AsInt);   // this run's limit, not the old buffer's
                Frames(w, "mode", "stop");
                Start(w, "Person:hip", "Person:hipControl", GoodPath, "20");
                Assert.NotSame(first, w.Bridge.T_TraceBuffer());   // too small: a bigger one
            }
        }

        [Fact]
        public void APlainFramesRunHasNoTrace()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                Start(w, "Person:hip", "Person:hipControl");
                Sample(w);
                Frames(w, "mode", "stop");
                int before = w.Bridge.Stub_StartedCoroutines.Count;
                JSONClass r = (JSONClass)Frames(w, "mode", "start")["content"];
                Assert.False(r.HasKey("trace"));
                Assert.Equal(before, w.Bridge.Stub_StartedCoroutines.Count);
                w.Bridge.T_TraceSample();
                Assert.False(((JSONClass)Frames(w, "mode", "status")["content"]).HasKey("trace"));
            }
        }

        [Fact]
        public void TimestampsStayDistinctAfterTenHours()
        {
            // Lesson T-03: a float clock steps ~2 ms after 10 h of uptime; the trace's is a double.
            using (var w = new VamWorld())
            {
                Build(w);
                Start(w, "Person:hip", "Person:hipControl");
                w.Bridge.Stub_FramesClock = 36000.0;
                Sample(w);
                w.Bridge.Stub_FramesClock = 36000.0011;
                Sample(w);
                w.Bridge.Stub_FramesClock = 36000.0022;
                Sample(w);
                Frames(w, "mode", "stop");
                string[] lines = File.ReadAllText(Full(w)).Split('\n');
                Assert.Equal("0", lines[1].Split(',')[1]);
                Assert.Equal("0.0011", lines[2].Split(',')[1]);
                Assert.Equal("0.0022", lines[3].Split(',')[1]);
            }
        }

        [Fact]
        public void SimTimeIsRecordedBesideWallTime()
        {
            // Lesson T-04: an unfocused VaM simulates ~0.42 s per real second; st shows it.
            using (var w = new VamWorld())
            {
                Build(w);
                Start(w, "Person:hip", "Person:hipControl");
                Time.Stub_SimRate = 0.5f;
                w.Bridge.Stub_FramesClock = 100.0;
                Sample(w);
                w.Bridge.Stub_FramesClock = 101.0;
                Sample(w, 60);   // 1 s of frames at half-rate simulation
                Frames(w, "mode", "stop");
                string[] row = File.ReadAllText(Full(w)).Split('\n')[2].Split(',');
                Assert.Equal("1", row[1]);
                Assert.Equal(0.5, double.Parse(row[2], System.Globalization.CultureInfo.InvariantCulture), 3);
            }
        }

        [Fact]
        public void AStaleLoopFromTheLastRunTakesNoRow()
        {
            // Final review I2: a stop and a start drained in the same Pump leave the OLD coroutine
            // waiting on its yield; when it resumes it must end, not take rows for the new run.
            using (var w = new VamWorld())
            {
                Build(w);
                int before = w.Bridge.Stub_StartedCoroutines.Count;
                Start(w, "Person:hip", "Person:hipControl");
                IEnumerator old = w.Bridge.Stub_StartedCoroutines[before];
                Assert.True(old.MoveNext());
                Frames(w, "mode", "stop");
                Start(w, "Person:hip", "Person:hipControl");
                Assert.False(old.MoveNext());
                Assert.Equal(0, Frames(w, "mode", "status")["content"]["trace"]["rows"].AsInt);
            }
        }

        [Fact]
        public void TheLostEndpointIsNamed()
        {
            // Lesson T-08: say which endpoint went away, not only that the run stopped.
            using (var w = new VamWorld())
            {
                Stage st = Build(w);
                Start(w, "Person:hip", "[CameraRig]:LeftHand");
                Sample(w);
                st.Person.destroyed = true;
                Sample(w);
                JSONNode t = Frames(w, "mode", "status")["content"]["trace"];
                Assert.Equal("source", t["lost"].Value);
            }
        }

        [Fact]
        public void TheCapIsReported()
        {
            // Lesson T-05: the prototype stopped silently at its cap.
            using (var w = new VamWorld())
            {
                Application.targetFrameRate = 0;
                Build(w);
                JSONNode start = Start(w, "Person:hip", "Person:hipControl", GoodPath, "1")["content"]["trace"];
                Assert.Equal(551, start["capacity"].AsInt);   // max(0, 500) x 1 s x 1.1, plus the first frame
                Assert.False(start["capped"].AsBool);
                for (int i = 0; i < 600; i++) Sample(w, 0);
                JSONNode t = Frames(w, "mode", "status")["content"];
                Assert.Equal("capacity", t["stopReason"].Value);
                Assert.True(t["trace"]["capped"].AsBool);
                Assert.Equal(551, t["trace"]["rows"].AsInt);
            }
        }

        [Fact]
        public void TheTargetsLinkIsReportedAtStartAndEnd()
        {
            // Lesson T-10: a link that was never made must not pass as a direct link in a
            // link-vs-Embody comparison. The trace reports, at start and at end, what the target
            // controller is linked to and whether that is the traced source.
            using (var w = new VamWorld())
            {
                Stage st = Build(w);
                st.HipCtl.linkToRB = st.Hip;   // linked, but to something else
                JSONNode s = Start(w, "[CameraRig]:LeftHand", "Person:hipControl")["content"]["trace"];
                Assert.Equal("hip", s["targetLinkStart"]["linkedTo"].Value);
                Assert.False(s["targetLinkStart"]["toSource"].AsBool);
                Assert.Equal("On", s["targetLinkStart"]["positionState"].Value);
                Sample(w);
                st.HipCtl.linkToRB = st.Hand;
                st.HipCtl.currentPositionState = "ParentLink";
                Sample(w);
                JSONNode t = Frames(w, "mode", "stop")["content"]["trace"];
                Assert.Equal("LeftHand", t["targetLinkEnd"]["linkedTo"].Value);
                Assert.True(t["targetLinkEnd"]["toSource"].AsBool);
                Assert.Equal("ParentLink", t["targetLinkEnd"]["positionState"].Value);
            }
        }

        [Fact]
        public void ABodyTargetReportsNoLink()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                JSONClass s = (JSONClass)Start(w, "[CameraRig]:LeftHand", "Person:hip")["content"]["trace"];
                Assert.False(s.HasKey("targetLinkStart"));
            }
        }

        [Fact]
        public void TheFinalReportCarriesRangesSpeedsAndGaps()
        {
            // Lessons T-15 / T-16: ranges, peak and p90 speed, and hitch holes -- not just means.
            using (var w = new VamWorld())
            {
                Stage st = Build(w);
                Start(w, "Person:hip", "Person:hipControl");
                double clock = 10.0;
                for (int i = 0; i < 5; i++)
                {
                    w.Bridge.Stub_FramesClock = clock;
                    st.Hip.transform.position = new Vector3(0.1f * i, 0.9f, 0f);
                    Sample(w);
                    clock += i == 2 ? 0.5 : 0.1;
                }
                JSONNode running = Frames(w, "mode", "status")["content"]["trace"];
                Assert.Equal(0.4f, running["sourceRangeM"]["x"].AsFloat, 4);
                Assert.False(((JSONClass)running).HasKey("sourceP90SpeedMps"));   // computed at the end only
                JSONNode t = Frames(w, "mode", "stop")["content"]["trace"];
                Assert.Equal(1f, t["sourcePeakSpeedMps"].AsFloat, 3);
                Assert.Equal(1f, t["sourceP90SpeedMps"].AsFloat, 3);
                Assert.Equal(0f, t["targetPeakSpeedMps"].AsFloat, 6);
                Assert.Equal(0.1f, t["medianFrameS"].AsFloat, 4);
                Assert.Equal(1, t["gaps"].AsInt);
                Assert.Equal(0.5f, t["maxGapS"].AsFloat, 4);
            }
        }

        [Fact]
        public void ATraceErrorStopsTheRunOnceAndStillWrites()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                Start(w, "Person:hip", "Person:hipControl");
                Sample(w);
                w.Bridge.T_TraceBreak();
                Sample(w);
                JSONNode r = Frames(w, "mode", "status")["content"];
                Assert.False(r["running"].AsBool);
                Assert.StartsWith("error: ", r["stopReason"].Value);
                Assert.True(r["trace"]["written"].AsBool);
                Assert.Equal(1, r["trace"]["rows"].AsInt);
            }
        }

        [Fact]
        public void AStillSourceIsWordedForASource()
        {
            using (var w = new VamWorld())
            {
                Stage st = Build(w);
                Start(w, "Person:hip", "[CameraRig]:LeftHand");
                Sample(w);
                st.Hand.transform.position = new Vector3(1f, 1f, 1f);
                Sample(w);
                string note = Frames(w, "mode", "stop")["content"]["trace"]["notes"][0].Value;
                Assert.Contains("source 'Person:hip' never moved", note);
                Assert.DoesNotContain("does not follow its source", note);
            }
        }

        [Fact]
        public void TheStartReplySaysATraceEndsOnAGoneEndpoint()
        {
            using (var w = new VamWorld())
            {
                Build(w);
                Assert.Contains("an endpoint gone", Start(w, "Person:hip", "Person:hipControl")["content"]["meansWhat"].Value);
                Assert.Contains("trace-gone", Frames(w, "mode", "status")["content"]["trace"]["meansWhat"].Value);
            }
        }
    }
}
