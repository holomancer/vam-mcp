// set_param on a float says what VaM did to its range, and on a morph says which morph it reached.
//
// From the IL of JSONStorableFloat.InternalSetVal: an UNCONSTRAINED float takes the value and grows
// its range to fit (5 on a 0..1 morph widens it to 0..5); a CONSTRAINED one clamps. Both are VaM
// working as designed, and both must be SAID: a bare "5" looks like an ordinary set.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class SetParamRangeTests
    {
        const string Uid = "Person";

        static JSONStorable Storable(VamWorld w, JSONStorable st = null, string id = "thing")
        {
            var atom = new Atom { uid = Uid };
            st = st ?? new JSONStorable();
            atom.Stub_Storables[id] = st;
            w.Controller.Stub_Atoms[Uid] = atom;
            return st;
        }

        static JSONNode Set(VamWorld w, string storable, string param, object value)
        {
            var p = new JSONClass();
            p["tool"] = "set_param";
            p["arguments"] = Args.Of("atom", Uid, "storable", storable, "param", param,
                                     "value", value);
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        static float F(JSONNode n)
        {
            return float.Parse(n.Value, System.Globalization.CultureInfo.InvariantCulture);
        }

        // --- any float -----------------------------------------------------------------------------

        [Fact]
        public void AnUnconstrainedFloatSetPastItsMaxReportsTheWidening()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] =
                    new JSONStorableFloat { min = 0f, max = 1f, val = 0.25f };

                JSONNode r = Set(w, "thing", "size", 5f);

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString());
                JSONNode c = r["content"];
                Assert.True(c["rangeWidened"].AsBool);
                Assert.Equal(5f, F(c["value"]), 4);
                Assert.Equal(0.25f, F(c["before"]), 4);
                Assert.Equal(0f, F(c["origMin"]), 4);
                Assert.Equal(1f, F(c["origMax"]), 4);
                Assert.Equal(5f, F(c["max"]), 4);
                Assert.Contains("widened", c["note"].Value);
            }
        }

        [Fact]
        public void AnUnconstrainedFloatSetBelowItsMinReportsTheWidening()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] =
                    new JSONStorableFloat { min = 0f, max = 1f, val = 0.5f };

                JSONNode c = Set(w, "thing", "size", -2f)["content"];

                Assert.True(c["rangeWidened"].AsBool);
                Assert.Equal(-2f, F(c["min"]), 4);
                Assert.Equal(0f, F(c["origMin"]), 4);
            }
        }

        [Fact]
        public void AWideningIsReportedNotUndone()
        {
            // Real content drives morphs past their UI range on purpose. Report, never clamp.
            using (var w = new VamWorld())
            {
                var f = new JSONStorableFloat { min = 0f, max = 1f, val = 0f };
                Storable(w).Stub_FloatParams["size"] = f;

                Set(w, "thing", "size", 3f);

                Assert.Equal(3f, f.val, 4);
                Assert.Equal(3f, f.max, 4);
            }
        }

        [Fact]
        public void AConstrainedFloatSetPastItsMaxReportsTheClamp()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] =
                    new JSONStorableFloat { min = 0f, max = 1f, val = 0.25f, constrained = true };

                JSONNode r = Set(w, "thing", "size", 5f);

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString());
                JSONNode c = r["content"];
                Assert.True(c["clamped"].AsBool);
                Assert.Equal(1f, F(c["value"]), 4);
                Assert.Equal(5f, F(c["requested"]), 4);
                Assert.Equal(0.25f, F(c["before"]), 4);
                Assert.Equal(1f, F(c["max"]), 4);
                Assert.Contains("clamped", c["note"].Value);
            }
        }

        [Fact]
        public void AClampAtTheBoundItAlreadyHeldIsAClampNotANoEffectError()
        {
            // after == before here, which alone would read as "NO EFFECT" (readback_mismatch). The
            // write DID take; VaM clamped it to where it already was.
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] =
                    new JSONStorableFloat { min = 0f, max = 1f, val = 1f, constrained = true };

                JSONNode r = Set(w, "thing", "size", 5f);

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString());
                Assert.True(r["content"]["clamped"].AsBool);
            }
        }

        [Fact]
        public void AConstrainedFloatThatIgnoresAnInRangeWriteIsNoEffect()
        {
            // The clamp exemption is only for a value OUTSIDE the range.
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] = new JSONStorableFloat
                {
                    min = 0f, max = 1f, val = 0.2f, constrained = true,
                    Stub_Transform = delegate(float incoming, float current) { return current; },
                };

                JSONNode r = Set(w, "thing", "size", 0.7f);

                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        [Fact]
        public void APlainInRangeFloatSetKeepsTheBareReply()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] =
                    new JSONStorableFloat { min = 0f, max = 1f, val = 0.2f };

                JSONNode r = Set(w, "thing", "size", 0.7f);

                Assert.Equal(0.7f, F(r["content"]), 4);
            }
        }

        // --- the morph path ------------------------------------------------------------------------

        static DAZCharacterSelector Person(VamWorld w, DAZCharacterSelector.Gender g =
            DAZCharacterSelector.Gender.Female)
        {
            var dcs = new DAZCharacterSelector { gender = g };
            Storable(w, dcs, "geometry");
            return dcs;
        }

        /// <summary>A morph registered the way ResyncMorphRegistry does: name "morph: X", altName X.</summary>
        static DAZMorph Morph(DAZCharacterSelector dcs, string uid, string display, float min,
                              float max, int bank = 1)
        {
            DAZMorph m = dcs.Stub_AddMorph(bank, uid, display, "Torso");
            m.min = min;
            m.max = max;
            m.jsonFloat.name = "morph: " + display;
            m.jsonFloat.altName = display;
            m.jsonFloat.min = min;
            m.jsonFloat.max = max;
            dcs.Stub_FloatParams[m.jsonFloat.name] = m.jsonFloat;
            return m;
        }

        [Fact]
        public void AMorphSetAlwaysRepliesWithItsBeforeValue()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                DAZMorph m = Morph(dcs, "Breasts Small", "Breasts Small", 0f, 1f);
                m.jsonFloat.val = 0.1f;

                JSONNode r = Set(w, "geometry", "morph: Breasts Small", 0.4f);

                JSONNode c = r["content"];
                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString());
                Assert.Equal(0.4f, F(c["value"]), 4);
                Assert.Equal(0.1f, F(c["before"]), 4);
                Assert.Equal(1f, F(c["max"]), 4);
                Assert.False(c["rangeWidened"].AsBool);
                Assert.Contains("next frame", c["valueMeans"].Value);
            }
        }

        [Fact]
        public void AMorphSetNamesTheMorphItReached()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                DAZMorph m = Morph(dcs, "Pkg.1:/Custom/Atom/Person/Morphs/female/x/Wide.vmi",
                                   "Wide", -1f, 1f, 2);
                m.resolvedRegionName = "Hips";
                m.packageUid = "Pkg.1";

                JSONNode c = Set(w, "geometry", "morph: Wide", 0.5f)["content"];

                Assert.Equal("Pkg.1:/Custom/Atom/Person/Morphs/female/x/Wide.vmi",
                             c["morph"]["uid"].Value);
                Assert.Equal("Wide", c["morph"]["displayName"].Value);
                Assert.Equal("Hips", c["morph"]["region"].Value);
                Assert.Equal("Pkg.1", c["morph"]["package"].Value);
            }
        }

        [Fact]
        public void AMorphSetPastItsMaxReportsTheWidening()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                Morph(dcs, "Breasts Small", "Breasts Small", 0f, 1f);

                JSONNode c = Set(w, "geometry", "morph: Breasts Small", 5f)["content"];

                Assert.True(c["rangeWidened"].AsBool);
                Assert.Equal(1f, F(c["origMax"]), 4);
                Assert.Equal(0f, F(c["before"]), 4);
                Assert.Equal("Breasts Small", c["morph"]["displayName"].Value);
            }
        }

        [Fact]
        public void AMorphSetInsideANegativeRangeIsPlain()
        {
            // Mouth Open is -0.5..2; -0.4 is inside it, so nothing to say about the range.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                Morph(dcs, "Mouth Open", "Mouth Open", -0.5f, 2f);

                JSONNode c = Set(w, "geometry", "morph: Mouth Open", -0.4f)["content"];

                Assert.Equal(-0.4f, F(c["value"]), 4);
                Assert.False(c["rangeWidened"].AsBool);
                Assert.False(c["clamped"].AsBool);
            }
        }

        [Fact]
        public void AMaleFolderMorphOnAFemaleWarns()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.Stub_BoolParams["useMaleMorphsOnFemale"] = new JSONStorableBool { val = false };
                Morph(dcs, "Pkg.1:/Custom/Atom/Person/Morphs/Male/x/Bulge.vmi", "Bulge", 0f, 1f, 4);

                JSONNode c = Set(w, "geometry", "morph: Bulge", 0.5f)["content"];

                Assert.Contains("Use Male Morphs on Female", c["warning"].Value);
            }
        }

        [Fact]
        public void AMaleFolderMorphWithTheSettingOnDoesNotWarn()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.Stub_BoolParams["useMaleMorphsOnFemale"] = new JSONStorableBool { val = true };
                Morph(dcs, "Pkg.1:/Custom/Atom/Person/Morphs/Male/x/Bulge.vmi", "Bulge", 0f, 1f, 4);

                JSONNode c = Set(w, "geometry", "morph: Bulge", 0.5f)["content"];

                Assert.Equal("", c["warning"].Value);
            }
        }

        [Fact]
        public void AMaleFolderMorphOnAMaleDoesNotWarn()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w, DAZCharacterSelector.Gender.Male);
                dcs.Stub_BoolParams["useMaleMorphsOnFemale"] = new JSONStorableBool { val = false };
                Morph(dcs, "Pkg.1:/Custom/Atom/Person/Morphs/Male/x/Bulge.vmi", "Bulge", 0f, 1f);

                JSONNode c = Set(w, "geometry", "morph: Bulge", 0.5f)["content"];

                Assert.Equal("", c["warning"].Value);
            }
        }

        [Fact]
        public void AUniversalMorphDoesNotWarn()
        {
            // On a female, universal morphs report from the OTHER-gender bank too, so bank
            // membership cannot say "male". Only the uid path can.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.Stub_BoolParams["useMaleMorphsOnFemale"] = new JSONStorableBool { val = false };
                Morph(dcs, "Shoulders Width", "Shoulders Width", -1f, 1f, 4);

                JSONNode c = Set(w, "geometry", "morph: Shoulders Width", 0.5f)["content"];

                Assert.Equal("", c["warning"].Value);
            }
        }

        [Fact]
        public void AFemaleFolderMorphIsNotMistakenForAMaleOne()
        {
            // "/female/" contains "male/": the match is on the whole "/male/" segment.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.Stub_BoolParams["useMaleMorphsOnFemale"] = new JSONStorableBool { val = false };
                Morph(dcs, "Pkg.1:/Custom/Atom/Person/Morphs/female/x/Hip.vmi", "Hip", 0f, 1f);

                JSONNode c = Set(w, "geometry", "morph: Hip", 0.5f)["content"];

                Assert.Equal("", c["warning"].Value);
            }
        }

        [Fact]
        public void ANonMorphFloatOnTheGeometryStorableKeepsTheBareReply()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.Stub_FloatParams["teethMaterialScale"] =
                    new JSONStorableFloat { name = "teethMaterialScale", min = 0f, max = 2f, val = 1f };

                JSONNode r = Set(w, "geometry", "teethMaterialScale", 1.5f);

                Assert.Equal(1.5f, F(r["content"]), 4);
            }
        }

        // --- ignored, clamped and non-finite writes ---------------------------------------------

        [Fact]
        public void AnOutOfRangeWriteVaMIgnoresIsNoEffect()
        {
            // A real clamp of 5 lands on MAX; staying at MIN is an ignored write.
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] = new JSONStorableFloat
                {
                    min = 0f, max = 1f, val = 0f, constrained = true,
                    Stub_Transform = delegate(float incoming, float current) { return current; },
                };

                JSONNode r = Set(w, "thing", "size", 5f);

                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        [Fact]
        public void AnOutOfRangeLowWriteClampsToTheMinimum()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] =
                    new JSONStorableFloat { min = 0f, max = 1f, val = 0.5f, constrained = true };

                JSONNode c = Set(w, "thing", "size", -3f)["content"];

                Assert.True(c["clamped"].AsBool, c.ToString(""));
                Assert.Equal(0f, F(c["value"]), 4);
            }
        }

        [Theory]
        [InlineData("NaN")]
        [InlineData("Infinity")]
        [InlineData("-Infinity")]
        public void ANonFiniteFloatIsRefusedAndNothingIsWritten(string raw)
        {
            // VaM's setter would store NaN, and +inf would widen the param's max to +inf.
            using (var w = new VamWorld())
            {
                var f = new JSONStorableFloat { min = 0f, max = 1f, val = 0.25f };
                Storable(w).Stub_FloatParams["size"] = f;

                JSONNode r = Set(w, "thing", "size", raw);

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0.25f, f.val, 4);
                Assert.Equal(1f, f.max, 4);
            }
        }

        // --- finding the morph behind the param --------------------------------------------------

        [Fact]
        public void FindingTheMorphDoesNotActivateASameNamedMorphInAnotherBank()
        {
            // GetMorphByDisplayName DEMAND-ACTIVATES (IL). Asking bank 1 for the name of an
            // other-gender morph would load an unrelated same-named package morph.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.morphBank1 = new DAZMorphBank
                {
                    morphs = new System.Collections.Generic.List<DAZMorph>(),
                };
                var sleeper = new DAZMorph
                {
                    uid = "Pkg.1:/Custom/Atom/Person/Morphs/female/Bulge.vmi",
                    resolvedDisplayName = "Bulge", lowerCaseResolvedDisplayName = "bulge",
                };
                dcs.morphBank1.Stub_Unactivated.Add(sleeper);
                // Ours is just activated: registered, but not yet in bank 4's `morphs`, so only the
                // name lookup can find it -- and only bank 4 may be asked.
                dcs.morphBank1OtherGender = new DAZMorphBank
                {
                    morphs = new System.Collections.Generic.List<DAZMorph>(),
                };
                var other = new DAZMorph
                {
                    uid = "MVR_Bulge", resolvedDisplayName = "Bulge",
                    lowerCaseResolvedDisplayName = "bulge", min = 0f, max = 1f,
                    jsonFloat = new JSONStorableFloat
                    {
                        name = "morphOtherGender: Bulge", altName = "Bulge", min = 0f, max = 1f,
                    },
                };
                dcs.morphBank1OtherGender.Stub_Unactivated.Add(other);
                dcs.Stub_FloatParams[other.jsonFloat.name] = other.jsonFloat;

                JSONNode c = Set(w, "geometry", "morphOtherGender: Bulge", 0.5f)["content"];

                Assert.Null(sleeper.jsonFloat);   // never activated
                Assert.Equal("MVR_Bulge", c["morph"]["uid"].Value);
            }
        }

        [Fact]
        public void ANamesakeInAnEarlierBankDoesNotHideTheMorph()
        {
            // A just-activated morph (not yet in `morphs`) in bank 2, with an unrelated same-named
            // morph in bank 1: the lookup moves on instead of giving up.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.morphBank1 = new DAZMorphBank { morphs = new System.Collections.Generic.List<DAZMorph>() };
                dcs.morphBank1.Stub_Unactivated.Add(new DAZMorph
                {
                    uid = "Other.1:/Custom/Atom/Person/Morphs/female/Wide.vmi",
                    resolvedDisplayName = "Wide", lowerCaseResolvedDisplayName = "wide",
                });
                dcs.morphBank2 = new DAZMorphBank { morphs = new System.Collections.Generic.List<DAZMorph>() };
                var ours = new DAZMorph
                {
                    uid = "Mine.1:/Custom/Atom/Person/Morphs/female/Wide.vmi",
                    resolvedDisplayName = "Wide", lowerCaseResolvedDisplayName = "wide",
                    min = 0f, max = 1f,
                    jsonFloat = new JSONStorableFloat
                    {
                        name = "morph: Wide", altName = "Wide", min = 0f, max = 1f,
                    },
                };
                dcs.morphBank2.Stub_Unactivated.Add(ours);
                dcs.Stub_FloatParams["morph: Wide"] = ours.jsonFloat;

                JSONNode c = Set(w, "geometry", "morph: Wide", 0.5f)["content"];

                Assert.Equal("Mine.1:/Custom/Atom/Person/Morphs/female/Wide.vmi", c["morph"]["uid"].Value);
            }
        }
    }
}
