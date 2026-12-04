// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-13 (b) (audit 03 rank 9): Vector3 params were unreadable and unsettable -- get_param/set_param
// knew float/bool/string/chooser/url/colour only. VaM's own users are HairSimControl 'wind' and
// ClothSimControl 'force' (Cecil scan for `newobj JSONStorableVector3`), plus any plugin that
// registers one. On the MCP surface a vector is a {x,y,z} OBJECT (P7-13), so that is the shape here.
//
// Two VaM facts (IL) the tests pin:
//   * RegisterVector3 adds to vector3ParamNames, NOT to allParamAndActionNames -- the same gap P3-12
//     found for colours -- so describe_atom's search has to ask for them explicitly.
//   * a constrained JSONStorableVector3 clamps x, y AND z to [min.x, max.x] (InternalSetVal). The
//     read-back reports what VaM actually stored, never the request.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class Vector3ParamTests
    {
        const string Uid = "Mia";
        const string Id = "rearHairSim";

        static JSONStorable Storable(VamWorld w)
        {
            var atom = new Atom { uid = Uid };
            var st = new JSONStorable();
            atom.Stub_Storables[Id] = st;
            w.Controller.Stub_Atoms[Uid] = atom;
            return st;
        }

        static JSONStorableVector3 Wind(VamWorld w, Vector3 val, bool constrained = false)
        {
            var p = new JSONStorableVector3
            {
                name = "wind",
                constrained = constrained,
                min = new Vector3(-1f, -1f, -1f),
                max = new Vector3(1f, 1f, 1f),
            };
            p.val = val;
            Storable(w).Stub_Vector3Params["wind"] = p;
            return p;
        }

        static JSONClass Vec(float x, float y, float z)
        {
            var o = new JSONClass();
            o["x"].AsFloat = x;
            o["y"].AsFloat = y;
            o["z"].AsFloat = z;
            return o;
        }

        static JSONNode Call(VamWorld w, string tool, JSONClass args)
        {
            var p = new JSONClass();
            p["tool"] = tool;
            p["arguments"] = args;
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        static JSONNode Set(VamWorld w, JSONNode value)
        {
            var a = Args.Of("atom", Uid, "storable", Id, "param", "wind");
            a["value"] = value;
            return Call(w, "set_param", a);
        }

        [Fact]
        public void GET_returns_a_Vector3_as_an_xyz_object()
        {
            using (var w = new VamWorld())
            {
                Wind(w, new Vector3(0.25f, 0f, -0.5f));
                JSONNode r = Call(w, "get_param", Args.Of("atom", Uid, "storable", Id, "param", "wind"));
                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
                Assert.Equal(0.25f, r["content"]["x"].AsFloat);
                Assert.Equal(-0.5f, r["content"]["z"].AsFloat);
            }
        }

        [Fact]
        public void SET_an_xyz_object_lands_through_VaMs_own_setter()
        {
            using (var w = new VamWorld())
            {
                JSONStorableVector3 p = Wind(w, new Vector3(0f, 0f, 0f));
                JSONNode r = Set(w, Vec(0.5f, 0.25f, -0.75f));
                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
                Assert.Equal(new Vector3(0.5f, 0.25f, -0.75f), p.val);
                Assert.Equal(0.25f, r["content"]["y"].AsFloat);
            }
        }

        [Fact]
        public void A_CLAMPED_SET_reports_what_VaM_STORED_with_a_note()
        {
            // y=3 against a constrained param: VaM clamps it to max.x (=1). Still a success -- the
            // write landed -- but the reply must carry the stored value and say it differs.
            using (var w = new VamWorld())
            {
                JSONStorableVector3 p = Wind(w, new Vector3(0f, 0f, 0f), constrained: true);
                JSONNode r = Set(w, Vec(0.5f, 3f, 0f));
                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
                Assert.Equal(1f, p.val.y);
                Assert.Equal(1f, r["content"]["value"]["y"].AsFloat);
                Assert.Contains("different", r["content"]["note"].Value);
            }
        }

        [Fact]
        public void A_SET_THAT_CANNOT_MOVE_is_a_READBACK_MISMATCH()
        {
            // Already pinned at the clamp: asking for more leaves it where it was. "after == before
            // and != want" is the one genuine failure, as for every other kind.
            using (var w = new VamWorld())
            {
                Wind(w, new Vector3(1f, 1f, 1f), constrained: true);
                JSONNode r = Set(w, Vec(5f, 5f, 5f));
                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        [Fact]
        public void A_MISSING_COMPONENT_is_REFUSED_rather_than_silently_zeroed()
        {
            // TransformOps' lenient parser reads an absent y/z as 0. For a param that would silently
            // re-pin the components the caller did not mention, so set_param demands all three.
            using (var w = new VamWorld())
            {
                JSONStorableVector3 p = Wind(w, new Vector3(0.1f, 0.2f, 0.3f));
                var partial = new JSONClass();
                partial["x"].AsFloat = 0.9f;
                JSONNode r = Set(w, partial);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(new Vector3(0.1f, 0.2f, 0.3f), p.val);
            }
        }

        [Fact]
        public void A_NON_NUMERIC_COMPONENT_is_REFUSED()
        {
            using (var w = new VamWorld())
            {
                JSONStorableVector3 p = Wind(w, new Vector3(0.1f, 0.2f, 0.3f));
                JSONClass v = Vec(0f, 0f, 0f);
                v["y"] = "gusty";
                JSONNode r = Set(w, v);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(new Vector3(0.1f, 0.2f, 0.3f), p.val);
            }
        }

        [Fact]
        public void DESCRIBE_lists_Vector3_params_under_their_own_category()
        {
            using (var w = new VamWorld())
            {
                Wind(w, new Vector3());
                JSONNode r = Call(w, "describe_atom",
                                  Args.Of("atom", Uid, "storable", Id, "category", "vector3"));
                Assert.Equal(1, r["content"]["total"].AsInt);
                Assert.Equal("wind", r["content"]["items"][0].Value);
            }
        }

        [Fact]
        public void A_KEYWORD_SEARCH_finds_a_Vector3_param_VaMs_own_list_omits()
        {
            using (var w = new VamWorld())
            {
                Wind(w, new Vector3());
                JSONNode r = Call(w, "describe_atom", Args.Of("atom", Uid, "keyword", "wind"));
                Assert.Equal(1, r["content"]["paramMatches"].AsInt);
            }
        }
    }
}
