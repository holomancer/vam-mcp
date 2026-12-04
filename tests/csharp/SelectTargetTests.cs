// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-018 (Possession Manager, D23): `command select_target` ANSWERS a select mode VaM is showing --
// the sphere picker a plugin starts with SelectModePossessAndAlign -- exactly as clicking that sphere
// does: it hands VaM's own SelectTarget to VaM's own ProcessSelectDoSelect (IL, 2026-11-13), and then
// reads the effect back. Plain Possess / TwoStagePossess are completed in VaM only by a VR controller
// GRAB, so they are refused with that reason rather than faked.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class SelectTargetTests
    {
        static JSONNode Cmd(VamWorld w, params object[] kv)
        {
            var p = new JSONClass();
            p["tool"] = "command";
            p["arguments"] = Args.Of(kv);
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        [Fact]
        public void PossessAndAlignIsAnsweredThroughVamsOwnClickPathAndReadBack()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Goth", "control", "headControl");
                w.Controller.SelectModePossessAndAlign();

                JSONNode r = Cmd(w, "command", "select_target", "atom", "Goth", "controller", "head");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(VamWorld.Ctrl(atom, "headControl").possessed);
                Assert.Equal(1, w.Controller.Stub_DoSelectCalls);  // VaM's path, not ours
                Assert.Equal("PossessAndAlign", r["content"]["modeBefore"].Value);
                Assert.Equal("Off", r["content"]["modeAfter"].Value);  // desktop: the mode ends
                Assert.True(r["content"]["possessed"].AsBool);
            }
        }

        [Fact]
        public void APickVamTookWithoutPossessingIsReportedNotClaimed()
        {
            // DEFENSIVE: VaM only offers grabbable controllers, so this needs the controller to
            // change between the offer and the click. HeadPossess then returns early (IL): the click
            // happened, nothing is possessed -- and the op must say so rather than claim it.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Goth", "control", "headControl");
                w.Controller.SelectModePossessAndAlign();
                var head = VamWorld.Ctrl(atom, "headControl");
                head.canGrabPosition = false;
                head.canGrabRotation = false;

                JSONNode r = Cmd(w, "command", "select_target", "atom", "Goth", "controller", "head");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Equal(1, w.Controller.Stub_DoSelectCalls);
                Assert.False(head.possessed);
            }
        }

        [Fact]
        public void UnpossessIsAnsweredAndTheControllerIsReleased()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Goth", "control", "headControl");
                w.Controller.SelectModePossessAndAlign();
                Assert.True(Cmd(w, "command", "select_target", "atom", "Goth", "controller", "head")["ok"].AsBool);
                w.Controller.SelectModeUnpossess();   // offers only what is possessed

                JSONNode r = Cmd(w, "command", "select_target", "atom", "Goth", "controller", "headControl");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(VamWorld.Ctrl(atom, "headControl").possessed);
                Assert.True(r["content"]["possessedBefore"].AsBool);
                Assert.False(r["content"]["possessed"].AsBool);
            }
        }

        [Fact]
        public void APossessionVamDidNotMakeIsNotReleasedAndTheOpSaysSo()
        {
            // Real ClearPossess releases only what VaM itself possessed. A controller a PLUGIN marked
            // possessed is offered by Unpossess, clicked -- and stays possessed: readback_mismatch.
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Goth", "control", "headControl");
                VamWorld.Ctrl(atom, "headControl").possessed = true;
                w.Controller.SelectModeUnpossess();

                JSONNode r = Cmd(w, "command", "select_target", "atom", "Goth", "controller", "head");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.True(VamWorld.Ctrl(atom, "headControl").possessed);
            }
        }

        [Fact]
        public void NoActiveSelectModeIsRefused()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Goth", "control", "headControl");
                JSONNode r = Cmd(w, "command", "select_target", "atom", "Goth", "controller", "head");
                Assert.False(r["ok"].AsBool);
                Assert.Contains("no select mode", r["error"].Value);
                Assert.Equal(0, w.Controller.Stub_DoSelectCalls);
            }
        }

        [Theory]
        [InlineData("possess")]
        [InlineData("twostage")]
        public void AModeVamCompletesOnlyByAVrGrabIsRefusedWithThatReason(string which)
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Goth", "control", "headControl", "rHandControl");
                if (which == "possess") w.Controller.SelectModePossess(true);
                else w.Controller.SelectModeTwoStagePossess();

                JSONNode r = Cmd(w, "command", "select_target", "atom", "Goth", "controller", "rHand");

                Assert.False(r["ok"].AsBool);
                Assert.Contains("VR controller", r["error"].Value);
                Assert.Equal(0, w.Controller.Stub_DoSelectCalls);
                Assert.False(VamWorld.Ctrl(atom, "rHandControl").possessed);
            }
        }

        [Fact]
        public void ASphereVamIsNotShowingIsRefusedAndTheOfferedOnesAreNamed()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Goth", "control", "headControl", "lFootControl");
                // A REAL controller VaM leaves out of the pick: it resolves, but is not on offer.
                VamWorld.Ctrl(atom, "lFootControl").possessable = false;
                w.Controller.SelectModePossessAndAlign();

                JSONNode r = Cmd(w, "command", "select_target", "atom", "Goth", "controller", "lFoot");

                Assert.False(r["ok"].AsBool);
                Assert.Contains("Goth:headControl", r["error"].Value);  // what IS on offer
                Assert.Contains("2 offered", r["error"].Value);          // and how many
                Assert.Equal(0, w.Controller.Stub_DoSelectCalls);
            }
        }

        [Fact]
        public void AnUnknownAtomIsRefused()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Goth", "control", "headControl");
                w.Controller.SelectModePossessAndAlign();
                JSONNode r = Cmd(w, "command", "select_target", "atom", "Nobody", "controller", "head");
                Assert.False(r["ok"].AsBool);
                Assert.Equal(0, w.Controller.Stub_DoSelectCalls);
            }
        }

        [Fact]
        public void GetStateReportsTheActiveSelectMode()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Goth", "control", "headControl");
                var p = new JSONClass();
                p["tool"] = "get_state";
                p["arguments"] = new JSONClass();
                Assert.Equal("Off", w.Bridge.T_Dispatch(p, "r")["content"]["selectMode"].Value);
                w.Controller.SelectModePossessAndAlign();
                Assert.Equal("PossessAndAlign", w.Bridge.T_Dispatch(p, "r")["content"]["selectMode"].Value);
            }
        }
    }
}
