// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// A '.latest' item address.
//
// A scene that declares "Creator.Pack.latest:/.../item.vam" names an item VaM's catalog only ever
// holds under its CONCRETE version ("Creator.Pack.3:/..."). Compared as text, every '.latest' item
// would be unmatched: the content check would say missing (even for an item VaM had already worn),
// repair would poll until its budget was gone, and wear would report item_not_found.
using MVR.FileManagement;
using SimpleJSON;
using UnityEngine;
using VamMcp;
using Xunit;

namespace VamMcp.Tests
{
    public class LatestRefTests
    {
        const string Group = "Creator.Pack";
        const string Inner = "/Custom/Clothing/Female/Creator/Eyes/eyes.vam";
        const string Latest = Group + ".latest:" + Inner;
        const string Newest = Group + ".3:" + Inner;
        const string Older = Group + ".2:" + Inner;

        static void InstallBoth()
        {
            FileManager.Stub_Install(Group + ".2", "C:/Games/VaMX/AddonPackages/Creator.Pack.2.var", true, 5);
            FileManager.Stub_Install(Group + ".3", "C:/Games/VaMX/AddonPackages/Creator.Pack.3.var", true, 5);
        }

        static DAZClothingItem Item(string path, bool worn)
        {
            return new DAZClothingItem
            {
                uid = path,
                dynamicRuntimeLoadPath = path,
                displayName = "eyes",
                packageUid = path.Substring(0, path.IndexOf(":/")),
                active = worn,
            };
        }

        [Fact]
        public void THE_STUB_RESOLVES_LATEST_AS_VAMS_GETPACKAGE_DOES()
        {
            using (var w = new VamWorld())
            {
                InstallBoth();
                Assert.Equal(Group + ".3", FileManager.GetPackage(Group + ".latest").Uid);
                Assert.Null(FileManager.GetPackage("Other.Pack.latest"));
            }
        }

        const string ScenePath = "Saves/scene/LatestScene.json";

        static JSONNode Check(VamWorld w, string declared)
        {
            FileManager.Stub_FileText[ScenePath] = "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\","
                + "\"storables\":[{\"id\":\"geometry\",\"clothing\":[{\"id\":\"" + declared
                + "\",\"enabled\":\"true\"}],\"hair\":[]}]}]}";
            SuperController.singleton.isLoading = false;
            SuperController.singleton.LoadedSceneName = "LatestScene";
            var payload = new JSONClass();
            payload["tool"] = "load_scene";
            payload["arguments"] = Args.Of("path", ScenePath, "timeout", "1.0", "recover", "false");
            JSONNode immediate = w.Bridge.T_Dispatch(payload, "l-1");
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            return w.Bridge.LastReply["content"]["contentCheck"];
        }

        [Fact]
        public void A_LATEST_ITEM_VAM_WORE_IS_PRESENT_NOT_MISSING()
        {
            using (var w = new VamWorld())
            {
                InstallBoth();
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(Older, false), Item(Newest, true) };

                JSONNode check = Check(w, Latest);

                Assert.Equal(1, check["present"].AsInt);
                Assert.Equal(0, check["missing"].Count);
            }
        }

