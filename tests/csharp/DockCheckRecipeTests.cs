// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 F13: vamctl `live-dock-check` (three orthogonal views of a contact point -- top-down plus two
// sides -- stitched into one image) is ONE view-set call. A profile alone hid a lateral miss live
// (field note "single-angle verification trap"), so the top-down view is the point of the recipe.
// docs/recipes/dock-check.md documents the call; this test runs exactly that call.
using System.IO;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class DockCheckRecipeTests
    {
        // The recipe, as docs/recipes/dock-check.md writes it (its path: tests/test_recipe_paths.py
        // runs that through the hub's capture guard, G-040 finding 5).
        static JSONClass Recipe(string path)
        {
            var a = new JSONClass();
            a["mode"] = "view-set";
            a["lookAt"] = CameraSubjectTests.P(0.1f, 1.0f, 0.2f);
            var keys = new JSONArray();   // score the contact point itself
            keys.Add(CameraSubjectTests.P(0.1f, 1.0f, 0.2f));
            a["keyPoints"] = keys;
            var subjects = new JSONArray();
            subjects.Add(new JSONData("Girl"));
            subjects.Add(new JSONData("Guy"));
            a["subjects"] = subjects;
            var angles = new JSONArray();
            angles.Add(new JSONData("0/89"));
            angles.Add(new JSONData("90/7"));
            angles.Add(new JSONData("0/7"));
            a["angles"] = angles;
            a["distance"].AsFloat = 0.4f;
            a["path"] = path;
            a["includeUi"] = "false";
            return a;
        }

        [Fact]
        public void The_dock_check_is_one_view_set_of_three_orthogonal_views_in_one_strip()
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
                CameraSubjectTests.StagePerson(w, "Girl", 1f);
                CameraSubjectTests.StagePerson(w, "Guy", 1f);
                var at = new System.Collections.Generic.List<Vector3>();
                int lastFrame = -1;
                Texture2D.Stub_OnReadPixels = () =>
                {
                    if (Time.frameCount == lastFrame) return;
                    lastFrame = Time.frameCount;
                    at.Add(cam.transform.position);
                };
                try
                {
                    JSONNode immediate = w.Bridge.T_CameraOp(Recipe(w.SavesPath("screenshots/dock/check.jpg")));
                    Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
                    Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                    JSONNode r = w.Bridge.LastReply;
                    Assert.True(r["ok"].AsBool, r.ToString(""));
                    JSONNode c = r["content"];
                    Assert.Equal(3, c["angles"].Count);
                    float[] yaws = { 0f, 90f, 0f }, pitches = { 89f, 7f, 7f };
                    for (int i = 0; i < 3; i++)
                    {
                        Assert.Equal(yaws[i], c["angles"][i]["yaw"].AsFloat, 3);
                        Assert.Equal(pitches[i], c["angles"][i]["pitch"].AsFloat, 3);
                        Assert.Equal(0.4f, c["angles"][i]["distance"].AsFloat, 4);
                    }
                    Assert.Equal(3 * c["frameW"].AsInt, c["w"].AsInt);   // one strip of three
                    Assert.True(File.Exists(w.SavesPath("screenshots/dock/check_0_89.jpg")));
                    Assert.True(File.Exists(w.SavesPath("screenshots/dock/check_90_7.jpg")));
                    Assert.True(File.Exists(w.SavesPath("screenshots/dock/check_0_7.jpg")));
                    // Top-down: straight above the point, 0.4 m up (sin 89 deg).
                    Assert.Equal(3, at.Count);
                    Assert.Equal(1.0f + 0.4f * Mathf.Sin(89f * Mathf.Deg2Rad), at[0].y, 3);
                    Assert.Equal(0.1f, at[0].x, 2);
                    // The +X side and the +Z side.
                    Assert.True(at[1].x > 0.45f && Mathf.Abs(at[1].z - 0.2f) < 0.01f);
                    Assert.True(at[2].z > 0.55f && Mathf.Abs(at[2].x - 0.1f) < 0.01f);
                }
                finally { Texture2D.Stub_OnReadPixels = null; }
            }
        }
    }
}
