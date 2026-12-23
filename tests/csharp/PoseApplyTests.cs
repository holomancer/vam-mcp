// Apply a WHOLE pose in one call. Executes the shipped bepinex/PoseOps.cs.
//
// Why one call: writing one controller at a time lets the springs share the mismatch out -- a 15 deg
// chest lean can come out -0.8 deg -- while freeze -> write every target -> unfreeze applies cleanly.
// These tests pin the sequence (root first, a frame between, every prior state restored) and that
// NOTHING is touched until every name, vector, state and limit has been checked (a param's value is
// judged when it is written).
using System.Collections;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class PoseApplySequenceTests
    {
        static JSONClass Vec(float x, float y, float z) { return PoseApplyValidationTests.Vec(x, y, z); }

        static JSONClass Target(string c, JSONClass pos = null, string ps = null)
        {
            return PoseApplyValidationTests.Target(c, pos, ps);
        }

        static JSONClass Pose(string atom, params JSONClass[] t) { return PoseApplyValidationTests.Pose(atom, t); }

        static float F(JSONNode n)
        {
            return float.Parse(n.Value, System.Globalization.CultureInfo.InvariantCulture);
        }

        static JSONNode Row(JSONNode content, string ctrl)
        {
            foreach (JSONNode r in content["controllers"].AsArray)
                if (r["controller"].Value == ctrl) return r;
            return null;
        }

        [Fact]
        public void FREEZE_AND_COLLISION_FIRST_THEN_THE_ROOT_THEN_A_FRAME_THEN_THE_LIMBS()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var root = VamWorld.Ctrl(atom, "control");
                var hip = VamWorld.Ctrl(atom, "hipControl");
                VamWorld.SetPos(root, 0f, 0f, 0f);
                VamWorld.SetPos(hip, 0f, 1f, 0f);

                w.Bridge.T_PoseApplyOp(Pose("Person", Target("hipControl", Vec(0, 1.5f, 0)),
                                            Target("control", Vec(2, 0, 0))), "r");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 1);

                Assert.True(w.Controller.Stub_FreezeFlag);                   // animation owners stopped
                Assert.Equal(new[] { false }, atom.Stub_CollisionCalls.ToArray());
                Assert.Equal(new[] { true }, atom.Stub_FreezeCalls.ToArray());
                Assert.Equal(2f, root.transform.position.x, 4);              // root placed...
                Assert.Equal(1f, hip.transform.position.y, 4);               // ...limbs NOT yet

                Coro.Step(routine, 1);
                Assert.Equal(1.5f, hip.transform.position.y, 4);             // limbs a frame later
            }
        }

        [Fact]
        public void AnApplyThatFailsBeforeItStartsIsAnsweredAndDoesNotBlockTheNextOne()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var flag = atom.freezePhysicsJSON;
                atom.freezePhysicsJSON = null;
                w.Bridge.T_PoseApplyOp(Pose("Person", Target("control", Vec(1, 0, 0))), "first");
                Assert.ThrowsAny<System.Exception>(
                    () => Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]));
                Assert.Equal(1, w.Bridge.ReplyCountFor("first"));

                atom.freezePhysicsJSON = flag;
                JSONNode r = w.Bridge.T_PoseApplyOp(Pose("Person", Target("control", Vec(1, 0, 0))), "second");
                Assert.True(VamMcpBridge.T_IsAsyncPending(r), r.ToString(""));
            }
        }

        [Fact]
        public void STATES_ARE_APPLIED_THROUGH_VAMS_OWN_SETTERS()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "lKneeControl");
                var t = Target("lKneeControl", null, "Off");
                t["rotationState"] = "LookAt";
                w.Bridge.T_PoseApplyOp(Pose("Person", t), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                var knee = VamWorld.Ctrl(atom, "lKneeControl");
                Assert.Equal("Off", knee.currentPositionState.ToString());
                Assert.Equal("LookAt", knee.currentRotationState.ToString());
            }
        }

        [Fact]
        public void A_POSE_STATE_REACHES_VAMS_STATE_CHOOSERS_TOO()
        {
            // VaM's string setters write only the field (IL). Its UI, get_param/set_param and scene
            // save read the CHOOSER -- left at "On", a saved scene keeps the old state and set_param
            // back to "On" is a silent no-op.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "lKneeControl");
                var t = Target("lKneeControl", null, "Off");
                t["rotationState"] = "LookAt";
                w.Bridge.T_PoseApplyOp(Pose("Person", t), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                var knee = VamWorld.Ctrl(atom, "lKneeControl");
                Assert.Equal("Off", knee.GetStringChooserJSONParam("positionState").val);
                Assert.Equal("LookAt", knee.GetStringChooserJSONParam("rotationState").val);
            }
        }

        [Fact]
        public void THE_ATOM_FRAME_IS_RELATIVE_TO_THE_ROOT()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "headControl");
                VamWorld.SetPos(VamWorld.Ctrl(atom, "control"), 2f, 0f, 0f);
                var t = Target("headControl", Vec(0, 1.6f, 0));
                t["frame"] = "atom";
                w.Bridge.T_PoseApplyOp(Pose("Person", t), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                var head = VamWorld.Ctrl(atom, "headControl");
                Assert.Equal(2f, head.transform.position.x, 4);
                Assert.Equal(1.6f, head.transform.position.y, 4);
            }
        }

        [Fact]
        public void PARAMS_ARE_SET_AND_EACH_IS_REPORTED()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var st = new JSONStorable();
                st.Stub_FloatParams["indexProximalBend"] = new JSONStorableFloat();
                atom.Stub_Storables["LeftHandFingerControl"] = st;
                var a = Pose("Person");
                var p = new JSONClass();
                p["storable"] = "LeftHandFingerControl";
                p["param"] = "indexProximalBend";
                p["value"].AsFloat = 40f;
                var ps = new JSONArray();
                ps.Add(p);
                a["params"] = ps;

                w.Bridge.T_PoseApplyOp(a, "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.Equal(40f, st.Stub_FloatParams["indexProximalBend"].val, 3);
                JSONNode row = w.Bridge.LastReply["content"]["params"][0];
                Assert.Equal("true", row["set"].Value);
            }
        }

        [Fact]
        public void A_TARGET_ITS_LINK_YANKS_BACK_IS_REPORTED_NOT_HELD()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var hip = VamWorld.Ctrl(atom, "hipControl");
                VamWorld.SetPos(hip, 0f, 1f, 0f);
                w.Bridge.T_PoseApplyOp(Pose("Person", Target("hipControl", Vec(0, 1.5f, 0))), "r");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 2);                       // limbs placed
                VamWorld.SetPos(hip, 0f, 1f, 0f);            // ...and yanked back
                Coro.RunToCompletion(routine);

                JSONNode row = Row(w.Bridge.LastReply["content"], "hipControl");
                Assert.Equal("false", row["targetHeld"].Value);
                Assert.Equal(0.5f, F(row["driftFromTargetM"]), 3);
            }
        }

        [Fact]
        public void EVERY_PRIOR_STATE_IS_RESTORED_NOT_BLINDLY_SWITCHED_OFF()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                atom.freezePhysicsJSON.val = true;           // the USER had frozen this atom
                w.Bridge.T_PoseApplyOp(Pose("Person", Target("hipControl", Vec(0, 1.5f, 0))), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.True(atom.isPhysicsFrozen);           // left as the user had it
                Assert.True(atom.collisionEnabled);          // collision back on (was on)
                Assert.False(w.Controller.Stub_FreezeFlag);  // animation back off (was off)
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("true", c["physicsFrozenBefore"].Value);
            }
        }

        [Fact]
        public void ANIMATION_ALREADY_FROZEN_IS_LEFT_ALONE()
        {
            // freezeAnimation is an AGGREGATE (flag || loading || resetSimulation || !autoSimulation;
            // IL), so its prior VALUE cannot be written back -- a freeze that came from loading would
            // stick forever.
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control", "hipControl");
                w.Controller.SetFreezeAnimation(true);
                w.Bridge.T_PoseApplyOp(Pose("Person", Target("hipControl", Vec(0, 1.5f, 0))), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.True(w.Controller.Stub_FreezeFlag);   // still the user's freeze
            }
        }

        [Fact]
        public void A_FAILURE_MID_SEQUENCE_STILL_RESTORES_EVERYTHING_AND_SAYS_WHAT_WAS_APPLIED()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var st = new JSONStorable();
                var bad = new JSONStorableFloat();
                bad.Stub_Transform = (a, b) => { throw new System.InvalidOperationException("plugin threw"); };
                st.Stub_FloatParams["x"] = bad;
                atom.Stub_Storables["Broken"] = st;
                var pose = Pose("Person", Target("hipControl", Vec(0, 1.5f, 0)));
                var p = new JSONClass();
                p["storable"] = "Broken"; p["param"] = "x"; p["value"].AsFloat = 1f;
                var ps = new JSONArray(); ps.Add(p); pose["params"] = ps;

                w.Bridge.T_PoseApplyOp(pose, "r");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Assert.Throws<System.InvalidOperationException>(() => Coro.RunToCompletion(routine));

                Assert.False(atom.isPhysicsFrozen);
                Assert.True(atom.collisionEnabled);
                Assert.False(w.Controller.Stub_FreezeFlag);
                JSONNode reply = w.Bridge.LastReply;
                Assert.Equal("false", reply["ok"].Value);
                Assert.Contains("hipControl", reply.ToString(""));   // what WAS applied is named
            }
        }
    }

    public class PoseApplySettleTests
    {
        static float F(JSONNode n)
        {
            return float.Parse(n.Value, System.Globalization.CultureInfo.InvariantCulture);
        }

        static Rigidbody Body(Atom atom, float vy, bool kinematic = false)
        {
            var rb = new Rigidbody { name = "hip", velocity = new Vector3(0f, vy, 0f), isKinematic = kinematic };
            atom.rigidbodies = new[] { rb };
            return rb;
        }

        static JSONClass Pose(float settleSeconds = 0f)
        {
            var a = PoseApplyValidationTests.Pose("Person",
                PoseApplyValidationTests.Target("hipControl", PoseApplyValidationTests.Vec(0, 1.5f, 0)));
            if (settleSeconds > 0f) a["settleSeconds"].AsFloat = settleSeconds;
            return a;
        }

        [Fact]
        public void A_BODY_THAT_STOPS_IS_REPORTED_SETTLED()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var rb = Body(atom, 2f);
                w.Bridge.T_PoseApplyOp(Pose(), "r");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 10);                     // still moving for a while...
                rb.velocity = new Vector3(0f, 0.001f, 0f);   // ...then it stops
                Coro.RunToCompletion(routine);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("true", c["settled"].Value);
                Assert.True(F(c["maxSpeed"]) < 0.1f);
                Assert.True(F(c["settleSimSeconds"]) > 0f);
            }
        }

        [Fact]
        public void SETTLED_NEEDS_A_FULL_SIMULATED_SECOND_OF_QUIET_NOT_THREE_FRAMES()
        {
            // Three slow frames are only a moment: a chest can go on leaning (10.18 -> 10.79 deg) after
            // them.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var rb = Body(atom, 2f);
                w.Bridge.T_PoseApplyOp(Pose(), "r");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 10);
                rb.velocity = new Vector3(0f, 0f, 0f);
                Coro.RunToCompletion(routine);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("true", c["settled"].Value);
                Assert.True(F(c["settleSimSeconds"]) >= 1.0f, c.ToString(""));
            }
        }

        [Fact]
        public void A_SLOW_LINEAR_CREEP_IS_NOT_SETTLED()
        {
            // 5 cm/s is a visible slide; a limit on speed alone (0.1 m/s, say) would call it settled.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                Body(atom, 0.05f);
                w.Bridge.T_PoseApplyOp(Pose(2f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.Equal("false", w.Bridge.LastReply["content"]["settled"].Value);
            }
        }

        [Fact]
        public void A_BODY_STILL_ROTATING_IS_NOT_SETTLED_THOUGH_IT_IS_NOT_TRANSLATING()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var rb = Body(atom, 0f);
                rb.angularVelocity = new Vector3(0.1f, 0f, 0f);   // 5.7 deg/s about its own centre...
                rb.transform = new Transform { Stub_Axes = Turning(new Vector3(1f, 0f, 0f), 0.1f) };   // ...and it really turns
                w.Bridge.T_PoseApplyOp(Pose(2f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("false", c["settled"].Value);
                Assert.InRange(F(c["maxAngularDegPerSec"]), 5.6f, 5.8f);
            }
        }

        [Fact]
        public void RESTORED_FREEZE_ANIMATION_SAYS_IT_IS_THE_SCENE_AGGREGATE()
        {
            // In a running VaM restored.freezeAnimation can read TRUE while only the atom's own
            // physics freeze is on: it is VaM's aggregate, not the flag pose_apply set. Correct, and
            // easy to misread as "pose_apply left animation frozen"; so the reply says so.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                Body(atom, 0f);
                w.Bridge.T_PoseApplyOp(Pose(), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                string note = w.Bridge.LastReply["content"]["restored"]["freezeAnimationIs"].Value;
                Assert.Contains("aggregate", note);
            }
        }

        /// <summary>A body's axes (0 right, 1 up, 2 forward) turning about the unit `axis` at
        /// `radPerSec` in SIMULATED time (Rodrigues' rotation of the world basis).</summary>
        static System.Func<int, Vector3> Turning(Vector3 axis, float radPerSec)
        {
            return k =>
            {
                Vector3 v = k == 0 ? new Vector3(1f, 0f, 0f) : k == 1 ? new Vector3(0f, 1f, 0f) : new Vector3(0f, 0f, 1f);
                float a = radPerSec * Time.time;
                float c = (float)System.Math.Cos(a), s = (float)System.Math.Sin(a);
                Vector3 cross = Vector3.Cross(axis, v);
                float d = Vector3.Dot(axis, v);
                return v * c + cross * s + axis * (d * (1f - c));
            };
        }

        [Fact]
        public void A_TURN_ABOUT_A_DIAGONAL_AXIS_IS_SEEN()
        {
            // Forward and up each see only ~0.71x a turn about an axis lying between them, so with
            // those two alone 0.3 deg per window would pass a 0.25 deg limit unnoticed. The right
            // axis sees all of it.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var rb = Body(atom, 0f);
                float r = 0.70710678f;
                rb.transform = new Transform { Stub_Axes = Turning(new Vector3(0f, r, r), 0.3f * 0.01745329f) };
                w.Bridge.T_PoseApplyOp(Pose(3f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.Equal("false", w.Bridge.LastReply["content"]["settled"].Value);
            }
        }

        [Fact]
        public void A_NAN_POSITION_IS_NEVER_SETTLED()
        {
            // NaN compares false against every limit, so an exploded body could read as QUIET.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var rb = Body(atom, 0f);
                w.Bridge.T_PoseApplyOp(Pose(2f), "r");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 5);
                rb.position = new Vector3(float.NaN, 0f, 0f);
                Coro.RunToCompletion(routine);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("false", c["settled"].Value);
                Assert.Contains("NaN", c["meansWhat"].Value);
            }
        }

        [Fact]
        public void NOT_SETTLED_SAYS_WHAT_MOVED_NOT_A_REPORTED_VELOCITY()
        {
            // The verdict states the displacement it measured, never the FASTEST REPORTED velocity of
            // any body: a finger can report a velocity it does not act on.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var chest = new Rigidbody { name = "chest", velocity = new Vector3(0f, 0f, 0.01f) };
                var finger = new Rigidbody
                {
                    name = "rIndex2", Stub_VelocityMoves = false,
                    velocity = new Vector3(0.5f, 0f, 0f), transform = new Transform(),
                };
                atom.rigidbodies = new[] { finger, chest };
                w.Bridge.T_PoseApplyOp(Pose(2f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("false", c["settled"].Value);
                Assert.Equal("chest", c["settleCriterion"]["movingBody"].Value);
                Assert.True(F(c["settleCriterion"]["movingBodyM"]) > 0.002f, c.ToString(""));
                Assert.Contains("'chest' moved", c["meansWhat"].Value);
                Assert.DoesNotContain("still moving at", c["meansWhat"].Value);
                Assert.DoesNotContain("rIndex2", c["meansWhat"].Value);
            }
        }

        [Fact]
        public void THE_MOVING_BODY_NAMED_IS_THE_WORST_NOT_THE_FIRST()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                atom.rigidbodies = new[]
                {
                    // Both exceed 2 mm in the SAME frame (3 mm vs 17 mm per 1/60 s); the lesser
                    // one comes first, so "first over the limit" and "worst" disagree.
                    new Rigidbody { name = "slow", velocity = new Vector3(0f, 0.2f, 0f) },
                    new Rigidbody { name = "fast", velocity = new Vector3(0f, 1f, 0f) },
                };
                w.Bridge.T_PoseApplyOp(Pose(2f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.Equal("fast", w.Bridge.LastReply["content"]["settleCriterion"]["movingBody"].Value);
            }
        }

        [Fact]
        public void A_REPLACED_BODY_RESTARTS_THE_QUIET_WINDOW()
        {
            // A replaced rigidbody judged over what was left of the window could be called settled on
            // less than a whole window of observation.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                Body(atom, 0f);
                w.Bridge.T_PoseApplyOp(Pose(3f), "r");
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 50);                                   // ~0.8 s into the window
                atom.rigidbodies[0] = new Rigidbody { name = "hip2" };    // VaM rebuilt the body
                Coro.RunToCompletion(routine);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("true", c["settled"].Value);
                Assert.True(F(c["settleSimSeconds"]) > 1.6f, c.ToString(""));
            }
        }

        [Fact]
        public void A_REPORTED_VELOCITY_THAT_MOVES_NOTHING_DOES_NOT_BLOCK_SETTLING()
        {
            // In a running VaM rIndex2 can report a constant 2.72 deg/s and 7 mm/s while shots 10 s
            // apart are identical. Judged by velocity it would be "still moving" forever, so settling
            // is judged on how far each body actually MOVED and TURNED.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var finger = new Rigidbody
                {
                    name = "rIndex2", Stub_VelocityMoves = false,
                    velocity = new Vector3(0.007f, 0f, 0f), angularVelocity = new Vector3(0f, 0.0475f, 0f),
                    transform = new Transform(),
                };
                atom.rigidbodies = new[] { new Rigidbody { name = "hip" }, finger };
                w.Bridge.T_PoseApplyOp(Pose(2f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("true", c["settled"].Value);
                Assert.True(F(c["maxAngularDegPerSec"]) > 2.5f);   // still REPORTED, informationally
            }
        }

        [Fact]
        public void NOT_SETTLED_NAMES_THE_BODY_THAT_KEPT_MOVING()
        {
            // A caller has to know WHICH body keeps moving: a pose bone, or soft-body jiggle that
            // never stops. The verdict names it.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var still = new Rigidbody { name = "hip" };
                var jiggle = new Rigidbody { name = "PhysicsMeshJoint", velocity = new Vector3(0f, 0.01f, 0f) };
                atom.rigidbodies = new[] { still, jiggle };
                w.Bridge.T_PoseApplyOp(Pose(2f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("false", c["settled"].Value);
                Assert.Equal("PhysicsMeshJoint", c["settleCriterion"]["movingBody"].Value);
                Assert.Contains("PhysicsMeshJoint", c["meansWhat"].Value);
            }
        }

        [Fact]
        public void A_SETTLE_SHORTER_THAN_THE_QUIET_WINDOW_IS_REFUSED_BEFORE_ANYTHING_MOVES()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                Body(atom, 0f);
                JSONNode r = w.Bridge.T_PoseApplyOp(Pose(0.5f), "r");
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void A_BODY_STILL_MOVING_AT_THE_CEILING_IS_SAID_PLAINLY()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                Body(atom, 2f);
                w.Bridge.T_PoseApplyOp(Pose(1f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("false", c["settled"].Value);
                Assert.Contains("NOT settled", c["meansWhat"].Value);   // stated as measured displacement
                Assert.Contains("'hip' moved", c["meansWhat"].Value);
                Assert.InRange(F(c["maxSpeed"]), 1.9f, 2.1f);
            }
        }

        [Fact]
        public void THE_SETTLE_CEILING_IS_SIMULATED_TIME_AND_THE_REAL_CAP_HOLDS()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                Body(atom, 2f);
                Time.Stub_SimRate = 0.5f;
                w.Bridge.T_PoseApplyOp(Pose(1f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.InRange(F(c["settleSimSeconds"]), 0.98f, 1.1f);
                Assert.InRange(F(c["settleRealSeconds"]), 1.95f, 2.2f);   // half speed: twice as long
            }
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                Body(atom, 2f);
                Time.Stub_SimRate = 0.04f;                   // 3 sim s would need 75 real s
                w.Bridge.T_PoseApplyOp(Pose(3f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0], 100000);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(F(c["settleRealSeconds"]) <= 20.2f, c.ToString(""));
                Assert.Equal("true", c["realCapReached"].Value);
            }
        }

        [Fact]
        public void KINEMATIC_BODIES_DO_NOT_COUNT_AS_MOVING()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                // A still body plus a FAST kinematic one: kinematic bodies are moved by script, not
                // by physics, so their speed says nothing about the pose settling.
                atom.rigidbodies = new[]
                {
                    new Rigidbody { name = "hip", velocity = new Vector3(0f, 0f, 0f) },
                    new Rigidbody { name = "grabber", velocity = new Vector3(0f, 5f, 0f), isKinematic = true },
                };
                w.Bridge.T_PoseApplyOp(Pose(), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.Equal("true", w.Bridge.LastReply["content"]["settled"].Value);
            }
        }

        [Fact]
        public void AN_ATOM_FROZEN_BEFORE_THE_CALL_IS_NOT_SETTLED_AND_THE_REPLY_SAYS_WHY()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                Body(atom, 2f);
                atom.isPhysicsFrozen = true;
                w.Bridge.T_PoseApplyOp(Pose(), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.Equal("", c["settled"].Value);        // not judged -- not "true", not "false"
                Assert.Contains("frozen before", c["meansWhat"].Value);
            }
        }
    }

    public class PoseApplyGroundTests
    {
        static float F(JSONNode n)
        {
            return float.Parse(n.Value, System.Globalization.CultureInfo.InvariantCulture);
        }

        /// <summary>A body part with ONE collider whose world AABB bottom is at `soleY`.</summary>
        static Rigidbody Sole(string name, float soleY)
        {
            var tr = new Transform();
            var col = new Collider();
            col.bounds = new Bounds { min = new Vector3(0f, soleY, 0f), max = new Vector3(0f, soleY + 0.08f, 0f) };
            tr.Stub_Children.Add(col);
            return new Rigidbody { name = name, transform = tr };
        }

        static JSONClass GroundOnly(float y)
        {
            var a = PoseApplyValidationTests.Pose("Person");
            var g = new JSONClass();
            g["y"].AsFloat = y;
            a["ground"] = g;
            return a;
        }

        [Fact]
        public void THE_ROOT_IS_LIFTED_UNTIL_THE_LOWEST_SOLE_SITS_ON_THE_FLOOR()
        {
            // A pose preset can leave the feet under the floor (5 cm and 19 cm in two measured).
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var root = VamWorld.Ctrl(atom, "control");
                VamWorld.SetPos(root, 0f, 0f, 0f);
                atom.rigidbodies = new[] { Sole("lFoot", -0.05f), Sole("rFoot", -0.19f), Sole("hip", 0.9f) };

                w.Bridge.T_PoseApplyOp(GroundOnly(0f), "r");   // ground-only: the after-a-preset use
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode g = w.Bridge.LastReply["content"]["grounded"];
                Assert.Equal(0.19f, root.transform.position.y, 3);
                Assert.Equal(0.19f, F(g["shiftM"]), 3);
                Assert.Equal(-0.19f, F(g["lowestY"]), 3);
                Assert.Contains("rFoot", g["soleBodies"].ToString(""));
                Assert.DoesNotContain("hip", g["soleBodies"].ToString(""));
            }
        }

        [Fact]
        public void CONTROLLER_HANDLES_ARE_NOT_SOLES_EVEN_WHEN_THEY_REACH_LOWER()
        {
            // A "foot"/"toe" name rule would also match the controller HANDLE bodies -- rFootControl,
            // rFootLink, rToeControl... -- whose larger colliders reach 0.1 m under the floor while the
            // real soles stand on it. The Person would be lifted ~0.2 m and "achieved" would re-measure
            // the same handles. The handle names here are ones a real Person has.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var root = VamWorld.Ctrl(atom, "control");
                VamWorld.SetPos(root, 0f, 0f, 0f);
                atom.rigidbodies = new[]
                {
                    Sole("rFootControl", -0.099f), Sole("rFootLink", -0.09f), Sole("lFootControl", -0.08f),
                    Sole("lFootLink", -0.07f), Sole("rToeControl", -0.06f), Sole("lToeControl", -0.06f),
                    Sole("rFoot", -0.01f), Sole("lBigToe", -0.02f),
                };

                w.Bridge.T_PoseApplyOp(GroundOnly(0f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode g = w.Bridge.LastReply["content"]["grounded"];
                Assert.Equal(-0.02f, F(g["lowestY"]), 4);
                Assert.Equal(0.02f, root.transform.position.y, 4);
                string used = g["soleBodies"].ToString("");
                Assert.DoesNotContain("Control", used);
                Assert.DoesNotContain("Link", used);
                Assert.Contains("lBigToe", used);
            }
        }

        [Fact]
        public void EVERY_OBSERVED_FOOT_BODY_IS_A_SOLE_AND_AN_UNKNOWN_NAME_IS_NOT()
        {
            // The 14 foot anatomy bodies a VaM Person reports. An unlisted name that merely CONTAINS
            // "foot" is not trusted as a sole: fail closed (unavailable), never lift.
            string[] observed =
            {
                "lFoot", "rFoot", "lToe", "rToe", "lBigToe", "rBigToe",
                "lSmallToe1", "lSmallToe2", "lSmallToe3", "lSmallToe4",
                "rSmallToe1", "rSmallToe2", "rSmallToe3", "rSmallToe4",
            };
            foreach (string name in observed)
            {
                using (var w = new VamWorld())
                {
                    var atom = w.AddPerson("Person", "control");
                    atom.rigidbodies = new[] { Sole(name, -0.03f) };
                    w.Bridge.T_PoseApplyOp(GroundOnly(0f), "r");
                    Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                    JSONNode g = w.Bridge.LastReply["content"]["grounded"];
                    Assert.True(g["available"].Value != "false", name);
                    Assert.Contains(name, g["soleBodies"].ToString(""));
                }
            }
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var root = VamWorld.Ctrl(atom, "control");
                VamWorld.SetPos(root, 0f, 0f, 0f);
                atom.rigidbodies = new[] { Sole("rFootTarget", -0.2f) };
                w.Bridge.T_PoseApplyOp(GroundOnly(0f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.Equal("false", w.Bridge.LastReply["content"]["grounded"]["available"].Value);
                Assert.Equal(0f, root.transform.position.y, 4);
            }
        }

        [Fact]
        public void WITH_NO_SOLE_COLLIDERS_GROUNDING_IS_UNAVAILABLE_AND_NOTHING_MOVES()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var root = VamWorld.Ctrl(atom, "control");
                VamWorld.SetPos(root, 0f, 0.3f, 0f);
                atom.rigidbodies = new[] { Sole("hip", 0.9f) };

                w.Bridge.T_PoseApplyOp(GroundOnly(0f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode g = w.Bridge.LastReply["content"]["grounded"];
                Assert.Equal("false", g["available"].Value);
                Assert.NotEqual("", g["reason"].Value);
                Assert.Equal(0.3f, root.transform.position.y, 4);
            }
        }

        [Fact]
        public void GROUNDING_IS_SKIPPED_AND_SAID_WHEN_PHYSICS_WAS_FROZEN_BEFORE()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var root = VamWorld.Ctrl(atom, "control");
                atom.rigidbodies = new[] { Sole("lFoot", -0.19f) };
                atom.isPhysicsFrozen = true;

                w.Bridge.T_PoseApplyOp(GroundOnly(0f), "r");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                JSONNode g = w.Bridge.LastReply["content"]["grounded"];
                Assert.Equal("false", g["available"].Value);
                Assert.Contains("frozen", g["reason"].Value);
                Assert.Equal(0f, root.transform.position.y, 4);
            }
        }
    }

    // Claims the reply must not make unchecked, and paths that could leave the user's atom changed.
    //
    // KNOWN UNIT-TIER GAP, stated rather than hidden: the stub's Quaternion is a placeholder
    // (Euler/operator*/Angle return constants), so ROTATION targets and the atom frame on a ROTATED
    // root cannot be verified here, only in a running VaM.
    public class PoseApplyRestoreAndReportTests
    {
        static float F(JSONNode n)
        {
            return float.Parse(n.Value, System.Globalization.CultureInfo.InvariantCulture);
        }

        static JSONClass Vec(float x, float y, float z) { return PoseApplyValidationTests.Vec(x, y, z); }

        static JSONClass HipPose()
        {
            return PoseApplyValidationTests.Pose("Person",
                PoseApplyValidationTests.Target("hipControl", Vec(0, 1.5f, 0)));
        }

        static Rigidbody Still(string name = "hip")
        {
            return new Rigidbody { name = name };
        }

        static Rigidbody Sole(string name, float soleY, Transform movesWith = null)
        {
            var tr = new Transform();
            var col = new Collider();
            col.bounds = new Bounds { min = new Vector3(0f, soleY, 0f), max = new Vector3(0f, soleY + 0.08f, 0f) };
            if (movesWith != null)
            {
                col.Stub_MovesWith = movesWith;
                col.Stub_MovesWithStartY = movesWith.position.y;
            }
            tr.Stub_Children.Add(col);
            return new Rigidbody { name = name, transform = tr };
        }

        static JSONNode Run(VamWorld w, JSONClass args)
        {
            w.Bridge.T_PoseApplyOp(args, "r");
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0], 100000);
            return w.Bridge.LastReply;
        }

        // ---- the freeze restore must not write a TEMPORARY freeze into the atom's own flag ----

        [Fact]
        public void A_TEMPORARY_FREEZE_IS_NOT_TURNED_INTO_A_PERMANENT_ONE()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                atom.Stub_TempFreeze = true;                 // scene temp-freeze / grab, NOT the user's flag
                Run(w, HipPose());
                Assert.False(atom.freezePhysicsJSON.val);    // the atom's own flag left as it was: off
            }
        }

        // ---- grounding is VERIFIED by re-measuring, never assumed ----

        [Fact]
        public void GROUNDING_THAT_DID_NOT_MOVE_THE_FEET_IS_REPORTED_NOT_ACHIEVED()
        {
            // Moving `control` after a pose may NOT drag an On-posed body.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                atom.rigidbodies = new[] { Sole("lFoot", -0.19f) };   // soles do NOT follow the root
                var a = PoseApplyValidationTests.Pose("Person");
                a["ground"] = new JSONClass();
                JSONNode g = Run(w, a)["content"]["grounded"];
                Assert.Equal("false", g["achieved"].Value);
                Assert.Equal(-0.19f, F(g["lowestYAfter"]), 3);
                Assert.Equal(0.19f, F(g["residualM"]), 3);
            }
        }

        [Fact]
        public void GROUNDING_THAT_MOVED_THE_FEET_IS_REPORTED_ACHIEVED()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var root = VamWorld.Ctrl(atom, "control");
                atom.rigidbodies = new[] { Sole("lFoot", -0.19f, root.transform) };   // soles follow
                var a = PoseApplyValidationTests.Pose("Person");
                a["ground"] = new JSONClass();
                JSONNode g = Run(w, a)["content"]["grounded"];
                Assert.Equal("true", g["achieved"].Value);
                Assert.InRange(F(g["residualM"]), -0.002f, 0.002f);
            }
        }

        // ---- ONE real-time budget for the whole op, and no overlapping runs ----

        [Fact]
        public void THE_WHOLE_OP_STAYS_INSIDE_ONE_REAL_TIME_BUDGET()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                atom.rigidbodies = new[] { new Rigidbody { name = "hip", velocity = new Vector3(0f, 2f, 0f) },
                                           Sole("lFoot", -0.1f) };
                Time.Stub_SimRate = 0.04f;
                var a = HipPose();
                a["ground"] = new JSONClass();
                a["settleSeconds"].AsFloat = 20f;
                int f0 = Time.frameCount;
                JSONNode c = Run(w, a)["content"];
                float realSeconds = (Time.frameCount - f0) * Time.AssumedFrameSeconds;
                Assert.True(realSeconds <= 21f, "the op ran " + realSeconds + " real s");
                Assert.Equal("true", c["realCapReached"].Value);
            }
        }

        [Fact]
        public void A_SECOND_POSE_WHILE_ONE_IS_RUNNING_IS_REFUSED()
        {
            // A hub timeout frees the lane while the bridge is still mid-pose; a retry would capture
            // the FIRST run's collision-off as its "prior" state and restore THAT. Refused instead.
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control", "hipControl");
                w.Bridge.T_PoseApplyOp(HipPose(), "r1");
                JSONNode second = w.Bridge.T_PoseApplyOp(HipPose(), "r2");
                Assert.Equal("precondition_failed", second["category"].Value);
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_PoseApplyOp(HipPose(), "r3")));
            }
        }

        // ---- restores that cannot be skipped, and a reply that reports what it READ BACK ----

        [Fact]
        public void A_THROWING_RESTORE_DOES_NOT_SKIP_THE_OTHERS_AND_A_REPLY_IS_SENT()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                atom.Stub_OnSetCollision = on => { if (on) throw new System.InvalidOperationException("destroyed"); };
                w.Bridge.T_PoseApplyOp(HipPose(), "r");
                try { Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]); }
                catch (System.InvalidOperationException) { }

                Assert.False(w.Controller.Stub_FreezeFlag);  // the GLOBAL animation freeze was undone
                Assert.False(atom.freezePhysicsJSON.val);
                JSONNode reply = w.Bridge.LastReply;
                Assert.NotNull(reply);
                Assert.Equal("false", reply["content"]["restored"]["collision"].Value);
            }
        }

        [Fact]
        public void THE_REPLY_REPORTS_THE_RESTORED_STATES_AS_READ_BACK()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control", "hipControl");
                JSONNode r = Run(w, HipPose())["content"]["restored"];
                Assert.Equal("false", r["freezePhysics"].Value);
                Assert.Equal("true", r["collision"].Value);
                Assert.Equal("false", r["freezeAnimation"].Value);
            }
        }

        // ---- only what was REQUESTED is reported as requested and checked ----

        [Fact]
        public void A_STATE_ONLY_TARGET_CLAIMS_NO_POSITION_CHECK()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control", "lKneeControl");
                var t = PoseApplyValidationTests.Target("lKneeControl", null, "Off");
                JSONNode row = Run(w, PoseApplyValidationTests.Pose("Person", t))["content"]["controllers"][0];
                Assert.Equal("", row["requested"].Value);
                Assert.Equal("", row["targetHeld"].Value);
            }
        }

        [Fact]
        public void A_ROTATION_TARGET_REPORTS_A_ROTATION_CHECK()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control", "headControl");
                var t = PoseApplyValidationTests.Target("headControl");
                t["rotation"] = Vec(10, 0, 0);
                JSONNode row = Run(w, PoseApplyValidationTests.Pose("Person", t))["content"]["controllers"][0];
                Assert.Equal("", row["targetHeld"].Value);           // no POSITION was asked for
                Assert.NotEqual("", row["rotationErrorDeg"].Value);  // the rotation IS checked
                Assert.NotEqual("", row["rotationHeld"].Value);
            }
        }

        // ---- the verdict covers the state AFTER collision is back ----

        [Fact]
        public void SETTLING_IS_JUDGED_AGAIN_AFTER_COLLISION_IS_RESTORED()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                atom.rigidbodies = new[] { Still() };
                JSONNode c = Run(w, HipPose())["content"];
                Assert.Equal("true", c["settledWithCollision"].Value);
            }
        }

        // ---- malformed requests, colliders that are not soles, a stopped simulation ----

        [Fact]
        public void A_DUPLICATE_CONTROLLER_IS_REFUSED()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control", "hipControl");
                var t = PoseApplyValidationTests.Target("hipControl", Vec(0, 1, 0));
                JSONNode r = w.Bridge.T_PoseApplyOp(PoseApplyValidationTests.Pose("Person", t, t), "r");
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void A_MALFORMED_VECTOR_IS_REFUSED_BY_THE_BRIDGE_TOO()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control", "hipControl");
                var t = PoseApplyValidationTests.Target("hipControl");
                var half = new JSONClass();
                half["y"].AsFloat = 1f;                      // no x: TryVec3 would silently skip it
                t["position"] = half;
                JSONNode r = w.Bridge.T_PoseApplyOp(PoseApplyValidationTests.Pose("Person", t), "r");
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void TRIGGER_AND_DISABLED_COLLIDERS_ARE_NOT_SOLES()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var trig = Sole("lFoot", -0.5f);
                ((Collider)trig.transform.Stub_Children[0]).isTrigger = true;
                var off = Sole("rFoot", -0.4f);
                ((Collider)off.transform.Stub_Children[0]).enabled = false;
                atom.rigidbodies = new[] { trig, off, Sole("lToe", -0.05f) };
                var a = PoseApplyValidationTests.Pose("Person");
                a["ground"] = new JSONClass();
                Assert.Equal(-0.05f, F(Run(w, a)["content"]["grounded"]["lowestY"]), 3);
            }
        }

        [Fact]
        public void A_SIMULATION_THAT_IS_NOT_ADVANCING_IS_NEVER_CALLED_SETTLED()
        {
            // autoSimulation off / timeScale 0: velocities read 0 because nothing is simulated.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                atom.rigidbodies = new[] { Still() };
                Time.Stub_SimRate = 0f;
                JSONNode c = Run(w, HipPose())["content"];
                Assert.NotEqual("true", c["settled"].Value);
                Assert.Contains("not advancing", c["meansWhat"].Value);
            }
        }
    }

    public class PoseApplyValidationTests
    {
        internal static JSONClass Vec(float x, float y, float z)
        {
            var v = new JSONClass();
            v["x"].AsFloat = x; v["y"].AsFloat = y; v["z"].AsFloat = z;
            return v;
        }

        internal static JSONClass Target(string ctrl, JSONClass pos = null, string pstate = null)
        {
            var t = new JSONClass();
            t["controller"] = ctrl;
            if (pos != null) t["position"] = pos;
            if (pstate != null) t["positionState"] = pstate;
            return t;
        }

        internal static JSONClass Pose(string atom, params JSONClass[] targets)
        {
            var a = new JSONClass();
            a["atom"] = atom;
            var arr = new JSONArray();
            foreach (var t in targets) arr.Add(t);
            a["controllers"] = arr;
            return a;
        }

        static void AssertNothingTouched(VamWorld w, Atom atom, FreeControllerV3 fc, float x)
        {
            Assert.Empty(atom.Stub_CollisionCalls);
            Assert.Empty(atom.Stub_FreezeCalls);
            Assert.False(w.Controller.freezeAnimation);
            Assert.Equal(x, fc.transform.position.x, 4);
            Assert.Empty(w.Bridge.Stub_StartedCoroutines);
        }

        [Fact]
        public void A_STATE_FOR_A_CONTROLLER_VAM_KEEPS_FIXED_REFUSES_THE_WHOLE_POSE()
        {
            // VaM's own state setter does nothing when stateCanBeModified is false; writing the
            // field anyway would bypass that lock and report a state VaM's UI never shows.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "lKneeControl");
                var knee = VamWorld.Ctrl(atom, "lKneeControl");
                knee.stateCanBeModified = false;
                VamWorld.SetPos(knee, 0.5f, 0f, 0f);

                JSONNode r = w.Bridge.T_PoseApplyOp(
                    Pose("Person", Target("lKneeControl", Vec(1, 0, 0), "Off")), "r");

                Assert.Equal("bad_request", r["category"].Value);
                AssertNothingTouched(w, atom, knee, 0.5f);
                Assert.Equal("On", knee.currentPositionState.ToString());
            }
        }

        [Fact]
        public void A_SNAPSHOT_REPLAY_OF_A_FIXED_CONTROLLERS_UNCHANGED_STATE_IS_ACCEPTED()
        {
            // pose_snapshot emits the state of EVERY controller, fixed ones too. Replaying it asks for
            // the state the controller already has -- a no-op -- so it must not refuse the whole pose.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "lKneeControl");
                var knee = VamWorld.Ctrl(atom, "lKneeControl");
                knee.stateCanBeModified = false;
                var t = Target("lKneeControl", Vec(1, 0, 0), "On");
                t["rotationState"] = "On";

                JSONNode r = w.Bridge.T_PoseApplyOp(Pose("Person", t), "r");

                Assert.True(VamMcpBridge.T_IsAsyncPending(r), r.ToString(""));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                Assert.Empty(knee.Stub_Calls);   // nothing written to a fixed controller
            }
        }

        [Fact]
        public void A_CONTROLLER_VAM_KEEPS_FIXED_CAN_STILL_BE_MOVED()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "lKneeControl");
                VamWorld.Ctrl(atom, "lKneeControl").stateCanBeModified = false;

                JSONNode r = w.Bridge.T_PoseApplyOp(
                    Pose("Person", Target("lKneeControl", Vec(1, 0, 0))), "r");

                Assert.True(VamMcpBridge.T_IsAsyncPending(r), r.ToString(""));
            }
        }

        [Fact]
        public void AN_UNKNOWN_ATOM_IS_ITEM_MISSING()
        {
            using (var w = new VamWorld())
                Assert.Equal("item_missing",
                    w.Bridge.T_PoseApplyOp(Pose("Nobody", Target("hipControl")), "r")["category"].Value);
        }

        [Fact]
        public void AN_UNKNOWN_CONTROLLER_REFUSES_THE_WHOLE_POSE_AND_LISTS_WHAT_EXISTS()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var hip = VamWorld.Ctrl(atom, "hipControl");
                VamWorld.SetPos(hip, 1f, 0f, 0f);

                JSONNode r = w.Bridge.T_PoseApplyOp(
                    Pose("Person", Target("hipControl", Vec(5, 0, 0)), Target("elbowControl", Vec(1, 1, 1))),
                    "r");

                Assert.Equal("item_missing", r["category"].Value);
                Assert.Contains("hipControl", r["available"].ToString(""));
                AssertNothingTouched(w, atom, hip, 1f);   // the VALID hip target was not applied either
            }
        }

        [Fact]
        public void AN_UNKNOWN_STATE_NAME_IS_REFUSED_BEFORE_VAM_SEES_IT()
        {
            // VaM's SetPositionStateFromString only LogErrors on a bad name (IL), so passing one
            // through would report success for a state that never changed.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var hip = VamWorld.Ctrl(atom, "hipControl");
                VamWorld.SetPos(hip, 1f, 0f, 0f);

                JSONNode r = w.Bridge.T_PoseApplyOp(
                    Pose("Person", Target("hipControl", Vec(5, 0, 0), "Locked")), "r");

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("ParentLink", r["error"].Value);   // names the valid states
                AssertNothingTouched(w, atom, hip, 1f);
            }
        }

        [Fact]
        public void AN_UNKNOWN_PARAM_REFUSES_THE_WHOLE_POSE()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control", "hipControl");
                var hip = VamWorld.Ctrl(atom, "hipControl");
                VamWorld.SetPos(hip, 1f, 0f, 0f);
                atom.Stub_Storables["LeftHandFingerControl"] = new JSONStorable();
                var a = Pose("Person", Target("hipControl", Vec(5, 0, 0)));
                var p = new JSONClass();
                p["storable"] = "LeftHandFingerControl";
                p["param"] = "indexProximalBendTypo";
                p["value"].AsFloat = 40f;
                var ps = new JSONArray();
                ps.Add(p);
                a["params"] = ps;

                JSONNode r = w.Bridge.T_PoseApplyOp(a, "r");

                Assert.Equal("item_missing", r["category"].Value);
                Assert.Contains("indexProximalBendTypo", r["error"].Value);
                AssertNothingTouched(w, atom, hip, 1f);
            }
        }

        [Fact]
        public void MORE_THAN_64_CONTROLLERS_IS_A_BAD_REQUEST()
        {
            using (var w = new VamWorld())
            {
                // 65 DISTINCT controllers: 65 copies of one would be refused by the duplicate check
                // even with no cap, and leave the cap untested.
                var names = new string[65];
                for (int i = 0; i < names.Length; i++) names[i] = "c" + i + "Control";
                w.AddPerson("Person", names);
                var targets = new JSONClass[65];
                for (int i = 0; i < targets.Length; i++) targets[i] = Target(names[i]);
                Assert.Equal("bad_request",
                    w.Bridge.T_PoseApplyOp(Pose("Person", targets), "r")["category"].Value);
            }
        }

        [Fact]
        public void A_VALID_POSE_STARTS_THE_SEQUENCE_ASYNCHRONOUSLY()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control", "hipControl");
                JSONNode r = w.Bridge.T_PoseApplyOp(Pose("Person", Target("hipControl", Vec(5, 0, 0))), "r");
                Assert.True(VamMcpBridge.T_IsAsyncPending(r), r.ToString(""));
                Assert.Single(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void THE_BRIDGE_DISPATCHES_POSE_APPLY_BY_ITS_WIRE_NAME()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control", "hipControl");
                var p = new JSONClass();
                p["tool"] = "pose_apply";
                p["arguments"] = Pose("Person", Target("hipControl", Vec(5, 0, 0)));
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(p, "r1")));
            }
        }
    }
}
