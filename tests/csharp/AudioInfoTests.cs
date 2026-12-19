// audio_info READS audio state and changes none of it.
//
// The op has to be TRUSTED not to play anything or touch the audio output, so the first test proves
// that before the others look at the report's contents. The stub's audio classes record mutations
// -- play/queue/stop and volume on the source control, mute/volume/time on the Unity AudioSource,
// Test() on a clip, TestClip() on the manager -- and that test asserts each record is EMPTY
// afterwards. Without them a read-only op and one that plays a clip would look the same here.
//
// Two other proofs live elsewhere: `scripts/source_lint.py` bans VaM's audio mutators across the
// plugin, apart from two reviewed call sites in other ops (invoke_action's clip call,
// audio_import's QueueClip), and the hub publishes this op as PermissionClass.READ with
// writes=False (so it carries no WriteTarget at all).
using System.Collections.Generic;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class AudioInfoTests
    {
        static NamedAudioClip Clip(string uid, string display, string cat)
        {
            return new NamedAudioClip { uid = uid, displayName = display, category = cat };
        }

        /// <summary>An atom with one wired audio source and a playing clip.</summary>
        static Atom StageAudioAtom(VamWorld w, string uid = "Person")
        {
            var atom = new Atom { uid = uid, type = "Person" };

            var src = new UnityEngine.AudioSource { clip = new UnityEngine.AudioClip { name = "moan_01" } };
            src.Stub_Stage(muted: false, vol: 0.8f);
            src.isPlaying = true;

            var ctl = new AudioSourceControl
            {
                name = "HeadAudioSource",
                audioSource = src,
                playingClip = Clip("moan_01", "Moan 01", "VAMMoan"),
            };
            ctl.Stub_Stage(vol: 0.5f, p: 1.0f, lp: false);
            atom.audioSourceControls = new[] { ctl };

            w.Controller.Stub_Atoms[uid] = atom;
            return atom;
        }

        static JSONStorable StageMoanPlugin(Atom atom, string storableId = "plugin#0_VAMMoan")
        {
            var st = new JSONStorable();
            st.Stub_FloatParams["Voice volume"] = new JSONStorableFloat { val = 0.65f };
            st.Stub_FloatParams["Breathing intensity"] = new JSONStorableFloat { val = 0.2f };
            // A param that must NOT be swept in: the heuristic is about sound, not about plugins.
            st.Stub_FloatParams["Hip thrust depth"] = new JSONStorableFloat { val = 0.9f };
            st.Stub_BoolParams["Enable audio"] = new JSONStorableBool { val = true };
            st.Stub_ChooserParams["Voice"] = new JSONStorableStringChooser { val = "Maki" };
            st.Stub_AudioClipActions.Add("PlayMoan");
            atom.Stub_Storables[storableId] = st;
            return st;
        }

        static URLAudioClipManager StageClipLibrary(params NamedAudioClip[] clips)
        {
            var mgr = new URLAudioClipManager();
            foreach (NamedAudioClip c in clips)
            {
                List<NamedAudioClip> list;
                if (!mgr.Stub_Categories.TryGetValue(c.category, out list))
                {
                    list = new List<NamedAudioClip>();
                    mgr.Stub_Categories[c.category] = list;
                }
                list.Add(c);
            }
            URLAudioClipManager.singleton = mgr;
            return mgr;
        }

        [Fact]
        public void ItMUTATESNOTHING_WhichIsTheWholePointOfTheOp()
        {
            // THE test. The audio objects staged here record their own mutations, so an empty
            // record is evidence -- and it covers paths a source scan cannot see, like a setter
            // reached through a property the report happens to read.
            using (var w = new VamWorld())
            {
                Atom atom = StageAudioAtom(w);
                StageMoanPlugin(atom);
                NamedAudioClip libClip = Clip("laugh", "Laugh", "Misc");
                URLAudioClipManager mgr = StageClipLibrary(libClip);
                AudioSourceControl ctl = atom.audioSourceControls[0];

                JSONNode r = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Empty(ctl.Stub_Mutations);
                Assert.Empty(ctl.audioSource.Stub_Mutations);
                Assert.Empty(ctl.playingClip.Stub_Mutations);
                Assert.Empty(libClip.Stub_Mutations);
                Assert.Empty(mgr.Stub_Mutations);
                // And it did not fire an action either -- an audio-clip action PLAYS SOUND, so the
                // op lists the names and never calls them.
                Assert.Empty(atom.Stub_Storables["plugin#0_VAMMoan"].Stub_CalledActions);
                Assert.True(r["content"]["readOnly"].AsBool);
            }
        }

        [Fact]
        public void ASourceIsReportedWithTheStateThatDecidesWhetherItIsAUDIBLE()
        {
            using (var w = new VamWorld())
            {
                StageAudioAtom(w);
                StageClipLibrary();

                JSONNode src = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"))["content"]["sources"][0];

                Assert.Equal("HeadAudioSource", src["name"].Value);
                Assert.Equal("0.5", src["volume"].Value);
                Assert.False(src["muted"].AsBool);
                Assert.True(src["playing"].AsBool);
                Assert.Equal("0.8", src["sourceVolume"].Value);
                Assert.Equal("moan_01", src["clipName"].Value);
                Assert.Equal("Moan 01", src["playingClip"]["displayName"].Value);
                Assert.Equal("VAMMoan", src["playingClip"]["category"].Value);
            }
        }

        [Fact]
        public void ASourceWhoseUnityAudioSourceIsNotWiredYetSAYSSoRatherThanThrowing()
        {
            // A control can exist before its AudioSource is attached. Reporting muted=false there
            // would be a guess presented as a reading.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var ctl = new AudioSourceControl { name = "Bare" };
                ctl.Stub_Stage(0.3f, 1f, true);
                atom.audioSourceControls = new[] { ctl };
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode src = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"))["content"]["sources"][0];

                Assert.False(src["audioSourceWired"].AsBool);
                Assert.Equal("", src["muted"].Value);   // absent, not guessed
                Assert.True(src["loop"].AsBool);
            }
        }

        [Fact]
        public void AnAtomWithNoAudioSourcesReportsAnEmptyListRatherThanFailing()
        {
            // An atom can have none. That is a fact about the scene, not an error.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_Atoms["Cube"] = new Atom { uid = "Cube", type = "Cube" };
                StageClipLibrary();

                JSONNode r = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Cube"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["sources"].Count);
            }
        }

        [Fact]
        public void AMoanStylePluginsAudioCONFIGIsReportedAndItsNonAudioParamsAreNOT()
        {
            // The VAMMoan-class case, done by keyword rather than by naming one plugin -- VaM has no
            // registry of "audio plugins", and hardcoding one would rot the moment a scene uses
            // another. The negative half matters as much: a plugin's unrelated params must not be
            // swept into an AUDIO report.
            using (var w = new VamWorld())
            {
                Atom atom = StageAudioAtom(w);
                StageMoanPlugin(atom);
                StageClipLibrary();

                JSONNode p = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"))["content"]["plugins"][0];

                Assert.Equal("plugin#0_VAMMoan", p["storable"].Value);
                Assert.Equal("0.65", p["floats"]["Voice volume"].Value);
                Assert.Equal("0.2", p["floats"]["Breathing intensity"].Value);
                Assert.Equal("", p["floats"]["Hip thrust depth"].Value);   // not audio
                Assert.True(p["bools"]["Enable audio"].AsBool);
                Assert.Equal("Maki", p["strings"]["Voice"].Value);
                Assert.Equal("PlayMoan", p["audioClipActions"][0].Value);
            }
        }

        [Fact]
        public void ANonPluginStorableIsNotReportedAsAPlugin()
        {
            // The scan is scoped to plugin# storables, so a Person's own machinery does not flood
            // the report even where a param's name matches, as this one on `geometry` does.
            using (var w = new VamWorld())
            {
                Atom atom = StageAudioAtom(w);
                var geometry = new JSONStorable();
                geometry.Stub_FloatParams["clip volume"] = new JSONStorableFloat { val = 1f };
                atom.Stub_Storables["geometry"] = geometry;
                StageClipLibrary();

                JSONNode r = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"));

                Assert.Equal(0, r["content"]["plugins"].Count);
            }
        }

        [Fact]
        public void ThePluginListSkipsStorablesWithNothingAudioAboutThem()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StageAudioAtom(w);
                var st = new JSONStorable();
                st.Stub_FloatParams["Thrust speed"] = new JSONStorableFloat { val = 1f };
                atom.Stub_Storables["plugin#0_Thruster"] = st;
                StageClipLibrary();

                JSONNode r = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"));

                Assert.Equal(0, r["content"]["plugins"].Count);
            }
        }

        [Fact]
        public void TheSceneCLIPLIBRARYIsReportedSoATriggerCanBeWiredFromThisReportAlone()
        {
            // An agent must be able to wire an audio trigger from the report WITHOUT playing
            // anything to find out what exists.
            using (var w = new VamWorld())
            {
                StageAudioAtom(w);
                StageClipLibrary(Clip("a", "Alpha", "Voice"), Clip("b", "Beta", "Voice"),
                                 Clip("c", "Gamma", "Sfx"));

                JSONNode clips = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"))["content"]["sceneClips"];

                Assert.True(clips["available"].AsBool);
                Assert.Equal(3, clips["clipCount"].AsInt);
                Assert.Equal(3, clips["clips"].Count);
                Assert.Equal(2, clips["categories"].Count);
            }
        }

        [Fact]
        public void VaMsBUILTINClipLibraryIsReportedTooSoAClipActionHasSomethingToPlay()
        {
            // invoke_action's audio branch tells a caller to find clip uids here, and it plays from
            // VaM's built-in library (EmbeddedAudioClipManager) as well as the scene's. A fresh
            // scene has 0 clips of its own, so without the built-in ones nothing would be playable
            // without guessing a uid. Reading that library must mutate nothing either.
            using (var w = new VamWorld())
            {
                StageAudioAtom(w);
                var mgr = new EmbeddedAudioClipManager();
                NamedAudioClip moan = Clip("Moan1", "Moan 1", "Voice");
                mgr.Stub_Categories["Voice"] = new List<NamedAudioClip> { moan };
                EmbeddedAudioClipManager.singleton = mgr;

                JSONNode c = w.Bridge.T_AudioInfoOp(
                    Args.Of("atom", "Person", "clipCategory", "Voice"))["content"];

                Assert.True(c["builtInClips"]["available"].AsBool);
                Assert.Equal(1, c["builtInClips"]["clipCount"].AsInt);
                Assert.Equal("Moan1", c["builtInClips"]["clips"][0]["uid"].Value);
                Assert.Empty(mgr.Stub_Mutations);
                Assert.Empty(moan.Stub_Mutations);
            }
        }

        [Fact]
        public void ByDEFAULTTheBuiltInLibraryIsSummarisedNotDumped()
        {
            // VaM ships 332 built-in clips in 11 categories, and listing them on every call would
            // cost ~20 KB of reply. The default is the CATEGORIES and the real total; a category
            // lists its uids on request. A summary that hid the total would read as "few".
            using (var w = new VamWorld())
            {
                StageAudioAtom(w);
                var mgr = new EmbeddedAudioClipManager();
                mgr.Stub_Categories["Voice"] = new List<NamedAudioClip> { Clip("Moan1", "M", "Voice") };
                mgr.Stub_Categories["Sfx"] = new List<NamedAudioClip> { Clip("Click", "C", "Sfx") };
                EmbeddedAudioClipManager.singleton = mgr;

                JSONNode b = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"))["content"]["builtInClips"];

                Assert.Equal(2, b["clipCount"].AsInt);
                Assert.Equal(2, b["categories"].Count);
                Assert.Equal(0, b["clips"].Count);
                Assert.Contains("clipCategory", b["listWith"].Value);
            }
        }

        [Fact]
        public void A_CATEGORY_lists_only_that_categorys_built_in_clips()
        {
            using (var w = new VamWorld())
            {
                StageAudioAtom(w);
                var mgr = new EmbeddedAudioClipManager();
                mgr.Stub_Categories["Voice"] = new List<NamedAudioClip> { Clip("Moan1", "M", "Voice") };
                mgr.Stub_Categories["Sfx"] = new List<NamedAudioClip> { Clip("Click", "C", "Sfx") };
                EmbeddedAudioClipManager.singleton = mgr;

                JSONNode b = w.Bridge.T_AudioInfoOp(
                    Args.Of("atom", "Person", "clipCategory", "Sfx"))["content"]["builtInClips"];

                Assert.Equal(1, b["clips"].Count);
                Assert.Equal("Click", b["clips"][0]["uid"].Value);
                Assert.Equal(2, b["clipCount"].AsInt);   // still the library's real total
            }
        }

        [Fact]
        public void NoClipManagerYetIsReportedAsUNAVAILABLERatherThanAsAnEmptyLibrary()
        {
            // "there are no clips" and "I could not look" are different answers, and an agent that
            // conflates them concludes a scene has no audio when the registry just is not up.
            using (var w = new VamWorld())
            {
                StageAudioAtom(w);
                URLAudioClipManager.singleton = null;

                JSONNode clips = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"))["content"]["sceneClips"];

                Assert.False(clips["available"].AsBool);
                Assert.Equal(0, clips["clips"].Count);
            }
        }

        [Fact]
        public void AHugeClipLibraryIsTRUNCATEDAndSaysSoWithTheRealTotal()
        {
            using (var w = new VamWorld())
            {
                StageAudioAtom(w);
                var many = new List<NamedAudioClip>();
                for (int i = 0; i < 250; i++) many.Add(Clip("c" + i, "Clip " + i, "Bulk"));
                StageClipLibrary(many.ToArray());

                JSONNode c = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"))["content"];

                Assert.Equal(250, c["sceneClips"]["clipCount"].AsInt);
                Assert.Equal(200, c["sceneClips"]["clips"].Count);
                Assert.Contains("prefix", c["sceneClipsTruncated"].Value);
            }
        }

        [Fact]
        public void TheClipLibraryCanBeOMITTEDForALeanReply()
        {
            using (var w = new VamWorld())
            {
                StageAudioAtom(w);
                StageClipLibrary(Clip("a", "Alpha", "Voice"));

                JSONNode c = w.Bridge.T_AudioInfoOp(
                    Args.Of("atom", "Person", "includeClips", false))["content"];

                Assert.Equal(0, c["sceneClips"].Count);
                Assert.Equal(1, c["sources"].Count);   // the rest is still there
            }
        }

        [Fact]
        public void AMissingAtomIsNOTFOUNDAndAMissingArgumentIsBADREQUEST()
        {
            using (var w = new VamWorld())
            {
                JSONNode gone = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Ghost"));
                Assert.False(gone["ok"].AsBool);
                Assert.Equal("not_found", gone["category"].Value);

                JSONNode bare = w.Bridge.T_AudioInfoOp(new JSONClass());
                Assert.False(bare["ok"].AsBool);
                Assert.Equal("bad_request", bare["category"].Value);
            }
        }

        [Fact]
        public void ItIsReachableThroughDispatchUnderItsOwnName()
        {
            using (var w = new VamWorld())
            {
                StageAudioAtom(w);
                StageClipLibrary();

                var payload = new JSONClass();
                payload["tool"] = "audio_info";
                payload["arguments"] = Args.Of("atom", "Person");

                Assert.True(w.Bridge.T_Dispatch(payload, "r1")["ok"].AsBool);
            }
        }

        // --- playback position, from the C# properties -----------------------------------------

        [Fact]
        public void AudioInfoReportsPlaybackTimeAndClipLength()
        {
            // time and length are Unity properties, not params, and sound is not in a screenshot:
            // this is how a caller sees that a clip is advancing (two reads a second apart).
            using (var w = new VamWorld())
            {
                Atom atom = StageAudioAtom(w);
                UnityEngine.AudioSource src = atom.audioSourceControls[0].audioSource;
                src.Stub_StageTime(1.25f);
                src.clip.length = 3.5f;

                JSONNode row = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"))["content"]["sources"][0];

                Assert.Equal(1.25f, row["time"].AsFloat, 4);
                Assert.Equal(3.5f, row["clipLength"].AsFloat, 4);
                Assert.Empty(src.Stub_Mutations);   // still read-only
            }
        }

        [Fact]
        public void AudioInfoOmitsTimeWithoutAClip()
        {
            // No clip is no reading -- absent, never a 0 that looks like "at the start".
            using (var w = new VamWorld())
            {
                Atom atom = StageAudioAtom(w);
                atom.audioSourceControls[0].audioSource.clip = null;

                JSONNode row = w.Bridge.T_AudioInfoOp(Args.Of("atom", "Person"))["content"]["sources"][0];

                Assert.Null(row["time"] as JSONData);
                Assert.Null(row["clipLength"] as JSONData);
            }
        }
    }
}