        [Fact]
        public void A_LATEST_ITEM_WORN_UNDER_AN_OLDER_VERSION_AT_ITS_PATH_IS_PRESENT()
        {
            // VaM's load can fall back to an older version that has the path, so '.latest' does not
            // mean only the newest -- calling the worn older item missing would send recovery to wear
            // a second copy.
            using (var w = new VamWorld())
            {
                InstallBoth();
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(Older, true) };

                JSONNode check = Check(w, Latest);

                Assert.Equal(1, check["present"].AsInt);
                Assert.Equal(0, check["missing"].Count);
            }
        }

        [Fact]
        public void THE_SAME_PATH_IN_ANOTHER_PACKAGE_GROUP_IS_NOT_THE_ITEM()
        {
            // '.latest' widens to the versions of ITS package only, never to another creator's package
            // holding the same path.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                DAZClothingItem other = Item("Other.Pack.3:" + Inner, true);
                geo.clothingItems = new[] { other };

                JSONNode check = Check(w, Latest);

                Assert.Equal(1, check["missing"].Count);
            }
        }

        [Fact]
        public void A_LATEST_ITEM_IS_WORN_AS_ITS_NEWEST_VERSION()
        {
            using (var w = new VamWorld())
            {
                InstallBoth();
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                DAZClothingItem eyes = Item(Newest, false);
                geo.clothingItems = new[] { Item(Older, false), eyes };
                geo.Stub_AddItemToggle(eyes, false);
                Atom atom = w.Controller.GetAtomByUid("Person");
                atom.Stub_PendingStorables["eyesMaterialIris"] = new JSONStorable();
                atom.Stub_StorablesArriveAtFrame = Time.frameCount + 5;

                var a = new JSONClass();
                a["atom"] = "Person";
                a["item"] = Latest;
                JSONNode immediate = w.Bridge.T_WearItemOp(a, "wl");
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode c = w.Bridge.LastReply["content"];

                Assert.Equal("worn", c["status"].Value);
                Assert.Equal(Newest, c["resolvedUid"].Value);
                Assert.True(geo.Stub_BoolParams["clothing:" + Newest].val);
            }
        }

        // --- how VaM resolves '.latest', and who else must ----------------------------------------

        [Fact]
        public void A_DISABLED_NEWEST_VERSION_RESOLVES_AS_SCENE_LOAD_DOES_TO_THE_NEWEST_ENABLED()
        {
            // Scene load resolves '.latest' with FileManager.NormalizeID -> NormalizeCommon ->
            // NewestEnabledPackage (IL), not GetPackage's NewestPackage. With .3 user-disabled (a
            // rollback), VaM wears .2's item; the check must say present.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Group + ".2", "C:/Games/VaMX/AddonPackages/Creator.Pack.2.var", true, 5);
                FileManager.Stub_Install(Group + ".3", "C:/Games/VaMX/AddonPackages/Creator.Pack.3.var", false, 5);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(Older, true) };

                JSONNode check = Check(w, Latest);

                Assert.Equal(1, check["present"].AsInt);
                Assert.Equal(0, check["missing"].Count);
            }
        }

        [Fact]
        public void AN_ITEM_REGISTERED_UNDER_THE_LATEST_TEXT_ITSELF_MATCHES()
        {
            // The exact-identity compare also sees the address as written.
            using (var w = new VamWorld())
            {
                InstallBoth();
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                DAZClothingItem odd = Item(Newest, true);
                odd.uid = Latest;
                odd.dynamicRuntimeLoadPath = "Creator.Pack.9:/elsewhere/other.vam";
                odd.packageUid = "";
                geo.clothingItems = new[] { odd };

                JSONNode check = Check(w, Latest);

                Assert.Equal(1, check["present"].AsInt);
            }
        }

        [Fact]
        public void THE_CONTENT_STATUS_OP_FINDS_A_LATEST_ITEM()
        {
            // content-status resolves through the same FindDynamicItem as the check and wear.
            using (var w = new VamWorld())
            {
                InstallBoth();
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                DAZClothingItem eyes = Item(Newest, true);
                geo.clothingItems = new[] { eyes };
                geo.Stub_AddItemToggle(eyes, false);

                var row = new JSONClass();
                row["atom"] = "Person";
                row["item"] = Latest;
                row["kind"] = "clothing";
                var items = new JSONArray();
                items.Add(row);
                var args = new JSONClass();
                args["items"] = items;
                var payload = new JSONClass();
                payload["tool"] = "content-status";
                payload["arguments"] = args;
                JSONNode reply = w.Bridge.T_Dispatch(payload, "cs-1");

                Assert.Equal("true", reply["content"]["results"][0]["found"].Value, true);
            }
        }

        [Fact]
        public void A_LATEST_MOUNT_AND_A_CONCRETE_ONE_SHARE_THE_PACKAGES_LANE()
        {
            // The single-flight lane is keyed on the package GROUP, so a '.latest' wear and a '.3'
            // wear of the same package serialise; keyed on the text they would not.
            using (var w = new VamWorld())
            {
                w.Bridge.T_ClaimMountLane(Group + ".3");
                Assert.True(w.Bridge.T_MountLaneBusy(Group + ".latest"));
                Assert.True(w.Bridge.T_MountLaneBusy(Group + ".2"));
                Assert.False(w.Bridge.T_MountLaneBusy("Other.Pack.3"));
            }
        }

        [Fact]
        public void A_DISABLED_EXPLICIT_VERSION_WORN_AS_ANOTHER_AT_ITS_PATH_IS_PRESENT()
        {
            // VaM's NormalizeCommon swaps a concrete uid whose package is disabled for the newest
            // enabled one and wears THAT; calling it missing would send recovery after the disabled
            // version. Worn under any version of the package at the same path is present.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Group + ".2", "C:/Games/VaMX/AddonPackages/Creator.Pack.2.var", true, 5);
                FileManager.Stub_Install(Group + ".3", "C:/Games/VaMX/AddonPackages/Creator.Pack.3.var", false, 5);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(Older, true) };

                JSONNode check = Check(w, Newest);

                Assert.Equal(1, check["present"].AsInt);
                Assert.Equal(0, check["missing"].Count);
            }
        }

        [Fact]
        public void AN_ENABLED_EXPLICIT_VERSION_WORN_AS_ANOTHER_AT_ITS_PATH_IS_PRESENT()
        {
            // The same for a concrete address VaM could use as named: worn is worn, whichever version
            // put it on -- calling it missing is what would make a recovery add a second copy.
            using (var w = new VamWorld())
            {
                InstallBoth();
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(Older, false), Item(Newest, true) };

                JSONNode check = Check(w, Older);

                Assert.Equal(1, check["present"].AsInt);
            }
        }

        // --- several versions with the item at the same path --------------------------------------

        static JSONNode WearLatest(VamWorld w, DAZCharacterSelector geo, string item)
        {
            Atom atom = w.Controller.GetAtomByUid("Person");
            atom.Stub_PendingStorables["eyesMaterialIris"] = new JSONStorable();
            atom.Stub_StorablesArriveAtFrame = Time.frameCount + 5;
            var a = new JSONClass();
            a["atom"] = "Person";
            a["item"] = item;
            JSONNode immediate = w.Bridge.T_WearItemOp(a, "wl2");
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            return w.Bridge.LastReply["content"];
        }

        [Fact]
        public void A_WORN_OLDER_VERSION_WINS_OVER_AN_UNWORN_NEWER_ONE_AT_THE_SAME_PATH()
        {
            // Both versions hold the path, the OLDER one is worn. The newest one is what NormalizeID
            // names, but the item is on the body: present, and a wear adds no second copy.
            using (var w = new VamWorld())
            {
                InstallBoth();
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                DAZClothingItem older = Item(Older, true);
                DAZClothingItem newest = Item(Newest, false);
                geo.clothingItems = new[] { newest, older };
                geo.Stub_AddItemToggle(older, false);
                geo.Stub_AddItemToggle(newest, false);
                geo.Stub_BoolParams["clothing:" + Older].val = true;

                Assert.Equal(1, Check(w, Latest)["present"].AsInt);
                JSONNode c = WearLatest(w, geo, Latest);

                Assert.Equal(Older, c["resolvedUid"].Value);
                Assert.False(geo.Stub_BoolParams["clothing:" + Newest].val, "wore a second copy");
            }
        }

        [Fact]
        public void NOTHING_WORN_A_LATEST_WEAR_TAKES_THE_NEWEST_ENABLED_VERSION_NOT_THE_DISABLED_ONE()
        {
            // Both versions hold the path, none is worn, .3 is user-disabled: VaM's NormalizeID names
            // .2, and the wear takes .2 -- not the highest version a path search alone would pick.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Group + ".2", "C:/Games/VaMX/AddonPackages/Creator.Pack.2.var", true, 5);
                FileManager.Stub_Install(Group + ".3", "C:/Games/VaMX/AddonPackages/Creator.Pack.3.var", false, 5);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                DAZClothingItem older = Item(Older, false);
                DAZClothingItem newest = Item(Newest, false);
                geo.clothingItems = new[] { newest, older };
                geo.Stub_AddItemToggle(older, false);
                geo.Stub_AddItemToggle(newest, false);

                JSONNode c = WearLatest(w, geo, Latest);

                Assert.Equal(Older, c["resolvedUid"].Value);
            }
        }

        [Fact]
        public void A_MIN_REF_NEVER_COUNTS_A_VERSION_BELOW_ITS_MINIMUM()
        {
            // '.min3' allows 3 and up; a worn v2 at the same path is not it.
            using (var w = new VamWorld())
            {
                InstallBoth();
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(Older, true) };
                Assert.Equal(1, Check(w, Group + ".min3:" + Inner)["missing"].Count);
            }
            using (var w = new VamWorld())
            {
                InstallBoth();
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(Newest, true) };
                Assert.Equal(1, Check(w, Group + ".min3:" + Inner)["present"].AsInt);
            }
        }

        [Fact]
        public void A_DISABLED_EXPLICIT_VERSION_OFFERS_THE_ENABLED_ONE_AT_ITS_PATH()
        {
            // Nothing worn: a concrete address whose package is disabled widens to the version VaM
            // would use (NormalizeCommon's newest enabled), so recovery can activate THAT item.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Group + ".2", "C:/Games/VaMX/AddonPackages/Creator.Pack.2.var", true, 5);
                FileManager.Stub_Install(Group + ".3", "C:/Games/VaMX/AddonPackages/Creator.Pack.3.var", false, 5);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(Older, false) };

                JSONNode check = Check(w, Newest);

                Assert.Equal(1, check["cataloguedNotWorn"].AsInt);
            }
        }
    }
}
