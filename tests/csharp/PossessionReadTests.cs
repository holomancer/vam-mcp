// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-028 (Possession Manager session, 2026-11-14): nothing in the MCP could read a controller's
// possession or link target, so "does a pose load end VaM's possession, or only cut the link?" was
// unanswerable MCP-only (it took ClaudeBridge reflection). Two reads:
//  * get_transform reports the controller's own `possessed` and its link target ("atom:rigidbody",
//    "" for none) -- the same `linkTo` form link_controller reads back;
//  * get_state reports VaM's possession SLOTS (head, both hands, both Leap hands, trackers 1-8):
//    which controller each holds. VaM keeps them in private SuperController fields (IL of
//    ClearPossess, 2026-11-14), read by name; a field this VaM build lacks reads "unavailable".
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class PossessionReadTests
    {
        static JSONNode Read(VamWorld w, string atom, string controller)
        {
            return w.Bridge.T_TransformOp(Args.Of("atom", atom, "controller", controller), "r");
        }

        static JSONNode State(VamWorld w)
        {
            var p = new JSONClass();
            p["tool"] = "get_state";
            p["arguments"] = new JSONClass();
            JSONNode r = w.Bridge.T_Dispatch(p, "req-1");
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        [Fact]
        public void GetTransformReportsWhetherTheControllerIsPossessed()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Goth", "headControl", "hipControl");
                VamWorld.Ctrl(atom, "headControl").possessed = true;

                Assert.True(Read(w, "Goth", "headControl")["content"]["possessed"].AsBool);
                JSONNode hip = Read(w, "Goth", "hipControl")["content"];
                Assert.Equal("false", hip["possessed"].Value);   // present, and false
            }
        }

        [Fact]
        public void GetTransformNamesTheLinkTargetAsAtomColonRigidbody()
        {
            using (var w = new VamWorld())
            {
                var goth = w.AddPerson("Goth", "hipControl");
                var guy = w.AddPerson("Guy", "control");
                var hip = new Rigidbody { name = "hip" };
                guy.linkableRigidbodies = new[] { new Rigidbody { name = "chest" }, hip };
                VamWorld.Ctrl(goth, "hipControl").linkToRB = hip;

                Assert.Equal("Guy:hip", Read(w, "Goth", "hipControl")["content"]["linkTo"].Value);
            }
        }

        [Fact]
        public void NoLinkReadsAsEmptyNotOmitted()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Goth", "hipControl");
                JSONClass c = (JSONClass)Read(w, "Goth", "hipControl")["content"];
                Assert.True(c.HasKey("linkTo"));
                Assert.Equal("", c["linkTo"].Value);
            }
        }

        [Fact]
        public void ALinkToARigidbodyNoAtomOwnsIsNamedByTheRigidbodyAlone()
        {
            using (var w = new VamWorld())
            {
                var goth = w.AddPerson("Goth", "hipControl");
                VamWorld.Ctrl(goth, "hipControl").linkToRB = new Rigidbody { name = "Stray" };

                Assert.Equal("Stray", Read(w, "Goth", "hipControl")["content"]["linkTo"].Value);
            }
        }

        [Fact]
        public void GetStateNamesWhatEachPossessionSlotHolds()
        {
            using (var w = new VamWorld())
            {
                var goth = w.AddPerson("Goth", "headControl", "rHandControl");
                w.Controller.Stub_SetPossessionSlot("headPossessedController", VamWorld.Ctrl(goth, "headControl"));
                w.Controller.Stub_SetPossessionSlot("tracker3PossessedController", VamWorld.Ctrl(goth, "rHandControl"));

                JSONNode slots = State(w)["possession"];

                Assert.Equal("Goth:headControl", slots["head"].Value);
                Assert.Equal("Goth:rHandControl", slots["tracker3"].Value);
                Assert.Equal("", slots["leftHand"].Value);
                Assert.Equal("", slots["rightHand"].Value);
                // Every slot is present, so an empty one reads "nothing", never "unknown".
                foreach (string k in new[] { "head", "leftHand", "rightHand", "leapLeftHand",
                                             "leapRightHand", "tracker1", "tracker8" })
                    Assert.True(((JSONClass)slots).HasKey(k), k);
            }
        }

        // ------------------------------------------------------------ review of 492c70a

        static readonly string[] AllSlots = { "head", "leftHand", "rightHand", "leapLeftHand",
            "leapRightHand", "tracker1", "tracker2", "tracker3", "tracker4", "tracker5", "tracker6",
            "tracker7", "tracker8" };

        [Fact]
        public void AllThirteenSlotsAreReported()
        {
            using (var w = new VamWorld())
            {
                JSONClass slots = (JSONClass)State(w)["possession"];
                foreach (string k in AllSlots) Assert.True(slots.HasKey(k), k);
                Assert.Equal(AllSlots.Length, slots.Count);
            }
        }

        [Fact]
        public void AMissingOrWrongTypedSlotFieldReadsUnavailableNotEmpty()
        {
            // "" would claim "nothing is possessed" when the truth is "this VaM build cannot say".
            using (var w = new VamWorld())
            {
                var missing = VamMcp.VamMcpBridge.T_Slot("head", null);
                // A field of the WRONG TYPE (a string) is as unusable as a missing one.
                var wrongType = VamMcp.VamMcpBridge.T_Slot("leftHand",
                    typeof(SuperController).GetField("errorLog",
                        System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic));

                JSONNode slots = VamMcp.VamMcpBridge.T_PossessionSlots(w.Controller,
                    new[] { missing, wrongType });

                Assert.Equal("unavailable", slots["head"].Value);
                Assert.Equal("unavailable", slots["leftHand"].Value);
            }
        }

        [Fact]
        public void AControllerWithNoAtomIsNamedByItself()
        {
            using (var w = new VamWorld())
            {
                var loose = new FreeControllerV3 { name = "CenterEyeAnchor" };
                w.Controller.Stub_SetPossessionSlot("headPossessedController", loose);

                Assert.Equal("CenterEyeAnchor", State(w)["possession"]["head"].Value);
            }
        }
    }
}
