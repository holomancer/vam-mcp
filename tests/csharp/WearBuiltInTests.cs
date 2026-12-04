// G-037 item 6 (live 2026-11-27): vam_core_wear refused 'SimV2 Hair' (it wanted a package path),
// while set_param geometry "hair:SimV2 Hair" true/false worked and describe_atom geometry (bool)
// lists exactly that catalog. A built-in item is in the same catalog, behind the same toggle, so
// wear takes it: by its catalog uid, or by the toggle name, with nothing mounted.
using System.Collections.Generic;
using MVR.FileManagement;
using SimpleJSON;
using UnityEngine;
using VamMcp;

namespace VamMcp.Tests
{
    public class WearBuiltInTests
    {
        static DAZCharacterSelector Person(VamWorld w, out Atom atom)
        {
            DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
            atom = w.Controller.GetAtomByUid("Person");
            var hair = new DAZHairGroup { uid = "SimV2 Hair", displayName = "SimV2 Hair" };
            var tee = new DAZClothingItem { uid = "Tank Top", displayName = "Tank Top" };
            geo.hairItems = new[] { hair };
            geo.clothingItems = new[] { tee };
            geo.Stub_AddItemToggle(hair, true);
            geo.Stub_AddItemToggle(tee, false);
            return geo;
        }

        static void MeshArrives(Atom atom, string prefix)
        {
            atom.Stub_PendingStorables[prefix + "Material"] = new JSONStorable();
            atom.Stub_StorablesArriveAtFrame = Time.frameCount + 3;
        }

        static JSONClass Args_(string item, string kind = null, bool? worn = null)
        {
            var a = new JSONClass();
            a["atom"] = "Person";
            a["item"] = item;
            if (kind != null) a["kind"] = kind;
            if (worn.HasValue) a["worn"] = worn.Value ? "true" : "false";
            return a;
        }

