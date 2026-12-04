// P3-05 apply_preset: drive VaM's OWN preset action, never a reflective invoke.
//
// THE FIRST IMPLEMENTATION USED THE WRONG API AND THESE TESTS DID NOT NOTICE. It called
// `Atom.LoadAppearancePreset`, whose IL restores only when the file's ["atoms"][0]["type"] matches
// the atom type -- and a modern .vap has no "atoms" array, so it returned silently having done
// nothing. Six tests passed because they asserted the STUB RECORDED THE CALL: at that tier a no-op
// and a success are the same observation. Only the live run could tell them apart, and it did.
//
// So the tests below deliberately assert something a stub CAN honestly know: that the op resolves
// the right STORABLE, picks the right named ACTION, refuses the wrong ones, and passes the path
// through untouched. Whether VaM then renders the preset is a LIVE question and is graded by
// scripts/p3_05_apply_preset_live.py, not here.
using System.Collections.Generic;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class ApplyPresetTests
    {
        const string Look = "Creator.Looks.1:/Custom/Atom/Person/Appearance/Mia.vap";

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
                var rec = StagePresetAtom(w, "Mia", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "path", Look));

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
                var rec = StagePresetAtom(w, "Mia", "AppearancePresets", "Preset");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "path", Look));

                Assert.Equal("appearance", r["content"]["kind"].Value);
                Assert.Single(rec["AppearancePresets/LoadPresetWithPath"].Paths);
                Assert.Empty(rec["Preset/LoadPresetWithPath"].Paths);
            }
        }

        [Fact]
        public void AnExplicitStorableWinsOverTheKindMap()
        {
            // The kind map is a CONVENTION and parts of it are unverified, so a caller must never be
            // blocked by a guess this code made.
            using (var w = new VamWorld())
            {
                var rec = StagePresetAtom(w, "Mia", "AppearancePresets", "PosePresets");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "path", Look, "storable", "PosePresets"));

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
                var rec = StagePresetAtom(w, "Mia", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "path", Look, "merge", "true"));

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
            // P3-40. This read `args["merge"].AsBool`, and AsBool returns TRUE for "no"/"0" (only
            // "false" parses), so a caller asking to REPLACE the Person could have got a MERGE --
            // the most consequential of the five arguments that bug touched. "false" is included as
            // the case that always worked, so a fix that broke it would be caught here too.
            using (var w = new VamWorld())
            {
                var rec = StagePresetAtom(w, "Mia", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "path", Look, "merge", raw));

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
            // The other direction: `_Truthy` accepts what a caller would reasonably send, where the
            // old code accepted "true" alone for `strict` and AsBool accepted almost anything here.
            using (var w = new VamWorld())
            {
                var rec = StagePresetAtom(w, "Mia", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "path", Look, "merge", raw));

                Assert.Equal("MergeLoadPresetWithPath", r["content"]["action"].Value);
                Assert.Single(rec["AppearancePresets/MergeLoadPresetWithPath"].Paths);
            }
        }

        [Fact]
        public void OmittingThePathDISCOVERSWhichStorablesCanLoadAPreset()
        {
            // Guessing this vocabulary is what went wrong the first time, so the op answers it.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Mia", type = "Person" };
                var withAction = new JSONStorable();
                withAction.Stub_PresetFilePathActions["LoadPresetWithPath"] =
                    new JSONStorableActionPresetFilePath { name = "LoadPresetWithPath" };
                atom.Stub_Storables["AppearancePresets"] = withAction;
                atom.Stub_Storables["geometry"] = new JSONStorable();   // no preset action
                w.Controller.Stub_Atoms["Mia"] = atom;

                JSONNode r = Run(w, Args.Of("atom", "Mia"));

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
                var rec = StagePresetAtom(w, "Mia", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "path", Look, "kind", "banana"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("AppearancePresets", r["content"]["presetStorables"][0].Value);
                Assert.Empty(rec["AppearancePresets/LoadPresetWithPath"].Paths);
            }
        }

        [Fact]
        public void AKindWhoseStorableTheAtomLACKSIsRefusedWithTheAvailableList()
        {
            // The unverified half of the kind map lands here rather than silently doing nothing --
            // a silent miss is exactly the failure mode that cost the previous implementation.
            using (var w = new VamWorld())
            {
                StagePresetAtom(w, "Mia", "AppearancePresets");

                JSONNode r = Run(w, Args.Of("atom", "Mia", "path", Look, "kind", "skin"));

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
                var atom = new Atom { uid = "Mia", type = "Person" };
                var storable = new JSONStorable();
                storable.Stub_PresetFilePathActions["SomethingElse"] =
                    new JSONStorableActionPresetFilePath { name = "SomethingElse" };
                atom.Stub_Storables["AppearancePresets"] = storable;
                w.Controller.Stub_Atoms["Mia"] = atom;

                JSONNode r = Run(w, Args.Of("atom", "Mia", "path", Look));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("SomethingElse", r["content"]["presetFilePathActions"][0].Value);
            }
        }

        [Fact]
        public void AnActionWithNoCallbackIsAnErrorRatherThanASilentSuccess()
        {
            // VaM wires the callback during Init; an unwired action would otherwise report ok while
            // doing nothing at all -- the precise defect this task exists to fix.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Mia", type = "Person" };
                var storable = new JSONStorable();
                storable.Stub_PresetFilePathActions["LoadPresetWithPath"] =
                    new JSONStorableActionPresetFilePath { name = "LoadPresetWithPath" };
                atom.Stub_Storables["AppearancePresets"] = storable;
                w.Controller.Stub_Atoms["Mia"] = atom;

                JSONNode r = Run(w, Args.Of("atom", "Mia", "path", Look));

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
                StagePresetAtom(w, "Mia", "AppearancePresets");

                JSONNode c = Run(w, Args.Of("atom", "Mia", "path", Look))["content"];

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
                var rec = StagePresetAtom(w, "Mia", "AppearancePresets");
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

        // ---- P4-18: does this preset MOVE the atom? -------------------------------------------
        //
        // A CONTRADICTION SETTLED BY MEASUREMENT. One project's notes said VaM PosePresets exclude
        // the root and pose IN PLACE; a live session watched a Person JUMP to the pose's authored
        // world location. Both were honest, because it is a property of the individual .vap:
        // `PresetManager.StoreStorablesInList` skips storables whose `exclude` flag is set, so what
        // a preset contains is decided WHEN IT IS SAVED.
        //
        // MEASURED on this install: 205 of 3,139 packaged pose presets (6.5%) carry a `control`
        // storable with a transform -- and all 5 loose poses saved on the rig do. So "poses do not
        // move the atom" holds 93.5% of the time and surprises you the rest, which is precisely the
        // shape of fact a tool should report rather than leave to folklore.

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
            // atom. Counting the id would label almost every preset a mover and the warning would
            // become noise nobody reads.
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
