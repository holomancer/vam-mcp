// wear_item's smaller promises: the hair catalog, the reply's echo fields, the timeout clamp, the
// one-per-package lane and the wire op's arguments.
//
// The clamp is wear's own, 0.5-120 s; mounting has another, 0.5-60 s, so a test of one says nothing
// about the other. A wrong value in any of these would not change the render, so only a test that
// reads the field can catch it.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class WearItemCoverageTests
    {
        const string Pkg = "Creator.Heels.1";
        const string ItemPath = Pkg + ":/Custom/Clothing/Female/Creator/Heels/Heels.vam";
        const string HairPkg = "Creator.Hairs.1";
        const string HairPath = HairPkg + ":/Custom/Hair/Female/Creator/Bob/Bob.vam";
        const string VarPath = "C:/Games/VaMX/AddonPackages/Creator.Heels.1.var";
        const string HairVarPath = "C:/Games/VaMX/AddonPackages/Creator.Hairs.1.var";

        static DAZCharacterSelector Dressed(VamWorld w, out Atom atom)
        {
            MVR.FileManagement.FileManager.Stub_Install(Pkg, VarPath, true, 6);
            DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
            var item = new DAZClothingItem
            {
                uid = "Creator:Heels",
                dynamicRuntimeLoadPath = ItemPath,
                displayName = "Heels",
                packageUid = Pkg,
            };
            geo.clothingItems = new[] { item };
            geo.Stub_AddItemToggle(item, false);
            atom = w.Controller.GetAtomByUid("Person");
            return geo;
        }

        /// <summary>The HAIR analogue -- the whole point of the kind:"hair" gap.</summary>
        static DAZCharacterSelector Haired(VamWorld w, out Atom atom)
        {
            MVR.FileManagement.FileManager.Stub_Install(HairPkg, HairVarPath, true, 6);
            DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
            var item = new DAZHairGroup
            {
                uid = "Creator:Bob",
                dynamicRuntimeLoadPath = HairPath,
                displayName = "Bob",
                packageUid = HairPkg,
            };
            geo.hairItems = new[] { item };
            geo.Stub_AddItemToggle(item, true);
            atom = w.Controller.GetAtomByUid("Person");
            return geo;
        }

        static void MeshArrivesAt(Atom atom, string prefix, int frame)
        {
            atom.Stub_PendingStorables[prefix + "MaterialA"] = new JSONStorable();
            atom.Stub_PendingStorables[prefix + "MaterialB"] = new JSONStorable();
            atom.Stub_StorablesArriveAtFrame = frame;
        }

        static JSONClass WearArgs(string item, string kind, string worn, string timeout)
        {
            var a = new JSONClass();
            a["atom"] = "Person";
            a["item"] = item;
            if (kind != null) a["kind"] = kind;
            if (worn != null) a["worn"] = worn;
            if (timeout != null) a["timeout"] = timeout;
            return a;
        }

        static JSONNode RunWear(VamWorld w, JSONClass args)
        {
            w.Bridge.T_WearItemOp(args, "r1");
            int last = w.Bridge.Stub_StartedCoroutines.Count - 1;
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[last]);
            return w.Bridge.LastReply;
        }

        // --- enable reaches the mount through wear -----------------------------------------------

        [Fact]
        public void WearWithEnableEnablesAUserDisabledPackage()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, out atom);
                MVR.FileManagement.VarPackage vp = MVR.FileManagement.FileManager.GetPackage(Pkg);
                vp.Stub_InitEnabled(false);
                MVR.FileManagement.FileManager.Stub_Files.Add(VarPath + ".disabled");
                MeshArrivesAt(atom, "Creator:Heels", Time.frameCount + 5);
                JSONClass args = WearArgs(ItemPath, null, null, "2");
                args["enable"] = "true";

                JSONNode c = RunWear(w, args)["content"];

                Assert.True(vp.Enabled, c.ToString(""));
                Assert.False(MVR.FileManagement.FileManager.Stub_Files.Contains(VarPath + ".disabled"));
                Assert.True(c["enabledUserDisabled"].AsBool);
                Assert.True(c["userDisabled"].AsBool);  // the first mount's account survives
            }
        }

        // --- the HAIR path through the wear op ------------------------------------------------

        [Fact]
        public void HairIsWornThroughTheSameOp()
        {
            // The catalogs are SEPARATE arrays on the geometry (hairItems vs clothingItems), so the
            // resolver takes a different branch for hair.
            using (var w = new VamWorld())
            {
                Atom atom;
                Haired(w, out atom);
                MeshArrivesAt(atom, "Creator:Bob", Time.frameCount + 5);

                JSONNode c = RunWear(w, WearArgs(HairPath, "hair", null, null))["content"];

                Assert.True(c["worn"].AsBool, c.ToString(""));
                Assert.Equal("hair", c["kind"].Value);
            }
        }

        [Fact]
        public void AskingForHairDoesNotFindAClothingItemOfTheSameName()
        {
            // The branch that matters: `kind` must actually select the catalog. If it did not, a
            // hair request would resolve the CLOTHING item and report success for the wrong thing.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, out atom);   // ONLY clothing exists

                JSONNode c = RunWear(w, WearArgs(ItemPath, "hair", null, null))["content"];

                Assert.False(c["worn"].AsBool);
                Assert.Equal("item_not_found", c["status"].Value);
                Assert.Equal("hair", c["kind"].Value);
            }
        }

        // --- the reply's echo fields ------------------------------------------------------------

        [Fact]
        public void TheReportEchoesWhatWasRequested()
        {
            // `requestedWorn` and `kind` are how a caller tells a REMOVAL that succeeded from a
            // WEAR that failed -- both report worn=false.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, out atom);
                MeshArrivesAt(atom, "Creator:Heels", Time.frameCount + 5);

                JSONNode c = RunWear(w, WearArgs(ItemPath, null, "false", null))["content"];

                Assert.False(c["requestedWorn"].AsBool);
                Assert.Equal("clothing", c["kind"].Value);
                Assert.Equal("removed", c["status"].Value);
            }
        }

        [Fact]
        public void ItemActiveIsReportedOnASuccessfulWear()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, out atom);
                MeshArrivesAt(atom, "Creator:Heels", Time.frameCount + 5);

                JSONNode c = RunWear(w, WearArgs(ItemPath, null, null, null))["content"];

                Assert.True(c["itemActive"].AsBool, c.ToString(""));
            }
        }

        // --- the timeout clamp ------------------------------------------------------------------

        [Fact]
        public void AnAbsurdTimeoutIsClampedRatherThanHonoured()
        {
            // Wear clamps to 120s. Without this, a caller could hold the single VaM lane as long as
            // it liked.
            //
            // THE FIXTURE IS THE TEST. If the mesh arrived, the wait loop would exit early and the
            // budget would not be spent, clamp or no clamp. So the mesh must NEVER arrive, and the
            // op burns its whole budget: clamped, that is 120 simulated seconds (~7,200 frames) and
            // finishes inside the cap below; unclamped it would be 99,999 seconds and the runner
            // throws long before.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, out atom);   // no MeshArrivesAt: the sub-storables never register

                w.Bridge.T_WearItemOp(WearArgs(ItemPath, null, null, "99999"), "r1");
                int last = w.Bridge.Stub_StartedCoroutines.Count - 1;
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[last], 20000);

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.False(c["worn"].AsBool);                      // it timed out, as designed
                Assert.Equal("load_timeout", c["status"].Value);
                Assert.True(c["waitedForMeshSec"].AsFloat <= 130f, c["waitedForMeshSec"].Value);
            }
        }

        [Fact]
        public void ANegativeTimeoutIsFlooredRatherThanTreatedAsGiveUpNow()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, out atom);
                MeshArrivesAt(atom, "Creator:Heels", Time.frameCount + 2);

                JSONNode c = RunWear(w, WearArgs(ItemPath, null, null, "-50"))["content"];

                // Floored to 0.5s. A negative budget passed through would make every call fail
                // before the mesh could possibly arrive.
                Assert.True(c["worn"].AsBool, c.ToString(""));
            }
        }

        // --- the single-flight lane --------------------------------------------------------------

        [Fact]
        public void ASecondWearOfTheSamePackageIsRefusedWhileTheFirstIsInFlight()
        {
            // Two concurrent mounts of one package would race each other's recovery, so the wear op
            // takes the package's lane too.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, out atom);
                MeshArrivesAt(atom, "Creator:Heels", Time.frameCount + 500);   // stays in flight

                w.Bridge.T_WearItemOp(WearArgs(ItemPath, null, null, null), "r1");  // not completed
                JSONNode reply = w.Bridge.T_WearItemOp(WearArgs(ItemPath, null, null, null), "r2");

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("queue_full", reply["category"].Value);
            }
        }

        [Fact]
        public void ADifferentPackageIsNotBlockedByThatLane()
        {
            // The negative control. A lane keyed too broadly would serialise unrelated content and
            // look identical to the test above.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, out atom);
                MVR.FileManagement.FileManager.Stub_Install(HairPkg, HairVarPath, true, 6);
                MeshArrivesAt(atom, "Creator:Heels", Time.frameCount + 500);

                w.Bridge.T_WearItemOp(WearArgs(ItemPath, null, null, null), "r1");
                JSONNode reply = w.Bridge.T_WearItemOp(WearArgs(HairPath, "hair", null, null), "r2");

                // It may fail for its own reasons, but NOT because the heels lane is busy.
                Assert.NotEqual("queue_full", reply["category"].Value);
            }
        }

        // --- argument handling -------------------------------------------------------------------

        [Fact]
        public void KindAndTimeoutAreAcceptedArgumentsOfTheWireOp()
        {
            // The hub forwards both when the caller gives them, so the WIRE op must take them.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, out atom);
                MeshArrivesAt(atom, "Creator:Heels", Time.frameCount + 5);

                JSONNode c = RunWear(w, WearArgs(ItemPath, "clothing", null, "30"))["content"];

                Assert.True(c["worn"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void AnUnknownKindIsRefused()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, out atom);
                JSONNode reply = w.Bridge.T_WearItemOp(WearArgs(ItemPath, "shoes", null, null), "r1");
                Assert.False(reply["ok"].AsBool);
            }
        }
    }
}
