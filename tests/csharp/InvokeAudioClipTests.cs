// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-13 (a) (audit 03 rank 7): PLAY an audio clip through VaM's own audio-clip action registry.
//
// invoke_action used to refuse that registry at every level, under the old "nothing may ever be
// audible" constraint. D-029 replaced it (the rule is about OUTPUT STATE; playing at the level the
// user chose is fine), and D-048 routes output state to its own tool, so the action plays with no
// operator switch (the D-038 refusal by registry KIND is gone).
//
// THE CALL IS VaM's OWN: JSONStorable has no CallAudioClipAction (probe: Register/Deregister/
// GetNames/Is/Get only), so it is GetAudioClipAction(name).actionCallback(clip). The clip is
// resolved by uid from the SCENE's library (URLAudioClipManager) or VaM's BUILT-IN one
// (EmbeddedAudioClipManager); a uid in both is ambiguous and refused rather than guessed.
using System.Collections.Generic;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class InvokeAudioClipTests
    {
        static List<string> StageAudioAction(VamWorld w, string action = "PlayNow")
        {
            var atom = new Atom { uid = "Mia", type = "Person" };
            var st = new JSONStorable();
            var played = new List<string>();
            st.Stub_AudioClipActionObjects[action] = new JSONStorableActionAudioClip
            {
                name = action, storable = st, actionCallback = c => played.Add(c.uid),
            };
            atom.Stub_Storables["HeadAudioSource"] = st;
            w.Controller.Stub_Atoms["Mia"] = atom;
            return played;
        }

        static void SceneClips(params string[] uids)
        {
            var mgr = new URLAudioClipManager();
            var list = new List<NamedAudioClip>();
            foreach (string u in uids) list.Add(new NamedAudioClip { uid = u, category = "web" });
            mgr.Stub_Categories["web"] = list;
            URLAudioClipManager.singleton = mgr;
        }

        static void EmbeddedClips(params string[] uids)
        {
            var mgr = new EmbeddedAudioClipManager();
            var list = new List<NamedAudioClip>();
            foreach (string u in uids) list.Add(new NamedAudioClip { uid = u, category = "voice" });
            mgr.Stub_Categories["voice"] = list;
            EmbeddedAudioClipManager.singleton = mgr;
        }

        static JSONNode Play(VamWorld w, string clip)
        {
            JSONClass a = Args.Of("atom", "Mia", "storable", "HeadAudioSource", "action", "PlayNow");
            if (clip != null) a["value"] = clip;
            return w.Bridge.T_InvokeActionOp(a);
        }

        [Fact]
        public void A_SCENE_clip_is_played_through_VaMs_own_action_callback()
        {
            using (var w = new VamWorld())
            {
                List<string> played = StageAudioAction(w);
                SceneClips("greeting.wav");
                JSONNode r = Play(w, "greeting.wav");
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "greeting.wav" }, played.ToArray());
                Assert.Equal("scene", r["content"]["clipSource"].Value);
            }
        }

        [Fact]
        public void A_BUILT_IN_clip_resolves_from_VaMs_embedded_library()
        {
            using (var w = new VamWorld())
            {
                List<string> played = StageAudioAction(w);
                EmbeddedClips("Moan1");
                JSONNode r = Play(w, "Moan1");
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "Moan1" }, played.ToArray());
                Assert.Equal("embedded", r["content"]["clipSource"].Value);
            }
        }

        [Fact]
        public void An_UNKNOWN_clip_is_not_found_and_nothing_plays()
        {
            using (var w = new VamWorld())
            {
                List<string> played = StageAudioAction(w);
                SceneClips("greeting.wav");
                JSONNode r = Play(w, "nope.wav");
                Assert.Equal("not_found", r["category"].Value);
                Assert.Empty(played);
            }
        }

        [Fact]
        public void A_clip_uid_in_BOTH_libraries_is_ambiguous_and_refused()
        {
            using (var w = new VamWorld())
            {
                List<string> played = StageAudioAction(w);
                SceneClips("Moan1");
                EmbeddedClips("Moan1");
                JSONNode r = Play(w, "Moan1");
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("both", r["error"].Value);
                Assert.Empty(played);
            }
        }

        [Fact]
        public void No_clip_named_is_a_bad_request()
        {
            using (var w = new VamWorld())
            {
                List<string> played = StageAudioAction(w);
                SceneClips("greeting.wav");
                JSONNode r = Play(w, null);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("audio_info", r["error"].Value);   // tells it where clips are listed
                Assert.Empty(played);
            }
        }

        [Fact]
        public void A_stale_blockAudioOutput_flag_no_longer_refuses_a_clip()
        {
            // D-048: the hub never sends it for invoke_action now, and a caller that does is not
            // refused -- playback is an ordinary control.
            using (var w = new VamWorld())
            {
                List<string> played = StageAudioAction(w);
                SceneClips("greeting.wav");
                JSONClass a = Args.Of("atom", "Mia", "storable", "HeadAudioSource", "action", "PlayNow");
                a["value"] = "greeting.wav";
                a["blockAudioOutput"] = "true";
                JSONNode r = w.Bridge.T_InvokeActionOp(a);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Single(played);
            }
        }
    }
}
