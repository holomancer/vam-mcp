// G-037 item 7 (found live 2026-11-27 on VaM's empty startup scene): get_state read frozen=true,
// autoSimulation=false; set_mode unfreeze replied flagMasked/autoSimulationOff and play_mode left
// frozenAfter=true, so a Person's bodies never followed their controllers -- and nothing said how
// to get physics running.
//
// IL (2026-11-27): _autoSimulation starts TRUE and goes false only via PauseAutoSimulation(flag); it
// comes back once the held flag is raised. ActivateWorldUI holds a "World UI Active" flag that
// DeactivateWorldUI raises, and LoadCo (every scene load, NewScene included) calls DeactivateWorldUI.
// The readable holders are worldUIActivated and pauseAutoSimulation; the rest are private.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class PhysicsPausedTests
    {
        static JSONNode Call(VamWorld w, string tool, JSONClass args)
        {
            var p = new JSONClass();
            p["tool"] = tool;
            p["arguments"] = args;
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        static void StartupScene(VamWorld w)
        {
            // What the live check saw: no scene, the world UI up, physics paused.
            w.Controller.autoSimulation = false;
            w.Controller.Stub_SetWorldUi(true);
        }

        [Fact]
        public void UnfreezeOnTheStartupSceneNamesTheWorldUiAndTheRoute()
        {
            using (var w = new VamWorld())
            {
                StartupScene(w);

                JSONNode c = w.Bridge.T_FreezeOp(Args.Of("on", "false"))["content"];

                Assert.Equal("worldUi", c["physicsPaused"]["by"].Value);
                string fix = c["physicsPaused"]["fix"].Value;
                Assert.Contains("vam_core_load_scene", fix);
                Assert.Contains("new: true", fix);
                Assert.Contains("preview", fix);   // it is a two-call op, said so
                Assert.True(c["holders"]["worldUiActive"].AsBool);
            }
        }

        [Fact]
        public void PlayModeOnTheStartupSceneNamesTheSameCause()
        {
            using (var w = new VamWorld())
            {
                StartupScene(w);

                JSONNode r = Call(w, "game_mode", Args.Of("mode", "play"));

                Assert.True(r["content"]["frozenAfter"].AsBool);
                Assert.Equal("worldUi", r["content"]["physicsPaused"]["by"].Value);
            }
        }

        [Fact]
        public void GetStateNamesTheCauseToo()
        {
            using (var w = new VamWorld())
            {
                StartupScene(w);

                JSONNode c = Call(w, "get_state", new JSONClass())["content"];

                Assert.False(c["autoSimulation"].AsBool);
                Assert.Equal("worldUi", c["physicsPaused"]["by"].Value);
            }
        }

        [Fact]
        public void ThePauseSettingIsNamedWhenItIsTheHolder()
        {
            using (var w = new VamWorld())
            {
                w.Controller.autoSimulation = false;
                w.Controller.pauseAutoSimulation = true;

                JSONNode c = w.Bridge.T_FreezeOp(Args.Of("on", "false"))["content"];

                Assert.Equal("pauseSetting", c["physicsPaused"]["by"].Value);
                Assert.True(c["holders"]["pauseAutoSimulation"].AsBool);
                Assert.DoesNotContain("load_scene", c["physicsPaused"]["fix"].Value);
            }
        }

        [Fact]
        public void AHolderNoReadableFlagExplainsIsInternalAndSaysSo()
        {
            using (var w = new VamWorld())
            {
                w.Controller.autoSimulation = false;

                JSONNode c = w.Bridge.T_FreezeOp(Args.Of("on", "false"))["content"];

                Assert.Equal("internal", c["physicsPaused"]["by"].Value);
                Assert.Contains("confirm", c["physicsPaused"]["fix"].Value);
            }
        }

        [Fact]
        public void RunningPhysicsCarriesNoHint()
        {
            using (var w = new VamWorld())
            {
                JSONNode freeze = w.Bridge.T_FreezeOp(Args.Of("on", "false"))["content"];
                JSONNode state = Call(w, "get_state", new JSONClass())["content"];
                JSONNode mode = Call(w, "game_mode", Args.Of("mode", "play"))["content"];

                Assert.Null(freeze["physicsPaused"] as JSONClass);
                Assert.Null(state["physicsPaused"] as JSONClass);
                Assert.Null(mode["physicsPaused"] as JSONClass);
            }
        }

        [Fact]
        public void TheWorldUiWinsOverTheSettingBecauseALoadClearsOnlyIt()
        {
            // Both held: the world UI is named first (its route is a load); the setting is still
            // reported in holders so the caller sees the second blocker.
            using (var w = new VamWorld())
            {
                StartupScene(w);
                w.Controller.pauseAutoSimulation = true;

                JSONNode c = w.Bridge.T_FreezeOp(Args.Of("on", "false"))["content"];

                Assert.Equal("worldUi", c["physicsPaused"]["by"].Value);
                Assert.Contains("pause", c["physicsPaused"]["also"].Value);
            }
        }

        [Fact]
        public void TheWorldUiFixSaysToCloseItFirstAndLoadOnlyOnTheStartScreen()
        {
            // Review I8: the world UI is also VaM's Hub or scene browser opened mid-session.
            // Closing it raises the same flag (CloseHub -> DeactivateWorldUI, IL); a load is only
            // the route on the startup screen, where nothing else closes it.
            using (var w = new VamWorld())
            {
                StartupScene(w);

                string fix = w.Bridge.T_FreezeOp(Args.Of("on", "false"))["content"]["physicsPaused"]["fix"].Value;

                Assert.StartsWith("Close VaM's world UI", fix);
                Assert.Contains("startup screen", fix);
                Assert.Contains("vam_core_load_scene", fix);
            }
        }

        [Fact]
        public void TheInternalFixNamesAGrabFreeze()
        {
            using (var w = new VamWorld())
            {
                w.Controller.autoSimulation = false;

                string fix = w.Bridge.T_FreezeOp(Args.Of("on", "false"))["content"]["physicsPaused"]["fix"].Value;

                Assert.Contains("freeze", fix);
            }
        }
    }
}
