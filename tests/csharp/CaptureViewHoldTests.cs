// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// A capture shows the view it placed. Another script (a plugin that keeps the room's floor level,
// say) can move the navigation rig in the same frame, after the placement and before the frame
// renders, so the capture holds its view in Camera.onPreCull, which runs last.
using System;
using System.Collections;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CaptureViewHoldTests
    {
        static JSONClass P(float x, float y, float z)
        {
            var p = new JSONClass();
            p["x"].AsFloat = x; p["y"].AsFloat = y; p["z"].AsFloat = z;
            return p;
        }

        static JSONClass Place(string path)
        {
            var a = new JSONClass();
            a["mode"] = "place";
            a["position"] = P(0f, 6f, -4f);
            a["lookAt"] = P(0f, 6f, 0f);
            a["path"] = path;
            return a;
        }

        static JSONClass FrontAndBack(string path)
        {
            var a = new JSONClass();
            a["mode"] = "view-set";
            var keys = new JSONArray();
            keys.Add(P(0f, 5f, 0f));
            keys.Add(P(0f, 7f, 0f));
            a["keyPoints"] = keys;
            var angles = new JSONArray();
            angles.Add(new JSONData("front"));
            angles.Add(new JSONData("back"));
            a["angles"] = angles;
            a["path"] = path;
            return a;
        }

        // In VaM the camera is a child of navigationRig, so it moves with it.
        static Camera RidingCamera(VamWorld w)
        {
            Camera cam = w.StageCameraRig();
            cam.enabled = true;
            Transform rig = w.Controller.navigationRig;
            rig.Stub_OnPositionSet = v =>
            {
                cam.transform.position = cam.transform.position + (v - rig.position);
                return v;
            };
            return cam;
        }

        // Runs the capture frame by frame: our coroutine, then the other script, then the render.
        // Returns where the camera was, and which way it faced, when each frame rendered.
        static List<KeyValuePair<Vector3, Quaternion>> Drive(VamWorld w, Camera cam, JSONClass args,
                                                          Action otherScript,
                                                          List<KeyValuePair<Vector3, Quaternion>> placed)
        {
            var rendered = new List<KeyValuePair<Vector3, Quaternion>>();
            JSONNode immediate = w.Bridge.T_CameraOp(args);
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
            IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
            for (int i = 0; i < 1000 && routine.MoveNext(); i++)
            {
                Time.frameCount++;
                if (!(routine.Current is WaitForEndOfFrame)) continue;
                placed.Add(new KeyValuePair<Vector3, Quaternion>(cam.transform.position,
                                                                 cam.transform.rotation));
                otherScript();
                Camera.Stub_RenderEnabled(cam);
                rendered.Add(new KeyValuePair<Vector3, Quaternion>(cam.transform.position,
                                                                cam.transform.rotation));
            }
            Assert.True(w.Bridge.LastReply["ok"].AsBool, w.Bridge.LastReply.ToString(""));
            return rendered;
        }

        [Theory]
        [InlineData(false)]
        [InlineData(true)]
        public void A_capture_shows_the_view_it_placed_when_another_script_moves_the_rig(bool viewSet)
        {
            using (var w = new VamWorld())
            {
                Camera cam = RidingCamera(w);
                Transform rig = w.Controller.navigationRig;
                string path = w.SavesPath("hold.jpg");
                var placed = new List<KeyValuePair<Vector3, Quaternion>>();

                var rendered = Drive(w, cam, viewSet ? FrontAndBack(path) : Place(path), () =>
                {
                    rig.position = rig.position + new Vector3(0f, -4.5f, 0f);
                    cam.transform.rotation = new Quaternion(0f, 0f, 1f, 0f);   // upside down
                }, placed);

                Assert.Equal(viewSet ? 2 : 1, rendered.Count);
                for (int i = 0; i < rendered.Count; i++)
                {
                    Assert.True((rendered[i].Key - placed[i].Key).magnitude < 0.001f,
                        "frame " + i + " rendered " + (rendered[i].Key - placed[i].Key).magnitude + " m off");
                    Quaternion now = rendered[i].Value, then = placed[i].Value;
                    Assert.True(now.x == then.x && now.y == then.y && now.z == then.z && now.w == then.w,
                                "frame " + i + " was turned away");
                }
            }
        }

        [Fact]
        public void Only_the_users_camera_is_held()
        {
            using (var w = new VamWorld())
            {
                Camera cam = RidingCamera(w);
                Transform rig = w.Controller.navigationRig;
                var other = new Camera { enabled = true };
                Vector3 rigWhenOtherRendered = new Vector3();
                Vector3 rigAfterTheMove = new Vector3();

                Drive(w, cam, Place(w.SavesPath("o.jpg")), () =>
                {
                    rig.position = rig.position + new Vector3(0f, -4.5f, 0f);
                    rigAfterTheMove = rig.position;
                    Camera.Stub_RenderEnabled(other);
                    rigWhenOtherRendered = rig.position;
                }, new List<KeyValuePair<Vector3, Quaternion>>());

                Assert.True((rigWhenOtherRendered - rigAfterTheMove).magnitude < 0.001f);
            }
        }

        [Theory]
        [InlineData(false)]
        [InlineData(true)]
        public void The_view_is_let_go_when_the_capture_ends(bool stoppedByAReset)
        {
            using (var w = new VamWorld())
            {
                RidingCamera(w);
                w.Bridge.T_CameraOp(FrontAndBack(w.SavesPath("e.jpg")));
                IEnumerator routine = w.Bridge.Stub_StartedCoroutines[0];
                Coro.Step(routine, 1);
                Assert.NotNull(Camera.onPreCull);
                if (stoppedByAReset)
                {
                    var reset = new JSONClass();
                    reset["mode"] = "reset";
                    w.Bridge.T_CameraOp(reset);
                }
                Coro.RunToCompletion(routine);

                Assert.Null(Camera.onPreCull);
            }
        }
    }
}
