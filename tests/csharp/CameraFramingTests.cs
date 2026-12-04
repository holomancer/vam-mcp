// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P7-11, from a live investigation (docs/evidence/p7-batch-live-2026-10-09.json). Two defects made
// `camera mode=frame` useless in a furnished room, and neither said so:
//   (a) with no `lookAt` the op silently orbited (0,0,0) -- the world origin, at FLOOR level -- so
//       the camera went to y=0, 5.6 m out;
//   (b) one-sided environment walls: from the user's OWN viewpoint every key point scored "blocked
//       by Room" and the camera was pulled in, while a render from that exact point showed the
//       subject clear. The wall's back face is culled; its collider still stops the casts.
// The fix for (b) is an explicit `ignore` list, and the reply must say what that costs: a real
// occluder that belongs to an ignored atom (furniture baked into a room asset) is not flagged either.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraFramingTests
    {
        static JSONClass P(float x, float y, float z)
        {
            var p = new JSONClass();
            p["x"].AsFloat = x; p["y"].AsFloat = y; p["z"].AsFloat = z;
            return p;
        }

        static JSONArray Uids(params string[] uids)
        {
            var arr = new JSONArray();
            foreach (string u in uids) arr.Add(new JSONData(u));
            return arr;
        }

        static RaycastHit Hit(string colliderName, Atom owner, float distance)
        {
            var col = new Collider { name = colliderName };
            col.Stub_Parent = owner;
            var h = new RaycastHit();
            h.collider = col;
            h.distance = distance;
            return h;
        }

        static Atom Add(VamWorld w, string uid, string type)
        {
            var a = new Atom { uid = uid, type = type };
            w.Controller.Stub_Atoms[uid] = a;
            return a;
        }

        // A place shot at one key point, the shape every visibility test below needs.
        static JSONClass PlaceAt(JSONArray ignore)
        {
            var args = new JSONClass();
            args["mode"] = "place";
            args["position"] = P(0f, 1.5f, -4f);
            args["lookAt"] = P(0f, 1.5f, 0f);
            args["subjects"] = Uids("Girl");
            var keys = new JSONArray();
            keys.Add(P(0f, 1.6f, 0f));
            args["keyPoints"] = keys;
            if (ignore != null) args["ignore"] = ignore;
            return args;
        }

        // ---- (a) lookAt ---------------------------------------------------------------------------

        [Fact]
        public void Frame_without_lookAt_aims_at_the_KEY_POINTS_centre_not_the_floor()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var args = new JSONClass();
                args["mode"] = "frame";
                var keys = new JSONArray();
                keys.Add(P(-0.2f, 0.2f, 1f));
                keys.Add(P(0.4f, 1.8f, 1f));
                args["keyPoints"] = keys;

                JSONNode c = w.Bridge.T_CameraOp(args)["content"];

                // The bounding-box centre, pinned as literals rather than recomputed.
                Assert.Equal("keyPointsCentre", c["lookAtSource"].Value);
                Assert.Equal(0.1f, c["lookAt"]["x"].AsFloat, 4);
                Assert.Equal(1.0f, c["lookAt"]["y"].AsFloat, 4);
                Assert.Equal(1.0f, c["lookAt"]["z"].AsFloat, 4);
                // The EFFECT: at pitch 0 the camera stands at the subject's height, not at y=0.
                Assert.Equal(1.0f, c["placed"]["y"].AsFloat, 4);
            }
        }

        [Fact]
        public void A_GIVEN_lookAt_is_used_and_reported_as_given()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONNode c = w.Bridge.T_CameraOp(PlaceAt(null))["content"];
                Assert.Equal("given", c["lookAtSource"].Value);
                Assert.Equal(1.5f, c["lookAt"]["y"].AsFloat, 4);
            }
        }

        [Fact]
        public void Orbit_with_NO_lookAt_and_NO_keyPoints_is_refused_rather_than_aimed_at_the_origin()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var args = new JSONClass();
                args["mode"] = "orbit";
                args["distance"].AsFloat = 2f;

                JSONNode r = w.Bridge.T_CameraOp(args);

                Assert.False(r["ok"].AsBool);
                Assert.Equal("item_missing", r["category"].Value);
                Assert.Contains("keyPoints to aim", r["error"].Value);
            }
        }

        // ---- (b) ignore ---------------------------------------------------------------------------

        [Fact]
        public void Without_ignore_the_NEAREST_hit_decides_even_when_the_casts_list_it_last()
        {
            // Unity's NonAlloc casts are unordered. Taking hits[0] would name the sofa here.
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                Physics.Stub_RaycastAll = new[] { Hit("seat", sofa, 2.0f), Hit("wall", room, 0.5f) };

                JSONNode kp = w.Bridge.T_CameraOp(PlaceAt(null))["content"]["keyPoints"][0];

                Assert.False(kp["visible"].AsBool);
                Assert.Equal("Room", kp["blockedByAtom"].Value);
            }
        }

        [Fact]
        public void An_IGNORED_wall_is_looked_PAST_and_the_real_blocker_behind_it_is_named()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                Physics.Stub_RaycastAll = new[] { Hit("seat", sofa, 2.0f), Hit("wall", room, 0.5f) };

                JSONNode kp = w.Bridge.T_CameraOp(PlaceAt(Uids("Room")))["content"]["keyPoints"][0];

                Assert.False(kp["visible"].AsBool);
                Assert.Equal("Sofa", kp["blockedByAtom"].Value);
            }
        }

        [Fact]
        public void An_ignored_wall_IN_FRONT_of_the_subject_leaves_the_subject_visible()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Atom girl = Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Physics.Stub_RaycastAll = new[] { Hit("head", girl, 1.5f), Hit("wall", room, 0.5f) };

                JSONNode c = w.Bridge.T_CameraOp(PlaceAt(Uids("Room")))["content"];

                Assert.Equal(1, c["visibleKeyPoints"].AsInt);
                Assert.DoesNotContain("blockedByAtom", c["keyPoints"].ToString());
            }
        }

        [Fact]
        public void An_ignored_wall_does_not_PULL_the_camera_in()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("wall", room, 0.3f) };

                JSONNode before = w.Bridge.T_CameraOp(PlaceAt(null))["content"];
                JSONNode after = w.Bridge.T_CameraOp(PlaceAt(Uids("Room")))["content"];

                // Before-state: the same wall DOES pull the camera in when it is not ignored.
                Assert.True(before["pulledInForOcclusion"].AsBool);
                Assert.Equal("Room", before["blockedByAtom"].Value);
                Assert.False(after["pulledInForOcclusion"].AsBool);
                Assert.Equal(-4f, after["placed"]["z"].AsFloat, 4);
            }
        }

        [Fact]
        public void One_calls_ignore_list_does_not_LEAK_into_the_next_call()
        {
            // The list lives on the bridge for the op's duration; a leak would silently clear the
            // wall for every later shot, and for any other op that scores visibility.
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("wall", room, 0.3f) };

                w.Bridge.T_CameraOp(PlaceAt(Uids("Room")));
                JSONNode next = w.Bridge.T_CameraOp(PlaceAt(null))["content"];

                Assert.True(next["pulledInForOcclusion"].AsBool);
                Assert.Equal("Room", next["blockedByAtom"].Value);
            }
        }

        [Fact]
        public void A_camera_inside_an_IGNORED_atom_is_not_treated_as_embedded()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                var wall = new Collider { name = "wall" };
                wall.Stub_Parent = room;
                Physics.Stub_OverlapColliders = new[] { wall };

                JSONNode before = w.Bridge.T_CameraOp(PlaceAt(null))["content"];
                JSONNode after = w.Bridge.T_CameraOp(PlaceAt(Uids("Room")))["content"];

                Assert.NotEqual(-4f, before["placed"]["z"].AsFloat, 4);   // pushed out of the wall
                Assert.Equal(-4f, after["placed"]["z"].AsFloat, 4);
            }
        }

        [Fact]
        public void The_reply_lists_what_was_ignored_and_states_the_COST()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Add(w, "Room", "CustomUnityAsset");

                JSONNode c = w.Bridge.T_CameraOp(PlaceAt(Uids("Room")))["content"];

                Assert.Equal("Room", c["ignored"][0].Value);
                Assert.Contains("not flagged", c["ignoreNote"].Value);
            }
        }

        [Fact]
        public void No_ignore_means_no_ignore_fields_in_the_reply()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                string c = w.Bridge.T_CameraOp(PlaceAt(null))["content"].ToString();
                Assert.DoesNotContain("ignoreNote", c);
            }
        }

        [Fact]
        public void An_UNKNOWN_ignore_uid_is_refused_rather_than_silently_ignoring_nothing()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");

                JSONNode r = w.Bridge.T_CameraOp(PlaceAt(Uids("Roon")));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("item_missing", r["category"].Value);
                Assert.Contains("Roon", r["error"].Value);
            }
        }

        [Fact]
        public void A_FULL_hit_buffer_re_casts_so_a_nearer_blocker_beyond_it_is_still_FOUND()
        {
            // Live 2026-10-09: aiming INSIDE a Person fills the 64-hit buffer with her own colliders,
            // and Unity keeps an arbitrary subset. Here the real blocker sits past the first 64.
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Atom girl = Add(w, "Girl", "Person");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                var many = new RaycastHit[200];
                for (int i = 0; i < 199; i++) many[i] = Hit("c" + i, girl, 1.0f + i * 0.001f);
                many[199] = Hit("seat", sofa, 0.4f);
                Physics.Stub_RaycastAll = many;

                JSONNode c = w.Bridge.T_CameraOp(PlaceAt(null))["content"];

                Assert.Equal("Sofa", c["keyPoints"][0]["blockedByAtom"].Value);
                Assert.False(c["castSaturated"].AsBool);   // the re-cast is complete: nothing missed
                Assert.True(Physics.Stub_AllCalls > 0);
            }
        }

        [Fact]
        public void A_buffer_with_ROOM_to_spare_never_pays_for_the_allocating_re_cast()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Atom girl = Add(w, "Girl", "Person");
                Physics.Stub_RaycastAll = new[] { Hit("head", girl, 1.0f) };
                Physics.Stub_SphereCastAll = new[] { Hit("head", girl, 1.0f) };

                w.Bridge.T_CameraOp(PlaceAt(null));

                Assert.Equal(0, Physics.Stub_AllCalls);
            }
        }

        // ---- review of c88634d: the sphere cast's INITIAL-OVERLAP hits -----------------------------
        // Unity's single-hit SphereCast skips a collider the sphere already overlaps at the start; the
        // multi-hit casts report it at distance 0. Taken as "nearest", that changed behaviour for
        // callers passing no `ignore` at all. Since P7-14 the cast starts at the FOCUS, so these are
        // overlaps at the subject's end of the arm; an obstacle among them is found by a ray along the
        // arm (SpringArmTests), and with nothing ahead it is not a blocker.

        [Fact]
        public void A_wall_touching_the_cast_sphere_at_its_START_with_nothing_ahead_is_not_a_blocker()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("wall", room, 0f) };

                JSONNode c = w.Bridge.T_CameraOp(PlaceAt(null))["content"];

                Assert.False(c["pulledInForOcclusion"].AsBool);
                Assert.DoesNotContain("blockedBy", c.ToString());
            }
        }

        [Fact]
        public void A_SUBJECT_touching_the_cast_sphere_at_its_START_does_not_hide_a_real_blocker()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = Add(w, "Girl", "Person");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                Physics.Stub_SphereCastAll = new[] { Hit("hand", girl, 0f), Hit("seat", sofa, 1.0f) };

                JSONNode c = w.Bridge.T_CameraOp(PlaceAt(null))["content"];

                Assert.True(c["pulledInForOcclusion"].AsBool);
                Assert.Equal("Sofa", c["blockedByAtom"].Value);
            }
        }

        // ---- review: the rest -------------------------------------------------------------------------

        [Fact]
        public void A_SUBJECT_also_listed_in_ignore_is_still_SEEN_when_hit()
        {
            // Subject wins: "hitting the subject is seeing it" must not be undone by a stray ignore.
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Atom girl = Add(w, "Girl", "Person");
                Atom sofa = Add(w, "Sofa", "CustomUnityAsset");
                Physics.Stub_RaycastAll = new[] { Hit("seat", sofa, 1.0f), Hit("head", girl, 0.5f) };

                JSONNode c = w.Bridge.T_CameraOp(PlaceAt(Uids("Girl")))["content"];

                Assert.Equal(1, c["visibleKeyPoints"].AsInt);
            }
        }

        [Fact]
        public void View_set_honours_ignore_and_carries_castSaturated()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Atom girl = Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Physics.Stub_RaycastAll = new[] { Hit("head", girl, 1.5f), Hit("wall", room, 0.5f) };
                var full = new Collider[64];
                for (int i = 0; i < full.Length; i++)
                {
                    full[i] = new Collider { name = "h" + i };
                    full[i].Stub_Parent = girl;
                }
                Physics.Stub_OverlapColliders = full;
                var args = new JSONClass();
                args["mode"] = "view-set";
                args["subjects"] = Uids("Girl");
                args["ignore"] = Uids("Room");
                var keys = new JSONArray();
                keys.Add(P(0f, 1.6f, 0f));
                args["keyPoints"] = keys;
                var angles = new JSONArray();
                angles.Add(new JSONData("front"));
                args["angles"] = angles;

                JSONNode c = w.Bridge.T_CameraOp(args)["content"];

                Assert.True(c["angles"][0]["allVisible"].AsBool);
                Assert.True(c["castSaturated"].AsBool);
                Assert.Equal("Room", c["ignored"][0].Value);
            }
        }

        [Fact]
        public void Place_with_keyPoints_and_NO_lookAt_aims_at_their_centre()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                var args = new JSONClass();
                args["mode"] = "place";
                args["position"] = P(0f, 1f, -3f);
                var keys = new JSONArray();
                keys.Add(P(0f, 0.5f, 0f));
                keys.Add(P(0f, 1.5f, 0f));
                args["keyPoints"] = keys;

                JSONNode c = w.Bridge.T_CameraOp(args)["content"];

                Assert.Equal("keyPointsCentre", c["lookAtSource"].Value);
                Assert.Equal(1.0f, c["lookAt"]["y"].AsFloat, 4);
            }
        }

        [Fact]
        public void An_ignore_that_is_NOT_a_list_is_refused()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Add(w, "Room", "CustomUnityAsset");
                JSONClass args = PlaceAt(null);
                args["ignore"] = "Room";

                JSONNode r = w.Bridge.T_CameraOp(args);

                Assert.False(r["ok"].AsBool);
                Assert.Contains("ignore must be a list", r["error"].Value);
            }
        }

        [Fact]
        public void A_lookAt_that_is_PRESENT_but_not_a_point_is_refused_not_defaulted()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                JSONClass args = PlaceAt(null);
                args["lookAt"] = "centre";

                JSONNode r = w.Bridge.T_CameraOp(args);

                Assert.False(r["ok"].AsBool);
                Assert.Contains("lookAt must be a point", r["error"].Value);
            }
        }
    }
}
