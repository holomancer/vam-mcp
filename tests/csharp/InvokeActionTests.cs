// P3-15 invoke_action: fire a NATIVE action on a storable.
//
// VaM HAS FIVE ACTION REGISTRIES. P1-17's design note named one (`IsAction`/`CallAction`), and a
// tool built on that alone would answer "no such action" for names VaM's own UI shows. Probing the
// type first -- the lesson P3-05 paid two mechanisms for -- found RegisterAction,
// RegisterStringChooserAction, RegisterAudioClipAction, RegisterSceneFilePathAction and
// RegisterPresetFilePathAction.
//
// The stub RECORDS every call as "registry:name[=value]", so these tests assert which registry was
// reached rather than that "a call happened" -- the distinction that let apply_preset's no-op ship
// green. The audio-clip registry is reachable since P1-13 (a) (InvokeAudioClipTests); the two
// file-path registries run since the refusal audit (2026-11-18), the path scoped like a url
// param, and VaM's own scene load points at load_scene.
using System.Collections.Generic;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class InvokeActionTests
    {
        static JSONStorable StageStorable(VamWorld w, string atomUid, string storableId)
        {
            var atom = new Atom { uid = atomUid, type = "Person" };
            var storable = new JSONStorable();
            atom.Stub_Storables[storableId] = storable;
            w.Controller.Stub_Atoms[atomUid] = atom;
            return storable;
        }

        static JSONNode Run(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_InvokeActionOp(args);
        }

        [Fact]
        public void ANoArgActionIsCalledOnVaMsOwnRegistry()
        {
            using (var w = new VamWorld())
            {
                // VaM registers these 15 on EVERY JSONStorable (confirmed from JSONStorable.Init's
                // IL literals), which is what makes them a real effect to verify against.
                JSONStorable st = StageStorable(w, "Mia", "geometry");
                st.Stub_Actions.Add("SaveToStore1");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "storable", "geometry", "action", "SaveToStore1"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "action:SaveToStore1" }, st.Stub_CalledActions);
                Assert.True(r["content"]["invoked"].AsBool);
            }
        }

        [Fact]
        public void AStringChooserActionIsCalledWithItsValueOnTHATRegistry()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Mia", "geometry");
                st.Stub_StringChooserActions.Add("SelectPose");

                JSONNode r = Run(
                    w,
                    Args.Of(
                        "atom", "Mia", "storable", "geometry", "action", "SelectPose", "value", "Sit"
                    )
                );

                Assert.True(r["ok"].AsBool, r.ToString(""));
                // Right registry AND right argument -- a no-arg call would have lost the value.
                Assert.Equal(new[] { "stringChooser:SelectPose=Sit" }, st.Stub_CalledActions);
            }
        }

        [Fact]
        public void AnAUDIOClipActionIsNotRefusedByAStaleBlockFlag()
        {
            // REPLACED, not deleted (P1-13 a, then D-048). This asserted a refusal at every level, then
            // only under D-038's operator block. D-048 removed that block: playing a clip is an
            // ordinary control, so a stale flag must not refuse it (it falls through to resolving the
            // clip, which this unknown uid then fails -- as any unknown clip does).
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Mia", "AudioSource");
                st.Stub_AudioClipActions.Add("PlayNow");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "storable", "AudioSource", "action", "PlayNow",
                                            "value", "x.wav", "blockAudioOutput", "true"));

                Assert.NotEqual("permission_denied", r["category"].Value);
            }
        }

        // Refusal audit (owner, 2026-11-18; inventory #11). A file-path action used to be refused
        // outright, pointing at apply_preset and load_scene -- but those call only VaM's own
        // LoadPresetWithPath and LoadSceneWithPath, so a PLUGIN's file action ("load animation from
        // file") had no route at all. It now runs with the path checked like a url param: a file
        // inside the VaM install or a package address, never a web address or a file elsewhere.
        static JSONStorable StageFileActions(VamWorld w, List<string> called)
        {
            JSONStorable st = StageStorable(w, "Mia", "plugin#0_Timeline");
            st.Stub_PresetFilePathActions["Import"] = new JSONStorableActionPresetFilePath
            {
                name = "Import",
                actionCallback = path => called.Add("preset:" + path),
            };
            st.Stub_SceneFilePathActions.Add("LoadFrom");
            st.Stub_SceneFilePathActionObjects["LoadFrom"] = new JSONStorableActionSceneFilePath
            {
                name = "LoadFrom",
                actionCallback = path => called.Add("scene:" + path),
            };
            return st;
        }

        [Theory]
        [InlineData("Import", "Saves/PluginData/anim.json", "preset:Saves/PluginData/anim.json")]
        [InlineData("LoadFrom", "Creator.Pack.1:/Saves/scene/x.json", "scene:Creator.Pack.1:/Saves/scene/x.json")]
        public void AFilePathActionRunsOnAFileInVaM(string action, string path, string expected)
        {
            using (var w = new VamWorld())
            {
                var called = new List<string>();
                StageFileActions(w, called);

                JSONNode r = Run(w, Args.Of("atom", "Mia", "storable", "plugin#0_Timeline",
                                            "action", action, "value", path));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { expected }, called.ToArray());
            }
        }

        [Theory]
        [InlineData("C:/Windows/win.ini")]
        [InlineData("../outside.json")]
        [InlineData("https://example.invalid/x.json")]
        public void AFilePathActionRefusesAPathOutsideVaM(string path)
        {
            using (var w = new VamWorld())
            {
                var called = new List<string>();
                StageFileActions(w, called);

                JSONNode r = Run(w, Args.Of("atom", "Mia", "storable", "plugin#0_Timeline",
                                            "action", "Import", "value", path));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(called);
            }
        }

        // Review of phase 1: VaM's OWN LoadScene/MergeLoadScene replace the scene. Through
        // invoke_action they would skip load_scene's preview, its undo checkpoint and its
        // missing-file check, losing unsaved work with no copy -- so they point at load_scene,
        // which does the same thing with that protection. A PLUGIN's scene-file action still runs.
        [Theory]
        [InlineData("LoadScene", "vam_core_load_scene")]
        [InlineData("MergeLoadScene", "merge")]
        public void VaMsOwnSceneLoadPointsAtLoadScene(string action, string named)
        {
            using (var w = new VamWorld())
            {
                var called = new List<string>();
                JSONStorable st = StageStorable(w, "CoreControl", "SceneLoader");
                st.Stub_SceneFilePathActions.Add(action);
                st.Stub_SceneFilePathActionObjects[action] = new JSONStorableActionSceneFilePath
                {
                    name = action,
                    actionCallback = path => called.Add(path),
                };

                JSONNode r = Run(w, Args.Of("atom", "CoreControl", "storable", "SceneLoader",
                                            "action", action, "value", "Saves/scene/x.json"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains(named, r["error"].Value);
                Assert.Empty(called);
            }
        }

        [Fact]
        public void APluginsOwnLoadSceneActionStillRuns()
        {
            using (var w = new VamWorld())
            {
                var called = new List<string>();
                JSONStorable st = StageStorable(w, "Mia", "plugin#0_SceneSwitcher");
                st.Stub_SceneFilePathActions.Add("LoadScene");
                st.Stub_SceneFilePathActionObjects["LoadScene"] = new JSONStorableActionSceneFilePath
                {
                    name = "LoadScene",
                    actionCallback = path => called.Add(path),
                };

                JSONNode r = Run(w, Args.Of("atom", "Mia", "storable", "plugin#0_SceneSwitcher",
                                            "action", "LoadScene", "value", "Saves/scene/x.json"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "Saves/scene/x.json" }, called.ToArray());
            }
        }

        [Fact]
        public void AFilePathActionNeedsAPath()
        {
            using (var w = new VamWorld())
            {
                var called = new List<string>();
                StageFileActions(w, called);

                JSONNode r = Run(w, Args.Of("atom", "Mia", "storable", "plugin#0_Timeline",
                                            "action", "LoadFrom"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("path", r["error"].Value);
                Assert.Empty(called);
            }
        }

        [Fact]
        public void ANameInTWORegistriesIsAMBIGUOUSAndRefused()
        {
            // Guessing would mean the caller asks for one thing and silently gets another.
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Mia", "geometry");
                st.Stub_Actions.Add("Reset");
                st.Stub_StringChooserActions.Add("Reset");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "storable", "geometry", "action", "Reset"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("ambiguous", r["error"].Value);
                Assert.Empty(st.Stub_CalledActions);
            }
        }

        [Fact]
        public void AValueGivenToANoArgActionIsRefusedRatherThanIgnored()
        {
            // Silently dropping it is how a caller comes to believe it was applied.
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Mia", "geometry");
                st.Stub_Actions.Add("SaveToStore1");

                JSONNode r = Run(
                    w,
                    Args.Of(
                        "atom", "Mia", "storable", "geometry", "action", "SaveToStore1", "value", "x"
                    )
                );

                Assert.False(r["ok"].AsBool);
                Assert.Contains("takes NO argument", r["error"].Value);
                Assert.Empty(st.Stub_CalledActions);
            }
        }

        [Fact]
        public void AStringChooserActionWithoutAValueIsRefused()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Mia", "geometry");
                st.Stub_StringChooserActions.Add("SelectPose");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "storable", "geometry", "action", "SelectPose"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("requires", r["error"].Value);
                Assert.Empty(st.Stub_CalledActions);
            }
        }

        [Fact]
        public void OmittingTheActionDISCOVERSEveryRegistryIncludingTheRefusedOnes()
        {
            // Hiding a capability helps nobody: the refused registries are REPORTED, so a caller can
            // see the action exists and be told which tool does reach it.
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Mia", "geometry");
                st.Stub_Actions.Add("SaveToStore1");
                st.Stub_StringChooserActions.Add("SelectPose");
                st.Stub_AudioClipActions.Add("PlayNow");

                JSONNode c = Run(w, Args.Of("atom", "Mia", "storable", "geometry"))["content"];

                Assert.Equal("SaveToStore1", c["actions"][0].Value);
                Assert.Equal("SelectPose", c["stringChooserActions"][0].Value);
                Assert.Equal("PlayNow", c["audioClipActions"][0].Value);
                // P1-13 (a): audio-clip actions now play, taking a clip uid as 'value'.
                Assert.Contains("audioClip actions take 'value'", c["discoveryMeans"].Value);
                Assert.Empty(st.Stub_CalledActions);
            }
        }

        [Fact]
        public void AnUnknownActionIsRefusedAndTheRealOnesAreListed()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Mia", "geometry");
                st.Stub_Actions.Add("SaveToStore1");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "storable", "geometry", "action", "Nope"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("SaveToStore1", r["content"]["actions"][0].Value);
                Assert.Empty(st.Stub_CalledActions);
            }
        }

        [Fact]
        public void AMissingStorableIsRefusedAndTheAtomsStorablesAreListed()
        {
            using (var w = new VamWorld())
            {
                StageStorable(w, "Mia", "geometry");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "storable", "nope", "action", "X"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("geometry", r["content"]["storables"][0].Value);
            }
        }

        [Fact]
        public void AMissingAtomOrStorableArgumentIsRefused()
        {
            using (var w = new VamWorld())
            {
                StageStorable(w, "Mia", "geometry");
                Assert.False(Run(w, Args.Of("storable", "geometry", "action", "X"))["ok"].AsBool);
                Assert.False(Run(w, Args.Of("atom", "Mia", "action", "X"))["ok"].AsBool);
                Assert.False(Run(w, Args.Of("atom", "Nobody", "storable", "geometry"))["ok"].AsBool);
            }
        }

        [Fact]
        public void ItReportsRanRatherThanAchieved()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Mia", "geometry");
                st.Stub_Actions.Add("SaveToStore1");

                JSONNode c = Run(
                    w, Args.Of("atom", "Mia", "storable", "geometry", "action", "SaveToStore1")
                )["content"];

                Assert.Contains("NOT evidence", c["invokedMeans"].Value);
            }
        }

        // --- scope addressing (follow-up to P4-27: a SESSION/SCENE plugin's action was previously
        // unreachable -- `ui tree` could name the route via `prefer.action` and this op had no way
        // to take it, because a session plugin's host atom has an EMPTY uid. `scope` reuses the SAME
        // resolver get_param/set_param/describe_atom already use (P1-26), rather than a second one. ---

        static Atom StageSessionHost(string storableId, JSONStorable storable)
        {
            var host = new Atom { uid = "", type = "SessionPluginManager" };
            host.Stub_Storables[storableId] = storable;
            var pm = new MVRPluginManager();
            pm.containingAtom = host;
            UnityEngine.Resources.Stub_Objects.Add(pm);
            return host;
        }

        [Fact]
        public void ScopeSESSIONResolvesTheSessionHostWithNoAtomUidAtAll()
        {
            // THE CASE THAT WAS IMPOSSIBLE BEFORE THIS FIX: the session host's atom uid is "", so
            // the old direct sc.GetAtomByUid(uid) path could never be given a uid that reaches it.
            using (var w = new VamWorld())
            {
                var storable = new JSONStorable();
                storable.Stub_Actions.Add("SaveToStore1");
                StageSessionHost("BrowserAssist", storable);

                JSONNode r = Run(
                    w, Args.Of("scope", "session", "storable", "BrowserAssist",
                               "action", "SaveToStore1"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "action:SaveToStore1" }, storable.Stub_CalledActions);
                Assert.Equal("", r["content"]["atom"].Value);
            }
        }

        [Fact]
        public void ScopeSCENEResolvesCoreControlWithNoAtomUid()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "CoreControl", "AtomControl");
                st.Stub_Actions.Add("Go");

                JSONNode r = Run(
                    w, Args.Of("scope", "scene", "storable", "AtomControl", "action", "Go"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "action:Go" }, st.Stub_CalledActions);
                Assert.Equal("CoreControl", r["content"]["atom"].Value);
            }
        }

        [Fact]
        public void ScopeSESSIONNeverFiresTheSCENEsStorableEvenWhenBothExistUnderTheSameId()
        {
            // Guards the exact mutation this class of resolver invites: scope='session' silently
            // resolving to CoreControl (or any other single-atom shortcut) rather than the real
            // session host. Two DIFFERENT JSONStorable instances share the same id on two different
            // atoms; only the session one's action may fire.
            using (var w = new VamWorld())
            {
                var sessionStorable = new JSONStorable();
                sessionStorable.Stub_Actions.Add("Go");
                StageSessionHost("plugin#0_X", sessionStorable);

                JSONStorable coreStorable = StageStorable(w, "CoreControl", "plugin#0_X");
                coreStorable.Stub_Actions.Add("Go");

                JSONNode r = Run(
                    w, Args.Of("scope", "session", "storable", "plugin#0_X", "action", "Go"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "action:Go" }, sessionStorable.Stub_CalledActions);
                Assert.Empty(coreStorable.Stub_CalledActions);
            }
        }

        [Fact]
        public void ScopeSESSIONIsRefusedWhenNoSessionHostExists()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Run(
                    w, Args.Of("scope", "session", "storable", "BrowserAssist", "action", "X"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("SessionPluginManager", r["error"].Value);
            }
        }

        [Fact]
        public void ScopeATOMWithoutAnAtomUidIsRefusedClearly()
        {
            // Meaningless to omit -- refuse it plainly rather than resolving to nothing in particular.
            using (var w = new VamWorld())
            {
                JSONNode r = Run(w, Args.Of("scope", "atom", "storable", "geometry", "action", "X"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("requires an 'atom'", r["error"].Value);
            }
        }

        [Fact]
        public void AnUnknownScopeIsRefused()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Run(
                    w, Args.Of("scope", "global", "atom", "Mia", "storable", "geometry",
                               "action", "X"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("unknown scope", r["error"].Value);
            }
        }

        [Fact]
        public void BothAtomAndScopeSESSIONIsRefusedAsAmbiguousRatherThanPickingOne()
        {
            // Silently preferring one is the exact ambiguity this project refuses elsewhere
            // (fixed_args on the hub side). Neither the atom nor the session storable is touched.
            using (var w = new VamWorld())
            {
                JSONStorable atomStorable = StageStorable(w, "Mia", "geometry");
                atomStorable.Stub_Actions.Add("Go");
                var sessionStorable = new JSONStorable();
                sessionStorable.Stub_Actions.Add("Go");
                StageSessionHost("geometry", sessionStorable);

                JSONNode r = Run(
                    w, Args.Of("atom", "Mia", "scope", "session", "storable", "geometry",
                               "action", "Go"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("ambiguous", r["error"].Value);
                Assert.Empty(atomStorable.Stub_CalledActions);
                Assert.Empty(sessionStorable.Stub_CalledActions);
            }
        }

        [Fact]
        public void BothAtomAndScopeSCENEIsRefusedAsAmbiguous()
        {
            using (var w = new VamWorld())
            {
                StageStorable(w, "Mia", "geometry");
                StageStorable(w, "CoreControl", "AtomControl");

                JSONNode r = Run(
                    w, Args.Of("atom", "Mia", "scope", "scene", "storable", "AtomControl",
                               "action", "Go"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("ambiguous", r["error"].Value);
            }
        }
    }
}
