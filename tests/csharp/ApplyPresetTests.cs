// apply_preset: drive VaM's OWN preset action, never a reflective invoke.
//
// A STUB CAN'T SHOW THAT A PRESET LOADED. It records a call, so a no-op and a success look the same
// here. VaM has such a no-op: `Atom.LoadAppearancePreset` restores only when the file's
// ["atoms"][0]["type"] matches the atom type, and a modern .vap has no "atoms" array, so the call
// returns silently having done nothing.
//
// So the tests below assert what a stub CAN honestly know: that the op resolves the right STORABLE,
// picks the right named ACTION, refuses the wrong ones, passes the path through untouched, and
// reads from the file whether the preset moves the atom. Whether VaM then renders the preset is a
// question for a live run.
using System.Collections.Generic;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class ApplyPresetTests
    {
        const string Look = "Creator.Looks.1:/Custom/Atom/Person/Appearance/Sample.vap";

        /// <summary>Records what VaM's action was actually invoked with.</summary>
        sealed class Recorder
        {
            public readonly List<string> Paths = new List<string>();
            public void Invoke(string filePath) { Paths.Add(filePath); }
        }

        /// <summary>A Person carrying preset storables shaped like VaM's: each one exposes the
        /// LoadPresetWithPath / MergeLoadPresetWithPath actions by name.</summary>
        static Dictionary<string, Recorder> StagePresetAtom(VamWorld w, string uid, params string[] storableIds)
        {
            var atom = new Atom { uid = uid, type = "Person" };
            var recorders = new Dictionary<string, Recorder>();
            foreach (string id in storableIds)
            {
                var storable = new JSONStorable();
                foreach (string action in new[] { "LoadPresetWithPath", "MergeLoadPresetWithPath" })
                {
                    var rec = new Recorder();
                    recorders[id + "/" + action] = rec;
                    storable.Stub_PresetFilePathActions[action] =
                        new JSONStorableActionPresetFilePath
                        {
                            name = action,
                            storable = storable,
                            actionCallback = rec.Invoke,
                        };
                }
                atom.Stub_Storables[id] = storable;
            }
            w.Controller.Stub_Atoms[uid] = atom;
            return recorders;
        }

        static JSONNode Run(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_ApplyPresetOp(args);
        }

        [Fact]
        public void ItInvokesVaMsOwnActionOnTheAppearanceStorableWithTheGivenPath()
        {
            using (var w = new VamWorld())
            {
                var rec = StagePresetAtom(w, "Person", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Person", "path", Look));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                // The OBSERVABLE is VaM's action having been called with that exact path.
                Assert.Equal(new[] { Look }, rec["AppearancePresets/LoadPresetWithPath"].Paths);
                Assert.Equal("AppearancePresets", r["content"]["storable"].Value);
                Assert.Equal("LoadPresetWithPath", r["content"]["action"].Value);
            }
        }

        [Fact]
        public void TheDefaultKindIsAppearanceAndItTouchesNoOtherStorable()
        {
            // Omitting `kind` must not reach the general `Preset` storable: that one replaces
            // physics and controller state as well as the look.
            using (var w = new VamWorld())
            {
                var rec = StagePresetAtom(w, "Person", "AppearancePresets", "Preset");

                JSONNode r = Run(w, Args.Of("atom", "Person", "path", Look));

                Assert.Equal("appearance", r["content"]["kind"].Value);
                Assert.Single(rec["AppearancePresets/LoadPresetWithPath"].Paths);
                Assert.Empty(rec["Preset/LoadPresetWithPath"].Paths);
            }
        }

        [Fact]
        public void AnExplicitStorableWinsOverTheKindMap()
        {
            // The kind map is fixed, and an atom can have preset storables that are not in it (a
            // plugin can add one), so a caller must be able to name the storable itself.
            using (var w = new VamWorld())
            {
                var rec = StagePresetAtom(w, "Person", "AppearancePresets", "PosePresets");

                JSONNode r = Run(w, Args.Of("atom", "Person", "path", Look,
                                            "storable", "PosePresets"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Single(rec["PosePresets/LoadPresetWithPath"].Paths);
                Assert.Empty(rec["AppearancePresets/LoadPresetWithPath"].Paths);
            }
        }

        [Fact]
        public void MergeUsesTheMergeActionAndNotTheReplacingOne()
        {
            using (var w = new VamWorld())
            {
                var rec = StagePresetAtom(w, "Person", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Person", "path", Look, "merge", "true"));

                Assert.Equal("MergeLoadPresetWithPath", r["content"]["action"].Value);
                Assert.Single(rec["AppearancePresets/MergeLoadPresetWithPath"].Paths);
                Assert.Empty(rec["AppearancePresets/LoadPresetWithPath"].Paths);
            }
        }

        [Theory]
        [InlineData("no")]
        [InlineData("0")]
        [InlineData("false")]
        public void ADISABLINGMergeValueDoesNOTMerge(string raw)
        {
            // SimpleJSON's AsBool returns TRUE for "no" and "0", so reading `merge` with it would
            // give a caller who asked to REPLACE the Person a MERGE. "false" is here too: AsBool
            // does read that one right, and the op must as well.
            using (var w = new VamWorld())
            {
                var rec = StagePresetAtom(w, "Person", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Person", "path", Look, "merge", raw));

                Assert.Equal("LoadPresetWithPath", r["content"]["action"].Value);
                Assert.Single(rec["AppearancePresets/LoadPresetWithPath"].Paths);
                Assert.Empty(rec["AppearancePresets/MergeLoadPresetWithPath"].Paths);
            }
        }

        [Theory]
        [InlineData("1")]
        [InlineData("yes")]
        public void AnENABLINGMergeValueOtherThanTrueDoesMerge(string raw)
        {
            // The other direction: what a caller would reasonably send for "yes" is accepted, not
            // the word "true" alone.
            using (var w = new VamWorld())
            {
                var rec = StagePresetAtom(w, "Person", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Person", "path", Look, "merge", raw));

                Assert.Equal("MergeLoadPresetWithPath", r["content"]["action"].Value);
                Assert.Single(rec["AppearancePresets/MergeLoadPresetWithPath"].Paths);
            }
        }

        [Fact]
        public void OmittingThePathDISCOVERSWhichStorablesCanLoadAPreset()
        {
            // Which preset storables an atom has varies, so the op lists them and nobody has to
            // guess.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var withAction = new JSONStorable();
                withAction.Stub_PresetFilePathActions["LoadPresetWithPath"] =
                    new JSONStorableActionPresetFilePath { name = "LoadPresetWithPath" };
                atom.Stub_Storables["AppearancePresets"] = withAction;
                atom.Stub_Storables["geometry"] = new JSONStorable();   // no preset action
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode r = Run(w, Args.Of("atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode listed = r["content"]["presetStorables"];
                Assert.Equal(1, listed.Count);
                Assert.Equal("AppearancePresets", listed[0].Value);
            }
        }

        [Fact]
        public void AnUnknownKindIsRefusedAndTHE_ERROR_LISTS_WHAT_THE_ATOM_REALLY_HAS()
        {
            using (var w = new VamWorld())
            {
                var rec = StagePresetAtom(w, "Person", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Person", "path", Look, "kind", "banana"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("AppearancePresets", r["content"]["presetStorables"][0].Value);
                Assert.Empty(rec["AppearancePresets/LoadPresetWithPath"].Paths);
            }
        }

        [Fact]
        public void AKindWhoseStorableTheAtomLACKSIsRefusedWithTheAvailableList()
        {
            // A kind can map to a storable this atom lacks. That is refused rather than silently
            // doing nothing.
            using (var w = new VamWorld())
            {
                StagePresetAtom(w, "Person", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Person", "path", Look, "kind", "skin"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("SkinPresets", r["error"].Value);
                Assert.Equal("AppearancePresets", r["content"]["presetStorables"][0].Value);
            }
        }

        [Fact]
        public void AStorableWithoutThatActionIsRefusedAndItsRealActionsAreReported()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var storable = new JSONStorable();
                storable.Stub_PresetFilePathActions["SomethingElse"] =
                    new JSONStorableActionPresetFilePath { name = "SomethingElse" };
                atom.Stub_Storables["AppearancePresets"] = storable;
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode r = Run(w, Args.Of("atom", "Person", "path", Look));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("SomethingElse", r["content"]["presetFilePathActions"][0].Value);
            }
        }

        [Fact]
        public void AnActionWithNoCallbackIsAnErrorRatherThanASilentSuccess()
        {
            // VaM wires the callback during Init; an unwired action would otherwise report ok while
            // doing nothing at all.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var storable = new JSONStorable();
                storable.Stub_PresetFilePathActions["LoadPresetWithPath"] =
                    new JSONStorableActionPresetFilePath { name = "LoadPresetWithPath" };
                atom.Stub_Storables["AppearancePresets"] = storable;
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode r = Run(w, Args.Of("atom", "Person", "path", Look));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("no callback bound", r["error"].Value);
            }
        }

        [Fact]
        public void ItReportsAcceptedRatherThanRendered()
        {
            // The callback returns void, so a successful call is NOT evidence the preset rendered.
            using (var w = new VamWorld())
            {
                StagePresetAtom(w, "Person", "AppearancePresets");

                JSONNode c = Run(w, Args.Of("atom", "Person", "path", Look))["content"];

                Assert.True(c["applied"].AsBool);
                Assert.Contains("does NOT confirm", c["appliedMeans"].Value);
                // And it names the trap that makes a correct load LOOK like a failure.
                Assert.Contains("LIGHT THE SCENE", c["appliedMeans"].Value);
            }
        }

        [Fact]
        public void AMissingAtomIsAnErrorAndNothingIsLoaded()
        {
            using (var w = new VamWorld())
            {
                var rec = StagePresetAtom(w, "Person", "AppearancePresets");
                Assert.False(Run(w, Args.Of("atom", "Nobody", "path", Look))["ok"].AsBool);
                Assert.Empty(rec["AppearancePresets/LoadPresetWithPath"].Paths);
            }
        }

        [Fact]
        public void AMissingAtomArgumentIsRefused()
        {
            using (var w = new VamWorld())
            {
                Assert.False(Run(w, Args.Of("path", Look))["ok"].AsBool);
            }
        }

        // ---- Does this preset MOVE the atom? --------------------------------------------------
        //
        // Some pose presets pose a Person IN PLACE and others make it JUMP to the world location
        // the pose was authored at. It is a property of the individual .vap:
        // `PresetManager.StoreStorablesInList` skips storables whose `exclude` flag is set, so what
        // a preset contains is decided WHEN IT IS SAVED.
        //
        // Measured over 3,139 packaged pose presets: 205 (6.5%) carry a `control` storable with a
        // transform. So "poses do not move the atom" holds for the other 93.5% and surprises you
        // for the rest, which is why the reply says which kind a preset is.

        static void StagePresetFile(VamWorld w, string path, string json)
        {
            MVR.FileManagement.FileManager.Stub_FileText[path] = json;
        }

        const string PosePath = "Custom/Atom/Person/Pose/Preset_Kneel.vap";

        [Fact]
        public void APresetCarryingROOTPLACEMENTIsReportedAndWARNEDAbout()
        {
            using (var w = new VamWorld())
            {
                StagePresetAtom(w, "Person", "PosePresets");
                StagePresetFile(w, PosePath,
                    "{\"storables\":[{\"id\":\"control\",\"position\":{\"x\":\"1\"}}]}");

                JSONNode c = Run(w, Args.Of("atom", "Person", "kind", "pose",
                                            "path", PosePath))["content"];

                Assert.True(c["carriesRootPlacement"].AsBool);
                Assert.Contains("MOVES the atom", c["rootPlacementWarning"].Value);
            }
        }

        [Fact]
        public void APresetWithNoRootTransformIsReportedAsPosingINPLACE()
        {
            using (var w = new VamWorld())
            {
                StagePresetAtom(w, "Person", "PosePresets");
                StagePresetFile(w, PosePath,
                    "{\"storables\":[{\"id\":\"hipControl\",\"position\":{\"x\":\"1\"}}]}");

                JSONNode c = Run(w, Args.Of("atom", "Person", "kind", "pose",
                                            "path", PosePath))["content"];

                Assert.False(c["carriesRootPlacement"].AsBool);
                Assert.Equal("", c["rootPlacementWarning"].Value);
            }
        }

        [Fact]
        public void ACONTROLStorableWithNOTransformDoesNOTCountAsAMover()
        {
            // The root storable alone is not enough -- it is the TRANSFORM on it that moves the
            // atom. Counting the id alone would warn about presets that move nothing.
            using (var w = new VamWorld())
            {
                StagePresetAtom(w, "Person", "PosePresets");
                StagePresetFile(w, PosePath,
                    "{\"storables\":[{\"id\":\"control\",\"atomUid\":\"Person\"}]}");

                JSONNode c = Run(w, Args.Of("atom", "Person", "kind", "pose",
                                            "path", PosePath))["content"];

                Assert.False(c["carriesRootPlacement"].AsBool);
            }
        }

        [Fact]
        public void AnUNREADABLEPresetIsUNKNOWNRatherThanAConfidentNo()
        {
            // The preset may live in a package this read cannot reach. Reporting a confident
            // "it will not move your atom" from a failure to look is the one answer that could
            // mislead someone into skipping a re-place.
            using (var w = new VamWorld())
            {
                StagePresetAtom(w, "Person", "PosePresets");
                // No file staged: ReadAllText throws.

                JSONNode c = Run(w, Args.Of("atom", "Person", "kind", "pose",
                                            "path", PosePath))["content"];

                Assert.Equal("unknown", c["carriesRootPlacement"].Value);
            }
        }

        [Fact]
        public void UNPARSEABLEJsonIsAlsoUNKNOWN()
        {
            using (var w = new VamWorld())
            {
                StagePresetAtom(w, "Person", "PosePresets");
                StagePresetFile(w, PosePath, "this is not json");

                JSONNode c = Run(w, Args.Of("atom", "Person", "kind", "pose",
                                            "path", PosePath))["content"];

                Assert.Equal("unknown", c["carriesRootPlacement"].Value);
            }
        }
    }
}
