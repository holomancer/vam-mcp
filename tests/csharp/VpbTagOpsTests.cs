// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
//
// G-012 Task 2: the five VPB tag wire ops, driven through the REAL dispatch and the REAL reflection
// against the VPB-shaped fakes (FakeVpb.cs). Every mutator's `after` must come from a read-back.
using System;
using System.Linq;
using SimpleJSON;
using VamMcp.Tests.FakeVpb;
using Xunit;

namespace VamMcp.Tests
{
    public class VpbTagOpsTests
    {
        const string Item = "A.Pack.3:/Saves/scene/one.json";

        static VamWorld World(params string[] categories)
        {
            var w = new VamWorld();
            Store.Reset();
            VamHookPlugin.Install(categories.Length > 0 ? categories : new[] { "Scenes", "Appearance" });
            VamMcpBridge.T_SetVpbTagTypes(typeof(VpbLocalDatabase), typeof(VamHookPlugin));
            return w;
        }

        static JSONNode Call(VamWorld w, string tool, JSONClass args)
        {
            var payload = new JSONClass();
            payload["tool"] = "vam_adapter_vpb_" + tool;
            payload["arguments"] = args ?? new JSONClass();
            return w.Bridge.T_Dispatch(payload, "req-1");
        }

        static JSONClass Args(string item, string category, params string[] tags)
        {
            var a = new JSONClass();
            if (item != null) a["item"] = item;
            if (category != null) a["category"] = category;
            if (tags.Length > 0)
            {
                var arr = new JSONArray();
                foreach (var t in tags) arr.Add(t);
                a["tags"] = arr;
            }
            return a;
        }

        static string[] Strings(JSONNode arr)
        {
            var list = new System.Collections.Generic.List<string>();
            foreach (JSONNode n in arr.AsArray) list.Add(n.Value);
            return list.ToArray();
        }

        static JSONNode ByName(JSONNode arr, string name)
        {
            foreach (JSONNode n in arr.AsArray) if (n["name"].Value == name) return n;
            throw new Xunit.Sdk.XunitException("no tag named " + name + " in " + arr.ToString(""));
        }

        // ---- address parsing ------------------------------------------------------------------

        [Fact]
        public void ParseItem_AcceptsPackageAddress()
        {
            string pkg, path, why;
            Assert.True(VamMcpBridge.T_TryParseVpbItem(Item, out pkg, out path, out why), why);
            Assert.Equal("A.Pack.3", pkg);
            Assert.Equal("Saves/scene/one.json", path);
        }

        [Theory]
        [InlineData("A.Pack.latest:/Saves/scene/one.json")]
        [InlineData("Saves/scene/one.json")]
        [InlineData("A.Pack.3:/")]
        [InlineData(":/Saves/scene/one.json")]
        [InlineData("")]
        [InlineData("C:/Games/VaMX/Saves/scene/one.json")]
        [InlineData("SELF:/Saves/scene/one.json")]
        [InlineData("Creator.Pack:/Saves/scene/one.json")]
        [InlineData("Creator.Pack.v3:/Saves/scene/one.json")]
        public void ParseItem_RefusesWhatVpbCannotKey(string raw)
        {
            string pkg, path, why;
            Assert.False(VamMcpBridge.T_TryParseVpbItem(raw, out pkg, out path, out why));
            Assert.False(string.IsNullOrEmpty(why));
        }

        [Fact]
        public void ParseItem_LatestSaysHowToResolveIt()
        {
            string pkg, path, why;
            Assert.False(VamMcpBridge.T_TryParseVpbItem("A.Pack.latest:/x.json", out pkg, out path, out why));
            Assert.Contains("vam_find_content", why);
        }

        // ---- reads ----------------------------------------------------------------------------

        [Fact]
        public void ListTags_CountsPerTagAndCategory_IncludingZeroItemVocabulary()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", "A.Pack.3", "Saves/scene/one.json", "red", "blue");
                Store.Seed("Scenes", "B.Pack.1", "Saves/scene/two.json", "red");
                Store.Seed("Appearance", "C.Look.2", "Custom/Atom/Person/Appearance/x.vap", "red");
                Store.Vocabulary.Add("unused");

