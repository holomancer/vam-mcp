// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-040 finding 2 (spec docs/superpowers/specs/2026-11-28-g040-camera-wear-design.md, ruling 2):
// live, view-set `top` in the LockerRoom with ignore:[Room] stood at y ~3.2 m among the ceiling
// fixtures -- the ignored room's ceiling was invisible to the spring-arm. The probe looks up the
// camera's own column: anything just above the camera (touching), or an IGNORED atom's surface
// under it that also spans the subject (a ceiling, not a counter the camera stands over).
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraCeilingTests
    {
        const float CeilingY = 3.0f;

        static Camera Rig(VamWorld w)
        {
            Camera cam = w.StageCameraRig();
            Transform rig = w.Controller.navigationRig;
            rig.Stub_OnPositionSet = v =>
            {
                cam.transform.position = cam.transform.position + (v - rig.position);
                return v;
            };
            return cam;
        }

        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        static Atom Atom(VamWorld w, string uid, string type)
        {
            var a = new Atom { uid = uid, type = type };
            w.Controller.Stub_Atoms[uid] = a;
            return a;
        }

        // One horizontal surface at height y owned by `owner`, met by a ray going straight up from
        // below it -- only where `covers(origin)` says it extends (default: everywhere).
        sealed class Surface
        {
            public Atom Owner;
            public float Y;
            public System.Func<Vector3, bool> Covers;
            public string Name = "ceilingPanel";
        }

        static void Stage(params Surface[] surfaces)
        {
            Physics.Stub_RayHitsFor = (origin, dir, max) =>
            {
                var hits = new List<RaycastHit>();
                if (dir.y < 0.999f) return hits.ToArray();
                foreach (Surface s in surfaces)
                {
                    if (origin.y >= s.Y || s.Y - origin.y > max + 1e-5f) continue;   // Unity honours max
                    if (s.Covers != null && !s.Covers(origin)) continue;
                    var col = new Collider { name = s.Name };
                    col.Stub_Parent = s.Owner;
                    hits.Add(new RaycastHit { collider = col, distance = s.Y - origin.y });
                }
                return hits.ToArray();
            };
        }

        static Surface Ceiling(Atom owner, float y) { return new Surface { Owner = owner, Y = y }; }

        static JSONArray Uids(params string[] uids)
        {
            var arr = new JSONArray();
            foreach (string u in uids) arr.Add(new JSONData(u));
            return arr;
        }

        static JSONClass Place(Vector3 pos, Vector3 aim, params string[] ignore)
        {
            var a = new JSONClass();
            a["mode"] = "place";
            a["position"] = CameraSubjectTests.P(pos.x, pos.y, pos.z);
            a["lookAt"] = CameraSubjectTests.P(aim.x, aim.y, aim.z);
            if (ignore.Length > 0) a["ignore"] = Uids(ignore);
            return a;
        }

        static Vector3 V(JSONNode n) { return new Vector3(n["x"].AsFloat, n["y"].AsFloat, n["z"].AsFloat); }

        [Fact]
        public void A_top_view_in_an_ignored_room_is_clamped_under_its_ceiling()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Stage(Ceiling(Atom(w, "Room", "CustomUnityAsset"), CeilingY));
                JSONClass a = CameraSubjectTests.ViewSet("Girl", "top");
                a["ignore"] = Uids("Room");
                a["distance"].AsFloat = 3.5f;   // the camera would stand at y ~4.3, over the ceiling
                JSONNode c = Ok(w, a);
                JSONNode row = c["angles"][0];
                Vector3 placed = V(row["placed"]);
                Vector3 aim = V(row["lookAt"]);
                Assert.True(placed.y <= CeilingY - 0.12f + 1e-3f, row.ToString(""));
                Assert.True(placed.y > aim.y, row.ToString(""));
                Assert.True(row["adjusted"].AsBool, row.ToString(""));
                Assert.True(row["requested"] is JSONClass, row.ToString(""));
                JSONNode adj = row["adjustments"][row["adjustments"].Count - 1];
                Assert.Equal("ceiling", adj["reason"].Value);
                Assert.Equal("Room", adj["atom"].Value);
                Assert.Equal("ceilingPanel", adj["collider"].Value);
                Assert.Equal(CeilingY, adj["ceilingY"].AsFloat, 3);
                // The pitch is kept: the camera moved ALONG the aim line, so `top` is still 72.
                Vector3 d = (placed - aim).normalized;
                float pitch = Mathf.Atan2(d.y, (float)System.Math.Sqrt(d.x * d.x + d.z * d.z))
                    * Mathf.Rad2Deg;
                Assert.Equal(72f, pitch, 1);
                Assert.False(row["aboveCeiling"].AsBool);
            }
        }

        [Fact]
        public void A_place_above_an_ignored_ceiling_is_lowered_along_its_line()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Stage(Ceiling(Atom(w, "Room", "CustomUnityAsset"), CeilingY));
                JSONNode c = Ok(w, Place(new Vector3(0f, 4.5f, 1f), new Vector3(0f, 1f, 0f), "Room"));
                Assert.Equal(2.88f, c["placed"]["y"].AsFloat, 3);
                // On the line from (0,1,0) to (0,4.5,1): z = (2.88 - 1) / 3.5.
                Assert.Equal(1.88f / 3.5f, c["placed"]["z"].AsFloat, 3);
                Assert.Equal("ceiling", c["adjustments"][0]["reason"].Value);
                Assert.False(c["aboveCeiling"].AsBool);
            }
        }

        [Fact]
        public void Avoid_false_reports_aboveCeiling_without_moving()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Stage(Ceiling(Atom(w, "Room", "CustomUnityAsset"), CeilingY));
                JSONClass a = Place(new Vector3(0f, 3.4f, 0.5f), new Vector3(0f, 1f, 0f), "Room");
                a["avoid"] = "false";
                JSONNode c = Ok(w, a);
                Assert.Equal(3.4f, c["placed"]["y"].AsFloat, 4);
                Assert.True(c["aboveCeiling"].AsBool, c.ToString(""));
                Assert.Equal("Room", c["ceilingAtom"].Value);
                Assert.False(c["adjusted"].AsBool);
            }
        }

        // Review I2: furniture the camera stands over is not a ceiling. A non-ignored one is the
        // spring-arm's to see (it is on the aim line or it is not in the way at all).
        [Fact]
        public void A_table_under_the_camera_is_not_a_ceiling()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Stage(new Surface { Owner = Atom(w, "Table", "CustomUnityAsset"), Y = 0.9f, Name = "top" });
                JSONNode c = Ok(w, Place(new Vector3(0.8f, 1.6f, 0f), new Vector3(0f, 0.5f, 0f)));
                Assert.Equal(1.6f, c["placed"]["y"].AsFloat, 4);
                Assert.False(c["adjusted"].AsBool);
                Assert.False(c["aboveCeiling"].AsBool);
            }
        }

        // ...nor an IGNORED room's counter that does not span the subject (a ceiling does).
        [Fact]
        public void An_ignored_rooms_counter_under_the_camera_is_not_a_ceiling()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Atom room = Atom(w, "Room", "CustomUnityAsset");
                Stage(new Surface { Owner = room, Y = 0.9f, Name = "counter", Covers = o => o.x > 0.5f });
                JSONNode c = Ok(w, Place(new Vector3(0.8f, 1.6f, 0f), new Vector3(0f, 0.5f, 0f), "Room"));
                Assert.Equal(1.6f, c["placed"]["y"].AsFloat, 4);
                Assert.False(c["adjusted"].AsBool);
                Assert.False(c["aboveCeiling"].AsBool);
            }
        }

        // Review round 2, I1: the LIVE shape -- ONE ignored Room atom owns the ceiling AND the
        // counters. Over a counter, the nearest surface under the camera is the counter; it is not
        // the ceiling because the same atom's surface over the subject is 2 m higher.
        [Fact]
        public void One_ignored_room_with_a_counter_and_a_ceiling_clamps_under_the_ceiling()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Atom room = Atom(w, "Room", "CustomUnityAsset");
                Stage(Ceiling(room, CeilingY),
                      new Surface { Owner = room, Y = 0.9f, Name = "counter", Covers = o => o.x > 0.5f });
                JSONNode c = Ok(w, Place(new Vector3(0.8f, 3.4f, 0f), new Vector3(0f, 0.5f, 0f), "Room"));
                Assert.Equal(2.88f, c["placed"]["y"].AsFloat, 3);
                // On the aim line: x = 0.8 x (2.88 - 0.5) / 2.9.
                Assert.Equal(0.8f * 2.38f / 2.9f, c["placed"]["x"].AsFloat, 3);
                Assert.Equal(CeilingY, c["adjustments"][0]["ceilingY"].AsFloat, 3);
                Assert.Equal("ceilingPanel", c["adjustments"][0]["collider"].Value);
            }
        }

        // Review round 2, M2: a surface exactly at the probe's end is already 2r clear -- no move,
        // and nothing listed.
        [Fact]
        public void A_surface_at_the_probes_end_is_already_clear()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Stage(Ceiling(Atom(w, "Beam", "Cube"), 1.72f));
                // Round 3: prove the probe MET the surface at its very end, so the test reaches
                // the clear gate rather than passing because the hit was filtered out.
                var stage = Physics.Stub_RayHitsFor;
                bool metAtEnd = false;
                Physics.Stub_RayHitsFor = (origin, dir, max) =>
                {
                    RaycastHit[] hits = stage(origin, dir, max);
                    foreach (RaycastHit h in hits)
                        if (Mathf.Abs(h.distance - max) < 1e-5f) metAtEnd = true;
                    return hits;
                };
                JSONNode c = Ok(w, Place(new Vector3(0.8f, 1.6f, 0f), new Vector3(0f, 0.5f, 0f)));
                Assert.True(metAtEnd);
                Assert.Equal(1.6f, c["placed"]["y"].AsFloat, 4);
                Assert.False(c["adjusted"].AsBool);
                Assert.Equal(0, c["adjustments"].Count);
                Assert.False(c["aboveCeiling"].AsBool);
            }
        }

        [Fact]
        public void An_avoid_false_row_names_its_ceiling()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Stage(Ceiling(Atom(w, "Room", "CustomUnityAsset"), CeilingY));
                JSONClass a = CameraSubjectTests.ViewSet("Girl", "top");
                a["ignore"] = Uids("Room");
                a["distance"].AsFloat = 3.5f;
                a["avoid"] = "false";
                JSONNode row = Ok(w, a)["angles"][0];
                Assert.True(row["aboveCeiling"].AsBool, row.ToString(""));
                Assert.Equal("Room", row["ceilingAtom"].Value);
                Assert.False(row["adjusted"].AsBool);
            }
        }

        // The camera's OWN column is probed: a surface just above the camera counts (any atom), one
        // just above the subject but not over the camera does not.
        [Fact]
        public void A_surface_touching_the_camera_counts_whoever_owns_it()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Stage(new Surface { Owner = Atom(w, "Beam", "Cube"), Y = 1.65f, Name = "beam",
                                    Covers = o => o.x > 0.5f });
                JSONNode c = Ok(w, Place(new Vector3(0.8f, 1.6f, 0f), new Vector3(0f, 0.5f, 0f)));
                Assert.Equal(1.53f, c["placed"]["y"].AsFloat, 3);
                Assert.Equal("ceiling", c["adjustments"][0]["reason"].Value);
                Assert.Equal("Beam", c["adjustments"][0]["atom"].Value);
            }
        }

        [Fact]
        public void A_surface_over_the_subject_only_is_not_probed()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Stage(new Surface { Owner = Atom(w, "Room", "CustomUnityAsset"), Y = 1.65f,
                                    Covers = o => o.x < 0.5f });
                JSONNode c = Ok(w, Place(new Vector3(0.8f, 1.6f, 0f), new Vector3(0f, 0.5f, 0f), "Room"));
                Assert.Equal(1.6f, c["placed"]["y"].AsFloat, 4);
                Assert.False(c["adjusted"].AsBool);
            }
        }

        [Fact]
        public void A_person_above_the_camera_column_is_not_a_ceiling()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Stage(Ceiling(Atom(w, "Guy", "Person"), 1.8f));
                JSONNode c = Ok(w, Place(new Vector3(0f, 2.5f, 1.5f), new Vector3(0f, 1f, 0f), "Guy"));
                Assert.Equal(2.5f, c["placed"]["y"].AsFloat, 4);
                Assert.False(c["adjusted"].AsBool);
                Assert.False(c["aboveCeiling"].AsBool);
                // Touching him is no ceiling either.
                Stage(Ceiling(w.Controller.Stub_Atoms["Guy"], 2.55f));
                JSONNode t = Ok(w, Place(new Vector3(0f, 2.5f, 1.5f), new Vector3(0f, 1f, 0f)));
                Assert.False(t["adjusted"].AsBool);
            }
        }

        [Fact]
        public void A_subjects_own_body_is_not_a_ceiling()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Stage(Ceiling(Atom(w, "Shelf", "Cube"), 2.55f));
                JSONClass a = Place(new Vector3(0f, 2.5f, 1.5f), new Vector3(0f, 1f, 0f));
                a["subjects"] = Uids("Shelf");
                JSONNode c = Ok(w, a);
                Assert.Equal(2.5f, c["placed"]["y"].AsFloat, 4);
                Assert.False(c["adjusted"].AsBool);
            }
        }

        [Fact]
        public void A_camera_level_with_the_aim_is_never_probed()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                var rays = new List<Vector3>();
                Atom room = Atom(w, "Room", "CustomUnityAsset");
                var col = new Collider { name = "low" };
                col.Stub_Parent = room;
                Physics.Stub_RayHitsFor = (origin, dir, max) =>
                {
                    if (dir.y > 0.999f) rays.Add(origin);
                    return new[] { new RaycastHit { collider = col, distance = 0.01f } };
                };
                JSONNode c = Ok(w, Place(new Vector3(0f, 1f, 2f), new Vector3(0f, 1f, 0f), "Room"));
                Assert.Empty(rays);
                Assert.Equal(1.0f, c["placed"]["y"].AsFloat, 4);
            }
        }

        [Fact]
        public void No_room_above_the_aim_leaves_the_camera_and_says_aboveCeiling()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                // 0.1 m above the aim: under it, the camera would sit below the aim.
                Stage(Ceiling(Atom(w, "Room", "CustomUnityAsset"), 1.1f));
                JSONNode c = Ok(w, Place(new Vector3(0f, 2f, 0.2f), new Vector3(0f, 1f, 0f), "Room"));
                Assert.Equal(2.0f, c["placed"]["y"].AsFloat, 4);
                Assert.True(c["aboveCeiling"].AsBool, c.ToString(""));
                Assert.False(c["adjusted"].AsBool);
            }
        }

        [Fact]
        public void A_clamp_that_would_put_the_camera_on_the_aim_is_not_made()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                // 0.2 m above the aim: the clamped camera would be 0.08 m from it (< 0.15 m).
                Stage(Ceiling(Atom(w, "Room", "CustomUnityAsset"), 1.2f));
                JSONNode c = Ok(w, Place(new Vector3(0f, 2f, 0.2f), new Vector3(0f, 1f, 0f), "Room"));
                Assert.Equal(2.0f, c["placed"]["y"].AsFloat, 4);
                Assert.True(c["aboveCeiling"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void An_escape_then_a_ceiling_lists_both_in_order()
        {
            using (var w = new VamWorld())
            {
                Rig(w);
                Atom room = Atom(w, "Room", "CustomUnityAsset");
                var wall = new Collider { name = "wall" };
                wall.Stub_Parent = Atom(w, "Locker", "CustomUnityAsset");   // not ignored
                // Only the requested pose is inside the wall.
                Physics.Stub_OverlapFor = p => p.z < 1.05f ? new[] { wall } : new Collider[0];
                Stage(Ceiling(room, CeilingY));
                JSONNode c = Ok(w, Place(new Vector3(0f, 3.0f, 1f), new Vector3(0f, 1f, 0f), "Room"));
                Assert.Equal(2, c["adjustments"].Count);
                Assert.Equal("embedded", c["adjustments"][0]["reason"].Value);
                Assert.Equal("ceiling", c["adjustments"][1]["reason"].Value);
                Assert.True(c["placed"]["y"].AsFloat <= CeilingY - 0.12f + 1e-3f);
            }
        }
    }
}
