// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-7 (b) (audit 03 rank 6): the rest of 03's SuperController allow-list that has a safe shape.
//
//   reset_physics {frames}: VaM's ResetSimulation(frames, name, hidden). IL: PauseSimulation is the
//     SAME call (every overload delegates to ResetSimulation), so one command covers "pause" and
//     "reset" -- physics is held for N frames, then resumes on its own. VaM gives no readable
//     accessor for its `resetSimulation` flag (the real-assembly compile tier rejects a read), but
//     the flag is a term of VaM's own `freezeAnimation` getter -- so the effect is observable as
//     freezeAnimation going false -> true. If animation was ALREADY frozen that transition cannot be
//     seen, and the reply says so instead of claiming success.
//   show_hidden_atoms {on}: VaM's ToggleShowHiddenAtoms, only when the state differs, read back.
//
// "New scene" is NOT here. The first version pointed agents at SuperController.newSceneName as a file
// for load_scene -- and the live run refuted it: NewScene (IL) loads an EMBEDDED scene
// (newJSONEmbedScene) when one is set, and only otherwise savesDir + newSceneName, else
// newSceneAltName; on the rig that file does not exist. It needs VaM's own NewScene() behind the
// two-call gate (load_scene {new}), which is its own item. ClearScene is decided-no (COVERAGE.md).
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class CommandPhysicsTests
    {
        static JSONNode Cmd(VamWorld w, params object[] kv)
        {
            var p = new JSONClass();
            p["tool"] = "command";
            p["arguments"] = Args.Of(kv);
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        [Fact]
        public void ResetPhysicsHoldsPhysicsThroughVaMsOwnCallAndSeesTheEffect()
        {
            using (var w = new VamWorld())
            {
                w.Controller.autoSimulation = true;
                Assert.False(w.Controller.freezeAnimation);   // before-state

                JSONNode r = Cmd(w, "command", "reset_physics", "frames", "45");   // not the default (30)

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(45, w.Controller.Stub_LastResetFrames);
                Assert.True(w.Controller.freezeAnimation);     // VaM's own aggregate shows the hold
                Assert.Equal(45, r["content"]["frames"].AsInt);
                Assert.True(r["content"]["verified"].AsBool);
            }
        }

        [Fact]
        public void ResetPhysicsWhenAlreadyFrozenSaysItCouldNotSeeTheEffect()
        {
            using (var w = new VamWorld())
            {
                w.Controller.autoSimulation = true;
                w.Controller.SetFreezeAnimation(true);

                JSONNode r = Cmd(w, "command", "reset_physics", "frames", "10");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(r["content"]["verified"].AsBool);
                Assert.Contains("already frozen", r["content"]["note"].Value);
            }
        }

        [Fact]
        public void AHoldThatDoesNotTakeIsAReadbackMismatchNotASuccess()
        {
            using (var w = new VamWorld())
            {
                w.Controller.autoSimulation = true;
                w.Controller.Stub_ResetRefuses = true;
                JSONNode r = Cmd(w, "command", "reset_physics", "frames", "10");
                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        [Fact]
        public void ResetPhysicsDefaultsToAShortHoldAndRefusesNonsense()
        {
            using (var w = new VamWorld())
            {
                w.Controller.autoSimulation = true;
                JSONNode ok = Cmd(w, "command", "reset_physics");
                Assert.True(ok["ok"].AsBool, ok.ToString(""));
                Assert.True(w.Controller.Stub_LastResetFrames > 0);

                JSONNode neg = Cmd(w, "command", "reset_physics", "frames", "0");
                Assert.Equal("bad_request", neg["category"].Value);
                JSONNode huge = Cmd(w, "command", "reset_physics", "frames", "100000");
                Assert.Equal("bad_request", huge["category"].Value);
            }
        }

        [Fact]
        public void ShowHiddenAtomsTogglesOnlyWhenTheStateDiffersAndReadsItBack()
        {
            using (var w = new VamWorld())
            {
                JSONNode on = Cmd(w, "command", "show_hidden_atoms", "on", "true");
                Assert.True(on["ok"].AsBool, on.ToString(""));
                Assert.True(w.Controller.showHiddenAtoms);
                Assert.Equal(1, w.Controller.Stub_ToggleHiddenCalls);

                JSONNode again = Cmd(w, "command", "show_hidden_atoms", "on", "true");
                Assert.True(again["ok"].AsBool);
                Assert.Equal(1, w.Controller.Stub_ToggleHiddenCalls);   // a toggle would flip it OFF

                JSONNode off = Cmd(w, "command", "show_hidden_atoms", "on", "false");
                Assert.False(w.Controller.showHiddenAtoms);
                Assert.Equal("false", off["content"]["showHiddenAtoms"].Value);
            }
        }

        [Fact]
        public void ShowHiddenAtomsNeedsAnExplicitOn()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Cmd(w, "command", "show_hidden_atoms");
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("'on'", r["error"].Value);   // refused for THAT reason
                Assert.Equal(0, w.Controller.Stub_ToggleHiddenCalls);
            }
        }

        [Fact]
        public void GetStateReportsWhetherHiddenAtomsAreShown()
        {
            using (var w = new VamWorld())
            {
                w.Controller.ToggleShowHiddenAtoms();
                var p = new JSONClass();
                p["tool"] = "get_state";
                p["arguments"] = new JSONClass();
                JSONNode r = w.Bridge.T_Dispatch(p, "req-1");
                Assert.True(r["content"]["showHiddenAtoms"].AsBool);
            }
        }
    }
}
