// P3-32. The occlusion engine had NO headless coverage, because the Unity stub could not stage a
// cast: SphereCast always missed, RaycastHit.collider was always null, and GetComponentInParent
// always returned default -- which is indistinguishable from "an ownerless collider is in the way",
// the very state the engine treats as a blocker. So the subject-skip branch, the one that decides
// whether a shot is of the subject or of the subject's own elbow, was never executed by a test.
//
// The measured failure these tests pin (2026-07-28, docs/evidence/p1-17-distinctive-set-*.json):
// `camera mode=frame` reported `blockedBy:"control"` and pulled the camera from z=5.28 to z=0.27
// with 0 of 2 key points visible. `control` is a Person's ROOT CONTROL -- the subject blocking
// itself, because the caller never passed `subjects`. The collider name alone could not say that.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraOcclusionTests
    {
        static Collider ColliderOwnedBy(string name, Atom owner)
        {
            var col = new Collider { name = name };
            col.Stub_Parent = owner;
            return col;
        }

        static JSONClass PlaceArgs(JSONNode subjects, JSONNode keyPoints)
        {
            var args = new JSONClass();
            args["mode"] = "place";
            args["position"]["x"].AsFloat = 0f;
            args["position"]["y"].AsFloat = 1.5f;
            args["position"]["z"].AsFloat = -4f;
            args["lookAt"]["x"].AsFloat = 0f;
            args["lookAt"]["y"].AsFloat = 1.5f;
            args["lookAt"]["z"].AsFloat = 0f;
            if (subjects != null) args["subjects"] = subjects;
            if (keyPoints != null) args["keyPoints"] = keyPoints;
            return args;
        }

        static JSONArray Uids(params string[] uids)
        {
            var arr = new JSONArray();
            foreach (string u in uids) arr.Add(new JSONData(u));
            return arr;
        }

        static JSONArray OnePoint(float x, float y, float z)
        {
            var p = new JSONClass();
            p["x"].AsFloat = x; p["y"].AsFloat = y; p["z"].AsFloat = z;
            var arr = new JSONArray();
            arr.Add(p);
            return arr;
        }

        [Fact]
        public void The_blocker_report_names_the_ATOM_that_owns_the_collider()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var wall = new Atom { uid = "Wall", type = "CustomUnityAsset" };
                w.Controller.Stub_Atoms["Wall"] = wall;
                Physics.Stub_SphereCastHits = true;
                Physics.Stub_SphereCastCollider = ColliderOwnedBy("panel", wall);
                Physics.Stub_SphereCastDistance = 1f;

                JSONNode reply = w.Bridge.T_CameraOp(PlaceArgs(null, null));
                JSONNode content = reply["content"];

                Assert.True(content["pulledInForOcclusion"].AsBool);
                Assert.Equal("panel", content["blockedBy"].Value);
                Assert.Equal("Wall", content["blockedByAtom"].Value);
            }
        }

        [Fact]
        public void A_LISTED_subject_is_not_an_occluder_and_no_blocker_is_named()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var girl = new Atom { uid = "Girl", type = "Person" };
                w.Controller.Stub_Atoms["Girl"] = girl;
                Physics.Stub_SphereCastHits = true;
                Physics.Stub_SphereCastCollider = ColliderOwnedBy("control", girl);
                Physics.Stub_SphereCastDistance = 1f;

                JSONNode reply = w.Bridge.T_CameraOp(PlaceArgs(Uids("Girl"), null));
                JSONNode content = reply["content"];

                Assert.False(content["pulledInForOcclusion"].AsBool);
                // SimpleJSON hands back a DEFAULT node for a missing key, so absence is only
                // provable from the serialised form.
                Assert.DoesNotContain("blockedBy", content.ToString());
            }
        }

        [Fact]
        public void An_UNLISTED_subject_blocks_ITSELF_and_the_report_says_WHOSE_collider_it_was()
        {
            // The exact 2026-07-28 measurement, in the headless tier. `subjects` is omitted, so the
            // Person's own root control counts as an occluder and the camera is dragged onto it.
            // Before this task the report said only `blockedBy:"control"` -- true, and useless.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var girl = new Atom { uid = "Girl", type = "Person" };
                w.Controller.Stub_Atoms["Girl"] = girl;
                Physics.Stub_SphereCastHits = true;
                Physics.Stub_SphereCastCollider = ColliderOwnedBy("control", girl);
                Physics.Stub_SphereCastDistance = 0.2f;

                JSONNode reply = w.Bridge.T_CameraOp(PlaceArgs(null, null));
                JSONNode content = reply["content"];

                // P7-14: the spring-arm now casts FROM the focus, which sits inside her, so her own
                // collider 0.2 m out leaves no room for a camera -- a blocked shot (noClearShot), not a
                // pull-in. What this test pins is unchanged: the report names WHOSE collider it was.
                Assert.True(content["noClearShot"].AsBool);
                Assert.Equal("control", content["blockedBy"].Value);
                Assert.Equal("Girl", content["blockedByAtom"].Value);
            }
        }

        [Fact]
        public void A_key_point_hidden_by_a_NON_subject_names_the_blocking_atom()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);   // centred, in front
                var wall = new Atom { uid = "Wall", type = "CustomUnityAsset" };
                w.Controller.Stub_Atoms["Wall"] = wall;
                Physics.Stub_RaycastHits = true;
                Physics.Stub_RaycastCollider = ColliderOwnedBy("panel", wall);
                Physics.Stub_RaycastDistance = 0.5f;

                JSONNode reply = w.Bridge.T_CameraOp(PlaceArgs(Uids("Girl"), OnePoint(0f, 1.6f, 0f)));
                JSONNode content = reply["content"];
                JSONNode kp = content["keyPoints"][0];

                Assert.Equal(1, content["totalKeyPoints"].AsInt);
                Assert.Equal(0, content["visibleKeyPoints"].AsInt);
                Assert.True(kp["inFrame"].AsBool);
                Assert.False(kp["visible"].AsBool);
                Assert.Equal("Wall", kp["blockedByAtom"].Value);
            }
        }

        [Fact]
        public void Hitting_the_SUBJECT_counts_as_SEEING_it_and_names_no_blocker()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                var girl = new Atom { uid = "Girl", type = "Person" };
                w.Controller.Stub_Atoms["Girl"] = girl;
                Physics.Stub_RaycastHits = true;
                Physics.Stub_RaycastCollider = ColliderOwnedBy("head", girl);
                Physics.Stub_RaycastDistance = 0.5f;

                JSONNode reply = w.Bridge.T_CameraOp(PlaceArgs(Uids("Girl"), OnePoint(0f, 1.6f, 0f)));
                JSONNode content = reply["content"];
                JSONNode kp = content["keyPoints"][0];

                Assert.Equal(1, content["visibleKeyPoints"].AsInt);
                Assert.True(kp["visible"].AsBool);
                Assert.DoesNotContain("blockedByAtom", content.ToString());
            }
        }

        [Fact]
        public void A_key_point_OUT_OF_FRAME_names_no_blocker_because_nothing_blocked_it()
        {
            // Two different reasons for "not visible", and conflating them would send a caller
            // hunting for an occluder that does not exist. Default viewport point => behind camera.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Physics.Stub_RaycastHits = true;
                Physics.Stub_RaycastCollider = ColliderOwnedBy("panel", null);

                JSONNode reply = w.Bridge.T_CameraOp(PlaceArgs(null, OnePoint(0f, 1.6f, 0f)));
                JSONNode content = reply["content"];
                JSONNode kp = content["keyPoints"][0];

                Assert.False(kp["inFrame"].AsBool);
                Assert.False(kp["visible"].AsBool);
                Assert.DoesNotContain("blockedByAtom", content.ToString());
            }
        }
    }

    /// <summary>
    /// P1-30b's photobomber guard clears an atom only when `on` is explicitly false -- and
    /// `list_atoms`, the ONLY production source of an atom list, did not emit the field. So the
    /// guard's PASS branch had no producer: it could be satisfied by a hand-written test dict and
    /// by nothing else, which means in production it could only ever fail. Measured live
    /// 2026-07-28: 8 atoms were turned off, read back off, and the guard still named all 8.
    /// </summary>
    public class ListAtomsVisibilityTests
    {
        [Fact]
        public void An_atom_row_reports_WHETHER_IT_DRAWS()
        {
            using (var w = new VamWorld())
            {
                var shown = new Atom { uid = "Panel", type = "UIButton" };
                var off = new Atom { uid = "Slider", type = "UISlider" };
                off.SetOn(false);
                shown.SetOn(true);
                w.Controller.Stub_Atoms["Panel"] = shown;
                w.Controller.Stub_Atoms["Slider"] = off;

                JSONNode reply = w.Bridge.T_Dispatch(Payload("list_atoms"), "r1");
                JSONNode items = reply["content"]["items"];

                JSONNode panel = RowFor(items, "Panel");
                JSONNode slider = RowFor(items, "Slider");
                Assert.NotNull(panel);
                Assert.NotNull(slider);
                Assert.True(VamMcpBridge.T_Truthy(panel["on"]));
                Assert.False(VamMcpBridge.T_Truthy(slider["on"]));
            }
        }

        [Fact]
        public void The_reported_position_is_the_MAIN_CONTROLLERS_not_the_container_root()
        {
            // Measured live: a freshly-added Cube's atom root stayed at its spawn point while its
            // mainController moved 3.30 METRES away to where `add_atom` had placed it. Reporting
            // the root sent a camera to empty space. The controller is the actionable point.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Prop", type = "Cube" };
                atom.transform.position = new Vector3(0.6f, 0.25f, -1f);      // container origin
                var fc = new FreeControllerV3 { name = "control" };
                fc.transform.position = new Vector3(2.5f, 1.75f, -3.25f);     // where it really is
                atom.mainController = fc;
                w.Controller.Stub_Atoms["Prop"] = atom;

                JSONNode reply = w.Bridge.T_Dispatch(Payload("list_atoms"), "p1");
                JSONNode row = RowFor(reply["content"]["items"], "Prop");

                Assert.NotNull(row);
                Assert.Equal(2.5f, row["position"]["x"].AsFloat, 3);
                Assert.Equal(1.75f, row["position"]["y"].AsFloat, 3);
                Assert.Equal(-3.25f, row["position"]["z"].AsFloat, 3);
            }
        }

        [Fact]
        public void An_atom_with_NO_main_controller_still_reports_its_root()
        {
            // Not every atom type has one, and a missing controller must not blank the position --
            // an absent field would read as "location unknown" for something that has a location.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Bare", type = "CustomUnityAsset" };
                atom.transform.position = new Vector3(4f, 5f, 6f);
                w.Controller.Stub_Atoms["Bare"] = atom;

                JSONNode reply = w.Bridge.T_Dispatch(Payload("list_atoms"), "p2");
                JSONNode row = RowFor(reply["content"]["items"], "Bare");

                Assert.NotNull(row);
                Assert.Equal(4f, row["position"]["x"].AsFloat, 3);
                Assert.Equal(6f, row["position"]["z"].AsFloat, 3);
            }
        }

        [Fact]
        public void Hidden_is_reported_SEPARATELY_from_on()
        {
            // They are different questions -- `hidden` is VaM's atom-LIST filter, `on` is whether it
            // exists and draws -- so collapsing them would let a merely-hidden atom read as absent.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Pattern1", type = "AnimationPattern" };
                atom.SetOn(true);
                atom.hidden = true;
                w.Controller.Stub_Atoms["Pattern1"] = atom;

                JSONNode reply = w.Bridge.T_Dispatch(Payload("list_atoms"), "r2");
                JSONNode row = RowFor(reply["content"]["items"], "Pattern1");

                Assert.NotNull(row);
                Assert.True(VamMcpBridge.T_Truthy(row["hidden"]));
                Assert.True(VamMcpBridge.T_Truthy(row["on"]));   // hidden does NOT imply not drawing
            }
        }

        static JSONClass Payload(string tool)
        {
            var p = new JSONClass();
            p["tool"] = tool;
            p["arguments"] = new JSONClass();
            return p;
        }

        static JSONNode RowFor(JSONNode items, string id)
        {
            for (int i = 0; i < items.Count; i++)
                if (items[i]["id"].Value == id) return items[i];
            return null;
        }
    }
}
