// P6-07: markers and the pixel probe.
//
// MARKERS exist because the worst errors so far came from LANDMARKS: two plugins' "orifice" positions
// 5.8 cm and 9.5 cm apart, each reported confidently. A marker drawn on top of everything, at the
// point a tool is actually using, makes WHICH point visible in a screenshot. So a marker must never
// touch physics (no collider), must say whether it really draws on top, and must not outlive its use.
//
// The PIXEL PROBE answers "is the skin black / is it lit" without a whole image: colours at a few
// screen points, read from the finished frame -- and a point that is off screen is SAID to be, never
// returned as a colour.
using System.Collections;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class PixelProbeTests
    {
        static JSONNode RunProbe(VamWorld w, JSONClass args, System.Action midFrame = null,
                                 System.Action endOfFrame = null)
        {
            JSONNode immediate = w.Bridge.T_PixelProbeOp(args);
            if (!VamMcpBridge.T_IsAsyncPending(immediate)) return immediate;
            IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
            for (int i = 0; i < 1000 && routine.MoveNext(); i++)
            {
                if (routine.Current is WaitForEndOfFrame) { if (endOfFrame != null) endOfFrame(); }
                else if (midFrame != null) midFrame();
            }
            return w.Bridge.LastReply;
        }

        static JSONClass Points(params JSONNode[] pts)
        {
            var arr = new JSONArray();
            foreach (var p in pts) arr.Add(p);
            var a = new JSONClass();
            a["points"] = arr;
            return a;
        }

        static JSONClass Uv(float u, float v)
        {
            var p = new JSONClass();
            p["u"] = new JSONData(u);
            p["v"] = new JSONData(v);
            return p;
        }

        [Fact]
        public void AScreenPointReturnsTheColourAtTHATPointAndItsLuminance()
        {
            using (var w = new VamWorld())
            {
                Screen.width = 1000;
                Screen.height = 500;
                Texture2D.Stub_PixelSource = (x, y) => new Color { r = x / 1000f, g = y / 500f, b = 0f };

                JSONNode r = RunProbe(w, Points(Uv(0.25f, 0.5f)));
                JSONNode p = r["content"]["points"][0];

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(p["onScreen"].AsBool);
                Assert.Equal(250, p["px"][0].AsInt);
                Assert.Equal(250, p["px"][1].AsInt);
                Assert.True(System.Math.Abs(p["rgb"][0].AsFloat - 0.25f) < 0.01f, p.ToString(""));
                Assert.True(System.Math.Abs(p["rgb"][1].AsFloat - 0.5f) < 0.01f, p.ToString(""));
                Assert.True(p["luminance"].AsFloat > 0f);
            }
        }

        [Fact]
        public void AWorldPointBehindTheCameraIsReportedOFFSCREENNeverAsAColour()
        {
            using (var w = new VamWorld())
            {
                w.Controller.MonitorCenterCamera = new Camera
                {
                    Stub_ViewportPoint = new Vector3(0.5f, 0.5f, -1f),
                };
                var pt = new JSONClass();
                var arr = new JSONArray();
                arr.Add(new JSONData(0f)); arr.Add(new JSONData(1f)); arr.Add(new JSONData(2f));
                pt["world"] = arr;

                JSONNode r = RunProbe(w, Points(pt));
                JSONNode p = r["content"]["points"][0];

                // An error reply also has no onScreen and no colour -- so without this the test
                // would pass for a probe that failed outright.
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("False", p["onScreen"].Value == "" ? "missing" : p["onScreen"].AsBool.ToString());
                Assert.Equal(0, p["rgb"].Count);
            }
        }

        [Fact]
        public void TheProbeReadsTheFINISHEDFrame()
        {
            // Black mid-frame, white once the frame is finished: only an end-of-frame read sees white.
            using (var w = new VamWorld())
            {
                bool done = false;
                Texture2D.Stub_PixelSource = (x, y) => done
                    ? new Color { r = 1f, g = 1f, b = 1f } : new Color();
                JSONNode p = RunProbe(w, Points(Uv(0.5f, 0.5f)), () => done = false,
                                      () => done = true)["content"]["points"][0];
                Assert.True(p["luminance"].AsFloat > 0.9f, p.ToString(""));
            }
        }

        [Fact]
        public void NoPointsIsABadRequest()
        {
            using (var w = new VamWorld())
                Assert.Equal("bad_request", RunProbe(w, new JSONClass())["category"].Value);
        }
    }

    public class MarkerTests
    {
        static Atom StageBody(VamWorld w, Vector3 hipAt)
        {
            var atom = new Atom { uid = "Person", type = "Person" };
            var hip = new Rigidbody { name = "hip", position = hipAt, transform = new Transform() };
            atom.linkableRigidbodies = new[] { hip };
            w.Controller.Stub_Atoms["Person"] = atom;
            return atom;
        }

        static JSONClass Add(params JSONNode[] pts)
        {
            var a = new JSONClass();
            a["mode"] = "add";
            var arr = new JSONArray();
            foreach (var p in pts) arr.Add(p);
            a["points"] = arr;
            return a;
        }

        static JSONClass World(float x, float y, float z)
        {
            var p = new JSONClass();
            var arr = new JSONArray();
            arr.Add(new JSONData(x)); arr.Add(new JSONData(y)); arr.Add(new JSONData(z));
            p["world"] = arr;
            return p;
        }

        static JSONClass Part(string atom, string part)
        {
            var p = new JSONClass();
            p["atom"] = atom;
            p["bodyPart"] = part;
            return p;
        }

        [Fact]
        public void AddReturnsIdsAndTheRESOLVEDWorldPositions()
        {
            // The point of a marker is to show WHICH point is in use -- so the reply says where it
            // actually went, not merely that something was added.
            using (var w = new VamWorld())
            {
                StageBody(w, new Vector3(0.1f, 0.9f, 0.2f));
                JSONNode r = w.Bridge.T_MarkersOp(Add(World(1f, 2f, 3f), Part("Person", "hip")));
                JSONNode m = r["content"]["markers"];

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(2, m.Count);
                Assert.NotEqual(m[0]["id"].Value, m[1]["id"].Value);
                Assert.Equal("2", m[0]["position"][1].Value);
                Assert.Equal("0.9", m[1]["position"][1].Value);
            }
        }

        [Fact]
        public void AMarkerHasNOColliderAndDrawsOnTopWhenItCan()
        {
            using (var w = new VamWorld())
            {
                Shader.Stub_Available = new List<string> { "Hidden/Internal-Colored", "Unlit/Color" };
                JSONNode r = w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f)));
                GameObject go = GameObject.Stub_Created[GameObject.Stub_Created.Count - 1];

                Assert.True(r["content"]["drawsOnTop"].AsBool, r.ToString(""));
                Assert.True(go.GetComponent<Collider>() == null || go.GetComponent<Collider>().Stub_Destroyed,
                            "a marker with a live collider can shove a body");
                Material mat = go.GetComponent<Renderer>().material;
                Assert.Equal(8, mat.Stub_Ints["_ZTest"]);   // CompareFunction.Always
                Assert.True(mat.renderQueue >= 4000);
            }
        }

        [Fact]
        public void WithoutTheOnTopShaderItSAYSItIsNotOnTop()
        {
            using (var w = new VamWorld())
            {
                Shader.Stub_Available = new List<string> { "Unlit/Color" };
                JSONNode r = w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f)));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(r["content"]["drawsOnTop"].AsBool);
            }
        }

        [Fact]
        public void ABodyPartMarkerFOLLOWSItsBodyPart()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StageBody(w, new Vector3(0f, 1f, 0f));
                w.Bridge.T_MarkersOp(Add(Part("Person", "hip")));
                GameObject go = GameObject.Stub_Created[GameObject.Stub_Created.Count - 1];
                atom.linkableRigidbodies[0].position = new Vector3(0f, 1.5f, 0f);

                IEnumerator follow = w.Bridge.Stub_StartedCoroutines[0];
                follow.MoveNext();
                Time.frameCount++;
                follow.MoveNext();

                Assert.Equal(1.5f, go.transform.position.y);
            }
        }

        // Final review 2026-11-18: VaM POOLS a removed Person, so its body parts outlive it. A
        // marker following one kept tracking an atom that was no longer in the scene, and a scene
        // load left every marker floating over the new scene.
        [Fact]
        public void RemovingTheAtomDropsTheMarkersThatFollowIt()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();   // subscribes to VaM's atom/scene events
                Atom atom = StageBody(w, new Vector3(0f, 1f, 0f));
                w.Bridge.T_MarkersOp(Add(Part("Person", "hip"), World(0f, 2f, 0f)));
                var made = new List<GameObject>(GameObject.Stub_Created);

                w.Controller.RemoveAtom(atom);

                Assert.True(made[0].Stub_Destroyed, "the marker on the removed atom's hip stayed");
                Assert.False(made[1].Stub_Destroyed, "a world marker belongs to no atom");
                var all = new JSONClass();
                all["mode"] = "clear";
                Assert.Equal(1, w.Bridge.T_MarkersOp(all)["content"]["cleared"].AsInt);
            }
        }

        [Fact]
        public void ASceneLoadClearsEveryMarker()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f), World(0f, 2f, 0f)));
                var made = new List<GameObject>(GameObject.Stub_Created);

                w.Controller.onSceneLoadedHandlers();

                foreach (var g in made) Assert.True(g.Stub_Destroyed);
            }
        }

        [Fact]
        public void ClearRemovesThemAll()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f), World(0f, 2f, 0f)));
                var made = new List<GameObject>(GameObject.Stub_Created);
                var clear = new JSONClass();
                clear["mode"] = "clear";
                JSONNode r = w.Bridge.T_MarkersOp(clear);

                Assert.Equal(2, r["content"]["cleared"].AsInt);
                foreach (var g in made) Assert.True(g.Stub_Destroyed);
            }
        }

        [Fact]
        public void ClearWithIDsRemovesOnlyThoseAndNamesTheUnknown()
        {
            // Task 13 follow-up: 'clear' took no ids, so a check that had to remove its own
            // marker removed everyone's.
            using (var w = new VamWorld())
            {
                JSONNode added = w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f), World(0f, 2f, 0f)));
                string first = added["content"]["markers"][0]["id"].Value;
                string second = added["content"]["markers"][1]["id"].Value;
                var made = new List<GameObject>(GameObject.Stub_Created);
                var clear = new JSONClass();
                clear["mode"] = "clear";
                var ids = new JSONArray();
                ids.Add(first);
                ids.Add("m999");
                clear["ids"] = ids;
                JSONNode r = w.Bridge.T_MarkersOp(clear);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["cleared"].AsInt);
                Assert.Equal(1, r["content"]["unknown"].Count);
                Assert.Equal("m999", r["content"]["unknown"][0].Value);
                Assert.Equal(1, r["content"]["remaining"].Count);
                Assert.Equal(second, r["content"]["remaining"][0].Value);
                Assert.True(made[0].Stub_Destroyed);
                Assert.False(made[1].Stub_Destroyed);
            }
        }

        [Fact]
        public void ClearWithAnEMPTYIdListClearsNothing()
        {
            // An empty list is a request to clear none, never "all".
            using (var w = new VamWorld())
            {
                w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f)));
                var clear = new JSONClass();
                clear["mode"] = "clear";
                clear["ids"] = new JSONArray();
                var made = new List<GameObject>(GameObject.Stub_Created);
                JSONNode r = w.Bridge.T_MarkersOp(clear);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["cleared"].AsInt);
                Assert.Equal(1, r["content"]["remaining"].Count);
                Assert.Equal(0, r["content"]["unknown"].Count);
                Assert.False(made[0].Stub_Destroyed);
            }
        }

        // --- review of the follow-up ------------------------------------------------------------

        static JSONClass ClearWith(string idsJson)
        {
            var c = (JSONClass)JSON.Parse("{\"mode\":\"clear\",\"ids\":" + idsJson + "}");
            return c;
        }

        [Theory]
        [InlineData("\"m1\"")]
        [InlineData("1")]
        [InlineData("null")]
        [InlineData("{\"a\":\"m1\"}")]
        public void AMalformedIdsIsRefusedAndClearsNOTHING(string idsJson)
        {
            // I-1: anything but a list used to fall through to clear-ALL.
            using (var w = new VamWorld())
            {
                w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f), World(0f, 2f, 0f)));
                var made = new List<GameObject>(GameObject.Stub_Created);
                JSONNode r = w.Bridge.T_MarkersOp(ClearWith(idsJson));
                Assert.Equal("false", r["ok"].Value);
                Assert.Equal("bad_request", r["category"].Value);
                foreach (var g in made) Assert.False(g.Stub_Destroyed);
            }
        }

        [Fact]
        public void IdsWithAddAreRefused()
        {
            // M-4: 'ids' belongs to clear; silently ignoring it hides a caller's mistake.
            using (var w = new VamWorld())
            {
                JSONClass add = Add(World(0f, 1f, 0f));
                var ids = new JSONArray();
                ids.Add("m1");
                add["ids"] = ids;
                JSONNode r = w.Bridge.T_MarkersOp(add);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void AnExpiredOrClearedMarkerIsGONENotUnknown()
        {
            // M-1: a check clearing its own marker after its ttl must not read as a bad id.
            using (var w = new VamWorld())
            {
                JSONNode added = w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f)));
                string id = added["content"]["markers"][0]["id"].Value;
                var all = new JSONClass();
                all["mode"] = "clear";
                w.Bridge.T_MarkersOp(all);
                JSONNode r = w.Bridge.T_MarkersOp(ClearWith("[\"" + id + "\", \"m999\", \"zz\"]"));
                Assert.Equal(0, r["content"]["cleared"].AsInt);
                Assert.Equal(id, r["content"]["gone"][0].Value);
                Assert.Equal(1, r["content"]["gone"].Count);
                Assert.Equal(2, r["content"]["unknown"].Count);
            }
        }

        [Fact]
        public void RemainingNeverListsAMarkerPastItsTtl()
        {
            // M-2: expiry is reaped by the loop; the reply must not wait for it.
            using (var w = new VamWorld())
            {
                JSONClass add = Add(World(0f, 1f, 0f), World(0f, 2f, 0f));
                add["ttl"].AsFloat = 1f;
                w.Bridge.T_MarkersOp(add);
                Time.frameCount += 600;   // 10 s of stub time, the loop never stepped
                JSONNode r = w.Bridge.T_MarkersOp(ClearWith("[\"zzz\"]"));
                Assert.Equal(0, r["content"]["remaining"].Count);
            }
        }

        [Fact]
        public void ClearAllRepliesInTheSameShape()
        {
            // M-3: one reader for both modes.
            using (var w = new VamWorld())
            {
                w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f)));
                var all = new JSONClass();
                all["mode"] = "clear";
                JSONNode r = w.Bridge.T_MarkersOp(all);
                Assert.Equal(0, r["content"]["remaining"].Count);
                Assert.Equal(0, r["content"]["unknown"].Count);
                Assert.True(r["content"]["remaining"] is JSONArray);
            }
        }

        [Fact]
        public void DuplicateAndNonStringIdsAreHandled()
        {
            using (var w = new VamWorld())
            {
                JSONNode added = w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f)));
                string id = added["content"]["markers"][0]["id"].Value;
                JSONNode r = w.Bridge.T_MarkersOp(ClearWith("[\"" + id + "\", \"" + id + "\"]"));
                Assert.Equal(1, r["content"]["cleared"].AsInt);
                Assert.Equal(0, r["content"]["unknown"].Count);
            }
        }

        [Fact]
        public void MoreIdsThanMarkersCanExistIsRefused()
        {
            // M-10: the bridge caps 'ids' as the hub does.
            using (var w = new VamWorld())
            {
                var sb = new System.Text.StringBuilder("[");
                for (int i = 0; i < 65; i++) sb.Append(i == 0 ? "" : ",").Append("\"m" + i + "\"");
                sb.Append("]");
                JSONNode r = w.Bridge.T_MarkersOp(ClearWith(sb.ToString()));
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void MarkersEXPIREAtTheirTtl()
        {
            using (var w = new VamWorld())
            {
                var add = Add(World(0f, 1f, 0f));
                add["ttl"] = "1";
                w.Bridge.T_MarkersOp(add);
                GameObject go = GameObject.Stub_Created[GameObject.Stub_Created.Count - 1];

                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0], 600);

                Assert.True(go.Stub_Destroyed, "a marker outlived its ttl");
            }
        }

        [Fact]
        public void AnUnresolvedBodyPartIsAnErrorAndCreatesNOTHING()
        {
            using (var w = new VamWorld())
            {
                StageBody(w, new Vector3(0f, 1f, 0f));
                int before = GameObject.Stub_Created.Count;
                JSONNode r = w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f), Part("Person", "nose")));

                Assert.Equal("item_missing", r["category"].Value);
                Assert.Equal(before, GameObject.Stub_Created.Count);
            }
        }

        [Fact]
        public void MarkersAreRemovedWhenThePluginUNLOADS()
        {
            // Nothing else would ever destroy them: the loop that expires them dies with the plugin.
            using (var w = new VamWorld())
            {
                w.Bridge.T_MarkersOp(Add(World(0f, 1f, 0f)));
                GameObject go = GameObject.Stub_Created[GameObject.Stub_Created.Count - 1];
                w.Bridge.T_OnDestroy();
                Assert.True(go.Stub_Destroyed);
            }
        }

        [Fact]
        public void BothOpsAreReachableThroughDispatchUnderTheirOwnNames()
        {
            using (var w = new VamWorld())
            {
                var probe = new JSONClass();
                probe["tool"] = "pixel_probe";
                var pa = new JSONClass();
                var pts = new JSONArray();
                var pt = new JSONClass();
                pt["u"] = "0.5";
                pt["v"] = "0.5";
                pts.Add(pt);
                pa["points"] = pts;
                probe["arguments"] = pa;
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(probe, "r1")));

                var mk = new JSONClass();
                mk["tool"] = "markers";
                var ma = new JSONClass();
                ma["mode"] = "clear";
                mk["arguments"] = ma;
                Assert.True(w.Bridge.T_Dispatch(mk, "r2")["ok"].AsBool);
            }
        }
    }
}
