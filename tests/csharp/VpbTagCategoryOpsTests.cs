// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
//
// VPB's tag CATEGORIES -- the four wire ops driven through the REAL dispatch and the REAL
// reflection against the VPB-shaped fakes (FakeVpb.cs). Every write must report what a READ-BACK
// shows, never VPB's return value; nothing may be created behind the caller's back; an old VPB
// keeps its tag ops and says which VPB the category ops need.
using System.Collections.Generic;
using SimpleJSON;
using VamMcp.Tests.FakeVpb;
using Xunit;

namespace VamMcp.Tests
{
    public class VpbTagCategoryOpsTests
    {
        static VamWorld World(System.Type db = null)
        {
            var w = new VamWorld();
            Store.Reset();
            VamHookPlugin.Install("Scenes", "Appearance");
            VamMcpBridge.T_SetVpbTagTypes(db ?? typeof(VpbLocalDatabase), typeof(VamHookPlugin));
            VamMcpBridge.T_SetVpbGalleryType(typeof(Gallery));
            return w;
        }

        static JSONNode Call(VamWorld w, string op, JSONClass args = null)
        {
            var payload = new JSONClass();
            payload["tool"] = "vam_adapter_vpb_" + op;
            payload["arguments"] = args ?? new JSONClass();
            return w.Bridge.T_Dispatch(payload, "req-1");
        }

        static JSONClass Create(string name, string color = null)
        {
            var a = new JSONClass();
            if (name != null) a["tagCategory"] = name;
            if (color != null) a["color"] = color;
            return a;
        }

        static JSONClass Assign(string category, params string[] tags)
        {
            var a = new JSONClass();
            if (category != null) a["tagCategory"] = category;
            var arr = new JSONArray();
            foreach (var t in tags) arr.Add(t);
            a["tags"] = arr;
            return a;
        }

        static string[] Strings(JSONNode arr)
        {
            var list = new List<string>();
            foreach (JSONNode n in arr.AsArray) list.Add(n.Value);
            return list.ToArray();
        }

        static JSONNode Row(JSONNode tags, string tag)
        {
            foreach (JSONNode n in tags.AsArray) if (n["tag"].Value == tag) return n;
            throw new Xunit.Sdk.XunitException("no row for " + tag + " in " + tags.ToString(""));
        }

        static void Vocab(params string[] tags)
        {
            foreach (var t in tags) Store.Vocabulary.Add(t);
        }

        // ---- binding ------------------------------------------------------------------------

        [Fact]
        public void Binding_BindsEveryCategoryMember()
        {
            using (World())
            {
                VpbTagCategoryBinding b = VamMcpBridge.T_BindVpbTagCategories();
                Assert.True(b.Available, string.Join(", ", b.Missing.ToArray()));
            }
        }

        [Fact]
        public void OldVpb_CategoryOpsArePreconditionFailedNamingTheVersion_TagOpsWork()
        {
            using (var w = World(typeof(VpbLocalDatabaseNoCategories)))
            {
                foreach (var op in new[] { "list_tag_categories", "create_tag_category",
                    "set_tag_category", "clear_tag_category", "delete_tag_category",
                    "rename_tag_category", "set_tag_category_color", "rename_tag", "delete_tag",
                    "merge_tags" })
                {
                    JSONNode r = Call(w, op, Assign("Group", "red"));
                    Assert.False(r["ok"].AsBool, op + ": " + r.ToString(""));
                    Assert.Equal("precondition_failed", r["category"].Value);
                    Assert.Contains("VPB 0.31", r["error"].Value);
                    Assert.Contains("TryListGalleryUserTagCategories", r["content"]["missing"].ToString(""));
                }
                // The tag store itself is untouched by the category binding's failure.
                JSONNode tags = Call(w, "list_tags");
                Assert.True(tags["ok"].AsBool, tags.ToString(""));
                Assert.Equal(0, Store.CategoryCreateCalls + Store.CategoryAssignCalls);
            }
        }

        // ---- list ---------------------------------------------------------------------------

        [Fact]
        public void List_ReportsIdNameColourAndTheTagsInEach_PlusUncategorized()
        {
            using (var w = World())
            {
                long a = Store.SeedCategory("Group B", "#112233");
                long b = Store.SeedCategory("group a", "#445566");
                Vocab("red", "blue", "green");
                Store.TagCategory["red"] = a;
                Store.TagCategory["blue"] = a;

                JSONNode r = Call(w, "list_tag_categories");
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode cats = r["content"]["tagCategories"];
                Assert.Equal(2, cats.Count);
                // VPB's own order (name, case-insensitive), names in their stored case.
                Assert.Equal("group a", cats[0]["name"].Value);
                Assert.Equal((int)b, cats[0]["id"].AsInt);
                Assert.Equal("#445566", cats[0]["color"].Value);
                Assert.Equal(0, cats[0]["tags"].Count);
                Assert.Equal("Group B", cats[1]["name"].Value);
                Assert.Equal(new[] { "blue", "red" }, Strings(cats[1]["tags"]));
                Assert.Equal(new[] { "green" }, Strings(r["content"]["uncategorized"]));
            }
        }

        [Fact]
        public void List_ATagWhoseCategoryIsGoneIsReportedNotDropped()
        {
            using (var w = World())
            {
                Vocab("red");
                Store.TagCategory["red"] = 77;
                JSONNode c = Call(w, "list_tag_categories")["content"];
                Assert.Equal("red", c["danglingTags"][0]["tag"].Value);
                Assert.Equal(77, c["danglingTags"][0]["categoryId"].AsInt);
            }
        }

        // ---- create -------------------------------------------------------------------------

