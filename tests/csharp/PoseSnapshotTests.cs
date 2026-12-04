// P7-06: ONE read returns a whole pose -- every controller's target, states and hold springs, and
// where the BODY it drives actually is.
//
// The posing session (2026-10-09) needed ~30 reads per snapshot, and a snapshot is the "before" of
// every pose diff and the input to a pose compiler. The target and the body come apart (a spring is
// not a weld; a frozen body never follows), so both are reported and the gap between them is stated.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class PoseSnapshotTests
    {
        static float F(JSONNode n)
        {
            return float.Parse(n.Value, System.Globalization.CultureInfo.InvariantCulture);
        }

        static JSONNode Snap(VamWorld w, string atom)
        {
            var a = new JSONClass();
            a["atom"] = atom;
            return w.Bridge.T_PoseSnapshotOp(a);
        }

        [Fact]
        public void EVERY_CONTROLLER_IS_REPORTED_WITH_TARGET_STATES_SPRINGS_AND_BODY()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl", "lHandControl");
                var hip = VamWorld.Ctrl(atom, "hipControl");
                VamWorld.SetPos(hip, 0f, 1f, 0f);
                hip.RBHoldPositionSpring = 2000f;
                hip.RBHoldPositionDamper = 35f;
                hip.RBHoldPositionMaxForce = 1e8f;
                hip.RBHoldRotationSpring = 100f;
                hip.RBHoldRotationDamper = 5f;
                hip.RBHoldRotationMaxForce = 1e8f;
                hip.followWhenOffRB = new Rigidbody { name = "hip", position = new Vector3(0f, 0.97f, 0f) };
                var hand = VamWorld.Ctrl(atom, "lHandControl");
                hand.currentPositionState = "Off";

                JSONNode r = Snap(w, "Person");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal(2, c["count"].AsInt);
                JSONNode h = c["controllers"][0];
                Assert.Equal("hipControl", h["controller"].Value);
                Assert.Equal(1f, F(h["position"]["y"]), 3);
                Assert.Equal("On", h["positionState"].Value);
                Assert.Equal(2000f, F(h["hold"]["positionSpring"]), 1);
                Assert.Equal(35f, F(h["hold"]["positionDamper"]), 1);
                Assert.Equal(100f, F(h["hold"]["rotationSpring"]), 1);
                Assert.Equal(5f, F(h["hold"]["rotationDamper"]), 1);
                Assert.Equal("hip", h["body"]["name"].Value);
                Assert.Equal(0.97f, F(h["body"]["position"]["y"]), 3);
                Assert.Equal(0.03f, F(h["targetToBodyM"]), 3);
                Assert.Equal("Off", c["controllers"][1]["positionState"].Value);
            }
        }

        [Fact]
        public void A_CONTROLLER_WITH_NO_BODY_REPORTS_NO_BODY_NOT_ZEROS()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control");
                JSONNode h = Snap(w, "Person")["content"]["controllers"][0];
                Assert.Equal("", h["body"].Value);
                Assert.Equal("", h["targetToBodyM"].Value);
            }
        }

        [Fact]
        public void AN_INACTIVE_BODY_IS_SAID_INACTIVE_NOT_PLACED_AT_THE_ORIGIN()
        {
            // Live finding F4 (2026-10-09): a female Person's Gen2/Gen3 bodies are inactive; the
            // snapshot reported them at (0,0,0) with a targetToBodyM of 0.91 m -- a plausible number
            // for something that was never measured.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "penisMidControl");
                var gen = VamWorld.Ctrl(atom, "penisMidControl");
                VamWorld.SetPos(gen, 0f, 0.91f, 0f);
                var body = new Rigidbody { name = "Gen2", position = new Vector3(0f, 0f, 0f) };
                body.gameObject.Stub_ActiveInHierarchy = false;
                gen.followWhenOffRB = body;

                JSONNode h = Snap(w, "Person")["content"]["controllers"][0];

                Assert.Equal("Gen2", h["body"]["name"].Value);
                Assert.Equal("false", h["body"]["active"].Value);
                Assert.Equal("", h["body"]["position"].Value);
                Assert.Equal("", h["targetToBodyM"].Value);
            }
        }

        [Fact]
        public void AN_ACTIVE_BODY_IS_MARKED_ACTIVE()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl");
                VamWorld.Ctrl(atom, "hipControl").followWhenOffRB = new Rigidbody { name = "hip" };
                JSONNode h = Snap(w, "Person")["content"]["controllers"][0];
                Assert.Equal("true", h["body"]["active"].Value);
                Assert.NotEqual("", h["targetToBodyM"].Value);
            }
        }

        [Fact]
        public void A_FROZEN_ATOM_IS_FLAGGED_ON_THE_SNAPSHOT()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "hipControl");
                atom.isPhysicsFrozen = true;
                Assert.Equal("true", Snap(w, "Person")["content"]["physicsFrozen"].Value);
            }
        }

        [Fact]
        public void THE_BRIDGE_DISPATCHES_POSE_SNAPSHOT_BY_ITS_WIRE_NAME()
        {
            // The hub sends "pose_snapshot"; without a dispatch case the op exists and is unreachable.
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "hipControl");
                var p = new JSONClass();
                p["tool"] = "pose_snapshot";
                p["arguments"] = new JSONClass();
                p["arguments"]["atom"] = "Person";

                JSONNode reply = w.Bridge.T_Dispatch(p, "r1");

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, reply["content"]["count"].AsInt);
            }
        }

        [Fact]
        public void AN_UNKNOWN_ATOM_IS_ITEM_MISSING()
        {
            using (var w = new VamWorld())
                Assert.Equal("item_missing", Snap(w, "Nobody")["category"].Value);
        }
    }
}
