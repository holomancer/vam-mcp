// Unit tier for P3-14, atom lifecycle. Executes the shipped bepinex/AtomOps.cs.
//
// The behaviour that needs proving is not "did AddAtomByType get called". It is that the op reports
// the atom it can actually SEE -- because VaM's own coroutine returns before the atom is resolvable,
// and because an unknown type produces no atom at all without necessarily throwing.
using System.Collections;
using SimpleJSON;
using UnityEngine;
using VamMcp;

namespace VamMcp.Tests
{
    public class AddAtomTests
    {
        static void Prefabs(VamWorld w, params string[] types)
        {
            var list = new System.Collections.Generic.List<Atom>();
            foreach (string t in types) list.Add(new Atom { type = t });
            w.Controller.atomPrefabs = list.ToArray();
        }

        static JSONClass Args_(string type, string id = null)
        {
            var a = new JSONClass();
            a["type"] = type;
            if (id != null) a["id"] = id;
            return a;
        }

        [Fact]
        public void AnAddIsDeferredAndReportsTheAtomItCanActuallySee()
        {
            using (var w = new VamWorld())
            {
                Prefabs(w, "InvisibleLight");
                w.Controller.Stub_AddAtomDelayFrames = 3;

                JSONNode immediate = w.Bridge.T_AddAtomOp(Args_("InvisibleLight"), "a1");
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.Equal(1, w.Bridge.ReplyCountFor("a1"));
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(w.Bridge.LastReply["ok"].AsBool, w.Bridge.LastReply.ToString(""));
                Assert.Equal("InvisibleLight", c["created"].Value);
                Assert.Equal("InvisibleLight", c["type"].Value);
                Assert.NotNull(w.Controller.GetAtomByUid("InvisibleLight"));
            }
        }

        [Fact]
        public void ThePollSurvivesAnAtomThatArrivesLate()
        {
            // VaM's coroutine returning does NOT mean the atom resolves. If the op trusted that, this
            // is the case that would report a uid for an atom that was not there yet.
            using (var w = new VamWorld())
            {
                Prefabs(w, "Cube");
                w.Controller.Stub_AddAtomDelayFrames = 40;

                w.Bridge.T_AddAtomOp(Args_("Cube"), "a");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.True(w.Bridge.LastReply["ok"].AsBool);
                Assert.Equal("Cube", w.Bridge.LastReply["content"]["created"].Value);
            }
        }

        [Fact]
        public void AnUnknownTypeFailsWithTheAVAILABLETypesRatherThanJustNo()
        {
            // An unknown type produces no atom and no exception -- the silent-no-op case. Verified by
            // effect, and the failure names what IS valid so an agent is not guessing type strings.
            using (var w = new VamWorld())
            {
                Prefabs(w, "InvisibleLight", "Cube", "Person");

                w.Bridge.T_AddAtomOp(Args_("Nonsense"), "a");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode r = w.Bridge.LastReply;
                Assert.False(r["ok"].AsBool);
                Assert.Equal("item_missing", r["category"].Value);
                string types = r["availableTypes"].ToString("");
                Assert.Contains("InvisibleLight", types);
                Assert.Contains("Person", types);
            }
        }

        [Fact]
        public void AThrowFromVaMIsReportedRatherThanEscaping()
        {
            using (var w = new VamWorld())
            {
                Prefabs(w, "Cube");
                w.Controller.Stub_AddAtomThrows = "bad prefab";

                w.Bridge.T_AddAtomOp(Args_("Cube"), "a");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode r = w.Bridge.LastReply;
                Assert.False(r["ok"].AsBool);
                Assert.Contains("bad prefab", r["error"].Value);
            }
        }

        [Fact]
        public void AUidCollisionIsSuffixedAndTheADJUSTMENTIsReported()
        {
            // VaM cannot host two atoms on one uid. Without the suffix the "add" would resolve to the
            // atom that already existed -- reporting success while creating nothing. And the caller
            // MUST be told, or it will address the old atom thinking it is the new one.
            using (var w = new VamWorld())
            {
                Prefabs(w, "Cube");
                w.AddPerson("Cube", "control");   // squat on the desired uid

                w.Bridge.T_AddAtomOp(Args_("Cube"), "a");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("Cube#2", c["created"].Value);
                Assert.Equal("Cube", c["requestedId"].Value);
                Assert.True(c["idWasAdjusted"].AsBool);
            }
        }

