// P4-18: which FRAME is a position delta in? Until `deltaSpace` existed the answer was "world,
// always", and nothing said so.
//
// THE REPORTED FAILURE. On a Person at rot (70,180,180) -- face-down with a 180 yaw -- a WORLD +Y
// "raise the feet" drove the legs BACKWARD over the spine, a hyperextension no hip can reach, and
// the 180 yaw mirrored left/right so "spread apart" pulled each leg across the other. The pose then
// fights physics every frame, which is what makes two-body contact impossible to settle.
//
// "Move her leg outward" is the ORDINARY instruction, and it is meaningless in world space on a
// rotated body. So the fix is a named frame, not a boolean: the ambiguity IS the bug.
//
// THE STUB DOES REAL ARITHMETIC HERE. Transform.TransformDirection is right*x + up*y + forward*z
// over a basis the test stages, so a mutation that skips the rotation produces a different vector
// rather than an identical one -- a stub returning world axes could not tell the two apart.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class DeltaSpaceTests
    {
        /// <summary>A Person whose MAIN controller is yawed 180 degrees: right and forward flip, up
        /// is unchanged. This is the mirroring half of the reported bug.</summary>
        static Atom StageYawed180(VamWorld w, string uid = "Person")
        {
            var atom = new Atom { uid = uid, type = "Person" };
            // `transform` is lazily created and read-only on Component, exactly as in Unity, so
            // the basis is set ON it rather than by assigning a new one.
            var root = new FreeControllerV3 { name = "control" };
            root.transform.position = new Vector3(0f, 0f, 0f);
            root.transform.right = new Vector3(-1f, 0f, 0f);
            root.transform.forward = new Vector3(0f, 0f, -1f);
            var hip = new FreeControllerV3 { name = "hipControl" };
            hip.transform.position = new Vector3(0f, 1f, 0f);
            // The controller's OWN frame differs from the atom's -- which is the whole reason the
            // two spaces are separate options rather than one "local".
            hip.transform.right = new Vector3(0f, 0f, 1f);
            hip.transform.forward = new Vector3(-1f, 0f, 0f);
            atom.mainController = root;
            atom.freeControllers = new[] { root, hip };
            w.Controller.Stub_Atoms[uid] = atom;
            return atom;
        }

        static JSONClass Vec(float x, float y, float z)
        {
            var n = new JSONClass();
            n["x"] = x.ToString(System.Globalization.CultureInfo.InvariantCulture);
            n["y"] = y.ToString(System.Globalization.CultureInfo.InvariantCulture);
            n["z"] = z.ToString(System.Globalization.CultureInfo.InvariantCulture);
            return n;
        }

        static JSONClass MoveArgs(string space, float x, float y, float z)
        {
            var a = Args.Of("atom", "Person", "controller", "hipControl");
            a["deltaPosition"] = Vec(x, y, z);
            if (space != null) a["deltaSpace"] = space;
            return a;
        }

        static JSONNode Reply(VamWorld w, JSONClass args)
        {
            JSONNode immediate = w.Bridge.T_TransformOp(args, "req-1");
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
            return w.Bridge.LastReply;
        }

        [Fact]
        public void WORLDIsTheDEFAULTSoNothingThatWorksTodayChanges()
        {
            using (var w = new VamWorld())
            {
                StageYawed180(w);

                JSONNode c = Reply(w, MoveArgs(null, 1f, 0f, 0f))["content"];

                Assert.Equal("world", c["deltaSpace"].Value);
                // No reframing happened, so no world vector is reported -- there is nothing to
                // disambiguate.
                Assert.Equal("", c["deltaPositionWorld"].Value);
            }
        }

        [Fact]
        public void ATOMSpaceMIRRORSAnOffsetOnAYawed180Body()
        {
            // THE REPORTED MIRRORING, fixed. "Move +X (her right)" on a body yawed 180 must become
            // world -X. Passing +X in world space is what pulled each leg across the other.
            using (var w = new VamWorld())
            {
                StageYawed180(w);

                JSONNode c = Reply(w, MoveArgs("atom", 1f, 0f, 0f))["content"];

                Assert.Equal("atom", c["deltaSpace"].Value);
                Assert.Equal("-1", c["deltaPositionWorld"]["x"].Value);
                Assert.Equal("0", c["deltaPositionWorld"]["z"].Value);
            }
        }

        [Fact]
        public void ATOMSpaceUsesTHATAtomsFrameNotTheControllers()
        {
            // The two frames differ in the fixture on purpose. A +Z offset in ATOM space follows the
            // atom's forward (0,0,-1); in CONTROLLER space it would follow (-1,0,0). If the op ever
            // reached for the wrong transform this is what catches it.
            using (var w = new VamWorld())
            {
                StageYawed180(w);

                JSONNode atomSpace = Reply(w, MoveArgs("atom", 0f, 0f, 1f))["content"];
                Assert.Equal("-1", atomSpace["deltaPositionWorld"]["z"].Value);
                Assert.Equal("0", atomSpace["deltaPositionWorld"]["x"].Value);
            }
        }

        [Fact]
        public void CONTROLLERSpaceUsesTheControllersOwnFrame()
        {
            using (var w = new VamWorld())
            {
                StageYawed180(w);

                JSONNode c = Reply(w, MoveArgs("controller", 0f, 0f, 1f))["content"];

                Assert.Equal("controller", c["deltaSpace"].Value);
                Assert.Equal("-1", c["deltaPositionWorld"]["x"].Value);
                Assert.Equal("0", c["deltaPositionWorld"]["z"].Value);
            }
        }

        [Fact]
        public void AnUNROTATEDBodyGivesTheSameAnswerInEveryFrame()
        {
            // The sanity check that keeps the feature honest: reframing must be a no-op when there
            // is nothing to reframe, or every existing caller silently changes behaviour.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var root = new FreeControllerV3 { name = "control" };   // world basis by default
                var hip = new FreeControllerV3 { name = "hipControl" };
                hip.transform.position = new Vector3(0f, 1f, 0f);
                atom.mainController = root;
                atom.freeControllers = new[] { root, hip };
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode c = Reply(w, MoveArgs("atom", 0f, 1f, 0f))["content"];

                Assert.Equal("0", c["deltaPositionWorld"]["x"].Value);
                Assert.Equal("1", c["deltaPositionWorld"]["y"].Value);
                Assert.Equal("0", c["deltaPositionWorld"]["z"].Value);
            }
        }

        [Fact]
        public void AnUNKNOWNDeltaSpaceIsREFUSEDRatherThanSilentlyTreatedAsWorld()
        {
            // Silently falling back to world is exactly the behaviour that caused the bug: the
            // caller believes they asked for a body frame and gets world anyway.
            using (var w = new VamWorld())
            {
                StageYawed180(w);

                JSONNode r = w.Bridge.T_TransformOp(MoveArgs("local", 1f, 0f, 0f), "req-x");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("deltaSpace", r["error"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);   // refused BEFORE any movement
            }
        }

        [Fact]
        public void ATOMSpaceOnAnAtomWithNoMainControllerIsAPreciseREFUSAL()
        {
            // Synchronous and specific, rather than a silent fallback to world from inside a yield.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Thing", type = "Cube" };
                var only = new FreeControllerV3 { name = "hipControl" };
                atom.freeControllers = new[] { only };
                w.Controller.Stub_Atoms["Thing"] = atom;

                var a = Args.Of("atom", "Thing", "controller", "hipControl");
                a["deltaPosition"] = Vec(1f, 0f, 0f);
                a["deltaSpace"] = "atom";

                JSONNode r = w.Bridge.T_TransformOp(a, "req-y");

                Assert.False(r["ok"].AsBool);
                Assert.Contains("main controller", r["error"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void PositionStateOFFIsNamedAsAnIKHINTRatherThanJustNotFree()
        {
            // Reported as a predictable agent failure: knee and elbow controllers are Off BY
            // DEFAULT, the write is ignored, held=false is honest -- and the CAUSE is invisible.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var root = new FreeControllerV3 { name = "control" };
                var knee = new FreeControllerV3 { name = "lKneeControl" };
                knee.currentPositionState = "Off";
                atom.mainController = root;
                atom.freeControllers = new[] { root, knee };
                w.Controller.Stub_Atoms["Person"] = atom;

                var a = Args.Of("atom", "Person", "controller", "lKneeControl");
                a["deltaPosition"] = Vec(0f, 0.2f, 0f);

                JSONNode c = Reply(w, a)["content"];

                Assert.Contains("IK HINT", c["note"].Value);
                Assert.Contains("BY DEFAULT", c["note"].Value);
                Assert.Contains("positionState=On", c["note"].Value);
            }
        }

        // ---- P4-19: a MALFORMED vector must never read as a successful no-op -------------------
        //
        // REPORTED AGAINST THE SIBLING BRIDGE, and this server had the SAME TRAP MIRRORED. There,
        // `dpos` had to be a LIST and an object was ignored; here `TryVec3` reads x/y/z KEYS, so a
        // LIST is the shape that fails. Either way `TryVec3` returns false, and when no vector
        // parses the op falls into its READ branch and answers ok=true with the current position --
        // a caller reads "success" and a position, and concludes the move happened.
        //
        // The reporter lost several rounds theorising about spring cancellation and approach-speed
        // profiles on top of commands that had never executed. ABSENT and PRESENT-BUT-MALFORMED are
        // different questions and must have different answers.

        [Fact]
        public void AMALFORMEDDeltaIsREFUSEDNotSilentlyReadBack()
        {
            using (var w = new VamWorld())
            {
                StageYawed180(w);
                var a = Args.Of("atom", "Person", "controller", "hipControl");
                var list = new JSONArray();          // the sibling's working shape; wrong here
                list.Add(new JSONData("0"));
                list.Add(new JSONData("0"));
                list.Add(new JSONData("-0.05"));
                a["deltaPosition"] = list;

                JSONNode r = w.Bridge.T_TransformOp(a, "req-bad");

                Assert.False(r["ok"].AsBool, "a malformed delta must not report success");
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("deltaPosition", r["error"].Value);
                Assert.Contains("x", r["error"].Value);      // says what the shape should be
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void EveryVectorArgumentIsCheckedNotJustDeltaPosition()
        {
            // One of the four being guarded would be worse than none: the caller would learn to
            // trust a check that only sometimes fires.
            foreach (string key in new[] { "position", "rotation", "deltaPosition", "deltaRotation" })
            {
                using (var w = new VamWorld())
                {
                    StageYawed180(w);
                    var a = Args.Of("atom", "Person", "controller", "hipControl");
                    a[key] = new JSONData("0,0,-0.05");    // a STRING: another plausible wrong shape

                    JSONNode r = w.Bridge.T_TransformOp(a, "req-" + key);

                    Assert.False(r["ok"].AsBool, key + " was accepted malformed");
                    Assert.Contains(key, r["error"].Value);
                }
            }
        }

        [Fact]
        public void ANoArgumentCallIsStillAPlainREADRatherThanAnError()
        {
            // The distinction the fix rests on. Omitting every vector is the legitimate READ; only a
            // vector that is PRESENT and unparseable is an error. Conflating them would break the
            // read path that `get_transform` is built on.
            using (var w = new VamWorld())
            {
                StageYawed180(w);

                JSONNode r = w.Bridge.T_TransformOp(
                    Args.Of("atom", "Person", "controller", "hipControl"), "req-read");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("", r["content"]["held"].Value);        // a read, not a move report
                Assert.NotEqual("", r["content"]["positionState"].Value);
            }
        }

        [Fact]
        public void AShortfallBetweenCOMMANDEDAndACHIEVEDIsReportedWithAWarning()
        {
            // Reported: commanded 0.05m gave 100% on the root and 10% on a sprung controller, and
            // nothing in the reply said so. `held`/drift describe the FINAL position; the fraction
            // describes how much of the COMMAND survived, which is the number that tells a caller
            // "this controller will not move incrementally, stop trying".
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var root = new FreeControllerV3 { name = "control" };
                var sprung = new FreeControllerV3 { name = "penisBaseControl" };
                sprung.transform.position = new Vector3(0f, 1f, 0f);
                // A hold spring that cancels most of an incremental move: the write lands, then the
                // transform is dragged most of the way back before the op re-reads.
                sprung.transform.Stub_OnPositionSet = v => new Vector3(v.x, v.y, v.z * 0.1f);
                atom.mainController = root;
                atom.freeControllers = new[] { root, sprung };
                w.Controller.Stub_Atoms["Person"] = atom;

                var a = Args.Of("atom", "Person", "controller", "penisBaseControl");
                a["deltaPosition"] = Vec(0f, 0f, 0.05f);

                JSONNode c = Reply(w, a)["content"];

                Assert.Equal("0.05", c["commandedM"].Value);
                float frac = float.Parse(c["achievedFraction"].Value,
                                         System.Globalization.CultureInfo.InvariantCulture);
                Assert.InRange(frac, 0.0f, 0.2f);
                Assert.Contains("10%", c["shortfallWarning"].Value);
            }
        }
    }
}