        [Fact]
        public void Create_WritesThroughVpbAndReportsTheReadBack()
        {
            using (var w = World())
            {
                JSONNode r = Call(w, "create_tag_category", Create("  Group  ", "#A1B2C3"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.True(c["created"].AsBool);
                Assert.Equal("Group", c["tagCategory"]["name"].Value);   // VPB trims; case kept
                Assert.Equal("#A1B2C3", c["tagCategory"]["color"].Value);
                Assert.Equal(1, c["tagCategory"]["id"].AsInt);
                Assert.Equal(0, c["categoriesBefore"].AsInt);
                Assert.Equal(1, c["categoriesAfter"].AsInt);
                Assert.Equal("Group", Store.CategoryName(1));
            }
        }

        [Fact]
        public void Create_WithoutAColourUsesVpbsOwnDefaultNewCategoryColour()
        {
            using (var w = World())
            {
                JSONNode c = Call(w, "create_tag_category", Create("Group"))["content"];
                // GalleryPanel.TagCategoryDefaultNewColor (0.30, 0.42, 0.55) via its ColorToHexRgb.
                Assert.Equal("#4C6B8C", c["tagCategory"]["color"].Value);
            }
        }

        [Fact]
        public void Create_AnExistingNameWritesNothingAndSaysTheColourWasNotChanged()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#111111");
                JSONNode r = Call(w, "create_tag_category", Create("Group", "#222222"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.False(c["created"].AsBool);
                Assert.Equal("#111111", c["tagCategory"]["color"].Value);
                Assert.Equal("#222222", c["colorNotApplied"].Value);
                Assert.Equal(0, Store.CategoryCreateCalls);
            }
        }

        [Fact]
        public void Create_ANameThatDiffersOnlyInCaseIsRefused()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#111111");
                JSONNode r = Call(w, "create_tag_category", Create("GROUP"));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("'Group'", r["error"].Value);
                Assert.Equal(0, Store.CategoryCreateCalls);
                Assert.Single(Store.Categories);
            }
        }

        [Theory]
        [InlineData("red")]
        [InlineData("#12345")]
        [InlineData("#1234567")]
        [InlineData("#GG0000")]
        [InlineData("123456")]
        public void Create_AColourNotRRGGBBIsRefused(string color)
        {
            using (var w = World())
            {
                JSONNode r = Call(w, "create_tag_category", Create("Group", color));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, Store.CategoryCreateCalls);
            }
        }

