// G-034 (spec 2026-11-28-undo-design.md), Task 2: the bridge half of a transform undo.
//
// A flagged MOVE reports the absolute pose it replaced (position + Euler rotation, even for a
// delta: U-04) and the epochs. A revert's guards -- the same scene, the same atom object, and the
// pose the change left (0.02 m, 2 degrees per axis) -- are checked BEFORE the coroutine starts, so
// a refused revert moves nothing. (Rotations are a live item: the stub's Quaternion is a
// placeholder, so only the position half and the Euler comparison are unit-testable.)
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class UndoTransformTests
    {
        static JSONClass Vec(float x, float y, float z)
        {
            var v = new JSONClass();
            v["x"].AsFloat = x; v["y"].AsFloat = y; v["z"].AsFloat = z;
            return v;
        }

        static JSONClass Move(float x, float y, float z, bool record = true)
        {
            var args = new JSONClass();
            args["atom"] = "Person";
            args["controller"] = "hipControl";
            args["position"] = Vec(x, y, z);
            if (record) args["undoRecord"] = "true";
            return args;
        }

        static JSONNode Run(VamWorld w, JSONClass args)
        {
            JSONNode immediate = w.Bridge.T_TransformOp(args, "t");
            if (!VamMcpBridge.T_IsAsyncPending(immediate)) return immediate;
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            return w.Bridge.LastReply;
        }

        static FreeControllerV3 Hip(VamWorld w)
        {
            var atom = w.AddPerson("Person", "hipControl");
            var fc = VamWorld.Ctrl(atom, "hipControl");
            VamWorld.SetPos(fc, 1f, 2f, 3f);
            return fc;
        }

        [Fact]
        public void AFlaggedMoveReportsTheAbsolutePoseItReplacedAndTheEpochs()
        {
            using (var w = new VamWorld())
            {
                Hip(w);
                JSONNode c = Run(w, Move(4f, 5f, 6f))["content"];

                Assert.Equal(1f, c["before"]["position"]["x"].AsFloat, 4);
                Assert.Equal(3f, c["before"]["position"]["z"].AsFloat, 4);
                Assert.True(c["before"]["rotation"] is JSONClass, c.ToString(""));
                Assert.False(string.IsNullOrEmpty(c["undoSceneEpoch"].Value));
                Assert.False(string.IsNullOrEmpty(c["undoAtomEpoch"].Value));
            }
        }

        [Fact]
        public void AFlaggedDeltaStillRecordsTheAbsolutePose()
        {
            using (var w = new VamWorld())
            {
                Hip(w);
                var args = new JSONClass();
                args["atom"] = "Person";
                args["controller"] = "hipControl";
                args["deltaPosition"] = Vec(0.05f, 0f, 0f);
                args["undoRecord"] = "true";

                JSONNode c = Run(w, args)["content"];

                Assert.Equal(1f, c["before"]["position"]["x"].AsFloat, 4);
            }
        }

        [Fact]
        public void AnUnflaggedMoveCarriesNoUndoFields()
        {
            using (var w = new VamWorld())
            {
                Hip(w);
                JSONNode c = Run(w, Move(4f, 5f, 6f, record: false))["content"];
                Assert.False(((JSONClass)c).HasKey("before"));
                Assert.False(((JSONClass)c).HasKey("undoSceneEpoch"));
            }
        }

        static JSONClass Revert(VamWorld w, float ex, float ey, float ez)
        {
            JSONNode rec = Run(w, Move(1f, 2f, 3f))["content"];   // records the epochs; pose unchanged
            JSONClass a = Move(9f, 9f, 9f, record: false);
            a["undoExpectSceneEpoch"] = rec["undoSceneEpoch"].Value;
            a["undoExpectAtomEpoch"] = rec["undoAtomEpoch"].Value;
            a["undoExpectPosition"] = Vec(ex, ey, ez);
            a["undoExpectRotation"] = Vec(0f, 0f, 0f);
            return a;
        }

        [Fact]
        public void APassingGuardMovesAndSaysItChecked()
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 fc = Hip(w);
                JSONNode r = Run(w, Revert(w, 1.01f, 2f, 3f));

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
                Assert.True(VamMcpBridge.T_Truthy(r["content"]["undoGuarded"]));
                Assert.Equal(9f, fc.transform.position.x, 3);
            }
        }

        [Fact]
        public void APoseChangedSinceRefusesBeforeAnythingMoves()
        {
            using (var w = new VamWorld())
            {
                FreeControllerV3 fc = Hip(w);
                int started = 0;
                JSONClass a = Revert(w, 1.5f, 2f, 3f);   // the hip is 0.5 m from what the change left
                started = w.Bridge.Stub_StartedCoroutines.Count;

                JSONNode r = w.Bridge.T_TransformOp(a, "t2");

                Assert.False(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Equal(1f, r["content"]["undoConflict"]["current"]["position"]["x"].AsFloat, 4);
                Assert.Equal(started, w.Bridge.Stub_StartedCoroutines.Count);
                Assert.Equal(1f, fc.transform.position.x, 4);
            }
        }

        [Fact]
        public void AStaleAtomEpochRefusesTheRevert()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                FreeControllerV3 fc = Hip(w);
                JSONClass a = Revert(w, 1f, 2f, 3f);
                Atom atom = w.Controller.Stub_Atoms["Person"];
                w.Controller.RemoveAtom(atom);
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode r = w.Bridge.T_TransformOp(a, "t2");

                Assert.Equal("atom", r["content"]["undoStale"].Value);
                Assert.Equal(1f, fc.transform.position.x, 4);
            }
        }

        [Fact]
        public void AStaleSceneEpochRefusesTheRevert()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_ObserveFrame();
                Hip(w);
                JSONClass a = Revert(w, 1f, 2f, 3f);
                w.Controller.onSceneLoadedHandlers();

                JSONNode r = w.Bridge.T_TransformOp(a, "t2");

                Assert.Equal("scene", r["content"]["undoStale"].Value);
            }
        }

        [Fact]
        public void AMalformedExpectedPoseIsABadRequest()
        {
            using (var w = new VamWorld())
            {
                Hip(w);
                JSONClass a = Revert(w, 1f, 2f, 3f);
                a["undoExpectPosition"] = "[1,2,3]";

                JSONNode r = w.Bridge.T_TransformOp(a, "t2");

                Assert.Equal("bad_request", r["category"].Value);
            }
        }
    }
}
