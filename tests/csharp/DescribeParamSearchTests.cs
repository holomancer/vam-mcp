// `describe_atom` searches PARAM names, not only storable names.
//
// With no `storable` and a `keyword`, the op returns the matching storable ids and every matching
// {storable, param} pair across the atom, so "freeze" finds `AtomControl.freezePhysics` without
// knowing which storable holds it. That includes url/colour/chooser params, which VaM's own
// all-names list omits.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class DescribeParamSearchTests
    {
        static JSONNode Describe(VamWorld w, string keyword, string category = null, int offset = 0,
                                 int limit = 50)
        {
            var a = new JSONClass();
            a["atom"] = "Person";
            if (keyword != null) a["keyword"] = keyword;
            if (category != null) a["category"] = category;
            a["offset"].AsInt = offset;
            a["limit"].AsInt = limit;
            var o = new JSONClass();
            o["tool"] = "describe_atom";
            o["arguments"] = a;
            return w.Bridge.T_Dispatch(o, "d-1");
        }

        static Atom Stage(VamWorld w)
        {
            var atom = w.AddPerson("Person", "control");
            var ctl = new JSONStorable();
            ctl.Stub_AllParamAndActionNames.Add("freezePhysics");
            ctl.Stub_AllParamAndActionNames.Add("collisionEnabled");
            atom.Stub_Storables["AtomControl"] = ctl;
            var tex = new JSONStorable();
            tex.Stub_UrlParams["decalUrl"] = new JSONStorableUrl();
            atom.Stub_Storables["textures"] = tex;
            return atom;
        }

        static bool HasPair(JSONNode items, string storable, string param)
        {
            for (int i = 0; i < items.Count; i++)
                if (items[i]["storable"].Value == storable && items[i]["param"].Value == param) return true;
            return false;
        }

        [Fact]
        public void A_KEYWORD_FINDS_THE_PARAM_AND_NAMES_ITS_STORABLE()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode r = Describe(w, "freeze");
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.True(HasPair(c["items"], "AtomControl", "freezePhysics"), c.ToString(""));
                Assert.False(HasPair(c["items"], "AtomControl", "collisionEnabled"));
                Assert.Equal(1, c["paramMatches"].AsInt);
                // It runs on VaM's MAIN thread, so its cost is reported, not guessed.
                Assert.True(c["searchMs"].AsFloat >= 0f && c["searchMs"].Value != "", c.ToString(""));
            }
        }

        [Fact]
        public void URL_PARAMS_ARE_SEARCHED_TOO()
        {
            // VaM's GetAllParamAndActionNames omits url/colour/chooser params; a search that used it
            // alone could never find a texture or decal slot.
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode c = Describe(w, "decal")["content"];
                Assert.True(HasPair(c["items"], "textures", "decalUrl"), c.ToString(""));
            }
        }

        [Fact]
        public void STORABLE_ID_MATCHES_ARE_RETURNED_AND_COUNTED()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode c = Describe(w, "atomcontrol")["content"];
                bool found = false;
                for (int i = 0; i < c["items"].Count; i++)
                    if (c["items"][i].Value == "AtomControl") found = true;
                Assert.True(found, c.ToString(""));
                Assert.Equal(1, c["storableMatches"].AsInt);
            }
        }

        [Fact]
        public void A_CATEGORY_NARROWS_THE_PARAM_SEARCH()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode c = Describe(w, "url", "url")["content"];
                Assert.True(HasPair(c["items"], "textures", "decalUrl"), c.ToString(""));
                JSONNode none = Describe(w, "freeze", "url")["content"];
                Assert.Equal(0, none["paramMatches"].AsInt);
            }
        }

        [Fact]
        public void A_CATEGORY_ALONE_AT_THE_ATOM_LEVEL_LISTS_THAT_KIND_OF_PARAM()
        {
            // A category alone leaves the storable ids out, so it must run the param search:
            // otherwise the page is EMPTY and labelled complete:true, on the path for finding
            // texture/tint/enum params.
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode c = Describe(w, null, "url")["content"];
                Assert.True(HasPair(c["items"], "textures", "decalUrl"), c.ToString(""));
                Assert.Equal(1, c["paramMatches"].AsInt);
            }
        }

        [Fact]
        public void PAGING_CROSSES_FROM_STORABLE_MATCHES_INTO_PARAM_PAIRS()
        {
            using (var w = new VamWorld())
            {
                var atom = Stage(w);
                ((JSONStorable)atom.Stub_Storables["AtomControl"]).Stub_AllParamAndActionNames.Add("atomLabel");
                JSONNode first = Describe(w, "atom", null, 0, 1)["content"];
                Assert.Equal("AtomControl", first["items"][0].Value);    // the storable id first
                JSONNode second = Describe(w, "atom", null, 1, 1)["content"];
                Assert.True(HasPair(second["items"], "AtomControl", "atomLabel"), second.ToString(""));
                Assert.Equal(2, second["total"].AsInt);
            }
        }

        [Fact]
        public void A_URL_SEARCH_OVER_GEOMETRY_IS_EXHAUSTIVE()
        {
            // Morphs are FLOAT params resolved on demand; a url search over geometry is exhaustive,
            // so it must not carry the morph caveat.
            using (var w = new VamWorld())
            {
                var atom = Stage(w);
                atom.Stub_Storables["geometry"] = new JSONStorable();
                JSONNode c = Describe(w, "decal", "url")["content"];
                Assert.Equal("true", c["complete"].Value);
                Assert.Equal("", c["note"].Value);
            }
        }

        [Fact]
        public void THE_KEYWORD_MATCH_IGNORES_CASE()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode c = Describe(w, "FREEZEPHYS")["content"];
                Assert.True(HasPair(c["items"], "AtomControl", "freezePhysics"), c.ToString(""));
            }
        }

        [Fact]
        public void A_SEARCH_OVER_GEOMETRY_SAYS_IT_IS_NOT_EXHAUSTIVE()
        {
            // Morphs resolve on demand and are not all listed; a search that silently found no morph
            // would read as "this morph does not exist".
            using (var w = new VamWorld())
            {
                var atom = Stage(w);
                atom.Stub_Storables["geometry"] = new JSONStorable();
                JSONNode c = Describe(w, "breast")["content"];
                Assert.Equal("false", c["complete"].Value);
                Assert.Contains("find_morphs", c["note"].Value);
            }
        }
    }
}
