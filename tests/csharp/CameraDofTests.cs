// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 F7: depth of field. The reference engine wrote SuperController.focusDistance AND the monitor
// camera's ImageEffects DepthOfField. IL: focusDistance is read by SetMonitorRigPositionOffset (the
// HUD view offset) and by ProcessMouseControl (the mouse-orbit pivot), so writing it moves the user's
// view and changes how their mouse orbits. Only the DepthOfField component is written here, and no VaM
// code outside the ImageEffects namespace references that component: it is the user's post-FX, so a
// missing or disabled one is refused, never switched on.
using SimpleJSON;
using UnityEngine;
using UnityStandardAssets.ImageEffects;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraDofTests
    {
        static DepthOfField StageDof(Camera cam, bool enabled = true)
        {
            var dof = new DepthOfField { enabled = enabled, focalLength = 10f, aperture = 0.5f };
            dof.focalTransform = new Transform();
            cam.gameObject.Stub_AddComponent(dof);
            return dof;
        }

        // The camera follows the rig, as in VaM, so the placed distance is real.
        static Camera Rig(VamWorld w)
        {
            Camera cam = w.StageCameraRig();
            Transform rig = w.Controller.navigationRig;
            rig.Stub_OnPositionSet = v =>
            {
                cam.transform.position = cam.transform.position + (v - rig.position);
                return v;
            };
            // The camera's forward is where the bridge last pointed it (the stub's LookRotation
            // records it), so the focal DEPTH along the view can be checked.
            cam.transform.Stub_Axes = i => i == 2 ? Quaternion.Stub_LastLookForward.normalized
                : (i == 0 ? new Vector3(1f, 0f, 0f) : new Vector3(0f, 1f, 0f));
            return cam;
        }

        static JSONClass Orbit(float dist)
        {
            var a = new JSONClass();
            a["mode"] = "orbit";
            a["subject"] = "Girl";
            a["distance"].AsFloat = dist;
            a["dof"] = "true";
            return a;
        }

        static float Depth(Camera cam, Vector3 p)
        {
            return Vector3.Dot(p - cam.transform.position, cam.transform.forward);
        }

        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        [Fact]
        public void Dof_focuses_the_component_on_her_head_and_never_touches_focusDistance()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                DepthOfField dof = StageDof(cam);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                w.Controller.focusDistance = 1.75f;
                JSONClass a = Orbit(3f);
                a["aperture"].AsFloat = 0.6f;
                float rigX = w.Controller.MonitorRig.localPosition.x;
                JSONNode c = Ok(w, a);
                // The head (y 1.6) is above the aim (the parts' box centre, y 0.825), so the
                // straight line is longer than the depth ALONG the view, which is the orbit's 3 m
                // (IL: DepthOfField.FocalDistance01 places the plane along the camera's forward).
                Assert.Equal(3f, dof.focalLength, 3);
                Assert.Null(dof.focalTransform);
                Assert.Equal(0.6f, dof.aperture, 4);
                Assert.Equal(1.75f, w.Controller.focusDistance, 6);
                Assert.Equal(rigX, w.Controller.MonitorRig.localPosition.x, 6);
                Assert.Equal("head", c["dof"]["focus"].Value);
                Assert.Equal(3f, c["dof"]["focalLength"].AsFloat, 3);
                Assert.Equal(0.6f, c["dof"]["aperture"].AsFloat, 4);
            }
        }

        [Fact]
        public void Without_a_subject_head_the_focus_is_the_aim()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                DepthOfField dof = StageDof(cam);
                var a = new JSONClass();
                a["mode"] = "place";
                a["position"] = CameraSubjectTests.P(0f, 1f, 2f);
                a["lookAt"] = CameraSubjectTests.P(0f, 1f, 0f);
                a["dof"] = "true";
                JSONNode c = Ok(w, a);
                Assert.Equal(2f, dof.focalLength, 3);
                Assert.Equal("lookAt", c["dof"]["focus"].Value);
                Assert.False(c["dof"]["aperture"] is JSONData, "aperture untouched");
                Assert.Equal(0.5f, dof.aperture, 4);
            }
        }

        [Fact]
        public void A_part_focus_focuses_on_that_part()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                DepthOfField dof = StageDof(cam);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.Frame("Girl");
                a["bodyPart"] = "hip";
                a["dof"] = "true";
                JSONNode c = Ok(w, a);
                Assert.Equal("hip", c["dof"]["focus"].Value);
                Assert.Equal(Depth(cam, new Vector3(0f, 1f, 0f)), dof.focalLength, 3);
            }
        }

        [Theory]
        [InlineData(false)]
        [InlineData(true)]
        public void A_missing_or_disabled_component_is_refused_before_anything_moves(bool present)
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                if (present) StageDof(cam, enabled: false);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONNode r = w.Bridge.T_CameraOp(Orbit(3f));
                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("depth of field", r["error"].Value);
                Assert.Equal(0f, cam.transform.position.z, 4);
                Assert.False(w.Bridge.T_ViewSnapshotTaken);
            }
        }

        [Theory]
        [InlineData("-1")]
        [InlineData("1")]
        [InlineData("12")]
        [InlineData("NaN")]
        public void An_aperture_outside_0_to_0_99_is_refused(string aperture)
        {
            using (var w = new VamWorld())
            {
                StageDof(Rig(w));
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = Orbit(3f);
                a["aperture"] = aperture;
                JSONNode r = w.Bridge.T_CameraOp(a);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void Aperture_without_dof_is_refused()
        {
            using (var w = new VamWorld())
            {
                StageDof(Rig(w));
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = Orbit(3f);
                a.Remove("dof");
                a["aperture"].AsFloat = 0.5f;
                JSONNode r = w.Bridge.T_CameraOp(a);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("dof", r["error"].Value);
            }
        }

        [Fact]
        public void Reset_puts_the_users_focus_back()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                DepthOfField dof = StageDof(cam);
                Transform theirs = dof.focalTransform;
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = Orbit(3f);
                a["aperture"].AsFloat = 0.8f;
                Ok(w, a);
                var reset = new JSONClass();
                reset["mode"] = "reset";
                JSONNode c = Ok(w, reset);
                Assert.True(c["dofRestored"].AsBool, c.ToString(""));
                Assert.Equal(10f, dof.focalLength, 4);
                Assert.Equal(0.5f, dof.aperture, 4);
                Assert.Same(theirs, dof.focalTransform);
            }
        }

        [Fact]
        public void A_focus_the_user_changed_since_is_left_alone()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                DepthOfField dof = StageDof(cam);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Ok(w, Orbit(3f));
                dof.focalLength = 7.5f;   // the user turned VaM's focus
                var reset = new JSONClass();
                reset["mode"] = "reset";
                JSONNode c = Ok(w, reset);
                Assert.False(c["dofRestored"].AsBool);
                Assert.Equal(7.5f, dof.focalLength, 4);
            }
        }

        [Fact]
        public void Two_dof_moves_restore_the_first_snapshot()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                DepthOfField dof = StageDof(cam);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Ok(w, Orbit(3f));
                Ok(w, Orbit(5f));
                var reset = new JSONClass();
                reset["mode"] = "reset";
                Ok(w, reset);
                Assert.Equal(10f, dof.focalLength, 4);
            }
        }

        [Fact]
        public void A_view_set_focuses_each_angle()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                DepthOfField dof = StageDof(cam);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = CameraSubjectTests.ViewSet("Girl", "front", "right");
                a["dof"] = "true";
                JSONNode c = Ok(w, a);
                Assert.True(c["angles"][1]["dof"]["focalLength"].AsFloat > 0f, c.ToString(""));
                Assert.Equal(Depth(cam, new Vector3(0f, 1.6f, 0f)), dof.focalLength, 3);
            }
        }

        [Fact]
        public void Without_dof_the_component_is_untouched()
        {
            using (var w = new VamWorld())
            {
                Camera cam = Rig(w);
                DepthOfField dof = StageDof(cam);
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                JSONClass a = Orbit(3f);
                a.Remove("dof");
                JSONNode c = Ok(w, a);
                Assert.Equal(10f, dof.focalLength, 4);
                Assert.False(c["dof"] is JSONClass);
            }
        }
    }
}