        [Fact]
        public void NoCollisionMeansNoAdjustmentFlag()
        {
            using (var w = new VamWorld())
            {
                Prefabs(w, "Cube");
                w.Bridge.T_AddAtomOp(Args_("Cube", "myCube"), "a");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("myCube", c["created"].Value);
                Assert.False(c["idWasAdjusted"].AsBool);
            }
        }

        [Fact]
        public void APositionRequestOnATypeWithNoMainControllerSaysSoInsteadOfSilentlySkipping()
        {
            // The stub's added atoms have no mainController, which is also true of some real VaM types.
            // A caller who asked for a position deserves to know it did not happen.
            using (var w = new VamWorld())
            {
                Prefabs(w, "Cube");
                var args = Args_("Cube");
                var v = new JSONClass();
                v["x"].AsFloat = 1f; v["y"].AsFloat = 2f; v["z"].AsFloat = 3f;
                args["position"] = v;

                w.Bridge.T_AddAtomOp(args, "a");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(w.Bridge.LastReply["ok"].AsBool);
                Assert.False(c["positioned"].AsBool);
                Assert.Contains("no mainController", c["positionError"].Value);
            }
        }

        // B3 (live 2026-11-16): add_atom places the CONTROLLER at once, but the atom's BODY travels
        // from VaM's spawn point over the next physics steps (a Cube's 'object' rigidbody was 0.66 m
        // short at the first read). set_parent attaches a child under the parent's
        // childAtomContainer, so a child parented meanwhile rides that travel: set_parent straight
        // after add_atom moved the child 1.6 m at once and 2.6 m within a second. So a positioned
        // add replies only once that point has stopped moving -- judged in SIMULATED time.

        // The point a child would be attached to, moving at `speed` (m per simulated second) along
        // x; the per-frame hook can change the speed at given frames.
        sealed class Mover
        {
            public Transform Point = new Transform();
            public float Speed;
            float _lastSim = -1f;
            public void SetSpeed(float s) { Speed = s; }
            // Called once per frame AFTER the script: a speed set at frame f moves the point at f.
            public void Step()
            {
                float sim = Time.time;
                if (_lastSim >= 0f)
                    Point.position = Point.position + new Vector3(Speed * (sim - _lastSim), 0f, 0f);
                _lastSim = sim;
            }
        }

        static JSONClass Positioned(string type)
        {
            var args = Args_(type);
            var v = new JSONClass();
            v["x"].AsFloat = 4f; v["y"].AsFloat = 1f; v["z"].AsFloat = 2f;
            args["position"] = v;
            return args;
        }

        // Runs a positioned add of a Cube whose attach point moves as `script` says, frame by frame
        // (frame 0 = the frame the atom appeared). Returns the reply's content and the realtime the
        // atom appeared.
        static JSONNode AddWithMover(VamWorld w, System.Action<int, Mover> script, out float created,
                                     bool withContainer = true)
        {
            Prefabs(w, "Cube");
            var mover = new Mover();
            int start = -1;
            float made = -1f;
            w.Controller.Stub_OnAtomAdded = a =>
            {
                a.mainController = new FreeControllerV3 { name = "control", containingAtom = a };
                if (withContainer) a.childAtomContainer = mover.Point;
                else mover.Point = a.transform;
                made = Time.realtimeSinceStartup;
                start = Time.frameCount;
                script(0, mover);
                mover.Step();
            };
            Time.Stub_FrameAdvanced = () =>
            {
                if (start < 0) return;
                script(Time.frameCount - start, mover);
                mover.Step();
            };
            try
            {
                w.Bridge.T_AddAtomOp(Positioned("Cube"), "a");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
            }
            finally { Time.Stub_FrameAdvanced = null; }
            created = made;
            Assert.True(w.Bridge.LastReply["ok"].AsBool, w.Bridge.LastReply.ToString(""));
            return w.Bridge.LastReply["content"];
        }

        static int FramesOf(JSONNode c)
        {
            return (int)System.Math.Round(c["settleSec"].AsFloat / Time.AssumedFrameSeconds);
        }

