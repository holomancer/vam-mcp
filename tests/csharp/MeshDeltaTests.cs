// mesh_delta -- did a morph, a fill, a deformation actually move the VISIBLE SURFACE?
//
// The failure class: a claim made from an AFTER-state alone (a slider moved, so the shape "changed").
// This measures the TRANSITION: a snapshot of the skinned vertices before, one after, the movement
// between them -- in a BODY-LOCAL frame, so walking the whole body somewhere else is not mistaken for
// deformation. VaM's own snapshot path supplies the vertices (DAZCharacterRun.doSnap, as the
// ExportCurrentCharacterOBJ feature uses). In a running VaM they arrive in the WORLD frame
// (skinToWorld identity), which is why they are converted with the body frame only.
using System.Collections;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class MeshDeltaTests
    {
        sealed class Staged
        {
            public Atom Atom;
            public DAZCharacterRun Run;
            public Rigidbody Hip;
            public Rigidbody Hand;
        }

        static Staged Stage(VamWorld w, params Vector3[] verts)
        {
            var atom = new Atom { uid = "Person", type = "Person" };
            var run = new DAZCharacterRun();
            run.snappedSkinnedVertices = verts;
            atom.Stub_Children.Add(run);
            var hipT = new Transform();
            hipT.position = new Vector3(0f, 1f, 0f);
            var hip = new Rigidbody { name = "hip", position = hipT.position, transform = hipT };
            var hand = new Rigidbody { name = "lHand", position = new Vector3(0.5f, 1f, 0f),
                                       transform = new Transform() };
            atom.linkableRigidbodies = new[] { hip, hand };
            w.Controller.Stub_Atoms["Person"] = atom;
            return new Staged { Atom = atom, Run = run, Hip = hip, Hand = hand };
        }

        static JSONNode Phase(VamWorld w, string phase, params object[] kv)
        {
            var a = Args.Of("atom", "Person", "phase", phase);
            for (int i = 0; i + 1 < kv.Length; i += 2)
                a[(string)kv[i]] = System.Convert.ToString(
                    kv[i + 1], System.Globalization.CultureInfo.InvariantCulture);
            int before = w.Bridge.Stub_StartedCoroutines.Count;
            JSONNode immediate = w.Bridge.T_MeshSnapOp(a);
            if (!VamMcpBridge.T_IsAsyncPending(immediate)) return immediate;
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[before]);
            return w.Bridge.LastReply;
        }

        static Vector3 V(float x, float y, float z) { return new Vector3(x, y, z); }

        [Fact]
        public void BeforeThenAfterReportsTheMOVEMENTOfTheSurface()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0f, 1f, 0f), V(0f, 1.1f, 0f), V(0f, 1.2f, 0.1f));
                Assert.True(Phase(w, "before")["ok"].AsBool);
                s.Run.snappedSkinnedVertices = new[] { V(0f, 1f, 0f), V(0f, 1.1f, 0f), V(0f, 1.2f, 0.11f) };
                JSONNode r = Phase(w, "after");
                JSONNode c = r["content"];

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(3, c["count"].AsInt);
                Assert.True(System.Math.Abs(c["maxMovement"].AsFloat - 0.01f) < 1e-4f, c.ToString(""));
                Assert.Equal(2, c["maxVertex"].AsInt);
                Assert.Equal(1, c["movedOver"].AsInt);
                Assert.True(s.Run.Stub_SnapRequests >= 2, "it read a stale array instead of asking VaM");
            }
        }

        [Fact]
        public void MovingTheWHOLEBodyIsNotDeformation()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0f, 1f, 0f), V(0f, 1.5f, 0f));
                Phase(w, "before");
                // Everything, hip included, moved 2 m along x: nothing deformed.
                s.Hip.transform.position = V(2f, 1f, 0f);
                s.Run.snappedSkinnedVertices = new[] { V(2f, 1f, 0f), V(2f, 1.5f, 0f) };
                JSONNode r = Phase(w, "after");
                JSONNode c = r["content"];

                // An ERROR reads as zero movement too -- the exact false zero this tool exists to
                // prevent -- so success must be asserted before the zero means anything.
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(2, c["count"].AsInt);
                Assert.True(c["maxMovement"].AsFloat < 1e-5f, c.ToString(""));
                Assert.Equal(0, c["movedOver"].AsInt);
            }
        }

        [Fact]
        public void AVertexREGIONRestrictsWhatIsCompared()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0f, 1f, 0f), V(0f, 1.1f, 0f), V(0f, 1.2f, 0f));
                Phase(w, "before");
                s.Run.snappedSkinnedVertices = new[] { V(0f, 1f, 0f), V(0f, 1.1f, 0f), V(0f, 1.3f, 0f) };
                var a = Args.Of("atom", "Person", "phase", "after");
                var idx = new JSONArray();
                idx.Add(new JSONData(0));
                idx.Add(new JSONData(1));
                a["vertices"] = idx;
                w.Bridge.T_MeshSnapOp(a);
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
                JSONNode c = w.Bridge.LastReply["content"];

                Assert.Equal(2, c["count"].AsInt);
                Assert.True(c["maxMovement"].AsFloat < 1e-5f, c.ToString(""));
            }
        }

        [Fact]
        public void ANearBodyPartRegionSelectsTheVerticesAroundIt()
        {
            using (var w = new VamWorld())
            {
                // lHand is at (0.5, 1, 0); only the first vertex is within 0.1 m of it.
                Staged s = Stage(w, V(0.52f, 1f, 0f), V(0f, 1f, 0f));
                Phase(w, "before");
                s.Run.snappedSkinnedVertices = new[] { V(0.52f, 1f, 0f), V(0f, 1.2f, 0f) };
                JSONNode c = Phase(w, "after", "nearBodyPart", "lHand", "radius", 0.1f)["content"];

                Assert.Equal(1, c["count"].AsInt);
                Assert.True(c["maxMovement"].AsFloat < 1e-5f, c.ToString(""));
            }
        }

        [Fact]
        public void ANearBodyPartThatMOVEDStillSelectsItsOwnVertices()
        {
            // The case mesh_delta exists for: the part moved further than the radius. Selecting
            // by where the part is AFTER against where the vertices were BEFORE would find nothing
            // and report zero movement.
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0.52f, 1f, 0f), V(0f, 1f, 0f));
                Phase(w, "before");
                s.Hand.position = V(0.5f, 1.3f, 0f);
                s.Run.snappedSkinnedVertices = new[] { V(0.52f, 1.3f, 0f), V(0f, 1f, 0f) };
                JSONNode r = Phase(w, "after", "nearBodyPart", "lHand", "radius", 0.1f);
                JSONNode c = r["content"];

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, c["count"].AsInt);
                Assert.True(System.Math.Abs(c["maxMovement"].AsFloat - 0.3f) < 1e-4f, c.ToString(""));
            }
        }

        [Fact]
        public void AVertexThatMovedAWAYFromAStillPartIsStillCompared()
        {
            // The mirror case: the part stayed, its vertex was pulled 0.3 m away (a stretch).
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0.52f, 1f, 0f), V(0f, 1f, 0f));
                Phase(w, "before");
                s.Run.snappedSkinnedVertices = new[] { V(0.82f, 1f, 0f), V(0f, 1f, 0f) };
                JSONNode r = Phase(w, "after", "nearBodyPart", "lHand", "radius", 0.1f);
                JSONNode c = r["content"];

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, c["count"].AsInt);
                Assert.True(System.Math.Abs(c["maxMovement"].AsFloat - 0.3f) < 1e-4f, c.ToString(""));
            }
        }

        [Fact]
        public void EachVertexIsComparedWithThePartAtTheSAMETime()
        {
            // Skin that WAS where the hand lands, then was pushed far away, is near the part at
            // neither time. Comparing the before-vertex with the part's AFTER position would pull
            // it in. Skin the part ends up next to IS in the region by design (near after), and the
            // schema says so.
            using (var w = new VamWorld())
            {
                // hand vertex at (0.52,1,0); vertex X sits where the hand will land.
                Staged s = Stage(w, V(0.52f, 1f, 0f), V(0.02f, 1.3f, 0f));
                Phase(w, "before");
                s.Hand.position = V(0.02f, 1.3f, 0f);
                s.Run.snappedSkinnedVertices = new[] { V(0.04f, 1.3f, 0f), V(0f, 2.0f, 0f) };
                JSONNode r = Phase(w, "after", "nearBodyPart", "lHand", "radius", 0.1f);
                JSONNode c = r["content"];

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, c["count"].AsInt);
                Assert.Equal(0, c["maxVertex"].AsInt);
            }
        }

        [Fact]
        public void SkinThePartEndsUpNextToIsInTheRegionAsDocumented()
        {
            // The AFTER half: a still torso vertex the hand lands next to is counted (the schema
            // says so: trust maxMovement, not count/meanMovement).
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0.52f, 1f, 0f), V(0f, 1.3f, 0f));
                Phase(w, "before");
                s.Hand.position = V(0.02f, 1.3f, 0f);
                s.Run.snappedSkinnedVertices = new[] { V(0.04f, 1.3f, 0f), V(0f, 1.3f, 0f) };
                JSONNode c = Phase(w, "after", "nearBodyPart", "lHand", "radius", 0.1f)["content"];

                Assert.Equal(2, c["count"].AsInt);
                Assert.Equal(0, c["maxVertex"].AsInt);
                Assert.True(c["maxMovement"].AsFloat > 0.5f, c.ToString(""));
            }
        }

        [Theory]
        [InlineData(0f)]
        [InlineData(-0.1f)]
        public void ARadiusThatIsNotAboveZeroIsRefused(float radius)
        {
            using (var w = new VamWorld())
            {
                Stage(w, V(0.52f, 1f, 0f));
                Phase(w, "before");
                JSONNode r = Phase(w, "after", "nearBodyPart", "lHand", "radius", radius);
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void ABEFOREFromARemovedAtomIsNeverPairedWithANewAtomOfTheSameName()
        {
            // A run that died between before and after left a snapshot; the Person was removed and
            // a new one added under the same uid. Its after must be "no before", not a delta
            // against the dead Person's mesh.
            using (var w = new VamWorld())
            {
                Stage(w, V(0f, 1f, 0f), V(0f, 1.5f, 0f));
                Phase(w, "before");
                Stage(w, V(0f, 1f, 0f), V(0f, 1.5f, 0f));   // a NEW atom object, same uid
                JSONNode r = Phase(w, "after");
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void ABEFOREDiesWithItsAtomEvenWhenVaMPoolsTheObject()
        {
            // VaM POOLS a removed Person: the next add can hand back the SAME object under the same
            // uid, so only the removal event can end the snapshot.
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0f, 1f, 0f), V(0f, 1.5f, 0f));
                w.Bridge.T_ObserveFrame();   // subscribes to VaM's events
                Phase(w, "before");
                w.Controller.RemoveAtom(s.Atom);
                w.Controller.Stub_Atoms["Person"] = s.Atom;   // pooled: the same object comes back
                JSONNode r = Phase(w, "after");
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void ASceneLoadEndsEveryPendingBEFORE()
        {
            using (var w = new VamWorld())
            {
                Stage(w, V(0f, 1f, 0f));
                w.Bridge.T_ObserveFrame();
                Phase(w, "before");
                w.Controller.onSceneLoadedHandlers();
                JSONNode r = Phase(w, "after");
                Assert.False(r["ok"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void ABEFOREDroppedWhileTheAFTERIsMeasuringPairsWithNothing()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0f, 1f, 0f));
                w.Bridge.T_ObserveFrame();
                Phase(w, "before");
                int before = w.Bridge.Stub_StartedCoroutines.Count;
                JSONNode pending = w.Bridge.T_MeshSnapOp(Args.Of("atom", "Person", "phase", "after"));
                Assert.True(VamMcpBridge.T_IsAsyncPending(pending));
                w.Controller.RemoveAtom(s.Atom);          // removed (and pooled) mid-measure
                w.Controller.Stub_Atoms["Person"] = s.Atom;
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[before]);
                JSONNode r = w.Bridge.LastReply;
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Contains("dropped while measuring", r["error"].Value + r.ToString(""));
            }
        }

        [Fact]
        public void ABEFOREWhoseAtomIsRemovedWhileItIsTakenIsNotStored()
        {
            // The before is stored only after the frames it takes. Stored whatever happened to the
            // atom in between, a removed atom would leave a snapshot its next instance under the same
            // name would pair with.
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0f, 1f, 0f));
                w.Bridge.T_ObserveFrame();
                int at = w.Bridge.Stub_StartedCoroutines.Count;
                JSONNode pending = w.Bridge.T_MeshSnapOp(Args.Of("atom", "Person", "phase", "before"));
                Assert.True(VamMcpBridge.T_IsAsyncPending(pending));
                w.Controller.RemoveAtom(s.Atom);          // removed while the snapshot is taken
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[at]);
                JSONNode r = w.Bridge.LastReply;
                Assert.False(r["ok"].AsBool, r.ToString(""));

                w.Controller.Stub_Atoms["Person"] = s.Atom;   // pooled, back under the same name
                Assert.Equal("bad_request", Phase(w, "after")["category"].Value);
            }
        }

        [Fact]
        public void ABEFOREWhoseAtomCameBackFromThePoolMidSnapshotIsNotStored()
        {
            // VaM pools a removed Person, so the SAME object can be back under the same uid before
            // the snapshot finishes; an identity check alone passes it.
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0f, 1f, 0f));
                w.Bridge.T_ObserveFrame();
                int at = w.Bridge.Stub_StartedCoroutines.Count;
                w.Bridge.T_MeshSnapOp(Args.Of("atom", "Person", "phase", "before"));
                w.Controller.RemoveAtom(s.Atom);
                w.Controller.Stub_Atoms["Person"] = s.Atom;   // back from the pool
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[at]);
                Assert.False(w.Bridge.LastReply["ok"].AsBool, w.Bridge.LastReply.ToString(""));
            }
        }

        [Fact]
        public void ABEFOREWhoseAtomWasReplacedByAnotherOfTheSameNameIsNotStored()
        {
            // Another Person holds the uid when the snapshot finishes, and no atom-removed event is
            // staged for the old one, so only the check that the uid still names the SAME atom can
            // refuse. The new Person must not inherit the old one's snapshot.
            using (var w = new VamWorld())
            {
                Stage(w, V(0f, 1f, 0f));
                w.Bridge.T_ObserveFrame();
                int at = w.Bridge.Stub_StartedCoroutines.Count;
                w.Bridge.T_MeshSnapOp(Args.Of("atom", "Person", "phase", "before"));
                w.Controller.Stub_Atoms["Person"] = new Atom { uid = "Person", type = "Person" };
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[at]);
                Assert.False(w.Bridge.LastReply["ok"].AsBool, w.Bridge.LastReply.ToString(""));
            }
        }

        [Fact]
        public void ABEFOREWhoseAtomWasRenamedMidSnapshotIsNotStored()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0f, 1f, 0f));
                w.Bridge.T_ObserveFrame();
                int at = w.Bridge.Stub_StartedCoroutines.Count;
                w.Bridge.T_MeshSnapOp(Args.Of("atom", "Person", "phase", "before"));
                w.Controller.Stub_Atoms.Remove("Person");
                s.Atom.uid = "Person#2";
                w.Controller.Stub_Atoms["Person#2"] = s.Atom;
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[at]);
                Assert.False(w.Bridge.LastReply["ok"].AsBool, w.Bridge.LastReply.ToString(""));
            }
        }

        [Fact]
        public void ANewBEFORETakenWhileAnAFTERIsMeasuringIsNotWhatItPairsWith()
        {
            // The after was accepted against snapshot A; before it finished, the atom was removed,
            // re-added and given a new before B. Pairing with B would compare two unrelated moments.
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0f, 1f, 0f));
                w.Bridge.T_ObserveFrame();
                Phase(w, "before");
                int at = w.Bridge.Stub_StartedCoroutines.Count;
                w.Bridge.T_MeshSnapOp(Args.Of("atom", "Person", "phase", "after"));
                w.Controller.RemoveAtom(s.Atom);
                w.Controller.Stub_Atoms["Person"] = s.Atom;
                Phase(w, "before");                       // snapshot B, completed first
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[at]);
                JSONNode r = w.Bridge.LastReply;
                Assert.False(r["ok"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void AFTERWithoutABEFOREIsAnErrorNotAZeroDelta()
        {
            using (var w = new VamWorld())
            {
                Stage(w, V(0f, 1f, 0f));
                Assert.Equal("bad_request", Phase(w, "after")["category"].Value);
            }
        }

        [Fact]
        public void AFTERClearsTheSnapshotSoASecondAfterIsAnError()
        {
            using (var w = new VamWorld())
            {
                Stage(w, V(0f, 1f, 0f));
                Phase(w, "before");
                Assert.True(Phase(w, "after")["ok"].AsBool);
                Assert.Equal("bad_request", Phase(w, "after")["category"].Value);
            }
        }

        [Fact]
        public void AChangedVertexCountIsIndeterminateNotADelta()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0f, 1f, 0f), V(0f, 2f, 0f));
                Phase(w, "before");
                s.Run.snappedSkinnedVertices = new[] { V(0f, 1f, 0f) };
                Assert.Equal("indeterminate", Phase(w, "after")["category"].Value);
            }
        }

        [Fact]
        public void NoSnapshotFromVaMIsIndeterminate()
        {
            using (var w = new VamWorld())
            {
                Stage(w, null);
                Assert.Equal("indeterminate", Phase(w, "before")["category"].Value);
            }
        }

        [Fact]
        public void ANonPersonIsAPreciseRefusal()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_Atoms["Cube"] = new Atom { uid = "Cube", type = "Cube" };
                var a = Args.Of("atom", "Cube", "phase", "before");
                Assert.Equal("not_found", w.Bridge.T_MeshSnapOp(a)["category"].Value);
            }
        }

        [Fact]
        public void ItIsReachableThroughDispatch()
        {
            using (var w = new VamWorld())
            {
                Stage(w, V(0f, 1f, 0f));
                var payload = new JSONClass();
                payload["tool"] = "mesh_delta";
                payload["arguments"] = Args.Of("atom", "Person", "phase", "before");
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_Dispatch(payload, "r1")));
            }
        }

        [Fact]
        public void AScaledBodyIsMeasuredInWorldMetres()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w, V(0f, 1f, 0f), V(0f, 1.2f, 0.1f));
                s.Hip.transform.localScale = V(2f, 2f, 2f);
                Assert.True(Phase(w, "before")["ok"].AsBool);
                s.Run.snappedSkinnedVertices = new[] { V(0f, 1f, 0f), V(0f, 1.2f, 0.12f) };
                JSONNode c = Phase(w, "after")["content"];
                Assert.Equal(0.02f, c["maxMovement"].AsFloat, 4);
            }
        }
    }
}
