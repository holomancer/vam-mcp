// invoke_action: fire a NATIVE action on a storable.
//
// VaM HAS FIVE ACTION REGISTRIES: RegisterAction, RegisterStringChooserAction, RegisterAudioClipAction,
// RegisterSceneFilePathAction and RegisterPresetFilePathAction. A tool that looked in the first alone
// (`IsAction`/`CallAction`) would answer "no such action" for names VaM's own UI shows.
//
// The stub RECORDS every call as "registry:name[=value]", so these tests assert which registry was
// reached rather than that "a call happened". InvokeAudioClipTests covers the audio-clip registry. The
// two file-path registries take a path scoped like a url param, and VaM's own scene load points at
// load_scene.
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
                // VaM registers SaveToStore1 on EVERY JSONStorable (JSONStorable.Init, IL), so it is
                // an action a real storable has.
                JSONStorable st = StageStorable(w, "Person", "geometry");
                st.Stub_Actions.Add("SaveToStore1");

                JSONNode r = Run(w, Args.Of("atom", "Person", "storable", "geometry", "action", "SaveToStore1"));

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
                JSONStorable st = StageStorable(w, "Person", "geometry");
                st.Stub_StringChooserActions.Add("SelectPose");

                JSONNode r = Run(
                    w,
                    Args.Of(
                        "atom", "Person", "storable", "geometry", "action", "SelectPose", "value", "Sit"
                    )
                );

                Assert.True(r["ok"].AsBool, r.ToString(""));
                // Right registry AND right argument -- a no-arg call would have lost the value.
                Assert.Equal(new[] { "stringChooser:SelectPose=Sit" }, st.Stub_CalledActions);
            }
        }

        [Fact]
        public void AnAUDIOClipActionIsNotRefusedByABlockAudioOutputFlag()
        {
            // Playing a clip is an ordinary control; only audio OUTPUT state (mute, volume, device) is
            // kept to vam_core_audio_output. So the `blockAudioOutput` flag the hub sends with UI and
            // binding ops must not refuse it here (it falls through to resolving the clip, which this
            // unknown uid then fails -- as any unknown clip does).
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Person", "AudioSource");
                st.Stub_AudioClipActions.Add("PlayNow");

                JSONNode r = Run(w, Args.Of("atom", "Person", "storable", "AudioSource", "action", "PlayNow",
                                            "value", "x.wav", "blockAudioOutput", "true"));

                Assert.NotEqual("permission_denied", r["category"].Value);
            }
        }

        // A PLUGIN's file action ("load animation from file") has no other route: apply_preset and
        // load_scene call only VaM's own loaders. It runs with the path checked like a url param: a
        // file inside the VaM install or a package address, never a web address or a file elsewhere.
        static JSONStorable StageFileActions(VamWorld w, List<string> called)
        {
            JSONStorable st = StageStorable(w, "Person", "plugin#0_Timeline");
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

                JSONNode r = Run(w, Args.Of("atom", "Person", "storable", "plugin#0_Timeline",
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

                JSONNode r = Run(w, Args.Of("atom", "Person", "storable", "plugin#0_Timeline",
                                            "action", "Import", "value", path));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(called);
            }
        }

        // VaM's OWN LoadScene/MergeLoadScene replace or add to the scene. Through invoke_action they
        // would skip load_scene's preview, its automatic checkpoint and its missing-file check, losing
        // unsaved work with no copy -- so they point at load_scene, which does the same thing with that
        // protection. A PLUGIN's own scene-file action runs.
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
        public void APluginsOwnLoadSceneActionRuns()
        {
            using (var w = new VamWorld())
            {
                var called = new List<string>();
                JSONStorable st = StageStorable(w, "Person", "plugin#0_SceneSwitcher");
                st.Stub_SceneFilePathActions.Add("LoadScene");
                st.Stub_SceneFilePathActionObjects["LoadScene"] = new JSONStorableActionSceneFilePath
                {
                    name = "LoadScene",
                    actionCallback = path => called.Add(path),
                };

                JSONNode r = Run(w, Args.Of("atom", "Person", "storable", "plugin#0_SceneSwitcher",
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

                JSONNode r = Run(w, Args.Of("atom", "Person", "storable", "plugin#0_Timeline",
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
                JSONStorable st = StageStorable(w, "Person", "geometry");
                st.Stub_Actions.Add("Reset");
                st.Stub_StringChooserActions.Add("Reset");

                JSONNode r = Run(w, Args.Of("atom", "Person", "storable", "geometry", "action", "Reset"));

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
                JSONStorable st = StageStorable(w, "Person", "geometry");
                st.Stub_Actions.Add("SaveToStore1");

                JSONNode r = Run(
                    w,
                    Args.Of(
                        "atom", "Person", "storable", "geometry", "action", "SaveToStore1", "value", "x"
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
                JSONStorable st = StageStorable(w, "Person", "geometry");
                st.Stub_StringChooserActions.Add("SelectPose");

                JSONNode r = Run(w, Args.Of("atom", "Person", "storable", "geometry", "action", "SelectPose"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("requires", r["error"].Value);
                Assert.Empty(st.Stub_CalledActions);
            }
        }

        [Fact]
        public void OmittingTheActionListsTheStorablesActionsByRegistry()
        {
            // Each registry's actions take a different 'value' (or none), so the reply lists them
            // apart and says what each takes.
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Person", "geometry");
                st.Stub_Actions.Add("SaveToStore1");
                st.Stub_StringChooserActions.Add("SelectPose");
                st.Stub_AudioClipActions.Add("PlayNow");

                JSONNode c = Run(w, Args.Of("atom", "Person", "storable", "geometry"))["content"];

                Assert.Equal("SaveToStore1", c["actions"][0].Value);
                Assert.Equal("SelectPose", c["stringChooserActions"][0].Value);
                Assert.Equal("PlayNow", c["audioClipActions"][0].Value);
                // An audio-clip action plays, taking a clip uid as 'value'.
                Assert.Contains("audioClip actions take 'value'", c["discoveryMeans"].Value);
                Assert.Empty(st.Stub_CalledActions);
            }
        }

        [Fact]
        public void AnUnknownActionIsRefusedAndTheRealOnesAreListed()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Person", "geometry");
                st.Stub_Actions.Add("SaveToStore1");

                JSONNode r = Run(w, Args.Of("atom", "Person", "storable", "geometry", "action", "Nope"));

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
                StageStorable(w, "Person", "geometry");

                JSONNode r = Run(w, Args.Of("atom", "Person", "storable", "nope", "action", "X"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("geometry", r["content"]["storables"][0].Value);
            }
        }

        [Fact]
        public void AMissingAtomOrStorableArgumentIsRefused()
        {
            using (var w = new VamWorld())
            {
                StageStorable(w, "Person", "geometry");
                Assert.False(Run(w, Args.Of("storable", "geometry", "action", "X"))["ok"].AsBool);
                Assert.False(Run(w, Args.Of("atom", "Person", "action", "X"))["ok"].AsBool);
                Assert.False(Run(w, Args.Of("atom", "Nobody", "storable", "geometry"))["ok"].AsBool);
            }
        }

        [Fact]
        public void ItReportsRanRatherThanAchieved()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = StageStorable(w, "Person", "geometry");
                st.Stub_Actions.Add("SaveToStore1");

                JSONNode c = Run(
                    w, Args.Of("atom", "Person", "storable", "geometry", "action", "SaveToStore1")
                )["content"];

                Assert.Contains("NOT evidence", c["invokedMeans"].Value);
            }
        }

        // --- scope addressing: a session plugin's host atom has an EMPTY uid, so no 'atom' value can
        // name it, and `ui tree` can report its action as the route to take (`prefer.action`). `scope`
        // uses the SAME resolver get_param/set_param/describe_atom use, rather than a second one. ---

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
            // The session host's atom uid is "", so sc.GetAtomByUid(uid) can never be given a uid that
            // reaches it.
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
            // scope='session' must not resolve to CoreControl (or any other single-atom shortcut)
            // rather than the real session host. Two DIFFERENT JSONStorable instances share the same
            // id on two different atoms; only the session one's action may fire.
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
                    w, Args.Of("scope", "global", "atom", "Person", "storable", "geometry",
                               "action", "X"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("unknown scope", r["error"].Value);
            }
        }

        [Fact]
        public void BothAtomAndScopeSESSIONIsRefusedAsAmbiguousRatherThanPickingOne()
        {
            // Silently preferring one could fire an action on a plugin the caller did not mean.
            // Neither the atom's nor the session's storable is touched.
            using (var w = new VamWorld())
            {
                JSONStorable atomStorable = StageStorable(w, "Person", "geometry");
                atomStorable.Stub_Actions.Add("Go");
                var sessionStorable = new JSONStorable();
                sessionStorable.Stub_Actions.Add("Go");
                StageSessionHost("geometry", sessionStorable);

                JSONNode r = Run(
                    w, Args.Of("atom", "Person", "scope", "session", "storable", "geometry",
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
                StageStorable(w, "Person", "geometry");
                StageStorable(w, "CoreControl", "AtomControl");

                JSONNode r = Run(
                    w, Args.Of("atom", "Person", "scope", "scene", "storable", "AtomControl",
                               "action", "Go"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("ambiguous", r["error"].Value);
            }
        }
    }
}
