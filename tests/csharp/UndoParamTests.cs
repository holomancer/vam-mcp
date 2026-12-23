// The bridge half of a param undo.
//
// A flagged set_param (`undoRecord`) reports the value it REPLACED, read in the same main-thread
// step as the write, plus the scene and atom epochs. A revert carries guards the bridge checks in
// the frame it writes: the same scene, the same atom object, the same morph, and the value the
// change left -- so an undo after a load, over a newer change, or onto another morph writes nothing.
using System.Globalization;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class UndoParamTests
    {
        const string Uid = "Person";

        static Atom Stage(VamWorld w, JSONStorable st, string id = "thing", string uid = Uid)
        {
            var atom = new Atom { uid = uid };
            atom.Stub_Storables[id] = st;
            w.Controller.Stub_Atoms[uid] = atom;
            return atom;
        }

        static JSONNode Set(VamWorld w, JSONClass args)
        {
            var p = new JSONClass();
            p["tool"] = "set_param";
            p["arguments"] = args;
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        static JSONClass SetArgs(string storable, string param, string value, bool record = true)
        {
            JSONClass a = Args.Of("atom", Uid, "storable", storable, "param", param, "value", value);
            if (record) a["undoRecord"] = "true";
            return a;
        }

        static float F(JSONNode n) { return float.Parse(n.Value, CultureInfo.InvariantCulture); }

        static bool Ok(JSONNode r) { return VamMcpBridge.T_Truthy(r["ok"]); }

        // --- before + epochs on every kind ----------------------------------------------------------

        [Fact]
        public void AFlaggedFloatSetReportsBeforeAndBothEpochs()
        {
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                st.Stub_FloatParams["size"] = new JSONStorableFloat { min = 0f, max = 1f, val = 0.25f };
                Stage(w, st);

                JSONNode r = Set(w, SetArgs("thing", "size", "0.5"));

                Assert.True(Ok(r), r.ToString());
                JSONNode c = r["content"];
                Assert.Equal(0.5f, F(c["value"]), 4);
                Assert.Equal(0.25f, F(c["before"]), 4);
                Assert.False(string.IsNullOrEmpty(c["undoSceneEpoch"].Value));
                Assert.False(string.IsNullOrEmpty(c["undoAtomEpoch"].Value));
            }
        }

        [Fact]
        public void AnUnflaggedSetKeepsItsBareReply()
        {
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                st.Stub_FloatParams["size"] = new JSONStorableFloat { min = 0f, max = 1f, val = 0.25f };
                Stage(w, st);

                JSONNode r = Set(w, SetArgs("thing", "size", "0.5", record: false));

                Assert.True(Ok(r), r.ToString());
                Assert.Null(r["content"] as JSONClass);
                Assert.Equal(0.5f, F(r["content"]), 4);
            }
        }

        [Fact]
        public void AFlaggedBoolSetReportsTheBoolItReplaced()
        {
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                st.Stub_BoolParams["on"] = new JSONStorableBool { val = true };
                Stage(w, st);

                JSONNode c = Set(w, SetArgs("thing", "on", "false"))["content"];

                Assert.Equal("false", c["value"].Value);
                Assert.Equal("true", c["before"].Value);
            }
        }

        [Fact]
        public void AFlaggedStringAndChooserSetReportTheirBefore()
        {
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                st.Stub_StringParams["text"] = new JSONStorableString { val = "old" };
                st.Stub_ChooserParams["positionState"] = new JSONStorableStringChooser { val = "Off" };
                Stage(w, st);

                Assert.Equal("old", Set(w, SetArgs("thing", "text", "new"))["content"]["before"].Value);
                JSONNode c = Set(w, SetArgs("thing", "positionState", "On"))["content"];
                Assert.Equal("Off", c["before"].Value);
                Assert.Equal("On", c["value"].Value);
            }
        }

        [Fact]
        public void ARevertPutsBackAChooserValueThatIsNotOneOfItsChoices()
        {
            // A scene file can leave a chooser on a value its list no longer has (an atom that is
            // gone). An ordinary set to such a value is refused, but a revert restores what was there.
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                st.Stub_ChooserParams["target"] = new JSONStorableStringChooser { val = "Gone" };
                st.Stub_ChooserChoices["target"] =
                    new System.Collections.Generic.List<string> { "None", "Cube" };
                Stage(w, st);
                JSONNode c = Set(w, SetArgs("thing", "target", "Cube"))["content"];
                Assert.Equal("Gone", c["before"].Value);

                Assert.Equal("bad_request",
                    Set(w, SetArgs("thing", "target", "Gone"))["category"].Value);

                JSONClass revert = SetArgs("thing", "target", "Gone", record: false);
                revert["undoExpectSceneEpoch"] = c["undoSceneEpoch"].Value;
                revert["undoExpectAtomEpoch"] = c["undoAtomEpoch"].Value;
                revert["undoExpectValue"] = "Cube";
                JSONNode r = Set(w, revert);

                Assert.True(Ok(r), r.ToString());
                Assert.Equal("Gone", st.Stub_ChooserParams["target"].val);
            }
        }

        [Fact]
        public void AFlaggedColourSetReportsTheHsvItReplaced()
        {
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                st.Stub_ColorParams["tint"] = new JSONStorableColor
                {
                    val = new HSVColor { H = 0.25f, S = 0.5f, V = 0.75f }
                };
                Stage(w, st);

                JSONNode b = Set(w, SetArgs("thing", "tint", "#FF0000"))["content"]["before"];

                Assert.Equal(0.25f, F(b["h"]), 4);
                Assert.Equal(0.5f, F(b["s"]), 4);
                Assert.Equal(0.75f, F(b["v"]), 4);
            }
        }

        [Fact]
        public void AColourSetsExactlyFromTheHsvObjectGetReturns()
        {
            // get_param returns {h,s,v,rgb}. Sent back whole, h/s/v are set as they are: going
            // through the 8-bit `rgb` would lose precision.
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                var col = new JSONStorableColor { val = new HSVColor { H = 0f, S = 1f, V = 1f } };
                st.Stub_ColorParams["tint"] = col;
                Stage(w, st);
                JSONClass a = SetArgs("thing", "tint", "x");
                var hsv = new JSONClass();
                hsv["h"] = "0.123457";
                hsv["s"] = "0.5";
                hsv["v"] = "0.333333";
                hsv["rgb"] = "#000000";   // ignored when h/s/v are there
                a["value"] = hsv;

                JSONNode r = Set(w, a);

                Assert.True(Ok(r), r.ToString());
                Assert.Equal(0.123457f, col.val.H, 5);
                Assert.Equal(0.5f, col.val.S, 5);
                Assert.Equal(0.333333f, col.val.V, 5);
            }
        }

        [Fact]
        public void AFlaggedVector3SetReportsTheVectorItReplaced()
        {
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                st.Stub_Vector3Params["wind"] = new JSONStorableVector3
                {
                    val = new UnityEngine.Vector3 { x = 1f, y = 2f, z = 3f }
                };
                Stage(w, st);
                JSONClass a = SetArgs("thing", "wind", "x");
                var v = new JSONClass();
                v["x"] = "0"; v["y"] = "0"; v["z"] = "0";
                a["value"] = v;

                JSONNode b = Set(w, a)["content"]["before"];

                Assert.Equal(2f, F(b["y"]), 4);
            }
        }

        [Fact]
        public void AFlaggedSceneScopeSetGetsEpochsFromItsHostAtom()
        {
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                st.Stub_FloatParams["level"] = new JSONStorableFloat { min = 0f, max = 2f, val = 1f };
                Stage(w, st, "Lighting", "CoreControl");
                JSONClass a = Args.Of("scope", "scene", "storable", "Lighting", "param", "level",
                                      "value", "1.5", "undoRecord", "true");

                JSONNode c = Set(w, a)["content"];

                Assert.False(string.IsNullOrEmpty(c["undoSceneEpoch"].Value), c.ToString());
                Assert.False(string.IsNullOrEmpty(c["undoAtomEpoch"].Value), c.ToString());
            }
        }

        // --- epochs move ------------------------------------------------------------------------------

        static string Epoch(VamWorld w)
        {
            var st = new JSONStorable();
            st.Stub_FloatParams["size"] = new JSONStorableFloat { min = 0f, max = 10f, val = 0f };
            if (!w.Controller.Stub_Atoms.ContainsKey(Uid)) Stage(w, st);
            return Set(w, SetArgs("thing", "size", "1"))["content"]["undoSceneEpoch"].Value;
        }

        [Fact]
        public void TheSceneEpochMovesWhenALoadCompletes()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                string before = Epoch(w);
                w.Controller.onSceneLoadedHandlers();
                Assert.NotEqual(before, Epoch(w));
            }
        }

        [Fact]
        public void TheSceneEpochMovesWhenALoadStarts()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                string before = Epoch(w);
                w.Controller.isLoading = true;
                w.Bridge.T_ObserveFrame();
                w.Controller.isLoading = false;
                Assert.NotEqual(before, Epoch(w));
            }
        }

        [Fact]
        public void TheSceneEpochStaysPutWithoutALoad()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                string before = Epoch(w);
                w.Bridge.T_ObserveFrame();
                Assert.Equal(before, Epoch(w));
            }
        }

        [Fact]
        public void TheAtomEpochCountsRemovalsOfThatAtomObject()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                var st = new JSONStorable();
                st.Stub_FloatParams["size"] = new JSONStorableFloat { min = 0f, max = 10f, val = 0f };
                Atom atom = Stage(w, st);
                string before = Set(w, SetArgs("thing", "size", "1"))["content"]["undoAtomEpoch"].Value;
                w.Controller.RemoveAtom(atom);
                w.Controller.Stub_Atoms[Uid] = atom;   // pooled: the same object, the same uid

                JSONNode c = Set(w, SetArgs("thing", "size", "2"))["content"];

                Assert.NotEqual(before, c["undoAtomEpoch"].Value);
            }
        }

        [Fact]
        public void ANewAtomObjectUnderTheSameUidIsANewAtomEpoch()
        {
            // A removal count alone is 0 for a NEW object that takes a freed uid (a Cube re-added, an
            // atom renamed onto it), the same 0 the original had. So the epoch names the object too.
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                var st = new JSONStorable();
                st.Stub_FloatParams["size"] = new JSONStorableFloat { min = 0f, max = 10f, val = 0f };
                Atom first = Stage(w, st);
                JSONNode rec = Set(w, SetArgs("thing", "size", "1"))["content"];
                w.Controller.RemoveAtom(first);
                var st2 = new JSONStorable();
                var f2 = new JSONStorableFloat { min = 0f, max = 10f, val = 1f };
                st2.Stub_FloatParams["size"] = f2;
                Stage(w, st2);   // a different object, the same uid

                JSONClass a = SetArgs("thing", "size", "0", record: false);
                a["undoExpectSceneEpoch"] = rec["undoSceneEpoch"].Value;
                a["undoExpectAtomEpoch"] = rec["undoAtomEpoch"].Value;
                JSONNode r = Set(w, a);

                Assert.False(Ok(r));
                Assert.Equal("atom", r["content"]["undoStale"].Value);
                Assert.Equal(1f, f2.val, 4);
            }
        }

        [Fact]
        public void AStaleRefusalNamesTheCurrentEpochs()
        {
            // The hub drops EVERY entry not recorded under the current epoch, not only the one it
            // tried, so the refusal has to say what the current epoch is.
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                StageFloat(w, 0.7f);
                JSONNode rec = Set(w, SetArgs("thing", "size", "0.7"))["content"];
                w.Controller.onSceneLoadedHandlers();
                string now = Set(w, SetArgs("thing", "size", "0.7"))["content"]["undoSceneEpoch"].Value;
                JSONClass a = SetArgs("thing", "size", "0.2", record: false);
                a["undoExpectSceneEpoch"] = rec["undoSceneEpoch"].Value;
                a["undoExpectAtomEpoch"] = rec["undoAtomEpoch"].Value;

                JSONNode c = Set(w, a)["content"];

                Assert.Equal(now, c["undoSceneEpoch"].Value);
                Assert.False(string.IsNullOrEmpty(c["undoAtomEpoch"].Value));
            }
        }

        [Fact]
        public void PingDoesNotAdvertiseTheUndoGuards()
        {
            // The hub does not ask whether the plugin checks undo guards: it sends them, and a revert
            // counts only when the reply says `undoGuarded`. So a flag in ping would have no reader.
            using (var w = new VamWorld())
            {
                var p = new JSONClass();
                p["tool"] = "ping";
                p["arguments"] = new JSONClass();
                JSONNode content = w.Bridge.T_Dispatch(p, "r")["content"];
                Assert.False(string.IsNullOrEmpty(content["ready"].Value));
                Assert.DoesNotContain("undoGuards", content.ToString(""));
            }
        }

        // --- guards -----------------------------------------------------------------------------------

        static JSONStorableFloat StageFloat(VamWorld w, float val, float min = 0f, float max = 1f)
        {
            var st = new JSONStorable();
            var f = new JSONStorableFloat { min = min, max = max, val = val };
            st.Stub_FloatParams["size"] = f;
            Stage(w, st);
            return f;
        }

        static JSONClass Revert(VamWorld w, string value, string expect)
        {
            JSONNode rec = Set(w, SetArgs("thing", "size", value))["content"];   // an epoch probe
            JSONClass a = SetArgs("thing", "size", value, record: false);
            a["undoExpectSceneEpoch"] = rec["undoSceneEpoch"].Value;
            a["undoExpectAtomEpoch"] = rec["undoAtomEpoch"].Value;
            if (expect != null) a["undoExpectValue"] = expect;
            return a;
        }

        [Fact]
        public void APassingGuardWritesAndSaysItChecked()
        {
            using (var w = new VamWorld())
            {
                JSONStorableFloat f = StageFloat(w, 0.7f);
                JSONClass a = Revert(w, "0.7", "0.7");
                a["value"] = "0.2";

                JSONNode r = Set(w, a);

                Assert.True(Ok(r), r.ToString());
                Assert.Equal(0.2f, f.val, 4);
                Assert.True(VamMcpBridge.T_Truthy(r["content"]["undoGuarded"]), r.ToString());
            }
        }

        [Fact]
        public void AStaleSceneEpochRefusesAndWritesNothing()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                JSONStorableFloat f = StageFloat(w, 0.7f);
                JSONClass a = Revert(w, "0.7", "0.7");
                a["value"] = "0.2";
                w.Controller.onSceneLoadedHandlers();

                JSONNode r = Set(w, a);

                Assert.False(Ok(r));
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Equal("scene", r["content"]["undoStale"].Value);
                Assert.Equal(0.7f, f.val, 4);
            }
        }

        [Fact]
        public void AStaleAtomEpochRefusesAndWritesNothing()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                JSONStorableFloat f = StageFloat(w, 0.7f);
                JSONClass a = Revert(w, "0.7", "0.7");
                a["value"] = "0.2";
                Atom atom = w.Controller.Stub_Atoms[Uid];
                w.Controller.RemoveAtom(atom);
                w.Controller.Stub_Atoms[Uid] = atom;

                JSONNode r = Set(w, a);

                Assert.False(Ok(r));
                Assert.Equal("atom", r["content"]["undoStale"].Value);
                Assert.Equal(0.7f, f.val, 4);
            }
        }

        [Fact]
        public void AValueChangedSinceRefusesWithCurrentAndExpected()
        {
            using (var w = new VamWorld())
            {
                JSONStorableFloat f = StageFloat(w, 0.7f);
                JSONClass a = Revert(w, "0.7", "0.4");
                a["value"] = "0.2";

                JSONNode r = Set(w, a);

                Assert.False(Ok(r));
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Equal(0.7f, F(r["content"]["undoConflict"]["current"]), 4);
                Assert.Equal(0.4f, F(r["content"]["undoConflict"]["expected"]), 4);
                Assert.Equal(0.7f, f.val, 4);
            }
        }

        [Theory]
        [InlineData(0f, true)]
        [InlineData(0.00005f, true)]
        [InlineData(0.001f, false)]
        public void AnExpectedValueOfZeroMatchesWithinTheFloor(float now, bool matches)
        {
            // The tolerance has an absolute floor (1e-4), so it does not shrink to nothing at 0.
            using (var w = new VamWorld())
            {
                JSONStorableFloat f = StageFloat(w, 0f);
                JSONClass a = Revert(w, "0", "0");
                f.val = now;
                a["value"] = "0.5";
                Assert.Equal(matches, Ok(Set(w, a)));
            }
        }

        [Fact]
        public void AStringChangedSinceIsAConflict()
        {
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                st.Stub_StringParams["text"] = new JSONStorableString { val = "theirs" };
                Stage(w, st);
                JSONNode rec = Set(w, SetArgs("thing", "text", "theirs"))["content"];
                JSONClass a = SetArgs("thing", "text", "mine-before", record: false);
                a["undoExpectSceneEpoch"] = rec["undoSceneEpoch"].Value;
                a["undoExpectAtomEpoch"] = rec["undoAtomEpoch"].Value;
                a["undoExpectValue"] = "mine-after";

                JSONNode r = Set(w, a);

                Assert.False(Ok(r));
                Assert.Equal("theirs", r["content"]["undoConflict"]["current"].Value);
            }
        }

        [Fact]
        public void AColourExpectationComparesInHsv()
        {
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                st.Stub_ColorParams["tint"] = new JSONStorableColor
                {
                    val = new HSVColor { H = 0.25f, S = 0.5f, V = 0.75f }
                };
                Stage(w, st);
                JSONNode rec = Set(w, SetArgs("thing", "tint", "#FF0000"))["content"];
                JSONClass ok = SetArgs("thing", "tint", "#00FF00", record: false);
                ok["undoExpectSceneEpoch"] = rec["undoSceneEpoch"].Value;
                ok["undoExpectAtomEpoch"] = rec["undoAtomEpoch"].Value;
                ok["undoExpectValue"] = rec["value"];   // what the change left, as get returns it
                Assert.True(Ok(Set(w, ok)), "the value the change left must match itself");

                JSONClass stale = SetArgs("thing", "tint", "#0000FF", record: false);
                stale["undoExpectSceneEpoch"] = rec["undoSceneEpoch"].Value;
                stale["undoExpectAtomEpoch"] = rec["undoAtomEpoch"].Value;
                stale["undoExpectValue"] = rec["value"];   // red, but it is green now
                Assert.False(Ok(Set(w, stale)));
            }
        }

        static JSONClass GuardedAgainst(VamWorld w, string param, JSONNode value, JSONNode expect)
        {
            JSONClass probe = SetArgs("thing", param, "", record: true);
            probe["value"] = value;
            JSONNode rec = Set(w, probe)["content"];   // takes the epochs; sets what is there
            JSONClass a = SetArgs("thing", param, "", record: false);
            a["value"] = value;
            a["undoExpectSceneEpoch"] = rec["undoSceneEpoch"].Value;
            a["undoExpectAtomEpoch"] = rec["undoAtomEpoch"].Value;
            a["undoExpectValue"] = expect;
            return a;
        }

        [Fact]
        public void AVector3ExpectationComparesEachComponent()
        {
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                st.Stub_Vector3Params["wind"] = new JSONStorableVector3();
                Stage(w, st);
                var now = new JSONClass();
                now["x"] = "1"; now["y"] = "2"; now["z"] = "3";
                var other = new JSONClass();
                other["x"] = "1"; other["y"] = "2"; other["z"] = "4";
                JSONClass ok = GuardedAgainst(w, "wind", now, now);
                Assert.True(Ok(Set(w, ok)));
                JSONClass stale = GuardedAgainst(w, "wind", now, other);
                Assert.False(Ok(Set(w, stale)));
            }
        }

        [Fact]
        public void ABoolExpectationMustMatchTheBool()
        {
            using (var w = new VamWorld())
            {
                var st = new JSONStorable();
                var b = new JSONStorableBool { val = true };
                st.Stub_BoolParams["on"] = b;
                Stage(w, st);
                JSONClass stale = GuardedAgainst(w, "on", new JSONData("true"), new JSONData("false"));
                stale["value"] = "false";
                Assert.False(Ok(Set(w, stale)));
                Assert.True(b.val);
                JSONClass ok = GuardedAgainst(w, "on", new JSONData("true"), new JSONData("true"));
                ok["value"] = "false";
                Assert.True(Ok(Set(w, ok)));
                Assert.False(b.val);
            }
        }

        // --- range restore --------------------------------------------------------------------------

        [Fact]
        public void ARevertOfAWideningPutsTheRangeBack()
        {
            using (var w = new VamWorld())
            {
                JSONStorableFloat f = StageFloat(w, 0.25f);
                JSONNode rec = Set(w, SetArgs("thing", "size", "5"))["content"];
                Assert.True(rec["rangeWidened"].AsBool);
                JSONClass a = SetArgs("thing", "size", "0.25", record: false);
                a["undoExpectSceneEpoch"] = rec["undoSceneEpoch"].Value;
                a["undoExpectAtomEpoch"] = rec["undoAtomEpoch"].Value;
                a["undoExpectValue"] = "5";
                a["undoRestoreMin"] = "0";
                a["undoRestoreMax"] = "1";

                JSONNode r = Set(w, a);

                Assert.True(Ok(r), r.ToString());
                Assert.Equal(0.25f, f.val, 4);
                Assert.Equal(0f, f.min, 4);
                Assert.Equal(1f, f.max, 4);
                JSONNode c = r["content"];
                Assert.True(c["rangeRestored"].AsBool, c.ToString());
                Assert.Equal(1f, F(c["max"]), 4);
                Assert.Equal(0.25f, F(c["value"]), 4);
            }
        }

        [Fact]
        public void ARangeIsNotRestoredAroundAValueOutsideIt()
        {
            using (var w = new VamWorld())
            {
                JSONStorableFloat f = StageFloat(w, 3f, 0f, 5f);
                JSONClass a = Revert(w, "3", "3");
                a["value"] = "4";
                a["undoRestoreMin"] = "0";
                a["undoRestoreMax"] = "1";

                JSONNode r = Set(w, a);

                Assert.True(Ok(r), r.ToString());
                Assert.False(r["content"]["rangeRestored"].AsBool);
                Assert.Equal(5f, f.max, 4);
                Assert.False(string.IsNullOrEmpty(r["content"]["rangeNote"].Value));
            }
        }

        [Fact]
        public void AMorphGuardRefusesAnotherMorph()
        {
            using (var w = new VamWorld())
            {
                var dcs = new DAZCharacterSelector { gender = DAZCharacterSelector.Gender.Female };
                Stage(w, dcs, "geometry");
                DAZMorph m = dcs.Stub_AddMorph(1, "Pkg.1:/x/Wide.vmi", "Wide", "Hips");
                m.jsonFloat.name = "morph: Wide";
                m.jsonFloat.altName = "Wide";
                m.jsonFloat.min = 0f;
                m.jsonFloat.max = 1f;
                dcs.Stub_FloatParams[m.jsonFloat.name] = m.jsonFloat;
                JSONNode rec = Set(w, SetArgs("geometry", "morph: Wide", "0.5"))["content"];
                Assert.Equal("Pkg.1:/x/Wide.vmi", rec["morph"]["uid"].Value);

                JSONClass a = SetArgs("geometry", "morph: Wide", "0", record: false);
                a["undoExpectSceneEpoch"] = rec["undoSceneEpoch"].Value;
                a["undoExpectAtomEpoch"] = rec["undoAtomEpoch"].Value;
                a["undoExpectMorph"] = "Other.1:/x/Wide.vmi";

                JSONNode r = Set(w, a);

                Assert.False(Ok(r));
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Equal(0.5f, m.jsonFloat.val, 4);

                a["undoExpectMorph"] = "Pkg.1:/x/Wide.vmi";
                Assert.True(Ok(Set(w, a)));
                Assert.Equal(0f, m.jsonFloat.val, 4);
            }
        }

        [Fact]
        public void AMorphGuardOnAParamThatIsNoMorphRefuses()
        {
            using (var w = new VamWorld())
            {
                StageFloat(w, 0.5f);
                JSONClass a = Revert(w, "0.5", null);
                a["undoExpectMorph"] = "Pkg.1:/x/Wide.vmi";
                JSONNode r = Set(w, a);
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("reaches no morph now, not 'Pkg.1:/x/Wide.vmi'", r["error"].Value);
            }
        }

        // --- the Euler comparison the transform guard uses -------------------------------------------

        [Theory]
        [InlineData(359.5f, 0f, 0f, 0.5f, 0f, 0f, true)]    // wraps across 0/360
        [InlineData(10f, 20f, 30f, 11.5f, 20f, 30f, true)]
        [InlineData(10f, 20f, 30f, 10f, 23f, 30f, false)]   // 3 degrees on one axis
        [InlineData(0f, 0f, 0f, 0f, 0f, 182f, false)]
        public void EulerNearWrapsEachAxis(float ax, float ay, float az, float bx, float by, float bz,
                                          bool near)
        {
            var a = new UnityEngine.Vector3 { x = ax, y = ay, z = az };
            var b = new UnityEngine.Vector3 { x = bx, y = by, z = bz };
            Assert.Equal(near, VamMcpBridge.T_EulerNear(a, b, 2f));
        }
    }
}
