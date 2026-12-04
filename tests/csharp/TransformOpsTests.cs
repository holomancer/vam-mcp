// Unit tier for P3-11, the pose primitive. Executes the shipped bepinex/TransformOps.cs.
//
// The property that matters is NOT "did the assignment run" -- that always succeeds. It is "did the
// controller STAY where it was put", because VaM re-drives any controller whose positionState is not
// free, and a synchronous set-then-report would describe a move that had already been undone.
using System.Collections;
using SimpleJSON;
using UnityEngine;
using VamMcp;

namespace VamMcp.Tests
{
    public class ControllerResolutionTests
    {
        static JSONNode Read(VamWorld w, string atom, string ctrl)
        {
            var args = new JSONClass();
            args["atom"] = atom;
            if (ctrl != null) args["controller"] = ctrl;
            return w.Bridge.T_TransformOp(args, "r");
        }

        [Fact]
        public void ABareNameAndTheControlSuffixedNameBothResolve()
        {
            // VaM names them "lHandControl"; an agent may reasonably say either.
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "headControl", "lHandControl");
                Assert.True(Read(w, "Person", "lHand")["ok"].AsBool);
                Assert.True(Read(w, "Person", "lHandControl")["ok"].AsBool);
            }
        }

        [Fact]
        public void AnOmittedControllerFallsBackToTheMainController()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control", "headControl");
                JSONNode r = Read(w, "Person", null);
                Assert.True(r["ok"].AsBool);
                Assert.Equal("control", r["content"]["controller"].Value);
            }
        }

        [Fact]
        public void AnUnknownControllerListsWhatIsAvailableInsteadOfJustSayingNo()
        {
            // An actionable failure. Without the list an agent can only guess VaM's naming and retry
            // blind, which is the shape of an unrecoverable loop.
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "headControl", "hipControl");
                JSONNode r = Read(w, "Person", "elbow");
                Assert.False(r["ok"].AsBool);
                Assert.Equal("item_missing", r["category"].Value);
                string avail = r["available"].ToString("");
                Assert.Contains("headControl", avail);
                Assert.Contains("hipControl", avail);
            }
        }

        [Fact]
        public void AnUnknownAtomIsItemMissing()
        {
            using (var w = new VamWorld())
                Assert.Equal("item_missing", Read(w, "Nobody", "headControl")["category"].Value);
        }

        [Fact]
        public void AReadReportsTheDrivingStatesAndWhetherAMoveWouldHold()
        {
            // freeToMove is on the READ so an agent can learn a move will not stick BEFORE trying it.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl");
                var fc = VamWorld.Ctrl(atom, "hipControl");
                VamWorld.SetPos(fc, 1f, 2f, 3f);

                JSONNode c = Read(w, "Person", "hipControl")["content"];
                Assert.Equal(1f, c["position"]["x"].AsFloat, 3);
                Assert.Equal(2f, c["position"]["y"].AsFloat, 3);
                Assert.Equal("On", c["positionState"].Value);
                Assert.True(c["freeToMove"].AsBool);

                fc.currentPositionState = "ParentLink";
                Assert.False(Read(w, "Person", "hipControl")["content"]["freeToMove"].AsBool);
            }
        }
    }

    public class TransformWriteTests
    {
        static JSONClass Move(string atom, string ctrl, float x, float y, float z, string key = "position")
        {
            var args = new JSONClass();
            args["atom"] = atom;
            args["controller"] = ctrl;
            var v = new JSONClass();
            v["x"].AsFloat = x; v["y"].AsFloat = y; v["z"].AsFloat = z;
            args[key] = v;
            return args;
        }

        [Fact]
        public void AWriteIsDeferredAndAnswersExactlyOnce()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "hipControl");
                JSONNode immediate = w.Bridge.T_TransformOp(Move("Person", "hipControl", 1, 2, 3), "t1");

                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                Assert.Empty(w.Bridge.Replies);
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.Equal(1, w.Bridge.ReplyCountFor("t1"));
            }
        }

        [Fact]
        public void AnOFFKneeFollowsItsBodySoTheMoveIsReportedAsNotHeld()
        {
            // P05-4 (c), audit 05 I7 c. In VaM knees and elbows are positionState=Off by default:
            // the handle FOLLOWS its body every frame, so a write snaps back. The stub used to keep
            // whatever it was given, so this exact case reported held:true here and failed live.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "lKneeControl");
                var fc = VamWorld.Ctrl(atom, "lKneeControl");
                fc.currentPositionState = "Off";
                fc.followWhenOffRB = new Rigidbody { name = "lShin", position = new Vector3(0f, 0.5f, 0f) };
                VamWorld.SetPos(fc, 0f, 0.5f, 0f);

                w.Bridge.T_TransformOp(Move("Person", "lKneeControl", 0.3f, 0.5f, 0f), "t");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.False(c["held"].AsBool, c.ToString(""));
                Assert.True(c["driftFromTargetM"].AsFloat > 0.2f);
                Assert.Equal("Off", c["positionState"].Value);
            }
        }

        [Fact]
        public void AFreeControllerHoldsAndIsReportedAsHeld()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "hipControl");
                w.Bridge.T_TransformOp(Move("Person", "hipControl", 1, 2, 3), "t");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(c["held"].AsBool);
                Assert.Equal(0f, c["driftFromTargetM"].AsFloat, 4);
                Assert.Equal(1f, c["achieved"]["x"].AsFloat, 3);
                Assert.Equal("", c["note"].Value);   // nothing to warn about
            }
        }

        [Fact]
        public void A_MOVE_ON_A_FROZEN_ATOM_NEVER_CLAIMS_AN_EFFECT_THE_BODY_DID_NOT_HAVE()
        {
            // P7-03, LIVE 2026-10-09: with AtomControl.freezePhysics on, set_transform said
            // held:true, achievedFraction:1 -- about the TARGET handle -- while the body had not
            // moved at all. Under a freeze only the target is stored; the reply must say exactly that.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl");
                var fc = VamWorld.Ctrl(atom, "hipControl");
                var body = new Rigidbody { name = "hip" };
                fc.followWhenOffRB = body;
                atom.isPhysicsFrozen = true;

                w.Bridge.T_TransformOp(Move("Person", "hipControl", 1, 2, 3), "t");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode r = w.Bridge.LastReply;
                JSONNode c = r["content"];
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(c["physicsFrozen"].AsBool);
                Assert.True(c["targetStored"].AsBool);
                Assert.Equal("", c["held"].Value);   // no field claims the body held anything
                Assert.Equal("", c["achievedFraction"].Value);
                Assert.Equal(1f, c["targetAchievedFraction"].AsFloat, 3);
                Assert.Equal(0f, c["bodyMovedM"].AsFloat, 4);
                Assert.Contains("FROZEN", c["note"].Value);
                Assert.Contains("unfrozen", c["note"].Value);
            }
        }

        [Fact]
        public void UNDER_A_FREEZE_A_TARGET_THAT_DID_NOT_STICK_IS_NOT_CLAIMED_AS_STORED()
        {
            // Review of P7-03: targetStored was set true unconditionally under a freeze, and the
            // freeze note replaced the link note -- a handle yanked back by its link was reported
            // "stored". It must be checked like `held` is, and the real cause kept.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl");
                var fc = VamWorld.Ctrl(atom, "hipControl");
                fc.currentPositionState = "ParentLink";
                atom.isPhysicsFrozen = true;
                VamWorld.SetPos(fc, 0f, 0f, 0f);

                w.Bridge.T_TransformOp(Move("Person", "hipControl", 5, 0, 0), "t");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 1);
                VamWorld.SetPos(fc, 0f, 0f, 0f);       // the link yanks the handle back
                Coro.RunToCompletion(routine);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(c["physicsFrozen"].AsBool);
                Assert.False(c["targetStored"].AsBool);
                Assert.Contains("FROZEN", c["note"].Value);
                Assert.Contains("move the LINK TARGET", c["note"].Value);   // the cause survives
            }
        }

        [Fact]
        public void AN_UNFROZEN_MOVE_ALSO_REPORTS_HOW_FAR_THE_BODY_WENT()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl");
                VamWorld.Ctrl(atom, "hipControl").followWhenOffRB = new Rigidbody { name = "hip" };

                w.Bridge.T_TransformOp(Move("Person", "hipControl", 1, 2, 3), "t");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(c["held"].AsBool);
                Assert.Equal("false", c["physicsFrozen"].Value);
                Assert.NotEqual("", c["bodyMovedM"].Value);
            }
        }

        [Fact]
        public void ADrivenControllerIsReportedNotHeldWithAnACTIONABLENote()
        {
            // THE case this op exists for. A ParentLink/PhysicsLink/Comply/Lock controller is re-driven
            // by VaM every frame, so the write is undone. Simulated by moving it back mid-coroutine,
            // which is exactly what a driver does. A synchronous op would have reported success.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl");
                var fc = VamWorld.Ctrl(atom, "hipControl");
                fc.currentPositionState = "ParentLink";
                VamWorld.SetPos(fc, 0f, 0f, 0f);

                w.Bridge.T_TransformOp(Move("Person", "hipControl", 5, 0, 0), "t");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 1);                 // the write has landed
                VamWorld.SetPos(fc, 0f, 0f, 0f);       // ...and the link yanks it back
                Coro.RunToCompletion(routine);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.False(c["held"].AsBool);
                Assert.Equal(5f, c["driftFromTargetM"].AsFloat, 2);
                Assert.Contains("DROVE the controller back", c["note"].Value);
                // The note must say what to do INSTEAD, or an agent can only retry identically forever.
                Assert.Contains("move the LINK TARGET", c["note"].Value);
                Assert.Equal("ParentLink", c["positionState"].Value);
            }
        }

        [Fact]
        public void AFreeControllerThatDriftsAnywayIsStillReportedHonestly()
        {
            // Not-held with a FREE state means something else in the scene is driving it. Different
            // cause, different advice -- and it must not be silently reported as a clean success.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl");
                var fc = VamWorld.Ctrl(atom, "hipControl");

                w.Bridge.T_TransformOp(Move("Person", "hipControl", 3, 0, 0), "t");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 1);
                VamWorld.SetPos(fc, 0f, 0f, 0f);
                Coro.RunToCompletion(routine);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.False(c["held"].AsBool);
                Assert.Contains("something else in the scene is driving it", c["note"].Value);
            }
        }

        [Fact]
        public void ADeltaMoveIsRelativeAndDoesNotZeroTheOtherAxes()
        {
            // The absent-vs-zero distinction: nudging one axis must not re-pin the rest to 0.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl");
                VamWorld.SetPos(VamWorld.Ctrl(atom, "hipControl"), 1f, 2f, 3f);

                w.Bridge.T_TransformOp(Move("Person", "hipControl", 0, 0.5f, 0, "deltaPosition"), "t");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode a = w.Bridge.LastReply["content"]["achieved"];
                Assert.Equal(1f, a["x"].AsFloat, 3);     // untouched
                Assert.Equal(2.5f, a["y"].AsFloat, 3);   // nudged
                Assert.Equal(3f, a["z"].AsFloat, 3);     // untouched
            }
        }

        [Fact]
        public void ARotationOnlyWriteLeavesThePositionAlone()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl");
                VamWorld.SetPos(VamWorld.Ctrl(atom, "hipControl"), 7f, 8f, 9f);

                w.Bridge.T_TransformOp(Move("Person", "hipControl", 0, 90, 0, "rotation"), "t");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode a = w.Bridge.LastReply["content"]["achieved"];
                Assert.Equal(7f, a["x"].AsFloat, 3);
                Assert.Equal(8f, a["y"].AsFloat, 3);
                Assert.Equal(9f, a["z"].AsFloat, 3);
            }
        }

        [Fact]
        public void MovedFromReportsTheActualDisplacement()
        {
            // Distinguishes "held where it already was" from "actually went somewhere" -- a write to
            // the current position would otherwise look identical to a successful move.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl");
                VamWorld.SetPos(VamWorld.Ctrl(atom, "hipControl"), 0f, 0f, 0f);

                w.Bridge.T_TransformOp(Move("Person", "hipControl", 0, 0, 2), "t");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.Equal(2f, w.Bridge.LastReply["content"]["movedFromM"].AsFloat, 3);
            }
        }
    }
}
