// The outfit workflow: SEE what is worn (worn_items), and STRIP it (remove_all_worn).
//
// `wear_item` puts one item on, but the JOB is "give this Person that outfit", which also needs a way
// to see what is ALREADY on and a way to take it all off.
//
// Recolouring is set_param's job: it reaches colour, url and float params. What a caller cannot guess
// is which storable ids to aim at, which is why worn_items hands back materialStorables using the SAME
// helper wear_item uses.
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
        /// view -- in a running VaM the one that agrees with the render when `di.active` does not.
        /// Without this the tests would only ever reach the objectFlag fallback and the path that
        /// actually runs against real VaM would be untested.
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
            // An agent cannot recolour what it cannot address, and the storable id varies per creator
            // so it cannot be guessed.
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
        public void TheCATALOGOverridesAStale_di_active()
        {
            // In a running VaM `di.active` can say an item is worn when the render shows nothing (45
            // changed pixels in a million), while the live bool-param view agrees with the render. So
            // when the two disagree the catalog wins, and an item it says is off is not listed.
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
            // Why the op calls RemoveAllRealClothing by default: an outfit change should take off the
            // OUTFIT, not whatever else the character model counts as clothing.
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
            // The other direction: the catalog says worn, the item's own flag says otherwise. The row
            // is listed (the catalog decides) but objectActive must report what the flag actually
            // said, so a caller can see that the two views disagree.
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
