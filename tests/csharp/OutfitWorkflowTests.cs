// P3-20 outfit workflow: SEE what is worn, and STRIP it.
//
// The creator review's point was that `wear_item` is the right primitive but the JOB is "give her
// this outfit", which needed two things the surface did not have: a way to see what is ALREADY on
// (describe_atom was never built for it -- a Person has 288 storables and the worn set is not one
// of them), and a way to take it all off.
//
// The MATERIAL half of that review is already answered by the generic surface: set_param reaches
// JSONStorableColor and JSONStorableUrl, so Specular/Subsurface, the gloss/alpha floats and texture
// swaps work today. What was missing was DISCOVERABILITY -- knowing which storable ids to aim at --
// which is why worn_items hands back materialStorables using the SAME helper wear_item uses.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class OutfitWorkflowTests
    {
        static DAZCharacterSelector StageWardrobe(VamWorld w, string atomUid)
        {
            var atom = new Atom { uid = atomUid, type = "Person" };
            var dcs = new DAZCharacterSelector();
            atom.Stub_Storables["geometry"] = dcs;
            w.Controller.Stub_Atoms[atomUid] = atom;
            return dcs;
        }

        /// <summary>
        /// Register VaM's per-item toggle for everything staged, so the op reads the LIVE CATALOG
        /// view -- the one that agreed with the render across five live runs while `di.active` did
        /// not. Without this the tests would only ever reach the objectFlag fallback and the path
        /// that actually runs against real VaM would be untested.
        /// </summary>
        static void Toggles(DAZCharacterSelector dcs)
        {
            foreach (DAZClothingItem c in dcs.clothingItems ?? new DAZClothingItem[0])
                dcs.Stub_AddItemToggle(c, false);
            foreach (DAZHairGroup h in dcs.hairItems ?? new DAZHairGroup[0])
                dcs.Stub_AddItemToggle(h, true);
        }

        static DAZClothingItem Cloth(string uid, string display, bool active = true)
        {
            return new DAZClothingItem
            {
                uid = uid,
                displayName = display,
                active = active,
                packageUid = "Creator.Pack.1",
            };
        }

        static DAZHairGroup Hair(string uid, string display, bool active = true)
        {
            return new DAZHairGroup { uid = uid, displayName = display, active = active };
        }

        // --- seeing what is worn ------------------------------------------------------------------

        [Fact]
        public void WornItemsListsONLYWhatIsActuallyON()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                dcs.clothingItems = new[]
                {
                    Cloth("pack:/dress.vam", "Dress"),
                    Cloth("pack:/boots.vam", "Boots", active: false),
                };
                dcs.hairItems = new[] { Hair("pack:/bob.vam", "Bob") };
                Toggles(dcs);

                JSONNode c = w.Bridge.T_WornItemsOp(Args.Of("atom", "Person"))["content"];

                Assert.Equal("catalog", c["items"][0]["wornSignal"].Value);
                Assert.Equal(2, c["count"].AsInt);   // the dress and the hair; NOT the stowed boots
                var names = new System.Collections.Generic.List<string>();
                for (int i = 0; i < c["items"].Count; i++) names.Add(c["items"][i]["displayName"].Value);
                Assert.Contains("Dress", names);
                Assert.Contains("Bob", names);
                Assert.DoesNotContain("Boots", names);
            }
        }

        [Fact]
        public void WornItemsHandsBackTheRECOLOURTargetsForEachItem()
        {
            // The discoverability gap the review actually named: an agent cannot recolour what it
            // cannot address, and the storable id varies per creator so it cannot be guessed.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                dcs.clothingItems = new[] { Cloth("pack:/dress.vam", "Dress") };
                Toggles(dcs);
                var atom = w.Controller.Stub_Atoms["Person"];
                atom.Stub_Storables["DressMaterial"] = new JSONStorable();
                atom.Stub_Storables["DressSim"] = new JSONStorable();   // physics, NOT colourable

                JSONNode row = w.Bridge.T_WornItemsOp(Args.Of("atom", "Person"))["content"]["items"][0];

                Assert.Equal(1, row["materialStorables"].Count);
                Assert.Equal("DressMaterial", row["materialStorables"][0].Value);
            }
        }

        [Fact]
        public void WornItemsFiltersByKIND()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                dcs.clothingItems = new[] { Cloth("pack:/dress.vam", "Dress") };
                dcs.hairItems = new[] { Hair("pack:/bob.vam", "Bob") };
                Toggles(dcs);

                JSONNode hairOnly = w.Bridge.T_WornItemsOp(
                    Args.Of("atom", "Person", "kind", "hair"))["content"];
                Assert.Equal(1, hairOnly["count"].AsInt);
                Assert.Equal("hair", hairOnly["items"][0]["kind"].Value);
            }
        }

        [Fact]
        public void AnAtomWithNoGeometryIsRefusedRatherThanReportedAsWearingNothing()
        {
            // "Wears nothing" and "is not a Person" must not read the same.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_Atoms["Cube"] = new Atom { uid = "Cube", type = "Cube" };
                JSONNode r = w.Bridge.T_WornItemsOp(Args.Of("atom", "Cube"));
                Assert.False(r["ok"].AsBool);
                Assert.Contains("wears nothing", r["error"].Value);
            }
        }

        [Fact]
        public void AnUnknownKindIsRefused()
        {
            using (var w = new VamWorld())
            {
                StageWardrobe(w, "Person");
                Assert.False(
                    w.Bridge.T_WornItemsOp(Args.Of("atom", "Person", "kind", "shoes"))["ok"].AsBool
                );
            }
        }

        [Fact]
        public void TheCATALOGOverridesAStale_di_active_AndTheRowSaysSo()
        {
            // The regression this op was built to avoid. Live, `di.active` reported an item worn
            // against 45 changed pixels in a million while the live bool-param view agreed with the
            // render every time. So when the two disagree the catalog wins -- and the row still
            // reports objectActive, because a disagreement silently resolved is a fact destroyed.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                var ghost = Cloth("pack:/ghost.vam", "Ghost");
                dcs.clothingItems = new[] { ghost };
                dcs.hairItems = new DAZHairGroup[0];
                dcs.Stub_AddItemToggle(ghost, false);
                // The toggle exists and reads FALSE; the item object still claims to be active.
                dcs.Stub_BoolParams["clothing:pack:/ghost.vam"].Stub_Item = null;
                ghost.active = true;

                JSONNode c = w.Bridge.T_WornItemsOp(Args.Of("atom", "Person"))["content"];

                Assert.Equal(0, c["count"].AsInt);   // NOT listed: the render would show nothing
            }
        }

        [Fact]
        public void WithNoToggleRegisteredItFallsBackToTheItemFlagAndLABELSThat()
        {
            // The native activation path registers no bool param, so the catalog cannot answer at
            // all. Falling back is right; doing it silently is not -- the caller has to be able to
            // tell which of the two signals it is holding.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                dcs.clothingItems = new[] { Cloth("pack:/dress.vam", "Dress") };
                dcs.hairItems = new DAZHairGroup[0];
                // deliberately NO Toggles(dcs)

                JSONNode c = w.Bridge.T_WornItemsOp(Args.Of("atom", "Person"))["content"];

                Assert.Equal(1, c["count"].AsInt);
                Assert.Equal("objectFlag", c["items"][0]["wornSignal"].Value);
                Assert.True(c["items"][0]["objectActive"].AsBool);
            }
        }

        // --- stripping ----------------------------------------------------------------------------

        [Fact]
        public void RemoveAllTakesTheOutfitOffAndVERIFIESByReReading()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                dcs.clothingItems = new[]
                {
                    Cloth("pack:/dress.vam", "Dress"),
                    Cloth("pack:/boots.vam", "Boots"),
                };
                dcs.hairItems = new[] { Hair("pack:/bob.vam", "Bob") };
                Toggles(dcs);

                JSONNode c = w.Bridge.T_RemoveAllWornOp(Args.Of("atom", "Person"))["content"];

                Assert.Equal(3, c["wornBefore"].AsInt);
                Assert.Equal(0, c["wornAfter"].AsInt);
                Assert.Equal(3, c["removed"].AsInt);
                // By EFFECT on VaM's own objects, not the op's arithmetic.
                Assert.All(dcs.clothingItems, i => Assert.False(i.active));
                Assert.All(dcs.hairItems, i => Assert.False(i.active));
            }
        }

        [Fact]
        public void ALOCKEDItemIsLEFTONAndREPORTEDAsStillWorn()
        {
            // Read from VaM's IL: BOTH RemoveAll variants skip a locked item. An agent stripping
            // something the user pinned is exactly the surprise worth not having -- and a count
            // that silently disagreed with the render would be worse.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                var locked = Cloth("pack:/collar.vam", "Collar");
                locked.locked = true;
                dcs.clothingItems = new[] { Cloth("pack:/dress.vam", "Dress"), locked };
                dcs.hairItems = new DAZHairGroup[0];
                Toggles(dcs);

                JSONNode c = w.Bridge.T_RemoveAllWornOp(Args.Of("atom", "Person"))["content"];

                Assert.Equal(1, c["removed"].AsInt);
                Assert.Equal(1, c["wornAfter"].AsInt);
                Assert.Equal("Collar", c["stillWorn"][0]["displayName"].Value);
                Assert.True(locked.active);
                Assert.Contains("LOCKED", c["removeMeans"].Value);
            }
        }

        [Fact]
        public void ANONREALItemSurvivesTheDefaultStripAndIsTakenByIncludeNonReal()
        {
            // The whole reason the op calls RemoveAllRealClothing by default: an outfit change
            // should take off the OUTFIT, not whatever else the character model counts as clothing.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                var systemItem = Cloth("pack:/anatomy.vam", "Anatomy");
                systemItem.isRealItem = false;
                dcs.clothingItems = new[] { Cloth("pack:/dress.vam", "Dress"), systemItem };
                dcs.hairItems = new DAZHairGroup[0];
                Toggles(dcs);

                JSONNode c = w.Bridge.T_RemoveAllWornOp(Args.Of("atom", "Person"))["content"];
                Assert.True(systemItem.active);                       // left alone by default
                Assert.Equal("Anatomy", c["stillWorn"][0]["displayName"].Value);

                JSONNode c2 = w.Bridge.T_RemoveAllWornOp(
                    Args.Of("atom", "Person", "includeNonReal", "true")
                )["content"];
                Assert.False(systemItem.active);                      // ...and taken when asked
                Assert.Equal(0, c2["wornAfter"].AsInt);
            }
        }

        [Fact]
        public void RemoveAllRespectsKINDSoStrippingClothesLeavesTheHair()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                dcs.clothingItems = new[] { Cloth("pack:/dress.vam", "Dress") };
                var bob = Hair("pack:/bob.vam", "Bob");
                dcs.hairItems = new[] { bob };
                Toggles(dcs);

                w.Bridge.T_RemoveAllWornOp(Args.Of("atom", "Person", "kind", "clothing"));

                Assert.False(dcs.clothingItems[0].active);
                Assert.True(bob.active);   // hair untouched
            }
        }

        [Fact]
        public void AHALFDoneStripSTILLReportsWhatIsActuallyOffRatherThanJustFailing()
        {
            // Clothing comes off, hair throws. The Person is now half-stripped, and an error that
            // carried only wornBefore would be indistinguishable from "nothing happened" -- the
            // difference a caller needs to decide whether retrying is safe.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                dcs.clothingItems = new[] { Cloth("pack:/dress.vam", "Dress") };
                var bob = Hair("pack:/bob.vam", "Bob");
                dcs.hairItems = new[] { bob };
                Toggles(dcs);
                dcs.Stub_RemoveHairThrows = "hair catalog is mid-rebuild";

                JSONNode r = w.Bridge.T_RemoveAllWornOp(Args.Of("atom", "Person"));

                Assert.False(r["ok"].AsBool);
                JSONNode c = r["content"];
                Assert.Equal(2, c["wornBefore"].AsInt);
                Assert.Equal(1, c["wornAfter"].AsInt);   // the hair is still on...
                Assert.Equal(1, c["removed"].AsInt);     // ...and the dress really did come off
                Assert.True(c["partial"].AsBool);
                Assert.Equal("Bob", c["stillWorn"][0]["displayName"].Value);
                Assert.False(dcs.clothingItems[0].active);
                Assert.True(bob.active);
            }
        }

        [Fact]
        public void ARowREPORTSAnObjectFlagThatDISAGREESWithTheCatalogRatherThanHidingIt()
        {
            // The other direction of the divergence: the catalog says worn, the item's own flag
            // says otherwise. The row is listed (the catalog decides) but objectActive must still
            // report what the flag actually said -- a disagreement resolved out of sight is a fact
            // destroyed, and it is the signal that would tell someone the two views had drifted.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                var item = Cloth("pack:/dress.vam", "Dress", active: false);
                dcs.clothingItems = new[] { item };
                dcs.hairItems = new DAZHairGroup[0];
                dcs.Stub_AddItemToggle(item, false);
                // Detach the toggle from the item, then assert the toggle ON: the catalog now says
                // worn while the item object still says inactive.
                dcs.Stub_BoolParams["clothing:pack:/dress.vam"].Stub_Item = null;
                dcs.Stub_BoolParams["clothing:pack:/dress.vam"].val = true;

                JSONNode c = w.Bridge.T_WornItemsOp(Args.Of("atom", "Person"))["content"];

                Assert.Equal(1, c["count"].AsInt);                        // catalog wins
                Assert.Equal("catalog", c["items"][0]["wornSignal"].Value);
                Assert.False(c["items"][0]["objectActive"].AsBool);       // ...and the flag is told
            }
        }

        [Fact]
        public void StrippingAnAlreadyBarePersonIsAClean_ZERO_NotAnError()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = StageWardrobe(w, "Person");
                dcs.clothingItems = new DAZClothingItem[0];
                dcs.hairItems = new DAZHairGroup[0];

                JSONNode r = w.Bridge.T_RemoveAllWornOp(Args.Of("atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["removed"].AsInt);
            }
        }
    }
}
