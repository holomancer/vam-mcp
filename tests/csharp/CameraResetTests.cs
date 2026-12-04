// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// camera reset restores the view from just before THIS displacement, not a stale one.
// Found by the capture smoke review, 2026-11-16: EnsureViewSnapshot ran once per VaM session, so a
// user who moved the camera after any earlier camera op was yanked back to the first-ever view by
// every later reset -- including every default auto_reset call.

using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraResetTests
    {
        static JSONClass P(float x, float y, float z)
        {
            var p = new JSONClass();
            p["x"].AsFloat = x;
            p["y"].AsFloat = y;
            p["z"].AsFloat = z;
            return p;
        }

        static JSONClass Place(float x, float y, float z)
        {
            var a = new JSONClass();
            a["mode"] = "place";
            a["position"] = P(x, y, z);
            a["lookAt"] = P(0f, 1f, 0f);
            return a;
        }

        static JSONClass Reset()
        {
            var a = new JSONClass();
            a["mode"] = "reset";
            return a;
        }

        static Camera Stage(VamWorld w)
        {
            Camera cam = w.StageCameraRig();
            Transform rig = w.Controller.navigationRig;
            rig.Stub_OnPositionSet = v =>
            {
                cam.transform.position = cam.transform.position + (v - rig.position);
                return v;
            };
            return cam;
        }

        [Fact]
        public void AResetReturnsToTheViewTheUserHadBeforeTHISMoveNotTheFirstEver()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                cam.transform.position = new Vector3(0.4f, 1.5f, -2f);
                w.Bridge.T_CameraOp(Place(3f, 1f, 3f));
                w.Bridge.T_CameraOp(Reset());

                // The user flies somewhere else; then an agent moves the camera and resets.
                Vector3 users = new Vector3(-1f, 1.7f, 2f);
                cam.transform.position = users;
                w.Bridge.T_CameraOp(Place(3f, 1f, 3f));
                Assert.True((cam.transform.position - users).magnitude > 0.1f);
                JSONNode r = w.Bridge.T_CameraOp(Reset());

                Assert.True(r["content"]["restored"].AsBool, r.ToString(""));
                Assert.True((cam.transform.position - users).magnitude < 0.01f,
                    "reset went to a stale view, " + (cam.transform.position - users).magnitude
                    + " m from where the user had the camera");
            }
        }

        [Fact]
        public void TwoMovesBeforeAResetStillReturnToTheViewBeforeTheFIRSTOfThem()
        {
            // The reason the snapshot is taken once per displacement: re-snapshotting on the second
            // move would capture our own placement and make reset a no-op.
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                Vector3 users = new Vector3(0.4f, 1.5f, -2f);
                cam.transform.position = users;
                w.Bridge.T_CameraOp(Place(3f, 1f, 3f));
                w.Bridge.T_CameraOp(Place(-3f, 1f, 3f));
                w.Bridge.T_CameraOp(Reset());

                Assert.True((cam.transform.position - users).magnitude < 0.01f);
            }
        }

        [Fact]
        public void ASecondResetWithNoMoveInBetweenSaysThereIsNothingToRestore()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                cam.transform.position = new Vector3(0.4f, 1.5f, -2f);
                w.Bridge.T_CameraOp(Place(3f, 1f, 3f));
                w.Bridge.T_CameraOp(Reset());
                JSONNode r = w.Bridge.T_CameraOp(Reset());
                Assert.False(r["content"]["restored"].AsBool, r.ToString(""));
                Assert.Contains("nothing to restore", r["content"]["reason"].Value);
            }
        }

        [Fact]
        public void AUserWhoFliesAfterAnUnresetMoveIsRestoredToWhereTheyFlew()
        {
            // auto_reset=false keeps the snapshot (to screenshot what was framed). If the user then
            // flies the camera, the old snapshot is not their view any more: the next move must
            // take a new one, so the reset after it lands where the user had flown.
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                cam.transform.position = new Vector3(0.4f, 1.5f, -2f);
                w.Bridge.T_CameraOp(Place(3f, 1f, 3f));          // no reset
                Transform rig = w.Controller.navigationRig;
                rig.position = rig.position + new Vector3(-4f, 0f, 1f);   // the user flies
                Vector3 users = cam.transform.position;
                w.Bridge.T_CameraOp(Place(-3f, 1f, 3f));
                w.Bridge.T_CameraOp(Reset());
                Assert.True((cam.transform.position - users).magnitude < 0.01f,
                    (cam.transform.position - users).magnitude + " m from where the user flew");
            }
        }

        [Fact]
        public void AResetThatCannotReachTheViewKeepsTheSnapshotAndSaysSo()
        {
            using (var w = new VamWorld())
            {
                Camera cam = w.StageCameraRig();
                Transform rig = w.Controller.navigationRig;
                rig.Stub_OnPositionSet = v =>
                {
                    cam.transform.position = cam.transform.position + (v - rig.position);
                    return v;
                };
                cam.transform.position = new Vector3(0.4f, 1.5f, -2f);
                w.Bridge.T_CameraOp(Place(3f, 1f, 3f));
                rig.Stub_OnPositionSet = v => rig.position;   // the rig is held: nothing moves
                JSONNode r = w.Bridge.T_CameraOp(Reset());
                Assert.False(r["content"]["restored"].AsBool, r.ToString(""));
                Assert.True(w.Bridge.T_ViewSnapshotTaken);
            }
        }

        [Fact]
        public void APartResetIsNotMistakenForTheUserTakingOver()
        {
            // Final review 2026-11-18: a reset that moved the rig but fell short kept the snapshot
            // without noting where it left the rig. The next move then read the rig's movement as
            // the USER flying, snapshotted our half-way view, and the reset after it never came
            // back to the user's.
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                Transform rig = w.Controller.navigationRig;
                Vector3 users = new Vector3(0.4f, 1.5f, -2f);
                cam.transform.position = users;
                w.Bridge.T_CameraOp(Place(3f, 1f, 3f));

                rig.Stub_OnPositionSet = v =>   // the rig only goes half way each time
                {
                    Vector3 half = rig.position + (v - rig.position) * 0.5f;
                    cam.transform.position = cam.transform.position + (half - rig.position);
                    return half;
                };
                JSONNode partial = w.Bridge.T_CameraOp(Reset());
                Assert.False(partial["content"]["restored"].AsBool, partial.ToString(""));

                rig.Stub_OnPositionSet = v =>   // the rig follows again
                {
                    cam.transform.position = cam.transform.position + (v - rig.position);
                    return v;
                };
                w.Bridge.T_CameraOp(Place(-3f, 1f, 3f));
                JSONNode r = w.Bridge.T_CameraOp(Reset());

                Assert.True(r["content"]["restored"].AsBool, r.ToString(""));
                Assert.True((cam.transform.position - users).magnitude < 0.01f,
                    (cam.transform.position - users).magnitude + " m from the user's view");
            }
        }

        [Fact]
        public void AnOpRefusedBeforeMovingFollowedByAResetLeavesTheCameraAlone()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Stage(w);
                Vector3 users = new Vector3(0.4f, 1.5f, -2f);
                cam.transform.position = users;
                var bad = new JSONClass();
                bad["mode"] = "place";   // no position: refused before anything moves
                w.Bridge.T_CameraOp(bad);
                JSONNode r = w.Bridge.T_CameraOp(Reset());
                Assert.False(r["content"]["restored"].AsBool, r.ToString(""));
                Assert.True((cam.transform.position - users).magnitude < 1e-6f);
            }
        }
    }
}