        static JSONNode Run(VamWorld w, JSONClass args, string id = "w1")
        {
            JSONNode immediate = w.Bridge.T_WearItemOp(args, id);
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), "must defer; got " + immediate);
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            Assert.Equal(1, w.Bridge.ReplyCountFor(id));
            return w.Bridge.LastReply;
        }

        [Fact]
        public void WearAcceptsABuiltInHairByItsCatalogUid()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Person(w, out atom);
                MeshArrives(atom, "SimV2Hair");

                JSONNode c = Run(w, Args_("SimV2 Hair", "hair"))["content"];

                Assert.True(c["worn"].AsBool, c.ToString(""));
                Assert.Equal("hair:SimV2 Hair", c["paramKey"].Value);
                Assert.True(geo.Stub_BoolParams["hair:SimV2 Hair"].val);
                Assert.Equal("", c["package"].Value);   // nothing mounted for a built-in
            }
        }

        // G-040 finding 3 (live 2026-11-28): 'SimV2 Hair' registers NO material storable, so wear
        // waited 15 s and said load_timeout / worn:false while it was plainly on. IL: VaM sets
        // JSONStorableDynamic.ready in OnLoadComplete, after RegisterDynamicObjs, and counts its
        // "loaded hair items" by it (DAZCharacterSelector.ReportMemory). A built-in item is loaded
        // when VaM says ready.
        [Fact]
        public void ABuiltInHairWithNoMaterialsIsWornOnceVaMSaysReady()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Person(w, out atom);
                geo.hairItems[0].ready = true;
                JSONClass a = Args_("SimV2 Hair", "hair");
                a["timeout"] = "1.0";

                JSONNode c = Run(w, a)["content"];

                Assert.True(c["worn"].AsBool, c.ToString(""));
                Assert.Equal("worn", c["status"].Value);
                Assert.Equal("ready", c["loadedBy"].Value);
                Assert.True(c["itemReady"].AsBool);
                Assert.True(c["reverified"].AsBool, c.ToString(""));
                Assert.True(c["waitedForMeshSec"].AsFloat < 0.5f, c.ToString(""));
            }
        }

        // ...but `ready` is NOT loaded for a runtime item (a package or loose .vam): VaM's own
        // creator flow waits for ready and only THEN loads the .vam (DelayLoadHairCreatorItem ->
        // DAZRuntimeCreator.LoadFromPath). Those keep the material/sim signal.
        [Fact]
        public void ARuntimeItemThatIsReadyWithoutMaterialsStillWaits()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Person(w, out atom);
                geo.hairItems[0].ready = true;
                geo.hairItems[0].isDynamicRuntimeLoaded = true;
                JSONClass a = Args_("SimV2 Hair", "hair");
                a["timeout"] = "0.3";

                JSONNode c = Run(w, a)["content"];

                Assert.False(c["worn"].AsBool, c.ToString(""));
                Assert.Equal("load_timeout", c["status"].Value);
            }
        }

        [Fact]
        public void ABuiltInThatIsNotReadyAndHasNoMaterialsStillTimesOut()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                Person(w, out atom);
                JSONClass a = Args_("SimV2 Hair", "hair");
                a["timeout"] = "0.3";

                JSONNode c = Run(w, a)["content"];

                Assert.Equal("load_timeout", c["status"].Value);
                Assert.False(c["itemReady"].AsBool);
            }
        }

        [Fact]
        public void AnItemWhoseMaterialsArriveSaysSo()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                Person(w, out atom);
                MeshArrives(atom, "SimV2Hair");

                JSONNode c = Run(w, Args_("SimV2 Hair", "hair"))["content"];

                Assert.Equal("subStorables", c["loadedBy"].Value);
            }
        }

        [Fact]
        public void TheToggleNameWorksAndSetsTheKind()
        {
            // describe_atom geometry lists 'hair:SimV2 Hair': that exact string is accepted.
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Person(w, out atom);
                MeshArrives(atom, "SimV2Hair");

                JSONNode c = Run(w, Args_("hair:SimV2 Hair"))["content"];

                Assert.True(c["worn"].AsBool, c.ToString(""));
                Assert.Equal("hair", c["kind"].Value);
                Assert.True(geo.Stub_BoolParams["hair:SimV2 Hair"].val);
            }
        }

        [Fact]
        public void ABuiltInComesOffWithWornFalse()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Person(w, out atom);
                geo.Stub_BoolParams["clothing:Tank Top"].val = true;

                JSONNode c = Run(w, Args_("clothing:Tank Top", null, false))["content"];

                Assert.Equal("removed", c["status"].Value);
                Assert.False(geo.Stub_BoolParams["clothing:Tank Top"].val);
            }
        }

        [Fact]
        public void APrefixThatContradictsKindIsRefusedUpFront()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                Person(w, out atom);

                JSONNode r = w.Bridge.T_WearItemOp(Args_("hair:SimV2 Hair", "clothing"), "w1");

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void AnUnknownBuiltInNameGivesCandidatesAndTheRoute()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                Person(w, out atom);

                JSONNode c = Run(w, Args_("simv2", "hair"))["content"];

                Assert.False(c["worn"].AsBool);
                Assert.Equal("item_not_found", c["status"].Value);
                Assert.Equal("SimV2 Hair", c["candidates"][0].Value);
                Assert.Contains("vam_core_describe_atom", c["failures"][0].Value);
                Assert.Contains("'bool'", c["failures"][0].Value);
            }
        }

        [Fact]
        public void ABareFilenameIsNotMountedAndEndsAsNotFound()
        {
            // It used to be refused up front ("full addressed path"); it is now looked up as a
            // catalog name, finds nothing, and says how to name a built-in or a package item.
            using (var w = new VamWorld())
            {
                Atom atom;
                Person(w, out atom);

                JSONNode c = Run(w, Args_("heels.vam"))["content"];

                Assert.Equal("item_not_found", c["status"].Value);
                Assert.Equal(0, c["candidates"].Count);
                Assert.Contains("Creator.Pack.1:/", c["failures"][0].Value);
            }
        }

        [Fact]
        public void AnEmptyItemIsStillRefusedUpFront()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                Person(w, out atom);

                JSONNode r = w.Bridge.T_WearItemOp(Args_(""), "w1");

                Assert.False(r["ok"].AsBool);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        // --- review fixes ----------------------------------------------------------------------

        [Fact]
        public void ABuiltInWearAsksVpbForNothing()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                Person(w, out atom);
                MeshArrives(atom, "SimV2Hair");
                int asked = 0;
                w.Bridge.Stub_Vpb = delegate(string uid) { asked++; return null; };

                Run(w, Args_("SimV2 Hair", "hair"));

                Assert.Equal(0, asked);
            }
        }

        [Fact]
        public void ATogglePrefixOnAPackageItemIsStrippedAndThePackageMounted()
        {
            // Review I5: describe_atom lists a package item as 'clothing:<uid>', and the uid is
            // often a path. The prefix comes off; the path is mounted as usual.
            using (var w = new VamWorld())
            {
                const string Item = "Creator.Heels.1:/Custom/Clothing/Female/Creator/Heels/heels.vam";
                MVR.FileManagement.FileManager.Stub_Install(
                    "Creator.Heels.1", "C:/Games/VaMX/AddonPackages/Creator.Heels.1.var", true, 6);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                Atom atom = w.Controller.GetAtomByUid("Person");
                var heels = new DAZClothingItem
                {
                    uid = Item, dynamicRuntimeLoadPath = Item, displayName = "Heels",
                    packageUid = "Creator.Heels.1",
                };
                geo.clothingItems = new[] { heels };
                geo.Stub_AddItemToggle(heels, false);
                MeshArrives(atom, "Heels");

                JSONNode c = Run(w, Args_("clothing:" + Item))["content"];

                Assert.True(c["worn"].AsBool, c.ToString(""));
                Assert.Equal("Creator.Heels.1", c["package"].Value);
            }
        }

        [Fact]
        public void ALooseCustomPathIsWornWithoutAMount()
        {
            using (var w = new VamWorld())
            {
                const string Loose = "Custom/Clothing/Female/Me/Top/top.vam";
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                Atom atom = w.Controller.GetAtomByUid("Person");
                var top = new DAZClothingItem
                {
                    uid = "Me:Top", dynamicRuntimeLoadPath = Loose, displayName = "Top",
                };
                geo.clothingItems = new[] { top };
                geo.Stub_AddItemToggle(top, false);
                MeshArrives(atom, "Top");

                JSONNode c = Run(w, Args_(Loose))["content"];

                Assert.True(c["worn"].AsBool, c.ToString(""));
                Assert.Equal("", c["package"].Value);
            }
        }
    }
}
