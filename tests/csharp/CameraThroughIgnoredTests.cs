// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 part 2, live note L4: view-set `back` with `ignore: ["Room"]` sat behind the room's locker
// block and reported every key point visible -- the documented ignore trade-off. A point that counts
// as visible ONLY because an ignored atom's collider was skipped now says so.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraThroughIgnoredTests
    {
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

        static JSONClass PlaceIgnoring(params string[] ignore)
        {
            var args = new JSONClass();
            args["mode"] = "place";
            args["position"] = CameraSubjectTests.P(0f, 1.5f, -4f);
            args["lookAt"] = CameraSubjectTests.P(0f, 1.5f, 0f);
            var subj = new JSONArray();
            subj.Add(new JSONData("Girl"));
            args["subjects"] = subj;
            var keys = new JSONArray();
            keys.Add(CameraSubjectTests.P(0f, 1.6f, 0f));
            args["keyPoints"] = keys;
            var ig = new JSONArray();
            foreach (string u in ignore) ig.Add(new JSONData(u));
            if (ignore.Length > 0) args["ignore"] = ig;
            return args;
        }

        [Fact]
        public void A_point_seen_only_through_an_ignored_atom_says_so()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Physics.Stub_RaycastAll = new[] { Hit("locker", room, 1.0f) };
                JSONNode c = w.Bridge.T_CameraOp(PlaceIgnoring("Room"))["content"];
                JSONNode kp = c["keyPoints"][0];
                Assert.True(kp["visible"].AsBool, c.ToString(""));
                Assert.Equal("Room", kp["throughIgnored"].Value);
                Assert.Equal(1, c["visibleThroughIgnored"].AsInt);
                Assert.Contains("Room", c["ignoreHint"].Value);
            }
        }

        [Fact]
        public void An_ignored_collider_BEHIND_the_subject_is_not_counted()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Atom girl = Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                // The subject is met first; the wall is past her.
                Physics.Stub_RaycastAll = new[] { Hit("wall", room, 3.0f), Hit("head", girl, 2.0f) };
                JSONNode c = w.Bridge.T_CameraOp(PlaceIgnoring("Room"))["content"];
                Assert.True(c["keyPoints"][0]["visible"].AsBool);
                Assert.False(c["keyPoints"][0]["throughIgnored"] is JSONData, c.ToString(""));
                Assert.Equal(0, c["visibleThroughIgnored"].AsInt);
                Assert.False(c["ignoreHint"] is JSONData);
            }
        }

        [Fact]
        public void Without_ignore_nothing_is_flagged()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Add(w, "Girl", "Person");
                JSONNode c = w.Bridge.T_CameraOp(PlaceIgnoring())["content"];
                Assert.Equal(0, c["visibleThroughIgnored"].AsInt);
            }
        }

        [Fact]
        public void A_view_set_row_carries_the_count()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
                Add(w, "Girl", "Person");
                Atom room = Add(w, "Room", "CustomUnityAsset");
                Physics.Stub_RaycastAll = new[] { Hit("locker", room, 0.1f) };
                JSONClass a = CameraViewSetAnglesTests.KeyViewSet("back");
                var ig = new JSONArray();
                ig.Add(new JSONData("Room"));
                a["ignore"] = ig;
                JSONNode c = w.Bridge.T_CameraOp(a)["content"];
                Assert.Equal(2, c["angles"][0]["visibleThroughIgnored"].AsInt);
            }
        }
    }
}