        [Fact]
        public void APositionedAddRepliesSoonAfterItsAttachPointStops()
        {
            using (var w = new VamWorld())
            {
                JSONNode c = AddWithMover(w, (f, m) =>
                {
                    if (f == 0) m.SetSpeed(1f);
                    if (f == 20) m.SetSpeed(0f);
                }, out float created);

                Assert.True(c["positioned"].AsBool);
                Assert.True(c["settled"].AsBool, c.ToString(""));
                // The last frame it moved is 19: a full still run after it, and not much later.
                int run = VamMcpBridge.T_BodyStillFrames;
                Assert.InRange(FramesOf(c), 19 + run, 19 + run + 3);
            }
        }

        [Fact]
        public void APauseShorterThanTheStillRunIsNotTakenForArrival()
        {
            // Live, physics overshoots and turns back: the point is briefly still mid-travel. A pause
            // one frame short of a still run, then 15 frames of travel, then the real stop.
            int pause = VamMcpBridge.T_BodyStillFrames - 1;
            using (var w = new VamWorld())
            {
                JSONNode c = AddWithMover(w, (f, m) =>
                {
                    if (f == 0) m.SetSpeed(1f);
                    if (f == 10) m.SetSpeed(0f);
                    if (f == 10 + pause) m.SetSpeed(-1f);
                    if (f == 25 + pause) m.SetSpeed(0f);
                }, out float created);

                Assert.True(c["settled"].AsBool, c.ToString(""));
                // The last frame it moved is 24 + pause: the reply comes a FULL still run after it.
                int lastMove = 24 + pause;
                Assert.InRange(FramesOf(c), lastMove + VamMcpBridge.T_BodyStillFrames,
                               lastMove + VamMcpBridge.T_BodyStillFrames + 3);
            }
        }

        [Theory]
        [InlineData(0.03f, false)]  // above the 2 cm/s threshold: never still
        [InlineData(0.01f, true)]   // below it: idle drift counts as still
        public void StillMeansSlowerThanTheThreshold(float speed, bool settles)
        {
            Assert.Equal(0.02f, VamMcpBridge.T_BodyStillSpeed);
            using (var w = new VamWorld())
            {
                JSONNode c = AddWithMover(w, (f, m) => { if (f == 0) m.SetSpeed(speed); }, out _);
                Assert.Equal(settles, c["settled"].AsBool);
            }
        }

        [Fact]
        public void AnAtomRemovedWhileSettlingIsSaidAtOnceNotWaitedOut()
        {
            // Final review 2026-11-18: the settle loop kept sampling a removed atom's attach point
            // until the cap, then reported it "still moving".
            using (var w = new VamWorld())
            {
                JSONNode c = AddWithMover(w, (f, m) =>
                {
                    if (f == 0) m.SetSpeed(1f);
                    if (f != 5) return;
                    foreach (Atom a in new System.Collections.Generic.List<Atom>(w.Controller.Stub_Atoms.Values))
                        if (a.type == "Cube") w.Controller.RemoveAtom(a);
                }, out _);
                Assert.False(c["settled"].AsBool, c.ToString(""));
                Assert.Contains("removed", c["settleNote"].Value);
                Assert.True(FramesOf(c) < 10, c.ToString(""));
            }
        }

        [Fact]
        public void APointThatNeverStopsIsReportedUnsettledAtTheCap()
        {
            using (var w = new VamWorld())
            {
                JSONNode c = AddWithMover(w, (f, m) => { if (f == 0) m.SetSpeed(1f); }, out _);
                Assert.False(c["settled"].AsBool, c.ToString(""));
                Assert.True(c["settleSec"].AsFloat >= VamMcpBridge.T_BodySettleTimeoutSec - 0.05f);
                Assert.Contains("still moving", c["settleNote"].Value);
            }
        }

        [Fact]
        public void PausedPhysicsIsNeverStill()
        {
            // Physics paused (VaM's global pause, a grab-freeze, a reset): the body has not moved yet
            // and will travel when physics resumes. Not "settled".
            using (var w = new VamWorld())
            {
                w.Controller.autoSimulation = false;
                JSONNode c = AddWithMover(w, (f, m) => { }, out _);
                Assert.False(c["settled"].AsBool, c.ToString(""));
                Assert.Contains("physics is paused", c["settleNote"].Value);
            }
        }

