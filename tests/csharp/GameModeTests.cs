// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-014 (Possession Manager session, 2026-11-11): an agent could not switch VaM between Play and
// Edit mode, so a toolbar change that fit in Play mode overflowed unseen in Edit mode (which adds
// four toolbar columns). The op wraps VaM's own SuperController.gameMode setter, reads the mode
// BACK, and reports the animation side effect that setter can have.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class GameModeTests
    {
        static JSONNode Mode(VamWorld w, string mode)
        {
            var payload = new JSONClass();
            payload["tool"] = "game_mode";
            payload["arguments"] = Args.Of("mode", mode);
            return w.Bridge.T_Dispatch(payload, "req-1");
        }

        [Fact]
        public void SwitchesToEditAndReportsThePreviousModeAndTheModeReadBack()
        {
            using (var w = new VamWorld())
            {
                SuperController.singleton.gameMode = SuperController.GameMode.Play;

                JSONNode r = Mode(w, "edit");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(SuperController.GameMode.Edit, SuperController.singleton.gameMode);
                Assert.Equal("play", r["content"]["previous"].Value);
                Assert.Equal("edit", r["content"]["mode"].Value);
            }
        }

        [Fact]
        public void SwitchesBackToPlay()
        {
            using (var w = new VamWorld())
            {
                SuperController.singleton.gameMode = SuperController.GameMode.Edit;

                JSONNode r = Mode(w, "PLAY");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(SuperController.GameMode.Play, SuperController.singleton.gameMode);
                Assert.Equal("edit", r["content"]["previous"].Value);
            }
        }

        [Fact]
        public void AnUnknownModeIsABadRequestAndChangesNothing()
        {
            using (var w = new VamWorld())
            {
                SuperController.singleton.gameMode = SuperController.GameMode.Play;

                JSONNode r = Mode(w, "vr");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(SuperController.GameMode.Play, SuperController.singleton.gameMode);
            }
        }

        [Fact]
        public void ARefusedSwitchIsAReadbackMismatchNotASuccess()
        {
            using (var w = new VamWorld())
            {
                SuperController.singleton.gameMode = SuperController.GameMode.Play;
                SuperController.singleton.Stub_RefuseGameModeSet = true;

                JSONNode r = Mode(w, "edit");

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        [Fact]
        public void SwitchingToPlayWithAutoFreezeOnREPORTSThatAnimationWasUnfrozen()
        {
            // VaM's own setter (IL): with auto-freeze on, SetFreezeAnimation(mode == Edit). So Play
            // UNFREEZES -- silently undoing a scene_stop an agent did earlier unless it is told.
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.gameMode = SuperController.GameMode.Edit;
                sc.autoFreezeAnimationOnSwitchToEditMode = true;
                sc.SetFreezeAnimation(true);

                JSONNode r = Mode(w, "play");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["frozenBefore"].AsBool);
                Assert.False(r["content"]["frozenAfter"].AsBool);
                Assert.True(r["content"]["autoFreezeOnEditMode"].AsBool);
            }
        }

        [Fact]
        public void TheUiModalBlockCarriesTheGameModeSoAnyUiReplyShowsIt()
        {
            using (var w = new VamWorld())
            {
                SuperController.singleton.gameMode = SuperController.GameMode.Edit;

                JSONNode r = w.Bridge.T_UiOp(Args.Of("mode", "tree", "limit", "1"), "req-1");

                Assert.Equal("edit", r["content"]["modal"]["gameMode"].Value);
            }
        }
    }
}
