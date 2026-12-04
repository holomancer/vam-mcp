// P4-21 camera mode=get: READ the current camera pose.
//
// THE GAP. Every camera mode WROTE; none read. A human can pick a far better diagnostic angle than
// any generated grid, and without a read there was no way to CAPTURE the one they had set -- the
// reporting session got at it through a reflective MonitorCenterCamera.transform.position, which is
// fragile and non-obvious.
//
// AND A WORLD POSE IS NOT THE USEFUL ANSWER. It does not reproduce across scenes, and it does not
// survive the subject being RESCALED -- a failure this project has already measured (a scale-4.94
// Person breaks any framing keyed to ~1.7m). So `subject` reports azimuth/elevation plus distance
// in multiples of the subject's MEASURED height, which is the term that transfers.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraGetTests
    {
        static void StageCamera(VamWorld w, Vector3 pos)
        {
            w.Controller.MonitorCenterCamera = new Camera { fieldOfView = 35f };
            w.Controller.MonitorCenterCamera.transform.position = pos;
        }

        static Atom StageSubject(VamWorld w, string uid, float footY, float headY, float x, float z)
        {
            var atom = new Atom { uid = uid, type = "Person" };
            atom.linkableRigidbodies = new[]
            {
                new Rigidbody { name = "foot", position = new Vector3(x, footY, z) },
                new Rigidbody { name = "head", position = new Vector3(x, headY, z) },
            };
            w.Controller.Stub_Atoms[uid] = atom;
            return atom;
        }

        [Fact]
        public void ItREADSThePoseWithoutMovingAnything()
        {
            using (var w = new VamWorld())
            {
                StageCamera(w, new Vector3(1f, 2f, 3f));

                JSONNode r = w.Bridge.T_CameraOp(Args.Of("mode", "get"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal("1", c["position"]["x"].Value);
                Assert.Equal("2", c["position"]["y"].Value);
                Assert.Equal("3", c["position"]["z"].Value);
                Assert.Equal("35", c["fov"].Value);
                // A read must not move the camera it is reading.
                Assert.Equal(1f, w.Controller.MonitorCenterCamera.transform.position.x);
            }
        }

        [Fact]
        public void SUBJECTRELATIVEReportsDistanceInSUBJECTHEIGHTSNotJustMetres()
        {
            // THE REPRODUCIBLE TERM. A 2m-tall subject viewed from 4m away is "2 heights back";
            // that transfers to a subject of any size, and metres do not.
            using (var w = new VamWorld())
            {
                StageSubject(w, "Person", 0f, 2f, 0f, 0f);       // 2m tall, centred on the origin
                StageCamera(w, new Vector3(0f, 1f, 4f));          // 4m away on +Z, at mid-height

                JSONNode c = w.Bridge.T_CameraOp(
                    Args.Of("mode", "get", "subject", "Person"))["content"]["subjectRelative"];

                Assert.Equal("2", c["subjectHeightM"].Value);
                Assert.Equal("4", c["distanceM"].Value);
                Assert.Equal("2", c["distanceInHeights"].Value);
            }
        }

        [Fact]
        public void TheSAMEShotOnARESCALEDSubjectGivesTheSameDistanceInHEIGHTS()
        {
            // The property the whole feature exists for, asserted as a comparison rather than
            // asserted about one scene: a 2m subject at 4m and a 4m subject at 8m are the SAME shot,
            // and only the height-relative number says so.
            using (var small = new VamWorld())
            {
                StageSubject(small, "P", 0f, 2f, 0f, 0f);
                StageCamera(small, new Vector3(0f, 1f, 4f));
                JSONNode a = small.Bridge.T_CameraOp(
                    Args.Of("mode", "get", "subject", "P"))["content"]["subjectRelative"];

                using (var big = new VamWorld())
                {
                    StageSubject(big, "P", 0f, 4f, 0f, 0f);
                    StageCamera(big, new Vector3(0f, 2f, 8f));
                    JSONNode b = big.Bridge.T_CameraOp(
                        Args.Of("mode", "get", "subject", "P"))["content"]["subjectRelative"];

                    Assert.NotEqual(a["distanceM"].Value, b["distanceM"].Value);      // metres differ
                    Assert.Equal(a["distanceInHeights"].Value, b["distanceInHeights"].Value);
                    Assert.Equal(a["azimuthDeg"].Value, b["azimuthDeg"].Value);
                }
            }
        }

        [Fact]
        public void AZIMUTHAndELEVATIONFollowTheStatedConvention()
        {
            // An unlabelled angle convention is a coin flip, so the reply states it and this pins it:
            // azimuth 0 = world +Z, increasing toward +X; elevation signed from the horizontal.
            using (var w = new VamWorld())
            {
                StageSubject(w, "P", 0f, 2f, 0f, 0f);
                StageCamera(w, new Vector3(4f, 1f, 0f));          // due +X, level with the centre

                JSONNode c = w.Bridge.T_CameraOp(
                    Args.Of("mode", "get", "subject", "P"))["content"]["subjectRelative"];

                Assert.Equal("90", c["azimuthDeg"].Value);        // +X is 90 deg from +Z
                Assert.Equal("0", c["elevationDeg"].Value);       // level
                Assert.Contains("azimuth 0 = world +Z", c["convention"].Value);
            }
        }

        [Fact]
        public void ELEVATIONIsSIGNEDSoAboveAndBelowAreDistinguishable()
        {
            using (var w = new VamWorld())
            {
                StageSubject(w, "P", 0f, 2f, 0f, 0f);
                StageCamera(w, new Vector3(0f, 5f, 4f));          // above the centre (which is y=1)

                JSONNode c = w.Bridge.T_CameraOp(
                    Args.Of("mode", "get", "subject", "P"))["content"]["subjectRelative"];

                float elev = float.Parse(c["elevationDeg"].Value,
                                         System.Globalization.CultureInfo.InvariantCulture);
                Assert.InRange(elev, 44f, 46f);                   // +4 up, +4 back => ~45 deg
            }
        }

        [Fact]
        public void TheSubjectHeightIsMEASUREDNotAssumed()
        {
            // Assuming ~1.7m is the exact bug this is meant to avoid. An 8m Person must report 8m.
            using (var w = new VamWorld())
            {
                StageSubject(w, "Giant", 0f, 8f, 0f, 0f);
                StageCamera(w, new Vector3(0f, 4f, 8f));

                JSONNode c = w.Bridge.T_CameraOp(
                    Args.Of("mode", "get", "subject", "Giant"))["content"]["subjectRelative"];

                Assert.Equal("8", c["subjectHeightM"].Value);
                Assert.Equal("1", c["distanceInHeights"].Value);
            }
        }

        [Fact]
        public void AnUNMEASURABLESubjectFAILSRatherThanInventingAHeight()
        {
            // A prop has no linkable bodies. Reporting a made-up height would produce a
            // subject-relative pose that silently does not reproduce.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_Atoms["Cube"] = new Atom { uid = "Cube", type = "Cube" };
                StageCamera(w, new Vector3(0f, 1f, 4f));

                JSONNode r = w.Bridge.T_CameraOp(Args.Of("mode", "get", "subject", "Cube"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("no body parts to measure", r["error"].Value);
                // The WORLD pose still travels with the error -- it was valid and is still useful.
                Assert.Equal("4", r["content"]["position"]["z"].Value);
            }
        }

        [Fact]
        public void AMissingSubjectIsNOTFOUNDAndKeepsTheWorldPose()
        {
            using (var w = new VamWorld())
            {
                StageCamera(w, new Vector3(0f, 1f, 4f));

                JSONNode r = w.Bridge.T_CameraOp(Args.Of("mode", "get", "subject", "Ghost"));

                Assert.Equal("not_found", r["category"].Value);
                Assert.Equal("4", r["content"]["position"]["z"].Value);
            }
        }

        [Fact]
        public void WithoutASubjectItIsJustTheWorldPose()
        {
            using (var w = new VamWorld())
            {
                StageCamera(w, new Vector3(0f, 1f, 4f));

                JSONNode c = w.Bridge.T_CameraOp(Args.Of("mode", "get"))["content"];

                Assert.Equal(0, c["subjectRelative"].Count);
            }
        }
    }
}
