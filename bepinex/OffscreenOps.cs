// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// zoom_shot: a zoomed shot from the USER's viewpoint, WITHOUT moving the user's camera.
//
// WHY: contact is best checked from the viewpoint the user is looking from, zoomed in. Orbit cameras
// can land inside bodies (the spring-arm clamps inside an 8 m scaled body), and moving the main
// camera moves the user's view.
//
// MECHANISM = VaM's OWN screenshot path. VaM never calls Camera.Render() to take a screenshot
// (SuperController.ProcessSaveScreenshot / ProcessHiResScreenshot): it ENABLES its screenshot camera
// so that camera renders in the NORMAL pipeline into its targetTexture, then reads that texture. A
// manual Render() drops Person skin (a black silhouette), so this op borrows hiResScreenshotCamera
// and does what VaM does: place it where the user's camera is (at VaM's menu-closed rig, as
// screenshots render), aim it at the target, narrow the field of view, let it render, read its
// texture at end of frame -- and put every property it touched back, in a finally.
//
// SKIN-BLANK GUARD: the op refuses rather than touch the main camera. If the centre of the frame is
// near-black while the rest is not, the render lost the skin: the op refuses with the luminance
// evidence and says to use vam_core_capture mode view. Residual: a subject in black clothing
// against a bright background can trip it. It also refuses a wholly black frame, and a frame whose
// camera was aimed more than half the field of view away from the target.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using System.IO;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        const float DefaultZoomFov = 15f;
        const int DefaultZoomSize = 768;
        const int DefaultZoomSettle = 2;
        // The acceptance harness's black-frame threshold (12/255); "lit" is twice it.
        const float BlankLuminance = 12f / 255f;
        const float LitLuminance = 24f / 255f;

        /// <summary>
        /// Claim the single capture lane, or refuse while a capture holds it. SHARED by every capture
        /// (screenshot, save_look, zoom_shot, the view-set captures): two captures interleaving
        /// RenderTexture.active, or two UI hides, corrupt each other -- and a lane check with two
        /// copies is one that drifts. A lane held for CaptureBusyMaxMs is taken as stuck and
        /// reclaimed: that capture's request is answered as abandoned (its coroutine is not stopped), and
        /// other deferred ops are left alone.
        /// </summary>
        JSONNode TryClaimCaptureLane()
        {
            if (_captureBusy)
            {
                if (!CaptureLaneStuck())
                    return Err("queue_full", "a capture is already in flight; retry when it completes");
                ReclaimCaptureLane();
            }
            _captureBusy = true;
            _captureBusyStartMs = Environment.TickCount;
            return null;
        }

        bool CaptureLaneStuck()
        {
            int heldMs = Environment.TickCount - _captureBusyStartMs;
            return _captureBusy && heldMs >= CaptureBusyMaxMs;   // negative when TickCount wrapped
        }

        void ReclaimCaptureLane()
        {
            int heldMs = Environment.TickCount - _captureBusyStartMs;
            Logger.LogError("[vam-mcp] capture lane stuck for " + heldMs
                            + "ms; reclaiming it. The previous capture coroutine never completed.");
            if (_captureReply != null)
                Abandon(_captureReply, "capture lane reclaimed after " + heldMs + "ms");
            _captureReply = null;
            _captureBusy = false;
            _viewSetCapturing = false;
        }

        JSONNode ZoomShotOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string path = args["path"].Value;
            if (string.IsNullOrEmpty(path)) return Err("bad_request", "requires a 'path'");
            string full = ResolveUnderSaves(path);
            if (full == null)
                return Err("permission_denied",
                    "path escapes Saves/: '" + path + "'. Write under Saves/.");

            Vector3 target;
            Rigidbody body;
            JSONNode error;
            if (!ResolvePoint(args["target"], out target, out body, out error)) return error;

            Camera main = sc.MonitorCenterCamera;
            if (main == null)
                return Err("indeterminate", "no view camera to shoot from.");
            Camera cam = sc.hiResScreenshotCamera ?? sc.screenshotCamera;
            if (cam == null)
                return Err("indeterminate",
                    "VaM's screenshot camera is not available, so there is no in-pipeline "
                    + "camera to borrow. Use vam_core_capture mode view.");

            float fov = args["fov"] != null && args["fov"].Value != "" ? args["fov"].AsFloat
                : DefaultZoomFov;
            // The camera's range (CameraOps MinFovDeg/MaxFovDeg). The hub's schema refuses
            // anything outside it before it gets here.
            if (!(fov >= MinFovDeg && fov <= MaxFovDeg)) fov = DefaultZoomFov;
            int size = args["size"] != null && args["size"].Value != "" ? args["size"].AsInt
                : DefaultZoomSize;
            if (size < 64 || size > 2048) size = DefaultZoomSize;
            int settle = args["settle"] != null && args["settle"].Value != "" ? args["settle"].AsInt
                : DefaultZoomSettle;
            if (settle < 1) settle = 1;   // it must render at least one frame
            if (settle > 30) settle = 30;
            int quality = args["quality"] != null && args["quality"].Value != ""
                ? args["quality"].AsInt : 85;
            if (quality < 1 || quality > 100) quality = 85;

            JSONNode busy = TryClaimCaptureLane();
            if (busy != null) return busy;

            // The CANONICAL viewpoint, as screenshots and camera place/get use: VaM slides the
            // desktop view sideways while its HUD is open (MonitorRig x), so the live position is
            // not where a screenshot beside this zoom renders from.
            // The rig is put back at once: the user's view does not move. After the lane claim,
            // so a refused call writes nothing (Normalize/Restore never throw: the lane is safe).
            Vector3 live = main.transform.position;
            float rigPrevX = NormalizeMonitorRig();
            Vector3 from;
            try { from = main.transform.position; }
            finally { RestoreMonitorRig(rigPrevX); }
            var where = new JSONClass();
            where["fromLive"] = Vec(live);
            where["hudOffsetMeters"] = FloatNode(Vector3.Distance(live, from));
            where["monitorRigOffsetNormalized"].AsFloat = rigPrevX;

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            _captureReply = reply;
            Coroutine started = null;
            try
            {
                started = StartCoroutine(ZoomCo(reply, cam, from, where, target, fov, size,
                                                settle, quality, path, full));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] zoom_shot coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                ReleaseCaptureLane(reply);
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        IEnumerator ZoomCo(AsyncReply reply, Camera cam, Vector3 from, JSONClass where,
                           Vector3 target, float fov, int size, int settle, int quality,
                           string relPath, string fullPath)
        {
            // EVERYTHING this op touches on the borrowed camera, restored in the finally.
            bool wasEnabled = cam.enabled;
            Vector3 wasPos = cam.transform.position;
            Quaternion wasRot = cam.transform.rotation;
            float wasFov = cam.fieldOfView;
            RenderTexture wasTarget = cam.targetTexture;
            RenderTexture rt = null;
            Texture2D tex = null;
            // VaM re-poses its screenshot camera EVERY FRAME (it follows the user's view), so a pose
            // set from this coroutine -- which resumes after Update and BEFORE LateUpdate -- is gone
            // by render time (a shot aimed at the head comes back centred on the waist). So the pose
            // is PINNED in Camera.onPreCull, which runs for this camera after every script's update,
            // immediately before it renders.
            Camera.CameraCallback pin = c =>
            {
                if (c != cam) return;
                c.transform.position = from;
                c.transform.LookAt(target);
                c.fieldOfView = fov;
            };
            Camera.onPreCull += pin;
            try
            {
                rt = new RenderTexture(size, size, 24);
                cam.targetTexture = rt;
                cam.transform.position = from;
                cam.transform.LookAt(target);
                cam.fieldOfView = fov;
                // In-pipeline: enabled, never Render() -- see the file header.
                cam.enabled = true;
                for (int i = 0; i < settle; i++) yield return null;
                yield return new WaitForEndOfFrame();

                RenderTexture prev = RenderTexture.active;
                try
                {
                    RenderTexture.active = rt;
                    tex = new Texture2D(size, size, TextureFormat.RGB24, false);
                    tex.ReadPixels(new Rect(0, 0, size, size), 0, 0, false);
                    tex.Apply();
                }
                finally { RenderTexture.active = prev; }

                float centre, frame;
                MeasureCentreAndFrame(tex, out centre, out frame);
                // VERIFY THE AIM BY EFFECT: where the camera ACTUALLY pointed when it rendered.
                float aimError = AimErrorDegrees(cam.transform, target);
                var content = new JSONClass();
                content["aimErrorDeg"] = FloatNode(aimError);
                content["fov"] = FloatNode(fov);
                content["from"] = Vec(from);
                foreach (string k in where.Keys) content[k] = where[k];
                content["target"] = Vec(target);
                content["centerLuminance"] = FloatNode(centre);
                content["frameLuminance"] = FloatNode(frame);
                content["camera"] = "hiResScreenshotCamera";

                if (aimError > fov * 0.5f)
                {
                    reply.Send(Err("indeterminate",
                        "the camera was NOT aimed at the target when it rendered ("
                        + aimError.ToString("F1") + " deg off, wider than half the "
                        + fov.ToString("F0") + " deg field of view) -- something repositioned it. "
                        + "Refused rather than returned as a shot of the target.",
                        content));
                    yield break;
                }

                if (centre < BlankLuminance)
                {
                    reply.Send(Err("indeterminate",
                        frame >= LitLuminance
                            ? "the subject at the centre rendered near-BLACK while the rest "
                              + "of the frame is lit -- the off-screen render lost the skin. Refused "
                              + "rather than returned. Use vam_core_capture mode view (it reads the user's "
                              + "own frame), or check the subject is not simply in black clothing."
                            : "the whole frame is black -- the off-screen camera rendered "
                              + "nothing usable. Use vam_core_capture mode view.",
                        content));
                    yield break;
                }

                bool wantPng = fullPath.EndsWith(".png", StringComparison.OrdinalIgnoreCase);
                byte[] bytes = wantPng ? tex.EncodeToPNG() : tex.EncodeToJPG(quality);
                string dir = Path.GetDirectoryName(fullPath);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                File.WriteAllBytes(fullPath, bytes);
                content["path"] = relPath.Replace('\\', '/');
                content["w"].AsInt = size;
                content["h"].AsInt = size;
                content["format"] = wantPng ? "png" : "jpg";
                reply.Send(Ok(content));
            }
            finally
            {
                Camera.onPreCull -= pin;
                cam.enabled = wasEnabled;
                cam.transform.position = wasPos;
                cam.transform.rotation = wasRot;
                cam.fieldOfView = wasFov;
                cam.targetTexture = wasTarget;
                if (rt != null) { rt.Release(); UnityEngine.Object.Destroy(rt); }
                if (tex != null) UnityEngine.Object.Destroy(tex);
                ReleaseCaptureLane(reply);
                reply.Send(Err("internal", "ended without producing a result"));
            }
        }

        /// <summary>Angle between where a camera points and the direction to a target.</summary>
        static float AimErrorDegrees(Transform cam, Vector3 target)
        {
            Vector3 f = cam.forward, p = cam.position;
            float dx = target.x - p.x, dy = target.y - p.y, dz = target.z - p.z;
            float dl = (float)Math.Sqrt(dx * dx + dy * dy + dz * dz);
            float fl = (float)Math.Sqrt(f.x * f.x + f.y * f.y + f.z * f.z);
            if (dl < 1e-6f || fl < 1e-6f) return 180f;
            double cos = (f.x * dx + f.y * dy + f.z * dz) / (fl * dl);
            if (cos > 1.0) cos = 1.0;
            if (cos < -1.0) cos = -1.0;
            return (float)(Math.Acos(cos) * 180.0 / Math.PI);
        }

        /// <summary>Mean luminance of the centre third vs the rest, on a sparse grid.</summary>
        static void MeasureCentreAndFrame(Texture2D tex, out float centre, out float frame)
        {
            const int n = 8;
            float cSum = 0f, fSum = 0f;
            int cN = 0, fN = 0;
            int w = tex.width, h = tex.height;
            for (int iy = 0; iy < n; iy++)
            {
                for (int ix = 0; ix < n; ix++)
                {
                    int x = (ix + 1) * w / (n + 1), y = (iy + 1) * h / (n + 1);
                    Color c = tex.GetPixel(x, y);
                    float l = c.r * 0.299f + c.g * 0.587f + c.b * 0.114f;
                    bool inCentre = x >= w / 3 && x < 2 * w / 3 && y >= h / 3 && y < 2 * h / 3;
                    if (inCentre) { cSum += l; cN++; } else { fSum += l; fN++; }
                }
            }
            centre = cN > 0 ? cSum / cN : 0f;
            frame = fN > 0 ? fSum / fN : 0f;
        }
    }
}
