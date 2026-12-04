// P7-08: joint limits, READ-ONLY. A pose compiler needs VaM's real joint ranges; they live on Unity
// ConfigurableJoints, not on storables. Traversal as Stopper.Contortionist (Hub 37058, CC BY) does it:
// the Person's `rescale2/PhysicsModel` subtree, bodies whose names contain "collider" skipped.
//
// THE TOPOLOGY (Assembly-CSharp IL, FreeControllerV3.set_followWhenOffRB, verified): a controller's
// DRIVE joint sits ON the anatomy body itself -- the body's GetComponents<ConfigurableJoint>() holds
// the joint whose connectedBody is the controller's own kinematic Rigidbody, BESIDE the body's natural
// joint. So a body can carry two joints, and the first one found may be the drive joint. Each joint is
// classified; only natural joints are reported as limits (code review of P7-08: an earlier version
// assumed drive joints lived on the handles and read whichever joint came first).
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class JointLimitsTests
    {
        static JSONNode Run(VamWorld w, string filter = null)
        {
            var a = new JSONClass();
            a["atom"] = "Person";
            if (filter != null) a["keyword"] = filter;
            var o = new JSONClass();
            o["tool"] = "joint_limits";
            o["arguments"] = a;
            return w.Bridge.T_Dispatch(o, "j-1");
        }

        static Rigidbody Body(Transform physics, string name, float lowX, float highX, float y, float z,
                              Rigidbody parent = null)
        {
            var rb = new Rigidbody { name = name };
            var j = new ConfigurableJoint
            {
                connectedBody = parent,
                axis = new Vector3(1f, 0f, 0f),
                secondaryAxis = new Vector3(0f, 1f, 0f),
                angularXMotion = ConfigurableJointMotion.Limited,
                angularYMotion = ConfigurableJointMotion.Limited,
                angularZMotion = ConfigurableJointMotion.Locked,
                lowAngularXLimit = new SoftJointLimit { limit = lowX },
                highAngularXLimit = new SoftJointLimit { limit = highX },
                angularYLimit = new SoftJointLimit { limit = y },
                angularZLimit = new SoftJointLimit { limit = z },
            };
            rb.gameObject.Stub_AddComponent(j);
            physics.Stub_ChildObjects.Add(rb);
            return rb;
        }

        /// <summary>A controller's DRIVE joint on `body`: connected to the controller's own
        /// kinematic Rigidbody (a body whose GameObject carries the FreeControllerV3).</summary>
        static void Drive(Rigidbody body, string controller)
        {
            var kinematic = new Rigidbody { name = controller };
            kinematic.gameObject.Stub_AddComponent(new FreeControllerV3());
            body.gameObject.Stub_AddComponent(new ConfigurableJoint
            {
                connectedBody = kinematic,
                angularXMotion = ConfigurableJointMotion.Free,
                lowAngularXLimit = new SoftJointLimit { limit = -177f },
            });
        }

        static Transform Physics(Atom atom)
        {
            var physics = new Transform();
            atom.transform.Stub_Find["rescale2/PhysicsModel"] = physics;
            return physics;
        }

        [Fact]
        public void EACH_ANATOMY_JOINT_IS_REPORTED_WITH_ITS_LIMITS_AXES_AND_MOTION()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var physics = Physics(atom);
                var thigh = Body(physics, "rThigh", -20f, 120f, 30f, 0f);
                Body(physics, "rShin", -150f, 0f, 5f, 0f, thigh);

                JSONNode r = Run(w);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal(2, c["count"].AsInt);
                JSONNode shin = null;
                for (int i = 0; i < c["joints"].Count; i++)
                    if (c["joints"][i]["body"].Value == "rShin") shin = c["joints"][i];
                Assert.NotNull(shin);
                Assert.Equal("rThigh", shin["connectedBody"].Value);
                Assert.Equal(-150f, shin["limitsDeg"]["lowX"].AsFloat, 3);
                Assert.Equal(0f, shin["limitsDeg"]["highX"].AsFloat, 3);
                Assert.Equal(5f, shin["limitsDeg"]["y"].AsFloat, 3);
                Assert.Equal("Limited", shin["motion"]["x"].Value);
                Assert.Equal("Locked", shin["motion"]["z"].Value);
                Assert.Equal(1f, shin["axis"]["x"].AsFloat, 3);
                Assert.Equal(1f, shin["secondaryAxis"]["y"].AsFloat, 3);
                Assert.Contains("own axes", c["meansWhat"].Value);
                Assert.Contains("rest orientation", c["meansWhat"].Value);   // the zero reference
            }
        }

        [Fact]
        public void COLLIDER_BODIES_AND_BODIES_WITHOUT_A_JOINT_ARE_SKIPPED()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var physics = Physics(atom);
                Body(physics, "rShin", -150f, 0f, 5f, 0f);
                Body(physics, "rShinCollider", -1f, 1f, 1f, 1f);           // Contortionist's skip rule
                physics.Stub_ChildObjects.Add(new Rigidbody { name = "rFoot" }); // no joint
                JSONNode c = Run(w)["content"];
                Assert.Equal(1, c["count"].AsInt);
                Assert.Equal("rShin", c["joints"][0]["body"].Value);
            }
        }

        [Fact]
        public void A_DRIVE_JOINT_ON_THE_BODY_IS_NEVER_REPORTED_AS_ITS_LIMITS()
        {
            // The drive joint is staged FIRST, so "the first ConfigurableJoint" is the wrong one.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var physics = Physics(atom);
                var rb = new Rigidbody { name = "rShin" };
                Drive(rb, "rKneeControl");
                rb.gameObject.Stub_AddComponent(new ConfigurableJoint
                {
                    connectedBody = new Rigidbody { name = "rThigh" },
                    angularXMotion = ConfigurableJointMotion.Limited,
                    lowAngularXLimit = new SoftJointLimit { limit = -150f },
                });
                physics.Stub_ChildObjects.Add(rb);

                JSONNode c = Run(w)["content"];
                Assert.Equal(1, c["count"].AsInt);
                JSONNode row = c["joints"][0];
                Assert.Equal("rThigh", row["connectedBody"].Value);
                Assert.Equal(-150f, row["limitsDeg"]["lowX"].AsFloat, 3);
                Assert.Equal(1, row["driveJointsSkipped"].AsInt);
            }
        }

        [Fact]
        public void A_BODY_WITH_ONLY_A_DRIVE_JOINT_IS_NAMED_NOT_REPORTED_AS_ANATOMY()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var physics = Physics(atom);
                var hip = new Rigidbody { name = "hip" };
                Drive(hip, "hipControl");
                physics.Stub_ChildObjects.Add(hip);
                JSONNode c = Run(w)["content"];
                Assert.Equal(0, c["count"].AsInt);
                Assert.Equal("hip", c["driveOnlyBodies"][0].Value);
            }
        }

        [Fact]
        public void AN_INACTIVE_BODY_IS_SKIPPED_AND_THE_REPLY_SAYS_ACTIVE_ONLY()
        {
            // Real GetComponentsInChildren skips inactive GameObjects: a female's Gen1-3 / Testes.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var physics = Physics(atom);
                Body(physics, "rShin", -150f, 0f, 5f, 0f);
                var gen = Body(physics, "Gen2", -10f, 10f, 10f, 10f);
                gen.gameObject.Stub_ActiveInHierarchy = false;
                JSONNode c = Run(w)["content"];
                Assert.Equal(1, c["count"].AsInt);
                Assert.Equal("true", c["physicsActive"].Value);
                Assert.Contains("active bodies", c["meansWhat"].Value);
            }
        }

        [Fact]
        public void AN_INACTIVE_PHYSICS_MODEL_IS_SAID_NOT_PASSED_OFF_AS_NO_JOINTS()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var physics = Physics(atom);
                Body(physics, "rShin", -150f, 0f, 5f, 0f);
                physics.gameObject.Stub_ActiveInHierarchy = false;
                JSONNode c = Run(w)["content"];
                Assert.Equal("false", c["physicsActive"].Value);
                Assert.Contains("inactive", c["note"].Value);
            }
        }

        [Fact]
        public void A_WORLD_ANCHORED_JOINT_SAYS_SO()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                Body(Physics(atom), "hip", -10f, 10f, 10f, 10f);   // no parent: anchored to the world
                Assert.Equal("(world)", Run(w)["content"]["joints"][0]["connectedBody"].Value);
            }
        }

        [Fact]
        public void THE_ROW_CAP_IS_STATED_AND_TOTAL_COUNTS_EVERY_MATCH()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var physics = Physics(atom);
                for (int i = 0; i < 205; i++) Body(physics, "bone" + i, -1f, 1f, 1f, 1f);
                JSONNode c = Run(w)["content"];
                Assert.Equal(200, c["count"].AsInt);
                Assert.Equal(205, c["total"].AsInt);
                Assert.Contains("200 of 205", c["truncated"].Value);
            }
        }

        [Fact]
        public void A_PLUGIN_CHOSEN_BODY_NAME_IS_CLIPPED()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                Body(Physics(atom), new string('x', 500), -1f, 1f, 1f, 1f);
                Assert.True(Run(w)["content"]["joints"][0]["body"].Value.Length <= 131);
            }
        }

        [Fact]
        public void A_FILTER_NARROWS_BY_BODY_NAME_CASE_INSENSITIVELY()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "control");
                var physics = Physics(atom);
                Body(physics, "rShin", -150f, 0f, 5f, 0f);
                Body(physics, "lIndex2", -90f, 0f, 0f, 0f);
                JSONNode c = Run(w, "INDEX")["content"];
                Assert.Equal(1, c["count"].AsInt);
                Assert.Equal("lIndex2", c["joints"][0]["body"].Value);
                Assert.Equal(1, c["total"].AsInt);
            }
        }

        [Fact]
        public void AN_ATOM_WITHOUT_A_PHYSICS_MODEL_IS_ITEM_MISSING()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "control");
                JSONNode r = Run(w);
                Assert.False(r["ok"].AsBool);
                Assert.Equal("item_missing", r["category"].Value);
            }
        }
    }
}