                JSONNode r = Call(w, "list_tags", null);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal(4, c["totalAssignments"].AsInt);
                JSONNode red = ByName(c["tags"], "red");
                Assert.Equal(3, red["items"].AsInt);
                Assert.Equal(2, red["byCategory"]["Scenes"].AsInt);
                Assert.Equal(1, red["byCategory"]["Appearance"].AsInt);
                JSONNode unused = ByName(c["tags"], "unused");
                Assert.Equal(0, unused["items"].AsInt);
                Assert.Equal(0, c["unparsedRows"].AsInt);
            }
        }

        [Fact]
        public void ListTags_KeyWithoutSeparator_IsCountedUnparsed()
        {
            using (var w = World("Scenes"))
            {
                Store.ExtraLoadKeys.Add("no-separator-here");
                JSONNode c = Call(w, "list_tags", null)["content"];
                Assert.Equal(1, c["unparsedRows"].AsInt);
            }
        }

        [Fact]
        public void ItemTags_ReturnsEachCategoryTheItemIsTaggedIn()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", "A.Pack.3", "Saves/scene/one.json", "red");
                Store.Seed("Appearance", "A.Pack.3", "Saves/scene/one.json", "blue");
                JSONNode r = Call(w, "get_item_tags", Args(Item, null));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode tagged = r["content"]["tagged"];
                Assert.Equal(2, tagged.Count);
                Assert.Equal("Scenes", tagged[0]["category"].Value);
                Assert.Equal(new[] { "red" }, Strings(tagged[0]["tags"]));
            }
        }

        [Theory]
        [InlineData("get_item_tags")]
        [InlineData("find_tagged")]
        public void ARefusalNamesNoOp(string op)
        {
            // D-073: the bridge names no tool or op (it once named one that does not exist); the
            // hub puts the merged tool and its mode in front.
            using (var w = World("Scenes"))
            {
                JSONClass args = op == "get_item_tags" ? Args("not an item", null) : Args(null, null);
                if (op == "find_tagged") args["match"] = "sometimes";
                JSONNode r = Call(w, op, args);
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.DoesNotContain("vam_adapter_vpb_", r["error"].Value);
            }
        }

        [Fact]
        public void FindTagged_AllVersusAny()
        {
            using (var w = World("Scenes"))
            {
                Store.Seed("Scenes", "A.Pack.3", "Saves/scene/one.json", "red", "blue");
                Store.Seed("Scenes", "B.Pack.1", "Saves/scene/two.json", "red");
                var all = Args(null, null, "red", "blue");
                Assert.Equal(1, Call(w, "find_tagged", all)["content"]["total"].AsInt);
                var any = Args(null, null, "red", "blue");
                any["match"] = "any";
                Assert.Equal(2, Call(w, "find_tagged", any)["content"]["total"].AsInt);
            }
        }

        [Fact]
        public void FindTagged_IsDeterministicAndPaginated()
        {
            using (var w = World("Scenes"))
            {
                Store.Seed("Scenes", "C.P.1", "Saves/scene/c.json", "x");
                Store.Seed("Scenes", "A.P.1", "Saves/scene/a.json", "x");
                Store.Seed("Scenes", "B.P.1", "Saves/scene/b.json", "x");
                var a = Args(null, null, "x");
                a["limit"].AsInt = 2;
                JSONNode c = Call(w, "find_tagged", a)["content"];
                Assert.Equal(3, c["total"].AsInt);
                Assert.True(c["has_more"].AsBool);
                Assert.Equal("A.P.1", c["items"][0]["package"].Value);
                Assert.Equal("B.P.1", c["items"][1]["package"].Value);
                Assert.Equal("A.P.1:/Saves/scene/a.json", c["items"][0]["item"].Value);
                a["offset"].AsInt = 2;
                c = Call(w, "find_tagged", a)["content"];
                Assert.Equal("C.P.1", c["items"][0]["package"].Value);
                Assert.False(c["has_more"].AsBool);
            }
        }

        [Fact]
        public void FindTagged_LimitAbove100IsClamped()
        {
            using (var w = World("Scenes"))
            {
                var a = Args(null, null, "x");
                a["limit"].AsInt = 5000;
                Assert.Equal(100, Call(w, "find_tagged", a)["content"]["limit"].AsInt);
            }
        }

        [Fact]
        public void FindTagged_UnknownCategoryIsRefused()
        {
            using (var w = World("Scenes"))
            {
                var a = Args(null, "Nope", "x");
                JSONNode r = Call(w, "find_tagged", a);
                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        // ---- add_item_tags -------------------------------------------------------------------------

        [Fact]
        public void TagItem_WritesThroughVpbAndReportsReadBack()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", "A.Pack.3", "Saves/scene/one.json", "old");
                JSONNode r = Call(w, "add_item_tags", Args(Item, "Scenes", "new"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal(new[] { "old" }, Strings(c["before"]));
                Assert.Contains("new", Strings(c["after"]));
                Assert.Equal(new[] { "new" }, Strings(c["added"]));
                Assert.Contains("new", Store.Rows[Store.Key("Scenes", "A.Pack.3", "Saves/scene/one.json")]);
            }
        }

        [Fact]
        public void TagItem_CategoryMustMatchVpbsTitleExactly()
        {
            using (var w = World())
            {
                JSONNode r = Call(w, "add_item_tags", Args(Item, "scenes", "new"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, Store.AssignCalls);
            }
        }

        [Fact]
        public void TagItem_PseudoCategoryRefused()
        {
            using (var w = World("Scenes", "ALL VAR"))
            {
                JSONNode r = Call(w, "add_item_tags", Args(Item, "ALL VAR", "new"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, Store.AssignCalls);
            }
        }

        // VPB's "All" tab lists whole .var packages, and VPB keys those rows to <pkg>:/meta.json
        // (GalleryPanel.UserTags.cs TryGetGalleryRowKeysForUserTags). A tag on an ITEM filed under
        // "All" is stored but no gallery view ever shows it (code check, 2026-11-11).
        [Fact]
        public void TagItem_AllTabRefusedBecauseItShowsPackagesNotItems()
        {
            using (var w = World("Scenes", "All", "EVERYTHING"))
            {
                JSONNode r = Call(w, "add_item_tags", Args(Item, "All", "new"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("package", r["error"].Value);
                Assert.Equal(0, Store.AssignCalls);
            }
        }

        [Fact]
        public void UntagItem_AllTabStillAllowedSoOldRowsCanBeCleanedUp()
        {
            using (var w = World("Scenes", "All"))
            {
                Store.Seed("All", "A.Pack.3", "Saves/scene/one.json", "stray");
                JSONNode r = Call(w, "remove_item_tags", Args(Item, "All", "stray"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "stray" }, Strings(r["content"]["removed"]));
            }
        }

        [Fact]
        public void TagItem_EverythingTabIsARealStoreAndAccepted()
        {
            // VPB's EVERYTHING filter pins gut.category to the literal 'EVERYTHING', so a tag filed
            // there IS shown in that tab (VpbLocalDatabase.GalleryUserTags.cs).
            using (var w = World("Scenes", "EVERYTHING"))
            {
                JSONNode r = Call(w, "add_item_tags", Args(Item, "EVERYTHING", "new"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, Store.AssignCalls);
            }
        }

        [Fact]
        public void TagItem_DuplicateRequestedTagsAreAppliedOnce()
        {
            using (var w = World())
            {
                JSONNode r = Call(w, "add_item_tags", Args(Item, "Scenes", "x", "X", "x"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, Store.LastAssigned.Count);
            }
        }

        [Fact]
        public void TagItem_ReportsTagsVpbSilentlyDidNotApply()
        {
            using (var w = World())
            {
                Store.SilentlyDrop = "capped";
                JSONNode r = Call(w, "add_item_tags", Args(Item, "Scenes", "fine", "capped"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal(new[] { "fine" }, Strings(c["added"]));
                Assert.Equal("capped", c["notApplied"][0]["tag"].Value);
                Assert.False(string.IsNullOrEmpty(c["notApplied"][0]["reason"].Value));
            }
        }

        [Fact]
        public void TagItem_VpbFalseIsAnErrorWithBeforeAndAfter()
        {
            using (var w = World())
            {
                Store.FailWrites = true;
                JSONNode r = Call(w, "add_item_tags", Args(Item, "Scenes", "new"));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("\"before\"", r["content"].ToString(""));
                Assert.Contains("\"after\"", r["content"].ToString(""));
            }
        }

        [Fact]
        public void TagItem_TagCountOutside1To8Refused()
        {
            using (var w = World())
            {
                Assert.Equal("bad_request", Call(w, "add_item_tags", Args(Item, "Scenes"))["category"].Value);
                var nine = Enumerable.Range(0, 9).Select(i => "t" + i).ToArray();
                Assert.Equal("bad_request",
                    Call(w, "add_item_tags", Args(Item, "Scenes", nine))["category"].Value);
                Assert.Equal(0, Store.AssignCalls);
            }
        }

        [Fact]
        public void TagItem_KnownToVaMReflectsFileManager()
        {
            using (var w = World())
            {
                JSONNode c = Call(w, "add_item_tags", Args(Item, "Scenes", "a"))["content"];
                Assert.False(c["knownToVaM"].AsBool);
                MVR.FileManagement.FileManager.Stub_Files.Add(Item);
                c = Call(w, "add_item_tags", Args(Item, "Scenes", "b"))["content"];
                Assert.True(c["knownToVaM"].AsBool);
            }
        }

        [Fact]
        public void TagItem_AlreadyPresentTagIsNotReportedAdded()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", "A.Pack.3", "Saves/scene/one.json", "old");
                JSONNode c = Call(w, "add_item_tags", Args(Item, "Scenes", "old", "new"))["content"];
                Assert.Equal(new[] { "new" }, Strings(c["added"]));
                Assert.Equal(0, c["notApplied"].Count);
            }
        }

        [Fact]
        public void TagItem_ReportsTheNamesVpbStoredNotTheCallersSpelling()
        {
            using (var w = World())
            {
                JSONNode c = Call(w, "add_item_tags", Args(Item, "Scenes", "Favourite"))["content"];
                Assert.Equal(new[] { "favourite" }, Strings(c["after"]));
                Assert.Equal(new[] { "favourite" }, Strings(c["added"]));
            }
        }

        [Fact]
        public void UntagItem_ReportsTheStoredNameRemoved()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", "A.Pack.3", "Saves/scene/one.json", "favourite");
                JSONNode c = Call(w, "remove_item_tags", Args(Item, "Scenes", "FAVOURITE"))["content"];
                Assert.Equal(new[] { "favourite" }, Strings(c["removed"]));
            }
        }

        // ---- remove_item_tags -----------------------------------------------------------------------

        [Fact]
        public void UntagItem_RemovesAndReportsNotRemovedForAbsentTags()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", "A.Pack.3", "Saves/scene/one.json", "keep", "drop");
                JSONNode r = Call(w, "remove_item_tags", Args(Item, "Scenes", "drop", "never"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal(new[] { "drop" }, Strings(c["removed"]));
                Assert.Equal(new[] { "keep" }, Strings(c["after"]));
                Assert.Equal("never", c["notRemoved"][0]["tag"].Value);
            }
        }

        // ---- availability ---------------------------------------------------------------------

        [Fact]
        public void Ops_WhenUnavailable_ReturnTypedErrorNamingMissing()
        {
            using (var w = new VamWorld())
            {
                VamMcpBridge.T_SetVpbTagTypes(null, null);
                foreach (var tool in new[] { "list_tags", "get_item_tags", "find_tagged", "add_item_tags", "remove_item_tags" })
                {
                    JSONNode r = Call(w, tool, Args(Item, "Scenes", "x"));
                    Assert.False(r["ok"].AsBool, tool);
                    Assert.Equal("precondition_failed", r["category"].Value);
                    Assert.Contains("VPB.VpbLocalDatabase", r.ToString(""));
                }
            }
        }
    }
}
