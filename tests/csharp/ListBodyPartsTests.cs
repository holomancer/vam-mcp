// P4-17 list_body_parts: where a body part IS, not where its handle is.
//
// THE MEASUREMENT THAT JUSTIFIES THE TOOL, reproduced as a test below. In a live two-person scene
// (female scale 1.0, male scale 4.94) the CONTROL HANDLES agreed to 2mm while the ANATOMY was 784mm
// apart -- so an agent aligning by handles reported success on a visibly broken scene. The
// handle-to-anatomy offset is small at scale 1.0 and large on a scaled atom, which is precisely
// where posing precision matters.
//
// The tests assert the three things the op has to get right: it reads RIGID BODIES (not
// controllers), `near` RANKS by real distance, and an atom with no linkable bodies is an EXPLAINED
// empty answer rather than a crash -- the last one because this was verified against a Person only.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class ListBodyPartsTests
    {
        static Rigidbody Body(string name, float x, float y, float z)
        {
            return new Rigidbody { name = name, position = new Vector3(x, y, z) };
        }

        /// <summary>A world point in the shape the wire really carries: an OBJECT with x/y/z,
        /// exactly as `add_atom`'s `position` does. A comma string would be a shape this server
        /// never sends.</summary>
        static JSONClass Point(float x, float y, float z)
        {
            var n = new JSONClass();
            n["x"] = x.ToString(System.Globalization.CultureInfo.InvariantCulture);
            n["y"] = y.ToString(System.Globalization.CultureInfo.InvariantCulture);
            n["z"] = z.ToString(System.Globalization.CultureInfo.InvariantCulture);
            return n;
        }

        static JSONClass ArgsWithNear(string atom, float x, float y, float z)
        {
            var a = Args.Of("atom", atom);
            a["near"] = Point(x, y, z);
            return a;
        }

        static Atom StagePerson(VamWorld w, string uid, params Rigidbody[] bodies)
        {
            var atom = new Atom { uid = uid, type = "Person" };
            atom.linkableRigidbodies = bodies;
            w.Controller.Stub_Atoms[uid] = atom;
            return atom;
        }

        [Fact]
        public void ItReportsRIGIDBODYPositionsWithTheirNames()
        {
            using (var w = new VamWorld())
            {
                StagePerson(w, "Person", Body("pelvis", 0.324f, 4.958f, 0.174f),
                            Body("head", 0.3f, 5.6f, 0.1f));

                JSONNode r = w.Bridge.T_ListBodyPartsOp(Args.Of("atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(2, r["content"]["total"].AsInt);
                Assert.Equal("linkableRigidbodies", r["content"]["source"].Value);
                JSONNode first = r["content"]["parts"][0];
                Assert.Equal("pelvis", first["name"].Value);
                Assert.Equal("0.324", first["position"]["x"].Value);
                Assert.Equal("4.958", first["position"]["y"].Value);
            }
        }

        [Fact]
        public void THEREPORTEDFAILURE_TheAnatomyIsFarApartWhileTheHandlesAgree()
        {
            // The exact numbers from the live report. The point is not that the op does arithmetic
            // -- it is that these positions are REACHABLE AT ALL, which is what "the handles are 2mm
            // apart" could never have told anyone.
            using (var w = new VamWorld())
            {
                StagePerson(w, "Fairy", Body("pelvis", 0.324f, 4.958f, 0.174f));
                StagePerson(w, "Giant", Body("penisTip", 0.032f, 4.397f, -0.290f));

                JSONNode fairy = w.Bridge.T_ListBodyPartsOp(Args.Of("atom", "Fairy"))["content"];
                // Ask the Giant which of HIS parts is nearest her pelvis -- the contact query.
                JSONNode giant = w.Bridge.T_ListBodyPartsOp(
                    ArgsWithNear("Giant", 0.324f, 4.958f, 0.174f))["content"];

                Assert.Equal("pelvis", fairy["parts"][0]["name"].Value);
                JSONNode tip = giant["parts"][0];
                Assert.Equal("penisTip", tip["name"].Value);
                // ~784mm, and REPORTED -- the number the agent needed and could not get.
                float d = float.Parse(tip["distance"].Value, System.Globalization.CultureInfo.InvariantCulture);
                Assert.InRange(d, 0.75f, 0.80f);
            }
        }

        [Fact]
        public void NEARRanksByRealDistanceNearestFirst()
        {
            using (var w = new VamWorld())
            {
                StagePerson(w, "Person",
                            Body("far", 10f, 0f, 0f),
                            Body("near", 0.1f, 0f, 0f),
                            Body("middle", 1f, 0f, 0f));

                JSONNode c = w.Bridge.T_ListBodyPartsOp(
                    ArgsWithNear("Person", 0f, 0f, 0f))["content"];

                Assert.Equal("near", c["parts"][0]["name"].Value);
                Assert.Equal("middle", c["parts"][1]["name"].Value);
                Assert.Equal("far", c["parts"][2]["name"].Value);
                Assert.Equal("0", c["near"]["x"].Value);
            }
        }

        [Fact]
        public void WithoutNEARNoDistanceIsInventedAndTheOrderIsVaMsOwn()
        {
            // A distance to nothing is meaningless; reporting one anyway would invite an agent to
            // compare numbers that share no origin.
            using (var w = new VamWorld())
            {
                StagePerson(w, "Person", Body("b", 1f, 0f, 0f), Body("a", 0f, 0f, 0f));

                JSONNode c = w.Bridge.T_ListBodyPartsOp(Args.Of("atom", "Person"))["content"];

                Assert.Equal("", c["parts"][0]["distance"].Value);
                Assert.Equal("b", c["parts"][0]["name"].Value);   // untouched order
            }
        }

        [Fact]
        public void FILTERNarrowsByNameCaseInsensitively()
        {
            using (var w = new VamWorld())
            {
                StagePerson(w, "Person", Body("lHand", 0f, 0f, 0f), Body("rHand", 1f, 0f, 0f),
                            Body("head", 2f, 0f, 0f));

                JSONNode c = w.Bridge.T_ListBodyPartsOp(
                    Args.Of("atom", "Person", "keyword", "HAND"))["content"];

                Assert.Equal(2, c["total"].AsInt);
                Assert.Equal(3, c["scanned"].AsInt);   // the filter narrowed a real scan
            }
        }

        [Fact]
        public void AnAtomWithNOLinkableBodiesIsAnEXPLAINEDEmptyAnswerNotACrash()
        {
            // THE SCOPE CAVEAT, handled rather than assumed. The op was verified against a Person;
            // VaM's getter is a bare field read, so an atom can hand back null. Reporting the atom
            // TYPE and why it has nothing turns an unverified assumption into an observation the
            // first caller gets for free.
            //
            // NOTE WHAT THIS FIXTURE IS AND IS NOT. It stages an atom with NO rigid bodies, which is
            // a real case -- but it is NOT "a non-Person atom", and reading it that way is how the
            // published description came to promise something false. See the test below.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_Atoms["Empty"] = new Atom { uid = "Empty", type = "Empty" };

                JSONNode r = w.Bridge.T_ListBodyPartsOp(Args.Of("atom", "Empty"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["unsupported"].AsBool);
                Assert.Equal(0, r["content"]["total"].AsInt);
                Assert.Contains("Empty", r["content"]["note"].Value);
                Assert.Contains("transform", r["content"]["note"].Value);
            }
        }

        [Fact]
        public void ANonPersonAtomThatHASRigidBodiesREPORTSThemAndIsNotCalledUnsupported()
        {
            // MEASURED LIVE 2026-08-07, and it contradicted the docs. A real VaM Cube reports TWO
            // linkable rigid bodies -- "object" and "control" -- so `unsupported` never fires for
            // it. The published description said "Non-Person atoms report unsupported=true", which
            // was generalised from a fixture that staged a Cube with NO bodies at all; the code was
            // right and the promise was wrong.
            //
            // This pins the real behaviour so the description cannot drift back: what decides the
            // answer is whether the ATOM HAS BODIES, never whether it is a Person.
            using (var w = new VamWorld())
            {
                var cube = new Atom { uid = "Cube", type = "Cube" };
                // The two a real Cube actually reports, at the position one actually reported.
                cube.linkableRigidbodies = new[]
                {
                    Body("object", 0.6f, 0.2485695f, -1f),
                    Body("control", 0.6f, 0.25f, -1f),
                };
                w.Controller.Stub_Atoms["Cube"] = cube;

                JSONNode c = w.Bridge.T_ListBodyPartsOp(Args.Of("atom", "Cube"))["content"];

                Assert.Equal(2, c["total"].AsInt);
                // Asserted on the SERIALISED value: SimpleJSON hands back a default node for a
                // missing key, so `AsBool` alone cannot tell "said false" from "said nothing".
                Assert.Equal("", c["unsupported"].Value);
                Assert.Equal("object", c["parts"][0]["name"].Value);
            }
        }

        [Fact]
        public void AnEMPTYArrayIsTreatedTheSameWayAsNULL()
        {
            // Both mean "this atom has no body parts". Handling only null would leave the other
            // shape returning an unexplained empty list.
            using (var w = new VamWorld())
            {
                StagePerson(w, "Person");   // zero bodies

                JSONNode r = w.Bridge.T_ListBodyPartsOp(Args.Of("atom", "Person"));

                Assert.True(r["ok"].AsBool);
                Assert.True(r["content"]["unsupported"].AsBool);
            }
        }

        [Fact]
        public void ANULLENTRYInTheArrayIsSkippedRatherThanCrashing()
        {
            // Unity arrays can carry destroyed entries. One bad element must not lose the other 67.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                atom.linkableRigidbodies = new[] { Body("pelvis", 0f, 1f, 0f), null };
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode r = w.Bridge.T_ListBodyPartsOp(Args.Of("atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["total"].AsInt);
                Assert.Equal(2, r["content"]["scanned"].AsInt);
            }
        }

        [Fact]
        public void TheListIsCAPPEDAndSaysSoWithTheRealTotal()
        {
            using (var w = new VamWorld())
            {
                var many = new System.Collections.Generic.List<Rigidbody>();
                for (int i = 0; i < 60; i++) many.Add(Body("part" + i, i, 0f, 0f));
                StagePerson(w, "Person", many.ToArray());

                JSONNode c = w.Bridge.T_ListBodyPartsOp(
                    Args.Of("atom", "Person", "limit", 5))["content"];

                Assert.Equal(5, c["parts"].Count);
                Assert.Equal(60, c["total"].AsInt);   // the REAL count, not the shown count
                Assert.Contains("5 of 60", c["truncated"].Value);
            }
        }

        [Fact]
        public void TheReplyWARNSThatControllersAreNotAnatomy()
        {
            // The one sentence that would have prevented the reported failure, carried where the
            // agent is already looking.
            using (var w = new VamWorld())
            {
                StagePerson(w, "Person", Body("pelvis", 0f, 1f, 0f));

                JSONNode c = w.Bridge.T_ListBodyPartsOp(Args.Of("atom", "Person"))["content"];

                Assert.Contains("JOINT CENTRE", c["meansWhat"].Value);
                Assert.Contains("scale", c["meansWhat"].Value);
            }
        }

        [Fact]
        public void AMissingAtomIsNOTFOUNDAndAMissingArgumentIsBADREQUEST()
        {
            using (var w = new VamWorld())
            {
                JSONNode gone = w.Bridge.T_ListBodyPartsOp(Args.Of("atom", "Ghost"));
                Assert.Equal("not_found", gone["category"].Value);

                JSONNode bare = w.Bridge.T_ListBodyPartsOp(new JSONClass());
                Assert.Equal("bad_request", bare["category"].Value);
            }
        }

        [Fact]
        public void ItIsReachableThroughDispatchUnderItsOwnName()
        {
            using (var w = new VamWorld())
            {
                StagePerson(w, "Person", Body("pelvis", 0f, 1f, 0f));

                var payload = new JSONClass();
                payload["tool"] = "list_body_parts";
                payload["arguments"] = Args.Of("atom", "Person");

                Assert.True(w.Bridge.T_Dispatch(payload, "r1")["ok"].AsBool);
            }
        }
    }
}
