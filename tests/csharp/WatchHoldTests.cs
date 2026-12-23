// watch_hold -- "did my write HOLD to the rendered frame?"
//
// THE FAILURE: a write that is correct mid-frame and overwritten later in the SAME frame. In VaM
// animation, IK and LateUpdate all run after a coroutine's normal resume point, so a check taken
// there only ever sees the value it has just written.
//
// So the runner below PLAYS THE ANIMATOR: whenever the op yields WaitForEndOfFrame it applies the
// "late" overwrite before resuming it, and on any other yield it restores the written value. A check
// that read mid-frame would see the written value every time and report the write as holding.
using System.Collections;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class WatchHoldTests
    {
        static JSONNode Run(VamWorld w, JSONClass args, System.Action midFrame,
                            System.Action endOfFrame)
        {
            JSONNode immediate = w.Bridge.T_SampleOp(args, false);
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
            IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
            for (int i = 0; i < 100000; i++)
            {
                if (!routine.MoveNext()) break;
                Time.frameCount += 1;
                if (routine.Current is WaitForEndOfFrame) endOfFrame();
                else midFrame();
            }
            return w.Bridge.LastReply;
        }

        static JSONClass HoldArgs(params object[] kv)
        {
            var a = Args.Of("atom", "Person", "mode", "hold");
            for (int i = 0; i + 1 < kv.Length; i += 2)
                a[(string)kv[i]] = System.Convert.ToString(
                    kv[i + 1], System.Globalization.CultureInfo.InvariantCulture);
            return a;
        }

        static FreeControllerV3 StageController(VamWorld w, Vector3 at)
        {
            var atom = new Atom { uid = "Person", type = "Person" };
            var hand = new FreeControllerV3 { name = "lHandControl" };
            hand.transform.position = at;
            atom.mainController = hand;
            atom.freeControllers = new[] { hand };
            w.Controller.Stub_Atoms["Person"] = atom;
            return hand;
        }

        static JSONClass WithExpected(JSONClass a, float x, float y, float z)
        {
            var arr = new JSONArray();
            arr.Add(new JSONData(x));
            arr.Add(new JSONData(y));
            arr.Add(new JSONData(z));
            a["expected"] = arr;
            return a;
        }

        [Fact]
        public void AWriteOVERWRITTENLaterInTheFrameIsCaughtEveryFrame()
        {
            using (var w = new VamWorld())
            {
                var written = new Vector3(0f, 1f, 0f);
                var hand = StageController(w, written);
                JSONNode r = Run(w,
                    WithExpected(HoldArgs("controller", "lHandControl", "tolerance", 0.001f,
                                          "frames", 10), 0f, 1f, 0f),
                    () => hand.transform.position = written,
                    () => hand.transform.position = new Vector3(0f, 0.9f, 0f));
                JSONNode c = r["content"];

                Assert.False(c["held"].AsBool, r.ToString(""));
                Assert.Equal(10, c["badFrames"].AsInt);
                Assert.Equal(0, c["firstBadFrame"].AsInt);
                Assert.True(System.Math.Abs(c["worstDrift"].AsFloat - 0.1f) < 1e-4f,
                            c["worstDrift"].Value);
            }
        }

        [Fact]
        public void AWriteThatHOLDSPasses()
        {
            using (var w = new VamWorld())
            {
                var written = new Vector3(0.2f, 1f, 0.3f);
                var hand = StageController(w, written);
                JSONNode c = Run(w,
                    WithExpected(HoldArgs("controller", "lHandControl", "tolerance", 0.001f,
                                          "frames", 12), 0.2f, 1f, 0.3f),
                    () => { }, () => { })["content"];

                Assert.True(c["held"].AsBool, c.ToString(""));
                Assert.Equal(12, c["frames"].AsInt);
                Assert.Equal(0, c["badFrames"].AsInt);
                Assert.Equal(-1, c["firstBadFrame"].AsInt);
            }
        }

        [Fact]
        public void AFloatParamIsWatchedAgainstANumber()
        {
            using (var w = new VamWorld())
            {
                bool late = false;
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                var f = new JSONStorableFloat();
                f.Stub_Read = () => late ? 0.2f : 0.5f;
                st.Stub_FloatParams["probe"] = f;
                atom.Stub_Storables["geometry"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode c = Run(w,
                    HoldArgs("storable", "geometry", "param", "probe", "expected", 0.5f,
                             "tolerance", 0.01f, "frames", 5),
                    () => late = false, () => late = true)["content"];

                Assert.False(c["held"].AsBool, c.ToString(""));
                Assert.Equal(5, c["badFrames"].AsInt);
                Assert.Equal("0.2", c["lastValue"].Value);
            }
        }

        [Fact]
        public void ATRANSIENTOverwriteIsCountedNotAveragedAway()
        {
            // Bad on 2 of 8 frames: the count and the first bad frame must say so, and `held` is
            // false -- one bad frame is a visible defect.
            using (var w = new VamWorld())
            {
                var written = new Vector3(0f, 1f, 0f);
                var hand = StageController(w, written);
                int endFrames = 0;
                JSONNode c = Run(w,
                    WithExpected(HoldArgs("controller", "lHandControl", "tolerance", 0.001f,
                                          "frames", 8), 0f, 1f, 0f),
                    () => hand.transform.position = written,
                    () =>
                    {
                        endFrames++;
                        hand.transform.position = (endFrames == 3 || endFrames == 6)
                            ? new Vector3(0f, 1.05f, 0f) : written;
                    })["content"];

                Assert.False(c["held"].AsBool);
                Assert.Equal(2, c["badFrames"].AsInt);
                Assert.Equal(2, c["firstBadFrame"].AsInt);
            }
        }

        [Fact]
        public void ToleranceAndExpectedAreREQUIREDAndTheSourceMustResolve()
        {
            using (var w = new VamWorld())
            {
                StageController(w, new Vector3(0f, 0f, 0f));
                JSONNode noTol = w.Bridge.T_SampleOp(
                    WithExpected(HoldArgs("controller", "lHandControl"), 0f, 0f, 0f), false);
                JSONNode noExp = w.Bridge.T_SampleOp(
                    HoldArgs("controller", "lHandControl", "tolerance", 0.01f), false);
                JSONNode badCtl = w.Bridge.T_SampleOp(
                    WithExpected(HoldArgs("controller", "nope", "tolerance", 0.01f), 0f, 0f, 0f),
                    false);

                Assert.Equal("bad_request", noTol["category"].Value);
                Assert.Equal("bad_request", noExp["category"].Value);
                Assert.Equal("not_found", badCtl["category"].Value);
            }
        }

        [Fact]
        public void TheFirstBadFrameCountsTheUnreadableFramesBeforeIt()
        {
            // Frames 0 and 1 cannot be read and frame 3 is bad: it is frame 3 of the watch.
            using (var w = new VamWorld())
            {
                var hand = StageController(w, new Vector3(0f, 1f, 0f));
                int frame = -1;
                JSONNode c = Run(w,
                    WithExpected(HoldArgs("controller", "lHandControl", "tolerance", 0.001f,
                                          "frames", 6), 0f, 1f, 0f),
                    () => { },
                    () =>
                    {
                        frame++;
                        hand.transform.position = frame < 2 ? new Vector3(float.NaN, 1f, 0f)
                            : new Vector3(0f, frame == 3 ? 1.05f : 1f, 0f);
                    })["content"];

                Assert.Equal(2, c["unreadableReads"].AsInt);
                Assert.Equal(3, c["firstBadFrame"].AsInt);
                Assert.Contains("on 1 of 4 readable frames", c["meansWhat"].Value);
            }
        }

        [Theory]
        [InlineData("NaN")]
        [InlineData("Infinity")]
        public void AToleranceThatIsNoNumberIsRefused(string tolerance)
        {
            using (var w = new VamWorld())
            {
                StageController(w, new Vector3(0f, 1f, 0f));
                JSONNode r = w.Bridge.T_SampleOp(
                    WithExpected(HoldArgs("controller", "lHandControl", "tolerance", tolerance), 0f, 1f, 0f),
                    false);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }
    }
}
