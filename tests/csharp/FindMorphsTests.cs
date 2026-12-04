// P3-13 find_morphs: a BOUNDED search over the Person's own morph banks.
//
// The two properties worth the most here are not "does it filter". They are:
//   * it reports the name SET_PARAM actually wants, so a result round-trips; and
//   * it distinguishes BUILT-IN from packaged, which is the reason this op is live at all rather
//     than a reuse of the offline .var index (built-in morphs are in no package).
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class FindMorphsTests
    {
        static DAZCharacterSelector Person(VamWorld w, string uid = "Mia")
        {
            DAZCharacterSelector geo = w.AddPersonWithGeometry(uid);
            geo.Stub_AddMorph(1, "Custom/Brow.vmi", "Brow Height", "Morph/Face");
            geo.Stub_AddMorph(1, "Custom/Cheek.vmi", "Cheek Depth", "Morph/Face");
            geo.Stub_AddMorph(2, "Custom/Thigh.vmi", "Thigh Width", "Morph/Legs");
            return geo;
        }

        static JSONNode Run(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_FindMorphsOp(args);
        }

        [Fact]
        public void ItFindsAMorphByNameSubstring()
        {
            using (var w = new VamWorld())
            {
                Person(w);
                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "cheek"))["content"];
                Assert.Equal(1, c["returned"].AsInt);
                Assert.Equal("Cheek Depth", c["morphs"][0]["displayName"].Value);
            }
        }

        [Fact]
        public void EXACTMatchesTheWholeNameNotASubstring()
        {
            // P8-06: "Brow Height" by substring also returns "Brow Height Left/Right" and pages of
            // others -- results are NOT ordered matches-first. exact answers the question asked.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = Person(w);
                geo.Stub_AddMorph(1, "Custom/BrowL.vmi", "Brow Height Left", "Morph/Face");

                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "BROW height", "exact", "true"))
                    ["content"];

                Assert.Equal(1, c["matched"].AsInt);
                Assert.Equal("Brow Height", c["morphs"][0]["displayName"].Value);
                Assert.True(c["unique"].AsBool);
            }
        }

        [Fact]
        public void EXACTAlsoMatchesTheMorphsUid()
        {
            using (var w = new VamWorld())
            {
                Person(w);
                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "Custom/Thigh.vmi", "exact", "true"))
                    ["content"];
                Assert.Equal("Thigh Width", c["morphs"][0]["displayName"].Value);
                Assert.True(c["unique"].AsBool);
            }
        }

        [Fact]
        public void EXACTWithTwoMorphsOfOneNameSaysItIsNotUnique()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = Person(w);
                geo.Stub_AddMorph(2, "Pkg.A.1:/Custom/Brow.vmi", "Brow Height", "Morph/Face");

                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "Brow Height", "exact", "true"))
                    ["content"];

                Assert.Equal(2, c["matched"].AsInt);
                Assert.Equal("false", c["unique"].Value);   // said, not absent
            }
        }

        [Fact]
        public void EXACTFindsAMorphVaMHasNotActivatedYet()
        {
            // Review C1/I3: a demand-loaded package morph is in no list the walk sees. VaM's own
            // per-bank lookup finds (and activates) it -- by name or by uid.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = Person(w);
                geo.morphBank2 = new DAZMorphBank();
                geo.morphBank2.Stub_Unactivated.Add(new DAZMorph
                {
                    uid = "Pkg.B.1:/Custom/Atom/Person/Morphs/female/Lips.vmi",
                    resolvedDisplayName = "Lip Curl", lowerCaseResolvedDisplayName = "lip curl",
                    resolvedRegionName = "Morph/Face", min = -1f, max = 1f, packageUid = "Pkg.B.1",
                });

                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword",
                    "Pkg.B.1:/Custom/Atom/Person/Morphs/female/Lips.vmi", "exact", "true"))["content"];

                Assert.Equal(1, c["matched"].AsInt);
                Assert.Equal("Lip Curl", c["morphs"][0]["paramName"].Value);
                Assert.True(c["unique"].AsBool);
                // VaM has NOT moved it into `morphs` yet: only the lookup's return value found it.
                Assert.Null(geo.morphBank2.morphs);
            }
        }

        [Fact]
        public void EXACTByDisplayNameAlsoReachesAMorphVaMHasNotActivated()
        {
            // P8-11 review I3: VaM's display-name index holds unactivated morphs too (IL).
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = Person(w);
                geo.morphBank2 = new DAZMorphBank();
                geo.morphBank2.Stub_Unactivated.Add(new DAZMorph
                {
                    uid = "Pkg.B.1:/Custom/Atom/Person/Morphs/female/Brow2.vmi",
                    resolvedDisplayName = "Brow Two", lowerCaseResolvedDisplayName = "brow two",
                    resolvedRegionName = "Morph/Face", min = -1f, max = 1f, packageUid = "Pkg.B.1",
                });

                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "Brow Two", "exact", "true"))
                    ["content"];

                Assert.Equal(1, c["matched"].AsInt);
                Assert.Equal("Pkg.B.1:/Custom/Atom/Person/Morphs/female/Brow2.vmi",
                             c["morphs"][0]["uid"].Value);
            }
        }

        [Fact]
        public void ASubstringSearchDoesNotClaimUniqueness()
        {
            using (var w = new VamWorld())
            {
                Person(w);
                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "cheek"))["content"];
                Assert.Equal("", c["unique"].Value);   // only an exact search can say "the one"
            }
        }

        [Fact]
        public void ItReportsTheNameSetParamWants_NotTheDisplayName()
        {
            // THE ACCEPTANCE for this task is that a returned name round-trips through set_param.
            // A display name is NOT reliably that name, so the op reports the registered storable's
            // OWN name -- which makes the round trip a fact rather than a hope.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = Person(w);
                DAZMorph m = geo.Stub_AddMorph(1, "Custom/Odd.vmi", "Odd One", "Morph/Face");
                m.jsonFloat.name = "morph_odd_one";   // VaM's registered name differs

                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "odd"))["content"];
                Assert.Equal("morph_odd_one", c["morphs"][0]["paramName"].Value);
                Assert.True(c["morphs"][0]["settable"].AsBool);
            }
        }

        [Fact]
        public void AMorphWithNoRegisteredParamIsReportedUnsettable_NotGuessed()
        {
            // Handing back a plausible-looking name that will not resolve is worse than saying so.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Mia");
                geo.Stub_AddMorph(1, "Custom/Ghost.vmi", "Ghost Morph", "Morph/Face", false);

                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "ghost"))["content"];
                Assert.False(c["morphs"][0]["settable"].AsBool);
                Assert.Equal("", c["morphs"][0]["paramName"].Value);
            }
        }

        [Fact]
        public void ItSearchesEveryBank()
        {
            // A morph in bank2/bank3/otherGender is as real as one in bank1. Searching only the
            // first would silently hide most of a Person's morphs.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Mia");
                geo.Stub_AddMorph(1, "u1", "Alpha One", "R");
                geo.Stub_AddMorph(2, "u2", "Alpha Two", "R");
                geo.Stub_AddMorph(3, "u3", "Alpha Three", "R");
                geo.Stub_AddMorph(4, "u4", "Alpha Four", "R");

                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "alpha"))["content"];
                Assert.Equal(4, c["returned"].AsInt);
            }
        }

        [Fact]
        public void TheSameMorphInTwoBanksIsReturnedOnce()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Mia");
                geo.Stub_AddMorph(1, "same-uid", "Shared Morph", "R");
                geo.Stub_AddMorph(2, "same-uid", "Shared Morph", "R");

                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "shared"))["content"];
                Assert.Equal(1, c["returned"].AsInt);
            }
        }

        [Fact]
        public void ItFiltersByRegion()
        {
            using (var w = new VamWorld())
            {
                Person(w);
                JSONNode c = Run(w, Args.Of("atom", "Mia", "region", "legs"))["content"];
                Assert.Equal(1, c["returned"].AsInt);
                Assert.Equal("Thigh Width", c["morphs"][0]["displayName"].Value);
            }
        }

        [Fact]
        public void ItReportsThePreCapMatchCount()
        {
            // Without it a full page is indistinguishable from a truncated one, and an agent cannot
            // tell "narrow your search" from "that is everything" -- the same contract
            // find_content keeps. P1-27 settled that ~10k morphs must never be dumped.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Mia");
                for (int i = 0; i < 40; i++)
                    geo.Stub_AddMorph(1, "u" + i, "Wide Morph " + i, "R");

                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "wide", "limit", 10))["content"];
                Assert.Equal(10, c["returned"].AsInt);
                Assert.Equal(40, c["matched"].AsInt);
                Assert.True(c["capped"].AsBool);
            }
        }

        [Fact]
        public void ItRefusesToDumpEverythingEvenIfAsked()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Mia");
                for (int i = 0; i < 300; i++) geo.Stub_AddMorph(1, "u" + i, "M" + i, "R");

                JSONNode c = Run(w, Args.Of("atom", "Mia", "limit", 9999))["content"];
                Assert.True(c["returned"].AsInt <= 100, "cap was not enforced");
                Assert.Equal(300, c["matched"].AsInt);
            }
        }

        [Fact]
        public void ActiveOnlyHidesMorphsSittingAtZero()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Mia");
                geo.Stub_AddMorph(1, "u1", "Resting", "R");
                DAZMorph applied = geo.Stub_AddMorph(1, "u2", "Applied", "R");
                applied.jsonFloat.val = 0.8f;

                JSONNode c = Run(w, Args.Of("atom", "Mia", "activeOnly", true))["content"];
                Assert.Equal(1, c["returned"].AsInt);
                Assert.Equal("Applied", c["morphs"][0]["displayName"].Value);
            }
        }

        [Fact]
        public void ANearZeroResidueDoesNotCountAsApplied()
        {
            // Morph values settle to tiny non-zero floats, so an exact != 0 test would report
            // thousands of untouched morphs as active and make activeOnly useless.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Mia");
                DAZMorph m = geo.Stub_AddMorph(1, "u1", "Residue", "R");
                m.jsonFloat.val = 0.00001f;

                JSONNode c = Run(w, Args.Of("atom", "Mia", "activeOnly", true))["content"];
                Assert.Equal(0, c["returned"].AsInt);
            }
        }

        [Fact]
        public void ItDistinguishesBuiltInFromPackagedMorphs()
        {
            // The distinction that decides whether the OFFLINE .var index could ever have found a
            // morph: a built-in ships with the game and appears in no package. This is precisely
            // why the op is live rather than a reuse of content_index.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Mia");
                geo.Stub_AddMorph(1, "u1", "Builtin Morph", "R");
                DAZMorph packaged = geo.Stub_AddMorph(1, "u2", "Packaged Morph", "R");
                packaged.packageUid = "Creator.Pack.1";

                JSONNode c = Run(w, Args.Of("atom", "Mia", "keyword", "builtin"))["content"];
                Assert.True(c["morphs"][0]["builtIn"].AsBool);
                JSONNode p = Run(w, Args.Of("atom", "Mia", "keyword", "packaged"))["content"];
                Assert.False(p["morphs"][0]["builtIn"].AsBool);
                Assert.Equal("Creator.Pack.1", p["morphs"][0]["package"].Value);
            }
        }

        [Fact]
        public void AnAtomWithNoGeometrySaysSo()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Box", "control");
                Assert.False(Run(w, Args.Of("atom", "Box", "keyword", "x"))["ok"].AsBool);
            }
        }

        [Fact]
        public void AMissingAtomIsAnError()
        {
            using (var w = new VamWorld())
            {
                Assert.False(Run(w, Args.Of("atom", "Nobody", "keyword", "x"))["ok"].AsBool);
            }
        }

        // ---- P1-13 (d), G-008: `offset` pages through every match --------------------------------
        // G-008 needed EVERY morph's poseControl flag once (~5,400 morphs) and the 100 cap with no
        // offset made that impossible without hand-picked queries that could not prove coverage.

        static DAZCharacterSelector EightMorphs(VamWorld w)
        {
            DAZCharacterSelector geo = Person(w);   // 3
            for (int i = 0; i < 5; i++)
                geo.Stub_AddMorph(i % 2 == 0 ? 1 : 3, "Custom/Extra" + i + ".vmi", "Extra " + i,
                                  "Morph/Body");
            return geo;
        }

        [Fact]
        public void OFFSETPagesThroughEveryMatchExactlyOnce()
        {
            using (var w = new VamWorld())
            {
                EightMorphs(w);
                var seen = new System.Collections.Generic.List<string>();
                int offset = 0, pages = 0;
                while (true)
                {
                    JSONNode c = Run(w, Args.Of("atom", "Mia", "limit", "3",
                                                "offset", offset.ToString()))["content"];
                    Assert.Equal(8, c["matched"].AsInt);   // the total, whatever page this is
                    for (int i = 0; i < c["morphs"].Count; i++) seen.Add(c["morphs"][i]["uid"].Value);
                    pages++;
                    if (c["nextOffset"] == null || c["nextOffset"].Value == "") break;
                    Assert.Equal(offset + c["returned"].AsInt, c["nextOffset"].AsInt);
                    offset = c["nextOffset"].AsInt;
                    Assert.True(pages < 10, "paging never ended");
                }
                Assert.Equal(3, pages);
                Assert.Equal(8, seen.Count);
                Assert.Equal(8, new System.Collections.Generic.HashSet<string>(seen).Count);
            }
        }

        [Fact]
        public void THELASTPageIsNotCappedAndHasNoNextOffset()
        {
            using (var w = new VamWorld())
            {
                EightMorphs(w);
                JSONNode c = Run(w, Args.Of("atom", "Mia", "limit", "3", "offset", "6"))["content"];
                Assert.Equal(2, c["returned"].AsInt);
                Assert.False(c["capped"].AsBool);
                Assert.True(c["nextOffset"] == null || c["nextOffset"].Value == "");
                Assert.Equal(6, c["offset"].AsInt);
            }
        }

        [Fact]
        public void AFIRSTPageThatLeavesMoreSaysCappedAndWhereToResume()
        {
            using (var w = new VamWorld())
            {
                EightMorphs(w);
                JSONNode c = Run(w, Args.Of("atom", "Mia", "limit", "3"))["content"];
                Assert.True(c["capped"].AsBool);
                Assert.Equal(3, c["nextOffset"].AsInt);
            }
        }

        [Fact]
        public void AnOFFSETPastTheEndReturnsNothingButStillCountsTheMatches()
        {
            using (var w = new VamWorld())
            {
                EightMorphs(w);
                JSONNode c = Run(w, Args.Of("atom", "Mia", "offset", "50"))["content"];
                Assert.Equal(0, c["returned"].AsInt);
                Assert.Equal(8, c["matched"].AsInt);
                Assert.False(c["capped"].AsBool);
            }
        }

        [Fact]
        public void ANegativeOFFSETIsRefused()
        {
            using (var w = new VamWorld())
            {
                EightMorphs(w);
                JSONNode r = Run(w, Args.Of("atom", "Mia", "offset", "-1"));
                Assert.Equal("bad_request", r["category"].Value);
            }
        }
    }
}
