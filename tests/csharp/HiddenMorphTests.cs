// A morph whose control VaM never registered on `geometry` is still reachable by the name
// find_morphs gives, and a name that reaches another morph is never reported as its own.
//
// From the IL: DAZCharacterSelector.ResyncMorphRegistry registers what the morph UI lists, and
// GenerateDAZMorphsControlUI.ResyncMorphs lists only morphs with `visible` on. A hidden morph has a
// control (DAZMorph.Init makes one, named by the display name) and no param. GetJSON stores the same
// list, so its value is not saved with a scene.
using System.Collections;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class HiddenMorphTests
    {
        const string Uid = "Person";
        const string Hidden = "101-Example-Shape";

        static DAZCharacterSelector Person(VamWorld w)
        {
            var dcs = new DAZCharacterSelector { gender = DAZCharacterSelector.Gender.Female };
            var atom = new Atom { uid = Uid, type = "Person" };
            atom.Stub_Storables["geometry"] = dcs;
            w.Controller.Stub_Atoms[Uid] = atom;
            return dcs;
        }

        static DAZMorph AddHidden(DAZCharacterSelector dcs, string uid = Hidden, string display = Hidden)
        {
            DAZMorph m = dcs.Stub_AddMorph(2, uid, display, "Morph/Example");
            m.visible = false;
            m.jsonFloat.min = 0f;
            m.jsonFloat.max = 1f;
            return m;
        }

        static DAZMorph AddRegistered(DAZCharacterSelector dcs, string uid, string display)
        {
            DAZMorph m = dcs.Stub_AddMorph(1, uid, display, "Morph/Example");
            m.jsonFloat.name = "morph: " + display;
            m.jsonFloat.altName = display;
            m.jsonFloat.min = 0f;
            m.jsonFloat.max = 1f;
            dcs.Stub_FloatParams[m.jsonFloat.name] = m.jsonFloat;
            return m;
        }

        static JSONNode Do(VamWorld w, string tool, JSONClass args)
        {
            var p = new JSONClass();
            p["tool"] = tool;
            p["arguments"] = args;
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        static JSONClass On(string param, params object[] more)
        {
            var a = Args.Of("atom", Uid, "storable", "geometry", "param", param);
            for (int i = 0; i + 1 < more.Length; i += 2)
                a[(string)more[i]] = System.Convert.ToString(
                    more[i + 1], System.Globalization.CultureInfo.InvariantCulture);
            return a;
        }

        static bool Ok(JSONNode r) { return VamMcpBridge.T_Truthy(r["ok"]); }

        static JSONNode Find(VamWorld w, string keyword)
        {
            return w.Bridge.T_FindMorphsOp(Args.Of("atom", Uid, "keyword", keyword))["content"]["morphs"];
        }

        [Fact]
        public void TheNameFindMorphsGivesForAHiddenMorphSetsItAndReadsItBack()
        {
            using (var w = new VamWorld())
            {
                DAZMorph m = AddHidden(Person(w));
                JSONNode row = Find(w, "101")[0];
                Assert.True(row["settable"].AsBool);

                JSONNode r = Do(w, "set_param", On(row["paramName"].Value, "value", 0.5f));

                Assert.True(Ok(r), r.ToString());
                Assert.Equal(0.5f, m.jsonFloat.val, 4);
                Assert.Equal(Hidden, r["content"]["morph"]["uid"].Value);
                JSONNode g = Do(w, "get_param", On(row["paramName"].Value));
                Assert.True(Ok(g), g.ToString());
                Assert.Contains("0.5", g["content"].ToString());
            }
        }

        [Fact]
        public void SettingAHiddenMorphSaysItMayNotStayAndIsNotSaved()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                AddHidden(dcs);
                AddRegistered(dcs, "Shown", "Shown");

                string warning = Do(w, "set_param", On(Hidden, "value", 0.5f))["content"]["warning"].Value;
                Assert.Contains("not saved", warning);
                Assert.Contains("vam_core_watch mode hold", warning);
                Assert.Equal("", Do(w, "set_param", On("morph: Shown", "value", 0.5f))
                    ["content"]["warning"].Value);
            }
        }

        [Fact]
        public void AHiddenMorphWhoseNameReachesAnotherMorphIsNotSettable()
        {
            // The registered morph answers to the display name too (its altName), so the hidden one's
            // own control name would set the wrong morph.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                AddRegistered(dcs, "Pkg.1:/x/Twin.vmi", "Twin");
                AddHidden(dcs, "Twin-hidden", "Twin");

                JSONNode rows = Find(w, "twin");

                Assert.Equal(2, rows.Count);
                Assert.Equal("morph: Twin", rows[0]["paramName"].Value);
                Assert.True(rows[0]["settable"].AsBool);
                Assert.Equal("Twin-hidden", rows[1]["uid"].Value);
                Assert.Equal("", rows[1]["paramName"].Value);
                Assert.False(rows[1]["settable"].AsBool);
            }
        }

        [Fact]
        public void AnotherKindOfParamIsNeverShadowedByAMorphOfItsName()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                DAZMorph m = AddHidden(dcs, "useExample", "useExample");
                var flag = new JSONStorableBool { val = false };
                dcs.Stub_BoolParams["useExample"] = flag;

                Assert.True(Ok(Do(w, "set_param", On("useExample", "value", "true"))));

                Assert.True(flag.val);
                Assert.Equal(0f, m.jsonFloat.val, 4);
                Assert.False(Find(w, "useExample")[0]["settable"].AsBool);
            }
        }

        [Fact]
        public void NamingAnActivatedPackageMorphDoesNotLoadItsNamesake()
        {
            // Two packages hold a morph of one name, neither loaded. VaM's name lookup would load the
            // FIRST one; the caller named the second by its uid.
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.morphBank2 = new DAZMorphBank();
                DAZMorph other = Unloaded("Pkg.A.1:/x/Lips.vmi"), wanted = Unloaded("Pkg.B.1:/x/Lips.vmi");
                dcs.morphBank2.Stub_Unactivated.Add(other);
                dcs.morphBank2.Stub_Unactivated.Add(wanted);

                JSONNode row = w.Bridge.T_FindMorphsOp(
                    Args.Of("atom", Uid, "keyword", wanted.uid, "exact", "true"))["content"]["morphs"][0];

                Assert.Equal(wanted.uid, row["uid"].Value);
                Assert.Equal("Lip Curl", row["paramName"].Value);
                Assert.True(row["settable"].AsBool);
                Assert.Null(other.jsonFloat);
            }
        }

        static DAZMorph Unloaded(string uid)
        {
            return new DAZMorph
            {
                uid = uid, resolvedDisplayName = "Lip Curl", lowerCaseResolvedDisplayName = "lip curl",
                resolvedRegionName = "Morph/Face", packageUid = uid.Substring(0, uid.IndexOf(':')),
            };
        }

        [Fact]
        public void AReadDoesNotLoadAPackageMorph()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                dcs.morphBank2 = new DAZMorphBank();
                DAZMorph m = Unloaded("Pkg.A.1:/x/Lips.vmi");
                dcs.morphBank2.Stub_Unactivated.Add(m);

                Assert.Equal("not_found", Do(w, "get_param", On("Lip Curl"))["category"].Value);
                Assert.Null(m.jsonFloat);
            }
        }

        [Fact]
        public void AWrongNameIsStillNotFound()
        {
            using (var w = new VamWorld())
            {
                AddHidden(Person(w));
                Assert.Equal("not_found", Do(w, "set_param", On("nope", "value", 1f))["category"].Value);
                Assert.Equal("not_found", Do(w, "get_param", On("nope"))["category"].Value);
            }
        }

        [Fact]
        public void AnUndoGuardStillRecognisesAHiddenMorph()
        {
            using (var w = new VamWorld())
            {
                DAZMorph m = AddHidden(Person(w));
                Assert.True(Ok(Do(w, "set_param", On(Hidden, "value", 0.5f))));

                JSONNode stale = Do(w, "set_param", On(Hidden, "value", 0f, "undoExpectMorph", Hidden,
                                                       "undoExpectValue", 0.4f));
                Assert.Equal("precondition_failed", stale["category"].Value);
                Assert.Equal(0.5f, m.jsonFloat.val, 4);

                JSONNode r = Do(w, "set_param", On(Hidden, "value", 0f, "undoExpectMorph", Hidden,
                                                   "undoExpectValue", 0.5f));
                Assert.True(Ok(r), r.ToString());
                Assert.Equal(0f, m.jsonFloat.val, 4);
            }
        }

        [Fact]
        public void AHiddenMorphCanBeSampled()
        {
            using (var w = new VamWorld())
            {
                AddHidden(Person(w)).jsonFloat.val = 0.25f;

                JSONNode immediate = w.Bridge.T_SampleOp(On(Hidden, "seconds", 0.2f), false);

                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                for (int i = 0; i < 10000 && routine.MoveNext(); i++) Time.frameCount++;
                Assert.Equal("0.25", w.Bridge.LastReply["content"]["max"].Value);
            }
        }

        [Fact]
        public void AMotionRunDrivesAHiddenMorphAndPutsItBack()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector dcs = Person(w);
                DAZMorph m = AddHidden(dcs);
                m.jsonFloat.val = 0.3f;
                JSONClass a = On(Hidden, "mode", "start", "seconds", "5");
                a["profile"] = JSON.Parse("{\"kind\":\"sine\",\"amplitude\":0.02,\"hz\":1}");

                JSONNode r = MotionTests.Call(w, a);

                Assert.True(Ok(r), r.ToString());
                MotionTests.Tick(w, 10);
                Assert.NotEqual(0.3f, m.jsonFloat.val);
                Assert.True(MotionTests.Call(w, Args.Of("mode", "status"))["content"]["running"].AsBool);
                MotionTests.Call(w, Args.Of("mode", "stop"));
                MotionTests.Tick(w, 20);
                Assert.Equal(0.3f, m.jsonFloat.val, 5);

                // Another `geometry` holds other morphs: the control in hand is orphaned.
                MotionTests.Call(w, a);
                MotionTests.Tick(w, 2);
                w.Controller.Stub_Atoms[Uid].Stub_Storables["geometry"] = new DAZCharacterSelector();
                MotionTests.Tick(w, 1);
                Assert.Equal("target-gone", MotionTests.Call(w, Args.Of("mode", "status"))
                    ["content"]["stopReason"].Value);
            }
        }
    }
}
