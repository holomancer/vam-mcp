// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// An item declared by its path in a package is never matched at ANOTHER relative path.
//
// The case: a scene declares Creator.Pack.latest:/.../Summer Set_F/Mask_F3/Mask_F3.vam. Version 2
// MOVED the file (.../SummerSet_V3/Mask_F3.vam); version 1, installed too, still has the declared
// path, and VaM's own load wears v1's item. A check that matched v2's item by FILE NAME would call
// it "in catalog but NOT WORN", and the recovery would wear it beside v1's: the item twice. Two
// rules prevent that:
//   (a) a '.latest'/'.minN' item worn under ANY version of its package at the SAME path is present;
//   (b) the name-based fallback never counts a DIFFERENT relative path as the declared item.
using MVR.FileManagement;
using SimpleJSON;
using UnityEngine;
using VamMcp;
using Xunit;

namespace VamMcp.Tests
{
    public class SamePathTests
    {
        const string Group = "Creator.Pack";
        const string Declared = "/Custom/Clothing/Female/Creator/Summer Set_F/Mask_F3/Mask_F3.vam";
        const string Moved = "/Custom/Clothing/Female/Creator/SummerSet_V3/Mask_F3.vam";
        const string Latest = Group + ".latest:" + Declared;
        const string V1Item = Group + ".1:" + Declared;
        const string V2Item = Group + ".2:" + Moved;
        const string ScenePath = "Saves/scene/SamePath.json";

        static void Install(bool withV1)
        {
            VarPackage v2 = FileManager.Stub_Install(Group + ".2", "C:/Games/VaMX/AddonPackages/Creator.Pack.2.var", true, 0);
            v2.FileEntries.Add(FileManager.Stub_Entry(Moved.TrimStart('/')));
            if (!withV1) return;
            VarPackage v1 = FileManager.Stub_Install(Group + ".1",
                "C:/Games/VaMX/AddonPackages/Someone/Dependencies/Creator.Pack.1.var", true, 0);
            v1.FileEntries.Add(FileManager.Stub_Entry(Declared.TrimStart('/')));
        }

        static DAZClothingItem Item(string path, bool worn)
        {
            return new DAZClothingItem
            {
                uid = path,
                dynamicRuntimeLoadPath = path,
                displayName = "Mask_F3",
                packageUid = path.Substring(0, path.IndexOf(":/")),
                active = worn,
            };
        }