        [Fact]
        public void ASimulationThatDoesNotAdvanceIsNeverStill()
        {
            using (var w = new VamWorld())
            {
                Time.Stub_SimRate = 0f;
                JSONNode c = AddWithMover(w, (f, m) => { }, out _);
                Assert.False(c["settled"].AsBool, c.ToString(""));
                Assert.Contains("physics is paused", c["settleNote"].Value);
            }
        }

        [Fact]
        public void WithoutAContainerTheAtomsOwnTransformIsWatched()
        {
            using (var w = new VamWorld())
            {
                JSONNode c = AddWithMover(w, (f, m) =>
                {
                    if (f == 0) m.SetSpeed(1f);
                    if (f == 20) m.SetSpeed(0f);
                }, out _, withContainer: false);
                Assert.True(c["settled"].AsBool, c.ToString(""));
                Assert.True(FramesOf(c) >= 19 + VamMcpBridge.T_BodyStillFrames, c.ToString(""));
            }
        }

        [Fact]
        public void AnUnpositionedAddDoesNotWait()
        {
            // Nothing moved the controller, so the body has nowhere to travel to.
            using (var w = new VamWorld())
            {
                Prefabs(w, "Cube");
                w.Bridge.T_AddAtomOp(Args_("Cube"), "a");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(w.Bridge.LastReply["ok"].AsBool);
                Assert.True(c["settled"] == null || c["settled"].Value == "", c.ToString(""));
            }
        }

        [Fact]
        public void TheAddStaysWellInsideTheHubsDeadline()
        {
            // The hub gives add_atom 30 s (OpClass.SLOW, errors.py). A hub timeout leaves the atom
            // made, and a retry would add a second one: keep a margin of at least 5 s.
            Assert.True(VamMcpBridge.T_AtomAppearTimeoutSec + VamMcpBridge.T_BodySettleTimeoutSec <= 25f);
        }

        [Fact]
        public void AMissingTypeIsRefusedBeforeAnyCoroutineStarts()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = w.Bridge.T_AddAtomOp(new JSONClass(), "a");
                Assert.False(VamMcpBridge.T_IsAsyncPending(r));
                Assert.False(r["ok"].AsBool);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }
    }

    public class AtomStateTests
    {
        static JSONClass St(string atom, bool? on = null, bool? hidden = null)
        {
            var a = new JSONClass();
            a["atom"] = atom;
            if (on.HasValue) a["on"] = on.Value ? "true" : "false";
            if (hidden.HasValue) a["hidden"] = hidden.Value ? "true" : "false";
            return a;
        }

        [Fact]
        public void DisableAndEnableRoundTrip()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control");
                JSONNode off = w.Bridge.T_AtomStateOp(St("Person", on: false));
                Assert.True(off["ok"].AsBool);
                Assert.False(off["content"]["on"].AsBool);

                JSONNode on = w.Bridge.T_AtomStateOp(St("Person", on: true));
                Assert.True(on["content"]["on"].AsBool);
            }
        }

        [Fact]
        public void HideAndShowRoundTrip()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control");
                Assert.True(w.Bridge.T_AtomStateOp(St("Person", hidden: true))["content"]["hidden"].AsBool);
                Assert.False(w.Bridge.T_AtomStateOp(St("Person", hidden: false))["content"]["hidden"].AsBool);
            }
        }

        [Fact]
        public void TheStateIsREADBACKNotEchoed()
        {
            // "false" is the SimpleJSON string trap AND the read-back test in one: a naive
            // implementation both mis-parses it as true and reports what it was asked for.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                w.Bridge.T_AtomStateOp(St("Person", on: false));
                Assert.False(atom.on);   // the real object moved, not just the response
            }
        }

        [Fact]
        public void AReadOnlyCallReportsCurrentStateAndChangesNothing()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                atom.hidden = true;
                JSONNode r = w.Bridge.T_AtomStateOp(St("Person"));
                Assert.True(r["content"]["on"].AsBool);
                Assert.True(r["content"]["hidden"].AsBool);
                Assert.True(atom.on);
            }
        }

        [Fact]
        public void AnUnknownAtomIsItemMissing()
        {
            using (var w = new VamWorld())
                Assert.Equal("item_missing", w.Bridge.T_AtomStateOp(St("Nobody", on: true))["category"].Value);
        }
    }
}