        [Theory]
        [InlineData(null)]
        [InlineData("   ")]
        [InlineData("two\nlines")]
        public void Create_ANameVpbWouldRefuseIsRefusedFirst(string name)
        {
            using (var w = World())
            {
                JSONNode r = Call(w, "create_tag_category", Create(name));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, Store.CategoryCreateCalls);
            }
        }

        [Fact]
        public void Create_ANameLongerThan64IsRefused()
        {
            using (var w = World())
            {
                JSONNode r = Call(w, "create_tag_category", Create(new string('x', 65)));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("64", r["error"].Value);
            }
        }

        [Fact]
        public void Create_VpbFalseIsAProviderError()
        {
            using (var w = World())
            {
                Store.FailCategoryWrites = true;
                JSONNode r = Call(w, "create_tag_category", Create("Group"));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Empty(Store.Categories);
            }
        }

        [Fact]
        public void Create_AnIdThatDoesNotReadBackIsAnError_NotASuccess()
        {
            using (var w = World())
            {
                Store.CreateReturnsUnknownId = true;
                JSONNode r = Call(w, "create_tag_category", Create("Group"));
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("read back", r["error"].Value);
            }
        }

        // ---- set / clear --------------------------------------------------------------------

        [Fact]
        public void Set_AssignsThroughVpbsBatchAndReportsBeforeAndAfterFromAReadBack()
        {
            using (var w = World())
            {
                long old = Store.SeedCategory("Old", "#000000");
                long target = Store.SeedCategory("Group", "#111111");
                Vocab("red", "blue");
                Store.TagCategory["red"] = old;

                JSONNode r = Call(w, "set_tag_category", Assign("Group", "Red", "blue"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal(1, Store.CategoryAssignCalls);           // ONE batch call
                Assert.Equal(target, Store.LastAssignedCategoryId);
                Assert.Equal("Group", c["tagCategory"]["name"].Value);
                Assert.Equal("Old", Row(c["tags"], "red")["before"].Value);   // VPB's stored name
                Assert.Equal("Group", Row(c["tags"], "red")["after"].Value);
                Assert.Equal("", Row(c["tags"], "blue")["before"].Value);
                Assert.Equal("Group", Row(c["tags"], "blue")["after"].Value);
                Assert.Equal(new[] { "blue", "red" }, Strings(c["changed"]));
                Assert.Equal(0, c["notApplied"].Count);
                Assert.True(c["complete"].AsBool);
            }
        }

        [Fact]
        public void Set_ATagAlreadyThereIsNotReportedChanged()
        {
            using (var w = World())
            {
                long g = Store.SeedCategory("Group", "#111111");
                Vocab("red");
                Store.TagCategory["red"] = g;
                JSONNode c = Call(w, "set_tag_category", Assign("Group", "red"))["content"];
                Assert.Equal(0, c["changed"].Count);
                Assert.True(c["complete"].AsBool);
            }
        }

        [Fact]
        public void Set_AnUnknownTagIsRefusedAndNothingIsWritten_VpbWouldCreateIt()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#111111");
                Vocab("red");
                JSONNode r = Call(w, "set_tag_category", Assign("Group", "red", "brandnew"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("brandnew", r["error"].Value);
                Assert.Equal(0, Store.CategoryAssignCalls);
                Assert.DoesNotContain("brandnew", Store.Vocabulary);
                Assert.Empty(Store.TagCategory);
            }
        }

        [Fact]
        public void Set_TheCategoryMustMatchExactly_CaseIncluded()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#111111");
                Vocab("red");
                JSONNode r = Call(w, "set_tag_category", Assign("group", "red"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("Group", r["error"].Value);   // the valid names are listed
                Assert.Equal(0, Store.CategoryAssignCalls);
            }
        }

        [Fact]
        public void Set_ATagVpbSilentlyDidNotMoveIsNotAppliedAndIncomplete()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#111111");
                Vocab("red", "blue");
                Store.SilentlyDropCategoryTag = "blue";
                JSONNode r = Call(w, "set_tag_category", Assign("Group", "red", "blue"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal(new[] { "red" }, Strings(c["changed"]));
                Assert.Equal("blue", c["notApplied"][0]["tag"].Value);
                Assert.False(string.IsNullOrEmpty(c["notApplied"][0]["reason"].Value));
                Assert.False(c["complete"].AsBool);
            }
        }

        [Fact]
        public void Set_VpbFalseIsAnErrorCarryingTheReadBack()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#111111");
                Vocab("red");
                Store.FailCategoryWrites = true;
                JSONNode r = Call(w, "set_tag_category", Assign("Group", "red"));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Equal("", Row(r["content"]["tags"], "red")["after"].Value);
            }
        }

        [Fact]
        public void Set_TagCountOutside1To8IsRefused()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#111111");
                Assert.Equal("bad_request", Call(w, "set_tag_category", Assign("Group"))["category"].Value);
                var nine = new string[9];
                for (int i = 0; i < 9; i++) { nine[i] = "t" + i; Vocab(nine[i]); }
                Assert.Equal("bad_request", Call(w, "set_tag_category", Assign("Group", nine))["category"].Value);
                Assert.Equal(0, Store.CategoryAssignCalls);
            }
        }

        [Fact]
        public void Clear_RemovesTheCategoryWithANegativeIdAndReadsBack()
        {
            using (var w = World())
            {
                long g = Store.SeedCategory("Group", "#111111");
                Vocab("red", "blue");
                Store.TagCategory["red"] = g;
                JSONNode r = Call(w, "clear_tag_category", Assign(null, "red", "blue"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(Store.LastAssignedCategoryId < 0);
                JSONNode c = r["content"];
                Assert.Equal("Group", Row(c["tags"], "red")["before"].Value);
                Assert.Equal("", Row(c["tags"], "red")["after"].Value);
                Assert.Equal(new[] { "red" }, Strings(c["changed"]));   // blue had none
                Assert.True(c["complete"].AsBool);
                Assert.Empty(Store.TagCategory);
            }
        }

        [Fact]
        public void Clear_AnUnknownTagIsRefused()
        {
            using (var w = World())
            {
                JSONNode r = Call(w, "clear_tag_category", Assign(null, "ghost"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, Store.CategoryAssignCalls);
                Assert.Empty(Store.Vocabulary);
            }
        }

        // ---- what VPB's lookup and the read-back say --------------------------------------------

        // VPB finds a tag with `name=?` (a BINARY compare) after lowercasing the request. A stored
        // name that is not lowercase therefore does not match, and VPB would create a lowercase
        // twin -- so the guard must compare the normalised name ordinally, too.
        [Fact]
        public void Set_ANonLowercaseStoredTagIsUnknownToVpbsLookup_SoNothingIsWritten()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#111111");
                Vocab("Mixed");
                foreach (var asked in new[] { "Mixed", "mixed" })
                {
                    JSONNode r = Call(w, "set_tag_category", Assign("Group", asked));
                    Assert.Equal("bad_request", r["category"].Value);
                }
                Assert.Equal(0, Store.CategoryAssignCalls);
                Assert.Equal(new[] { "Mixed" }, Store.Vocabulary.ToArray());   // no lowercase twin
            }
        }

        // A write that landed but cannot be read back is not a plain failure.
        [Fact]
        public void Set_AReadBackThatFailsAfterTheWriteSaysItMayHaveLanded_AndRefreshes()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                Store.SeedCategory("Group", "#111111");
                Vocab("red");
                Store.BreakCategoryReadsAfterWrite = true;
                JSONNode r = Call(w, "set_tag_category", Assign("Group", "red"));
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("may have", r["error"].Value);
                Assert.Contains("categories", r["error"].Value);   // where to check it
                Assert.Equal(1, r["content"]["gallery"]["refreshedPanels"].AsInt);
                Assert.Equal(1, g.Panels[0].Refreshes);
                Assert.Equal(1, Store.CategoryAssignCalls);
            }
        }

        [Fact]
        public void Create_AReadBackThatFailsAfterTheWriteSaysItMayHaveLanded_AndRefreshes()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                Store.BreakCategoryReadsAfterWrite = true;
                JSONNode r = Call(w, "create_tag_category", Create("Group"));
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("may have", r["error"].Value);
                Assert.Contains("categories", r["error"].Value);
                Assert.Equal(1, g.Panels[0].Refreshes);
            }
        }

        [Fact]
        public void Create_AnUnreadableIdSaysTheWriteMayHaveLanded_AndRefreshes()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                Store.CreateReturnsId = -1;   // VPB said true but its id lookup found nothing
                JSONNode r = Call(w, "create_tag_category", Create("Group"));
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("may have", r["error"].Value);
                Assert.Equal(1, g.Panels[0].Refreshes);
            }
        }

        // `created` comes from the read-back, never from VPB's bool.
        [Fact]
        public void Create_AnIdThatWasAlreadyThereBeforeIsNotReportedCreated()
        {
            using (var w = World())
            {
                long other = Store.SeedCategory("Other", "#222222");
                Store.CreateReturnsId = other;   // true, with an id that existed before the call
                JSONNode r = Call(w, "create_tag_category", Create("Group"));
                Assert.False(r["content"]["created"].AsBool, r.ToString(""));
                Assert.False(r["ok"].AsBool);   // and it reads back as another category
                Assert.Contains("'Other'", r["error"].Value);
            }
        }

        // A retyped Name or Color is a binding failure, not a silent "".
        [Fact]
        public void ARetypedRowFieldIsPreconditionFailed_NotSilentEmptyNames()
        {
            using (var w = World(typeof(VpbLocalDatabaseRetypedRow)))
            {
                JSONNode r = Call(w, "list_tag_categories");
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("GalleryUserTagCategoryInfo", r["content"]["missing"].ToString(""));
            }
        }

        // Set never turns into a clear, whatever id a category reads back with.
        [Fact]
        public void Set_ACategoryWithANegativeIdIsRefused_SetNeverClears()
        {
            using (var w = World())
            {
                Store.NextCategoryId = -5;
                Store.SeedCategory("Group", "#111111");
                Vocab("red");
                Store.TagCategory["red"] = 3;
                JSONNode r = Call(w, "set_tag_category", Assign("Group", "red"));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Equal(0, Store.CategoryAssignCalls);
                Assert.Equal(3, Store.TagCategory["red"]);
            }
        }

        // ---- delete ---------------------------------------------------------------------------

        static JSONClass Named(string category)
        {
            var a = new JSONClass();
            if (category != null) a["tagCategory"] = category;
            return a;
        }

        [Fact]
        public void Delete_RemovesTheCategoryAndClearsItsTags_ReportingWhatToRebuildFrom()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                long gone = Store.SeedCategory("Group", "#112233");
                long kept = Store.SeedCategory("Other", "#445566");
                Vocab("red", "blue", "green");
                Store.TagCategory["red"] = gone;
                Store.TagCategory["blue"] = gone;
                Store.TagCategory["green"] = kept;

                JSONNode r = Call(w, "delete_tag_category", Named("Group"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal("Group", c["deleted"]["name"].Value);
                Assert.Equal("#112233", c["deleted"]["color"].Value);
                Assert.Equal((int)gone, c["deleted"]["id"].AsInt);
                Assert.Equal(new[] { "blue", "red" }, Strings(c["tagsCleared"]));   // read BEFORE
                Assert.Equal(0, c["notCleared"].Count);
                Assert.True(c["complete"].AsBool);
                Assert.False(string.IsNullOrEmpty(c["rebuild"].Value));
                Assert.Equal(1, c["gallery"]["refreshedPanels"].AsInt);
                // The store: the row is gone, its tags have none, the other category is untouched.
                Assert.Null(Store.CategoryName(gone));
                Assert.False(Store.TagCategory.ContainsKey("red"));
                Assert.Equal(kept, Store.TagCategory["green"]);
                Assert.Equal(1, Store.CategoryDeleteCalls);
                Assert.Equal(1, g.Panels[0].Refreshes);
            }
        }

        [Theory]
        [InlineData("group")]   // case matters, as VPB stores it
        [InlineData("Nope")]
        [InlineData(null)]
        public void Delete_TheCategoryMustExistSpelledExactly_NothingDeleted(string name)
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#112233");
                JSONNode r = Call(w, "delete_tag_category", Named(name));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, Store.CategoryDeleteCalls);
                Assert.Single(Store.Categories);
            }
        }

        [Fact]
        public void Delete_VpbFalseIsAnErrorCarryingTheReadBack()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                Store.SeedCategory("Group", "#112233");
                Store.FailCategoryWrites = true;
                JSONNode r = Call(w, "delete_tag_category", Named("Group"));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("provider_error", r["category"].Value);
                Assert.True(r["content"]["stillListed"].AsBool, r.ToString(""));
                // VPB's own failure is said as such (not as a lying "deleted, but still listed"),
                // and nothing changed, so VPB's gallery is not refreshed.
                Assert.Contains("reported failure", r["error"].Value);
                Assert.Equal(0, g.Panels[0].Refreshes);
            }
        }

        [Fact]
        public void Delete_ACategoryThatStillReadsBackIsAnError_NotASuccess()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#112233");
                Store.DeleteKeepsRow = true;
                JSONNode r = Call(w, "delete_tag_category", Named("Group"));
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("still", r["error"].Value);
            }
        }

        [Fact]
        public void Delete_ATagStillPointingAtItIsNotCleared_AndIncomplete()
        {
            using (var w = World())
            {
                long gone = Store.SeedCategory("Group", "#112233");
                Vocab("red", "blue");
                Store.TagCategory["red"] = gone;
                Store.TagCategory["blue"] = gone;
                Store.DeleteKeepsTag = "blue";
                JSONNode r = Call(w, "delete_tag_category", Named("Group"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal("blue", c["notCleared"][0].Value);
                Assert.False(c["complete"].AsBool);
            }
        }

        [Fact]
        public void Delete_AReadBackThatFailsAfterwardsSaysItMayHaveLanded_AndRefreshes()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                Store.SeedCategory("Group", "#112233");
                Store.BreakCategoryReadsAfterWrite = true;
                JSONNode r = Call(w, "delete_tag_category", Named("Group"));
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Contains("may have", r["error"].Value);
                Assert.Equal("Group", r["content"]["deleted"]["name"].Value);   // what it was
                Assert.Equal(1, g.Panels[0].Refreshes);
            }
        }

        [Fact]
        public void Delete_ACategoryWithANegativeIdIsRefused()
        {
            using (var w = World())
            {
                Store.NextCategoryId = -5;
                Store.SeedCategory("Group", "#112233");
                JSONNode r = Call(w, "delete_tag_category", Named("Group"));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Equal(0, Store.CategoryDeleteCalls);
            }
        }

        [Fact]
        public void AVpbWithoutDelete_RefusesOnlyDelete_TheOtherCategoryModesWork()
        {
            using (var w = World(typeof(VpbLocalDatabaseNoDelete)))
            {
                Store.SeedCategory("Group", "#112233");
                JSONNode r = Call(w, "delete_tag_category", Named("Group"));
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("TryDeleteGalleryUserTagCategory", r["content"]["missing"].ToString(""));
                Assert.True(Call(w, "list_tag_categories")["ok"].AsBool);
                Assert.True(Call(w, "create_tag_category", Create("Another"))["ok"].AsBool);
                Assert.Equal(2, Store.Categories.Count);
            }
        }

        // ---- tag rename / delete / merge, category rename / recolour ----------------------------

        const string Pkg = "A.Pack.3", Path1 = "Saves/scene/one.json", Path2 = "Saves/scene/two.json";

        static JSONClass A(params string[] kv)
        {
            var a = new JSONClass();
            for (int i = 0; i + 1 < kv.Length; i += 2) a[kv[i]] = kv[i + 1];
            return a;
        }

        static JSONClass WithTags(JSONClass a, params string[] tags)
        {
            var arr = new JSONArray();
            foreach (var t in tags) arr.Add(t);
            a["tags"] = arr;
            return a;
        }

        static JSONNode ByKey(JSONNode arr, string key, string value)
        {
            foreach (JSONNode n in arr.AsArray) if (n[key].Value == value) return n;
            throw new Xunit.Sdk.XunitException("no " + key + "=" + value + " in " + arr.ToString(""));
        }

        [Fact]
        public void RenameTag_RenamesTheTagAndItsChildren_KeepingEachCategory_ReadBack()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                long cat = Store.SeedCategory("Group", "#111111");
                Store.Seed("Scenes", Pkg, Path1, "pose", "pose standing", "poser");
                Store.Seed("Scenes", Pkg, Path2, "pose");
                Store.TagCategory["pose"] = cat;
                Store.TagCategory["pose standing"] = cat;

                JSONNode r = Call(w, "rename_tag", A("tag", "Pose", "newName", "Stance"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal(2, c["renamed"].Count);   // "poser" is not a child: no space after
                JSONNode top = ByKey(c["renamed"], "from", "pose");
                Assert.Equal("stance", top["to"].Value);
                Assert.Equal(2, top["items"].AsInt);
                Assert.Equal("Group", top["tagCategory"].Value);
                Assert.Equal("stance standing", ByKey(c["renamed"], "from", "pose standing")["to"].Value);
                Assert.True(c["complete"].AsBool);
                // VPB's new rows had no category; the bridge put each back.
                Assert.Equal(cat, Store.TagCategory["stance"]);
                Assert.Equal(cat, Store.TagCategory["stance standing"]);
                Assert.Contains("poser", Store.Vocabulary);
                Assert.DoesNotContain("pose", Store.Vocabulary);
                Assert.Equal(1, g.Panels[0].Refreshes);
            }
        }

        [Fact]
        public void RenameTag_OntoAnExistingTagIsAMerge_RefusedNothingChanged()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "pose", "stance");
                JSONNode r = Call(w, "rename_tag", A("tag", "pose", "newName", "stance"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("merge_tags", r["error"].Value);
                Assert.DoesNotContain("vam_adapter_vpb_", r["error"].Value);  // the hub names it
                Assert.Equal(0, Store.TagAdminCalls);
                Assert.Contains("pose", Store.Vocabulary);
            }
        }

        [Theory]
        [InlineData("ghost", "x")]   // not a tag
        [InlineData("pose", "POSE")] // the same name
        [InlineData("pose", "")]
        [InlineData("pose", "two\nlines")]
        public void RenameTag_BadNamesAreRefusedFirst(string tag, string newName)
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "pose");
                JSONNode r = Call(w, "rename_tag", A("tag", tag, "newName", newName));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, Store.TagAdminCalls);
            }
        }

        [Fact]
        public void DeleteTag_PurgesIt_ReturningItsCategoryAndItemsToRebuildFrom()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                long cat = Store.SeedCategory("Group", "#111111");
                Store.Seed("Scenes", Pkg, Path1, "pose", "keep");
                Store.Seed("Appearance", Pkg, Path2, "pose");
                Store.TagCategory["pose"] = cat;

                JSONNode r = Call(w, "delete_tag", A("tag", "Pose"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal("pose", c["tag"].Value);
                Assert.Equal("Group", c["tagCategory"]["name"].Value);
                Assert.Equal("#111111", c["tagCategory"]["color"].Value);
                Assert.Equal(2, c["itemsTotal"].AsInt);
                Assert.Equal(0, c["itemsOmitted"].AsInt);
                Assert.Equal(Pkg + ":/" + Path1, ByKey(c["items"], "category", "Scenes")["item"].Value);
                Assert.Equal(2, c["itemLinksRemoved"].AsInt);
                Assert.False(c["stillListed"].AsBool);
                Assert.Equal(0, c["linksLeft"].AsInt);
                Assert.True(c["complete"].AsBool);
                Assert.False(string.IsNullOrEmpty(c["rebuild"].Value));
                Assert.DoesNotContain("pose", Store.Vocabulary);
                Assert.Contains("keep", Store.Rows[Store.Key("Scenes", Pkg, Path1)]);
                Assert.Equal(1, g.Panels[0].Refreshes);
            }
        }

        [Fact]
        public void DeleteTag_TheRebuildItemsAreCappedAt200_WithTheTotal()
        {
            using (var w = World())
            {
                for (int i = 0; i < 205; i++) Store.Seed("Scenes", Pkg, "Saves/scene/s" + i + ".json", "pose");
                JSONNode c = Call(w, "delete_tag", A("tag", "pose"))["content"];
                Assert.Equal(200, c["items"].Count);
                Assert.Equal(205, c["itemsTotal"].AsInt);
                Assert.Equal(5, c["itemsOmitted"].AsInt);
            }
        }

        [Fact]
        public void DeleteTag_AnUnknownTagIsRefused_AndAStillListedTagIsAnError()
        {
            using (var w = World())
            {
                Assert.Equal("bad_request", Call(w, "delete_tag", A("tag", "ghost"))["category"].Value);
                Assert.Equal(0, Store.TagAdminCalls);
                Store.Seed("Scenes", Pkg, Path1, "pose");
                Store.DeleteKeepsTag = "pose";
                JSONNode r = Call(w, "delete_tag", A("tag", "pose"));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.True(r["content"]["stillListed"].AsBool);
            }
        }

        [Fact]
        public void DeleteTag_VpbFalseIsAnError_NoRefresh()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                Store.Seed("Scenes", Pkg, Path1, "pose");
                Store.FailCategoryWrites = true;
                JSONNode r = Call(w, "delete_tag", A("tag", "pose"));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("reported failure", r["error"].Value);
                Assert.Equal(0, g.Panels[0].Refreshes);
            }
        }

        [Fact]
        public void MergeTags_MovesSourcesIntoTheTarget_TargetKeepsItsCategory_SourcesReported()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                long a = Store.SeedCategory("Alpha", "#111111");
                long b = Store.SeedCategory("Beta", "#222222");
                Store.Seed("Scenes", Pkg, Path1, "stand", "standing");
                Store.Seed("Scenes", Pkg, Path2, "upright");
                Store.TagCategory["standing"] = a;
                Store.TagCategory["upright"] = b;
                Store.TagCategory["stand"] = b;

                JSONNode r = Call(w, "merge_tags", WithTags(A("into", "Stand"), "standing", "upright"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal("stand", c["into"].Value);
                Assert.True(c["intoExisted"].AsBool);
                Assert.Equal("Beta", c["intoTagCategory"]["name"].Value);   // the target keeps its own
                JSONNode standing = ByKey(c["sources"], "tag", "standing");
                Assert.Equal("Alpha", standing["tagCategory"]["name"].Value);   // reported, now lost
                Assert.Equal(1, standing["itemsTotal"].AsInt);
                Assert.Equal(0, c["notRemoved"].Count);
                Assert.True(c["complete"].AsBool);
                Assert.Equal(2, c["intoItemsAfter"].AsInt);
                Assert.DoesNotContain("standing", Store.Vocabulary);
                Assert.Equal(b, Store.TagCategory["stand"]);
                Assert.Equal(1, g.Panels[0].Refreshes);
            }
        }

        [Fact]
        public void MergeTags_IntoANewNameCreatesIt_AndAnUnknownSourceIsRefused()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "stand");
                Assert.Equal("bad_request",
                    Call(w, "merge_tags", WithTags(A("into", "x"), "stand", "ghost"))["category"].Value);
                Assert.Equal(0, Store.TagAdminCalls);
                JSONNode c = Call(w, "merge_tags", WithTags(A("into", "Upright"), "stand"))["content"];
                Assert.False(c["intoExisted"].AsBool);
                Assert.Contains("upright", Store.Vocabulary);
            }
        }

        [Fact]
        public void MergeTags_ASourceVpbLeftBehindIsNotRemoved_Incomplete()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "stand", "standing", "upright");
                Store.DeleteKeepsTag = "upright";
                JSONNode c = Call(w, "merge_tags", WithTags(A("into", "stand"), "standing", "upright"))["content"];
                Assert.Equal("upright", c["notRemoved"][0].Value);
                Assert.False(c["complete"].AsBool);
            }
        }

        [Fact]
        public void RenameTagCategory_ReadsBackByIdAndRefusesACollision()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                long id = Store.SeedCategory("Group", "#111111");
                Store.SeedCategory("Other", "#222222");
                JSONNode r = Call(w, "rename_tag_category", A("tagCategory", "Group", "newName", " Poses "));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Group", r["content"]["before"].Value);
                Assert.Equal("Poses", r["content"]["after"].Value);
                Assert.Equal("Poses", Store.CategoryName(id));
                Assert.Equal(1, g.Panels[0].Refreshes);
                foreach (var clash in new[] { "Other", "OTHER", "Poses" })
                    Assert.Equal("bad_request",
                        Call(w, "rename_tag_category", A("tagCategory", "Poses", "newName", clash))["category"].Value);
                // A case change of its own name is allowed.
                Assert.True(Call(w, "rename_tag_category", A("tagCategory", "Poses", "newName", "POSES"))["ok"].AsBool);
            }
        }

        [Fact]
        public void RenameTagCategory_AWriteThatDoesNotReadBackIsAnError()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#111111");
                Store.RenameIgnored = true;
                JSONNode r = Call(w, "rename_tag_category", A("tagCategory", "Group", "newName", "Poses"));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("reads back", r["error"].Value);
            }
        }

        [Fact]
        public void SetTagCategoryColor_ReadsBackBeforeAndAfter()
        {
            using (var w = World())
            {
                long id = Store.SeedCategory("Group", "#111111");
                JSONNode r = Call(w, "set_tag_category_color", A("tagCategory", "Group", "color", "#ABCDEF"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("#111111", r["content"]["before"].Value);
                Assert.Equal("#ABCDEF", r["content"]["after"].Value);
                Assert.Equal("bad_request",
                    Call(w, "set_tag_category_color", A("tagCategory", "Group", "color", "blue"))["category"].Value);
                Assert.Equal("bad_request",
                    Call(w, "set_tag_category_color", A("tagCategory", "Group"))["category"].Value);
                Store.RenameIgnored = true;
                Assert.Equal("provider_error",
                    Call(w, "set_tag_category_color", A("tagCategory", "Group", "color", "#000000"))["category"].Value);
            }
        }

        [Fact]
        public void AVpbWithoutTheTagAdminCalls_RefusesOnlyThoseModes()
        {
            using (var w = World(typeof(VpbLocalDatabaseNoDelete)))
            {
                Store.Seed("Scenes", Pkg, Path1, "pose");
                Store.SeedCategory("Group", "#111111");
                foreach (var call in new[] {
                    new KeyValuePair<string, JSONClass>("rename_tag", A("tag", "pose", "newName", "x")),
                    new KeyValuePair<string, JSONClass>("delete_tag", A("tag", "pose")),
                    new KeyValuePair<string, JSONClass>("merge_tags", WithTags(A("into", "x"), "pose")),
                    new KeyValuePair<string, JSONClass>("rename_tag_category", A("tagCategory", "Group", "newName", "x")),
                    new KeyValuePair<string, JSONClass>("set_tag_category_color", A("tagCategory", "Group", "color", "#000000")),
                })
                {
                    JSONNode r = Call(w, call.Key, call.Value);
                    Assert.Equal("precondition_failed", r["category"].Value);
                    Assert.Contains("Try", r["content"]["missing"].ToString(""));
                }
                Assert.True(Call(w, "list_tag_categories")["ok"].AsBool);
            }
        }

        // ---- what a tag-wide write must not hide ------------------------------------------

        // VPB 0.32.688's preview fails whenever a FREE target precedes another target (it resets
        // its statement only on a hit), so a bridge that relied on it could not rename a tag with a
        // "<tag> ..." child.
        [Fact]
        public void RenameTag_ATagWithAChild_Renames_DespiteVpbsPreviewDefect()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "red", "red dress");
                JSONNode r = Call(w, "rename_tag", A("tag", "red", "newName", "crimson"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(2, r["content"]["renamed"].Count);
                Assert.Contains("crimson dress", Store.Vocabulary);
                Assert.DoesNotContain("red", Store.Vocabulary);
            }
        }

        [Fact]
        public void RenameTag_AChildThatWouldLandOnAnExistingTagIsAMerge_Refused()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "red", "red dress", "crimson dress");
                JSONNode r = Call(w, "rename_tag", A("tag", "red", "newName", "crimson"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("merge_tags", r["error"].Value);
                Assert.Equal(0, Store.TagAdminCalls);
            }
        }

        // Renaming back must undo it -- not also sweep up an existing "<newName> ..." tag.
        [Fact]
        public void RenameTag_RefusedWhenRenamingBackWouldAlsoCatchAnotherTag()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "a", "b y");
                JSONNode r = Call(w, "rename_tag", A("tag", "a", "newName", "b"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("'b y'", r["error"].Value);
                Assert.Equal(0, Store.TagAdminCalls);
                Assert.Contains("a", Store.Vocabulary);
            }
        }

        // The merge's rebuild needs the items the TARGET carried before.
        [Fact]
        public void MergeTags_ReportsTheItemsTheTargetCarriedBefore()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "standing");
                Store.Seed("Scenes", Pkg, Path2, "stand");
                JSONNode c = Call(w, "merge_tags", WithTags(A("into", "stand"), "standing"))["content"];
                Assert.Equal(1, c["intoBefore"]["itemsTotal"].AsInt);
                Assert.Equal(Pkg + ":/" + Path2, c["intoBefore"]["items"][0]["item"].Value);
            }
        }

        // `complete` checks that every source item carries the target after the merge.
        [Fact]
        public void MergeTags_SourceItemsThatDidNotReachTheTargetMakeItIncomplete()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "standing", "stand");
                Store.Seed("Scenes", Pkg, Path2, "upright");
                Store.MergeDropsLinks = true;
                JSONNode c = Call(w, "merge_tags", WithTags(A("into", "stand"), "upright"))["content"];
                Assert.Equal(1, c["itemsNotMoved"].AsInt);
                Assert.False(c["complete"].AsBool);
                // VPB's count agrees here (it claims the link moved): only the read-back catches it.
                Assert.True(c["vpbCountAgrees"].AsBool);
            }
        }

        // vpbCountAgrees: VPB's own link count is checked against the links read before, not echoed.
        [Fact]
        public void DeleteRenameAndMerge_ReportWhenVpbsLinkCountDisagrees()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "pose", "stand", "sit");
                Store.Seed("Scenes", Pkg, Path2, "seated");
                Store.MiscountLinks = true;
                Assert.False(Call(w, "delete_tag", A("tag", "pose"))["content"]["vpbCountAgrees"].AsBool);
                Assert.False(Call(w, "rename_tag", A("tag", "stand", "newName", "upright"))["content"]["vpbCountAgrees"].AsBool);
                Assert.False(Call(w, "merge_tags", WithTags(A("into", "sit"), "seated"))["content"]["vpbCountAgrees"].AsBool);
            }
        }

        // A renamed tag that carries fewer items than before is NOT renamed, though its new row exists.
        [Fact]
        public void RenameTag_ATagThatLostItemLinksIsNotRenamed_Incomplete()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "stand");
                Store.Seed("Scenes", Pkg, Path2, "stand");
                Store.RenameDropsLinks = true;
                JSONNode c = Call(w, "rename_tag", A("tag", "stand", "newName", "upright"))["content"];
                Assert.Equal(new[] { "stand" }, Strings(c["notRenamed"]));
                Assert.False(c["complete"].AsBool);
                Assert.Equal(2, ByKey(c["renamed"], "from", "stand")["items"].AsInt);
                Assert.Equal(1, ByKey(c["renamed"], "from", "stand")["itemsAfter"].AsInt);
            }
        }

        // The WHOLE link table -- a pseudo-category row and a loose file are counted, flagged as
        // not rebuildable with add_tags, and checked against VPB's own count.
        [Fact]
        public void DeleteTag_SeesEveryLink_FlaggingWhatAddTagsCannotRebuild()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "pose");
                Store.Seed("ALL VAR", Pkg, Path2, "pose");
                Store.Seed("Scenes", "__local__", "Saves/scene/loose.json", "pose");
                JSONNode c = Call(w, "delete_tag", A("tag", "pose"))["content"];
                Assert.Equal(3, c["itemsTotal"].AsInt);
                Assert.Equal(2, c["itemsNotRestorable"].AsInt);
                Assert.Equal(3, c["itemLinksRemoved"].AsInt);
                Assert.True(c["vpbCountAgrees"].AsBool);
                // A loose file is named by its path (add_tags takes package items only), a row in a
                // category add_tags does not offer keeps its category; both say why.
                Assert.False(string.IsNullOrEmpty(ByKey(c["items"], "item", "Saves/scene/loose.json")["note"].Value));
                Assert.False(string.IsNullOrEmpty(ByKey(c["items"], "category", "ALL VAR")["note"].Value));
                Assert.True(string.IsNullOrEmpty(ByKey(c["items"], "item", Pkg + ":/" + Path1)["note"].Value));
                Assert.Equal(0, c["linksLeft"].AsInt);
            }
        }

        // An old colour VPB accepts but this mode cannot set is said, not advertised as an undo.
        [Fact]
        public void SetTagCategoryColor_AnOldColourThatIsNotRRGGBB_SaysHowToRestoreIt()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "teal");
                JSONNode c = Call(w, "set_tag_category_color", A("tagCategory", "Group", "color", "#112233"))["content"];
                Assert.Contains("Tag Editor", c["undo"].Value);
                Assert.DoesNotContain("color 'teal'", c["undo"].Value);
            }
        }

        // The create note points at the mode that recolours.
        [Fact]
        public void CreateTagCategory_AnExistingNameSaysWhichModeRecolours()
        {
            using (var w = World())
            {
                Store.SeedCategory("Group", "#111111");
                JSONNode c = Call(w, "create_tag_category", Create("Group", "#222222"))["content"];
                Assert.Contains("set_tag_category_color", c["note"].Value);
            }
        }

        // A tag-wide write runs VPB's own tag refresh (InvalidateTags, then
        // RefreshFilesThenUpdateTabs(true), then AfterTagCategoryChange) and reports a panel that
        // filters on a name that is gone.
        [Fact]
        public void ATagWideWriteRunsVpbsTagRefresh_AndReportsStaleFilters()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(2);
                g.Panels[0].Filter("pose");
                Store.Seed("Scenes", Pkg, Path1, "pose");
                JSONNode c = Call(w, "delete_tag", A("tag", "pose"))["content"];
                foreach (var p in g.Panels)
                {
                    Assert.Equal(1, p.TagInvalidations);
                    Assert.Equal(1, p.FileRefreshes);
                    Assert.True(p.LastKeepScroll);
                    Assert.Equal(1, p.Refreshes);
                }
                JSONNode stale = c["gallery"]["staleFilters"];
                Assert.Equal(1, stale.Count);
                Assert.Equal(0, stale[0]["panel"].AsInt);
                Assert.Equal(new[] { "pose" }, Strings(stale[0]["tags"]));
            }
        }

        // VPB's RefreshFiles stops the panel's loading and restarts it with StartCoroutine, which
        // Unity refuses on an inactive panel -- so a hidden panel gets no tag refresh (VPB's own
        // handlers refresh only the active one); it is counted, and the category refresh runs on it
        // all the same.
        [Fact]
        public void ATagWideWriteSkipsTheTagRefreshOnAnInactivePanel()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(3);
                g.Panels[1].gameObject.SetActive(false);
                g.Panels[2].enabled = false;
                Store.Seed("Scenes", Pkg, Path1, "pose");
                JSONNode c = Call(w, "delete_tag", A("tag", "pose"))["content"];
                Assert.Equal(1, g.Panels[0].TagInvalidations);
                Assert.Equal(1, g.Panels[0].FileRefreshes);
                for (int i = 1; i < 3; i++)
                {
                    Assert.Equal(0, g.Panels[i].TagInvalidations);
                    Assert.Equal(0, g.Panels[i].FileRefreshes);
                    Assert.Equal(1, g.Panels[i].Refreshes);
                }
                Assert.Equal(2, c["gallery"]["skippedInactivePanels"].AsInt);
                Assert.Equal(3, c["gallery"]["refreshedPanels"].AsInt);
                Assert.Equal(0, c["gallery"]["failedPanels"].AsInt);
            }
        }

        // The rename-back check looks at the tags left AFTER the rename: a "<newName> ..." tag that
        // is itself renamed away is no obstacle, since renaming back maps every target back
        // exactly.
        [Fact]
        public void RenameTag_ATagSweptOnlyByItsOwnRenameIsAllowed_AndRenamingBackUndoesIt()
        {
            using (var w = World())
            {
                Store.Seed("Scenes", Pkg, Path1, "a");
                Store.Seed("Scenes", Pkg, Path2, "a b y");
                JSONNode c = Call(w, "rename_tag", A("tag", "a", "newName", "a b"));
                Assert.True(c["ok"].AsBool, c.ToString());
                Assert.True(c["content"]["complete"].AsBool);
                Assert.Contains("a b b y", Store.Vocabulary);
                JSONNode back = Call(w, "rename_tag", A("tag", "a b", "newName", "a"));
                Assert.True(back["content"]["complete"].AsBool, back.ToString());
                var after = new List<string>(Store.Vocabulary);
                after.Sort(System.StringComparer.Ordinal);
                Assert.Equal(new[] { "a", "a b y" }, after.ToArray());
            }
        }

        [Fact]
        public void ACategoryWriteRunsOnlyTheCategoryRefresh()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                Call(w, "create_tag_category", Create("Group"));
                Assert.Equal(1, g.Panels[0].Refreshes);
                Assert.Equal(0, g.Panels[0].TagInvalidations);
                Assert.Equal(0, g.Panels[0].FileRefreshes);
            }
        }

        // ---- VPB's own gallery refresh --------------------------------------------------------

        [Fact]
        public void EveryWriteRunsVpbsOwnRefreshOnEachOpenPanel()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(2);
                Vocab("red");
                JSONNode c = Call(w, "create_tag_category", Create("Group"))["content"];
                Assert.Equal(2, c["gallery"]["refreshedPanels"].AsInt);
                Call(w, "set_tag_category", Assign("Group", "red"));
                Call(w, "clear_tag_category", Assign(null, "red"));
                Assert.Equal(3, g.Panels[0].Refreshes);
                Assert.Equal(3, g.Panels[1].Refreshes);
            }
        }

        [Fact]
        public void TheReadsAndARefusalRefreshNothing()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                Call(w, "list_tag_categories");
                Call(w, "set_tag_category", Assign("Nope", "red"));
                Assert.Equal(0, g.Panels[0].Refreshes);
            }
        }

        [Fact]
        public void APanelWhoseRefreshThrowsIsCountedApart_TheWriteStands()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(2, oneThrows: true);
                JSONNode r = Call(w, "create_tag_category", Create("Group"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["gallery"]["refreshedPanels"].AsInt);
                Assert.Equal(1, r["content"]["gallery"]["failedPanels"].AsInt);
                Assert.Equal(1, g.Panels[0].Refreshes);
            }
        }

        [Fact]
        public void NoGalleryIsReported_TheWriteHappens()
        {
            using (var w = World())
            {
                VamMcpBridge.T_SetVpbGalleryType(null);
                JSONNode r = Call(w, "create_tag_category", Create("Group"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["gallery"]["refreshedPanels"].AsInt);
                Assert.False(string.IsNullOrEmpty(r["content"]["gallery"]["why"].Value));
                Assert.Single(Store.Categories);
            }
        }

        [Fact]
        public void AGalleryNotYetOpenedIsZeroPanels_NotAnError()
        {
            using (var w = World())
            {
                // Gallery.singleton stays null until VPB builds its gallery.
                JSONNode r = Call(w, "create_tag_category", Create("Group"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["gallery"]["refreshedPanels"].AsInt);
            }
        }

        [Fact]
        public void RenameTag_ThatLandedButWasReportedFailed_KeepsTheCategories()
        {
            using (var w = World())
            {
                long cat = Store.SeedCategory("Group", "#111111");
                Store.Seed("Scenes", Pkg, Path1, "pose");
                Store.TagCategory["pose"] = cat;
                Store.RenameTagReturnsFalse = true;

                JSONNode r = Call(w, "rename_tag", A("tag", "pose", "newName", "stance"));

                Assert.Equal("provider_error", r["category"].Value);
                Assert.Equal(cat, Store.TagCategory["stance"]);
            }
        }

        [Fact]
        public void RenameTag_ThatThrowsAfterTheRenameLanded_SaysSoAndKeepsTheCategories()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                long cat = Store.SeedCategory("Group", "#111111");
                Store.Seed("Scenes", Pkg, Path1, "pose");
                Store.TagCategory["pose"] = cat;
                Store.ThrowAfterWrite = true;

                JSONNode r = Call(w, "rename_tag", A("tag", "pose", "newName", "stance"));

                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("database is locked", r["error"].Value);
                Assert.Equal(0, r["content"]["notRenamed"].Count);          // the read-back is there
                Assert.Equal(cat, Store.TagCategory["stance"]);
                Assert.Equal(1, g.Panels[0].Refreshes);
            }
        }

        [Fact]
        public void RenameTag_WhoseCategoryCannotBePutBack_SaysTheTagWasRenamed()
        {
            using (var w = World())
            {
                long cat = Store.SeedCategory("Group", "#111111");
                Store.Seed("Scenes", Pkg, Path1, "pose");
                Store.TagCategory["pose"] = cat;
                Store.AssignThrows = true;

                JSONNode r = Call(w, "rename_tag", A("tag", "pose", "newName", "stance"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(r["content"]["complete"].AsBool);
                Assert.Equal("stance", r["content"]["categoryNotKept"][0].Value);
                Assert.Contains("database is locked", r["content"]["categoryError"].Value);
            }
        }

        [Theory]
        [InlineData("delete_tag_category")]
        [InlineData("rename_tag_category")]
        [InlineData("set_tag_category_color")]
        [InlineData("set_tag_category")]
        [InlineData("delete_tag")]
        [InlineData("merge_tags")]
        public void AWriteThatThrowsIsReadBackAndTheGalleryRefreshed(string op)
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                Store.SeedCategory("Group", "#111111");
                Store.Seed("Scenes", Pkg, Path1, "pose", "stance");
                Store.ThrowAfterWrite = true;
                JSONClass a = op == "delete_tag_category" ? Create("Group")
                    : op == "rename_tag_category" ? A("tagCategory", "Group", "newName", "Poses")
                    : op == "set_tag_category_color" ? A("tagCategory", "Group", "color", "#333333")
                    : op == "set_tag_category" ? Assign("Group", "pose")
                    : op == "delete_tag" ? A("tag", "pose")
                    : WithTags(A("into", "stance"), "pose");

                JSONNode r = Call(w, op, a);

                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("database is locked", r["error"].Value);
                Assert.True(r["content"].Count > 0, "no read-back: " + r.ToString(""));
                Assert.Equal(1, g.Panels[0].Refreshes);
            }
        }

        [Fact]
        public void Create_ThatThrowsAfterItLanded_ReportsTheCategoryItReadsBack()
        {
            using (var w = World())
            {
                Gallery g = Gallery.Install(1);
                Store.ThrowAfterWrite = true;
                JSONNode r = Call(w, "create_tag_category", Create("New", "#222222"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["created"].AsBool);
                Assert.Equal("New", r["content"]["tagCategory"]["name"].Value);
                Assert.Contains("database is locked", r["content"]["note"].Value);
                Assert.Equal(1, g.Panels[0].Refreshes);
            }
        }
    }
}