        static JSONNode Check(VamWorld w, string declared)
        {
            FileManager.Stub_FileText[ScenePath] = "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\","
                + "\"storables\":[{\"id\":\"geometry\",\"clothing\":[{\"id\":\"" + declared
                + "\",\"enabled\":\"true\"}],\"hair\":[]}]}]}";
            SuperController.singleton.isLoading = false;
            SuperController.singleton.LoadedSceneName = "SamePath";
            var payload = new JSONClass();
            payload["tool"] = "load_scene";
            payload["arguments"] = Args.Of("path", ScenePath, "timeout", "1.0", "recover", "false");
            Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(payload, "sp-1")));
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            return w.Bridge.LastReply["content"]["contentCheck"];
        }

        static JSONNode Wear(VamWorld w, string item, float timeout)
        {
            var a = new JSONClass();
            a["atom"] = "Person";
            a["item"] = item;
            a["timeout"] = timeout.ToString(System.Globalization.CultureInfo.InvariantCulture);
            JSONNode immediate = w.Bridge.T_WearItemOp(a, "sp-w");
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString());
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
            return w.Bridge.LastReply["content"];
        }

        [Fact]
        public void A_LATEST_ITEM_VAM_WORE_FROM_AN_OLDER_VERSION_IS_PRESENT()
        {
            using (var w = new VamWorld())
            {
                Install(true);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(V2Item, false), Item(V1Item, true) };

                JSONNode check = Check(w, Latest);

                Assert.Equal(1, check["present"].AsInt);
                Assert.Equal(0, check["missing"].Count);
            }
        }

        [Fact]
        public void THE_NEWEST_VERSIONS_MOVED_FILE_IS_NEVER_A_STAND_IN()
        {
            // Only v2 is installed, and it holds the file elsewhere: the declared item is NOT in
            // the catalog -- not "catalogued but not worn", which would make the recovery wear
            // v2's.
            using (var w = new VamWorld())
            {
                Install(false);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(V2Item, false) };

                JSONNode check = Check(w, Latest);

                Assert.Equal(1, check["missing"].Count);
                Assert.Equal("declared by the scene but not in the Person's catalog",
                    check["missing"][0]["reason"].Value);
                Assert.Equal(0, check["cataloguedNotWorn"].AsInt);
            }
        }

        [Fact]
        public void A_SAME_NAME_IN_ANOTHER_FOLDER_OF_ONE_VERSION_IS_NOT_THE_ITEM()
        {
            // (b) without any '.latest': a concrete address, the same file name elsewhere in the
            // same package.
            using (var w = new VamWorld())
            {
                Install(false);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(V2Item, true) };

                JSONNode check = Check(w, Group + ".2:" + Declared);

                Assert.Equal(0, check["present"].AsInt);
                Assert.Equal(1, check["missing"].Count);
            }
        }

        [Fact]
        public void WEAR_OF_A_LATEST_ITEM_WEARS_THE_VERSION_THAT_HAS_ITS_PATH()
        {
            using (var w = new VamWorld())
            {
                Install(true);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                DAZClothingItem v1 = Item(V1Item, false);
                DAZClothingItem v2 = Item(V2Item, false);
                geo.clothingItems = new[] { v2, v1 };
                geo.Stub_AddItemToggle(v1, false);
                geo.Stub_AddItemToggle(v2, false);
                Atom atom = w.Controller.GetAtomByUid("Person");
                atom.Stub_PendingStorables["Mask_F3Material"] = new JSONStorable();
                atom.Stub_StorablesArriveAtFrame = Time.frameCount + 5;

                JSONNode c = Wear(w, Latest, 15f);

                Assert.Equal("worn", c["status"].Value);
                Assert.Equal(V1Item, c["resolvedUid"].Value);
                Assert.True(geo.Stub_BoolParams["clothing:" + V1Item].val);
                Assert.False(geo.Stub_BoolParams["clothing:" + V2Item].val, "wore a stand-in");
            }
        }

        [Fact]
        public void WEAR_OF_A_LATEST_ITEM_ALREADY_WORN_UNDER_AN_OLDER_VERSION_ADDS_NO_SECOND_ONE()
        {
            // The double-wear itself: v1's item is on the body; wearing the '.latest' address must
            // not put v2's (or any second) copy on.
            using (var w = new VamWorld())
            {
                Install(true);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                DAZClothingItem v1 = Item(V1Item, true);
                DAZClothingItem v2 = Item(V2Item, false);
                geo.clothingItems = new[] { v2, v1 };
                geo.Stub_AddItemToggle(v1, false);
                geo.Stub_AddItemToggle(v2, false);
                geo.Stub_BoolParams["clothing:" + V1Item].val = true;
                Atom atom = w.Controller.GetAtomByUid("Person");
                atom.Stub_PendingStorables["Mask_F3Material"] = new JSONStorable();
                atom.Stub_StorablesArriveAtFrame = Time.frameCount + 5;

                JSONNode c = Wear(w, Latest, 15f);

                Assert.Equal(V1Item, c["resolvedUid"].Value);
                Assert.False(geo.Stub_BoolParams["clothing:" + V2Item].val, "wore a second copy");
            }
        }

        [Fact]
        public void WEAR_REFUSES_A_STAND_IN_AND_SAYS_THE_PACKAGE_LACKS_THE_PATH()
        {
            // Only v2 (the moved file): no stand-in is worn, and the package's own file list ends
            // the wait at once.
            using (var w = new VamWorld())
            {
                Install(false);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                DAZClothingItem v2 = Item(V2Item, false);
                geo.clothingItems = new[] { v2 };
                geo.Stub_AddItemToggle(v2, false);

                JSONNode c = Wear(w, Latest, 5f);

                Assert.NotEqual("worn", c["status"].Value);
                Assert.False(geo.Stub_BoolParams["clothing:" + V2Item].val, "wore a stand-in");
                Assert.True(c["notInPackage"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void THE_CONTENT_STATUS_OP_FINDS_A_LATEST_ITEM_WORN_UNDER_AN_OLDER_VERSION()
        {
            using (var w = new VamWorld())
            {
                Install(true);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                DAZClothingItem v1 = Item(V1Item, true);
                DAZClothingItem v2 = Item(V2Item, false);
                geo.clothingItems = new[] { v2, v1 };
                geo.Stub_AddItemToggle(v2, false);
                geo.Stub_AddItemToggle(v1, false);
                geo.Stub_BoolParams["clothing:" + V1Item].val = true;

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
                JSONNode r = w.Bridge.T_Dispatch(payload, "sp-cs")["content"]["results"][0];

                Assert.Equal("true", r["found"].Value, true);
                Assert.Equal("true", r["active"].Value, true);
                Assert.Equal("clothing:" + V1Item, r["param"].Value);
            }
        }

        [Fact]
        public void A_MOUNT_SAYS_WHICH_VERSION_HELD_THE_ITEM_IT_VERIFIED()
        {
            // mount_package X.2 verifying X.latest:/<path only v1 has> is satisfied by v1's
            // catalogued item; the reply says so instead of reading as "v2 has it".
            using (var w = new VamWorld())
            {
                Install(true);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(V2Item, false), Item(V1Item, false) };
                var a = new JSONClass();
                a["package"] = Group + ".2";
                a["verifyItem"] = Latest;
                a["timeout"] = "2.0";
                JSONNode immediate = w.Bridge.T_MountPackageOp(a, "sp-m");
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString());
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
                JSONNode c = w.Bridge.LastReply["content"];

                Assert.Equal(Group + ".1", c["resolvedPackage"].Value);
            }
        }

        [Fact]
        public void A_MOVED_PATH_REFUSAL_NAMES_THE_OTHER_VERSIONS_THAT_HOLD_IT()
        {
            // The newest version moved the file, and the older one that holds it is installed but
            // not catalogued; the refusal says which version has the path.
            using (var w = new VamWorld())
            {
                Install(true);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                DAZClothingItem v2 = Item(V2Item, false);
                geo.clothingItems = new[] { v2 };
                geo.Stub_AddItemToggle(v2, false);

                JSONNode c = Wear(w, Latest, 5f);

                Assert.True(c["notInPackage"].AsBool, c.ToString(""));
                Assert.Contains(Group + ".1", c["failures"].ToString());
                Assert.False(geo.Stub_BoolParams["clothing:" + V2Item].val, "wore a stand-in");
            }
        }

        [Fact]
        public void CONTENT_STATUS_RESOLVES_THROUGH_THE_SAME_RESOLVER()
        {
            // content-status asks FindDynamicItem. A substring match would take an empty id, or a
            // short uid inside the wanted path, for a hit.
            using (var w = new VamWorld())
            {
                Install(false);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                var builtin = new DAZClothingItem { uid = "Mask", dynamicRuntimeLoadPath = "", displayName = "Mask", active = true };
                geo.clothingItems = new[] { builtin, Item(V2Item, false) };
                geo.Stub_AddItemToggle(builtin, false);
                geo.Stub_BoolParams["clothing:Mask"].val = true;

                var row = new JSONClass();
                row["atom"] = "Person";
                row["item"] = Group + ".2:" + Declared;
                row["kind"] = "clothing";
                var exact = new JSONClass();
                exact["atom"] = "Person";
                exact["item"] = V2Item;
                exact["kind"] = "clothing";
                var items = new JSONArray();
                items.Add(row);
                items.Add(exact);
                var args = new JSONClass();
                args["items"] = items;
                var payload = new JSONClass();
                payload["tool"] = "content-status";
                payload["arguments"] = args;
                JSONNode results = w.Bridge.T_Dispatch(payload, "sp-cs2")["content"]["results"];

                Assert.Equal("false", results[0]["found"].Value, true);
                // The item's OWN state, not "catalogued = on": v2's item is there but not worn.
                Assert.Equal("true", results[1]["found"].Value, true);
                Assert.Equal("false", results[1]["active"].Value, true);
            }
        }
    }
}
