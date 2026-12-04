// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-24 clause 2: did the scene's content actually ARRIVE?
//
// The sibling measured 34 of 38 clothing/hair items silently dropping on a bridge load, and HAIR
// LOGS NOTHING AT ALL -- so the VaM log cannot be the observable. The scene file says what was
// intended; the live Person's catalog says what exists. Comparing them is the only honest check.
//
// These are READ-ONLY verification tests. Recovery is the remaining clause and is deliberately not
// covered here -- a verification step that mutated the scene it judges would be a worse tool.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class SceneContentVerifyTests
    {
        const string ScenePath = "Saves/scene/MyScene.json";
        const string Dress = "Creator.Pack.1:/Custom/Clothing/Female/Creator/Dress/dress.vam";
        const string Hair = "Creator.Pack.1:/Custom/Hair/Female/Creator/Long/long.vam";

        static string SceneJson(string body)
        {
            return "{\"atoms\":[" + body + "]}";
        }

        static string PersonWith(string clothing, string hair)
        {
            return "{\"id\":\"Person\",\"type\":\"Person\",\"storables\":[{\"id\":\"geometry\","
                + "\"clothing\":[" + clothing + "],\"hair\":[" + hair + "]}]}";
        }

        static string Item(string id, string enabled)
        {
            return "{\"id\":\"" + id + "\",\"enabled\":\"" + enabled + "\"}";
        }

        /// <summary>An item that ARRIVED: in the Person's catalog AND actually worn.</summary>
        /// <remarks>
        /// `active = true` is not decoration. The stub defaults it to FALSE, so before P3-08's
        /// defect-1 fix this helper built a catalogued-but-UNWORN item and every test called it
        /// "arrived" -- which is exactly the state the old check could not see and the state a
        /// scene reported HEALTHY while the Person wore nothing. A fixture that cannot tell the two
        /// apart cannot test the difference.
        /// </remarks>
        static DAZClothingItem Wearable(string path)
        {
            return new DAZClothingItem
            {
                uid = path,
                dynamicRuntimeLoadPath = path,
                displayName = "thing",
                active = true,
            };
        }

        /// <summary>In the catalog, NOT worn -- the P3-08 defect-1 state.</summary>
        static DAZClothingItem CataloguedNotWorn(string path)
        {
            DAZClothingItem item = Wearable(path);
            item.active = false;
            return item;
        }

        static JSONNode Load(VamWorld w, string sceneJson)
        {
            MVR.FileManagement.FileManager.Stub_FileText[ScenePath] = sceneJson;
            SuperController.singleton.isLoading = false;
            SuperController.singleton.LoadedSceneName = "MyScene";

            var payload = new JSONClass();
            payload["tool"] = "load_scene";
            payload["arguments"] = Args.Of("path", ScenePath, "timeout", "1.0");
            JSONNode immediate = w.Bridge.T_Dispatch(payload, "v-1");
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            return w.Bridge.LastReply["content"]["contentCheck"];
        }

        [Fact]
        public void ADROPPEDItemIsReportedMissing()
        {
            // THE CASE THIS EXISTS FOR. The scene asked for a dress; the Person's catalog does not
            // have it. Nothing in the VaM log would have said so.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];

                JSONNode check = Load(w, SceneJson(PersonWith(Item(Dress, "true"), "")));

                Assert.True(check["checked"].AsBool, check.ToString(""));
                Assert.Equal(1, check["intended"].AsInt);
                Assert.Equal(0, check["present"].AsInt);
                Assert.False(check["complete"].AsBool);
                Assert.Equal(Dress, check["missing"][0]["item"].Value);
                Assert.Equal("clothing", check["missing"][0]["kind"].Value);
            }
        }

        [Fact]
        public void AnItemTHATARRIVEDIsNotReportedMissing()
        {
            // The other direction, and it is what keeps the report worth reading: a check that
            // always cried "missing" would be ignored within a day.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[] { Wearable(Dress) };

                JSONNode check = Load(w, SceneJson(PersonWith(Item(Dress, "true"), "")));

                Assert.Equal(1, check["present"].AsInt);
                Assert.True(check["complete"].AsBool);
                Assert.Equal(0, check["missing"].Count);
            }
        }

        [Fact]
        public void AnItemINTheCatalogButNOTWORNIsReportedMISSING()
        {
            // P3-08 DEFECT 1, measured live: after a fetch+refresh the package was
            // resolved/enabled/usable with 31 file entries, `missing` was EMPTY and repair had
            // nothing to do -- while `content-status` said the item was INACTIVE. The check asked
            // `FindDynamicItem(...) != null`, i.e. catalog MEMBERSHIP, so once the refresh
            // repopulated the catalog the gap became invisible to diagnose AND to repair, and the
            // scene reported HEALTHY with nothing on the Person.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[] { CataloguedNotWorn(Dress) };

                JSONNode check = Load(w, SceneJson(PersonWith(Item(Dress, "true"), "")));

                Assert.False(check["complete"].AsBool, "a scene missing a declared item is not complete");
                Assert.Equal(1, check["missing"].Count);
                Assert.Equal(1, check["cataloguedNotWorn"].AsInt);
                Assert.Equal(0, check["present"].AsInt);
                // The REASON has to distinguish the two gaps, because they need different fixes:
                // not-installed needs a FETCH, catalogued-but-unworn needs an ACTIVATE.
                Assert.Contains("NOT WORN", check["missing"][0]["reason"].Value);
                Assert.True(check["missing"][0]["catalogued"].AsBool);
            }
        }

        [Fact]
        public void AnItemThatIsNEITHERCataloguedNORWornIsStillReportedTheOldWay()
        {
            // The other gap must not be swallowed by the new one: an absent package still reads as
            // "not in the catalog", and must NOT be counted as catalogued-but-unworn -- a caller
            // choosing between fetching and activating relies on that split.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");   // no catalog entries at all

                JSONNode check = Load(w, SceneJson(PersonWith(Item(Dress, "true"), "")));

                Assert.False(check["complete"].AsBool);
                Assert.Equal(1, check["missing"].Count);
                Assert.Equal(0, check["cataloguedNotWorn"].AsInt);
                Assert.Contains("not in the Person's catalog", check["missing"][0]["reason"].Value);
            }
        }

        [Fact]
        public void AnItemTheSceneDISABLEDIsNotReportedEvenThoughItIsNotWorn()
        {
            // THE FALSE-ALARM GUARD. `enabled:"false"` means the scene deliberately switched the
            // item off, so it is not worn ON PURPOSE. Requiring worn state must not turn every
            // deliberately-disabled item into a fault -- that is the fastest way to make a health
            // signal something callers ignore.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[] { CataloguedNotWorn(Dress) };

                JSONNode check = Load(w, SceneJson(PersonWith(Item(Dress, "false"), "")));

                Assert.True(check["complete"].AsBool);
                Assert.Equal(0, check["missing"].Count);
                Assert.Equal(0, check["cataloguedNotWorn"].AsInt);
            }
        }

        [Fact]
        public void HAIRIsCheckedToo()
        {
            // Hair is the half that logs NOTHING when it drops, so a clothing-only check would miss
            // exactly the case with no other signal.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");

                JSONNode check = Load(w, SceneJson(PersonWith("", Item(Hair, "true"))));

                Assert.Equal(1, check["intended"].AsInt);
                Assert.Equal("hair", check["missing"][0]["kind"].Value);
            }
        }

        [Fact]
        public void AnItemTheSceneDISABLEDIsNotCountedAsIntended()
        {
            // `enabled:"false"` means the scene deliberately turned it off. Reporting that as a
            // drop would be a false alarm -- the fastest way to make a caller stop reading the field.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");

                JSONNode check = Load(w, SceneJson(PersonWith(Item(Dress, "false"), "")));

                Assert.Equal(0, check["intended"].AsInt);
                Assert.True(check["complete"].AsBool);
            }
        }

        [Fact]
        public void PersonsAreMatchedByORDER_NotByUid()
        {
            // VaM RENAMES atoms on load when a uid collides (Person -> Person#2). Matching by name
            // would compare the wrong pair and report every item of both as missing.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");
                DAZCharacterSelector second = w.AddPersonWithGeometry("Person#2");
                second.clothingItems = new DAZClothingItem[] { Wearable(Dress) };

                // The file's SECOND person wants the dress; live, that Person was renamed.
                string body = PersonWith("", "") + "," + PersonWith(Item(Dress, "true"), "");
                JSONNode check = Load(w, SceneJson(body));

                Assert.Equal(1, check["present"].AsInt);
                Assert.True(check["complete"].AsBool);
            }
        }

        [Fact]
        public void AnUNREADABLESceneFileSaysSoRatherThanReportingAllClear()
        {
            // The scene IS loaded; only the check could not run. Reporting zero missing here would
            // assert something the op never established.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");
                MVR.FileManagement.FileManager.Stub_FileText.Remove(ScenePath);
                // It EXISTS (load_scene refuses a missing path up front) but cannot be read.
                MVR.FileManagement.FileManager.Stub_Files.Add(ScenePath);
                SuperController.singleton.LoadedSceneName = "MyScene";

                var payload = new JSONClass();
                payload["tool"] = "load_scene";
                payload["arguments"] = Args.Of("path", ScenePath, "timeout", "1.0");
                w.Bridge.T_Dispatch(payload, "v-2");
                Coro.RunToCompletion(
                    w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
                JSONNode reply = w.Bridge.LastReply;

                Assert.True(reply["ok"].AsBool, "an unreadable scene file is not a failed LOAD");
                Assert.False(reply["content"]["contentCheck"]["checked"].AsBool);
                Assert.Contains("could not read", reply["content"]["contentCheck"]["note"].Value);
            }
        }

        [Fact]
        public void MOREPersonsInTheFileThanLoadedIsReported()
        {
            // A file-Person with no live counterpart is a real defect, not something to skip past.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");

                string body = PersonWith("", "") + "," + PersonWith(Item(Dress, "true"), "");
                JSONNode check = Load(w, SceneJson(body));

                Assert.Equal(2, check["personsInFile"].AsInt);
                Assert.Equal(1, check["personsLive"].AsInt);
                Assert.Contains("more Persons than loaded", check["missing"][0]["reason"].Value);
            }
        }
    }
}
