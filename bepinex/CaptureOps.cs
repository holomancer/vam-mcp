// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp capture ops: the MULTI-FRAME (coroutine) op path plus the backbuffer capture it exists for.
// Ported from the sibling ClaudeBridge (vam-scene-builder/bepinex/ClaudeBridgePlugin.cs CaptureCo +
// CaptureBackbufferToFile), NOT reinvented -- that implementation has been in production use and encodes
// hazards found the hard way. Keep ASCII, Mono-2.0/.NET-3.5, C#5.
//
// WHY A COROUTINE AT ALL. Every other op answers inside the same Update() that dequeued it. A capture
// cannot: ReadPixels only returns the composited frame AFTER `WaitForEndOfFrame`, cloth/hair need settle
// frames to stop moving, and HideMonitorUI does not take effect until the next frame is drawn. So the
// capture op returns AsyncPending from Dispatch and answers LATER over the same request id.
//
// WHY THIS IS SIMPLER HERE THAN IN THE SIBLING. The sibling speaks HTTP, so its async ops must park a
// WorkItem and BLOCK the handler thread on a ManualResetEvent until the coroutine completes. vam-mcp
// speaks a framed socket where every response already carries its request id, so a deferred answer is
// just a later Send with the same id -- no WorkItem, no blocked thread, no HTTP window to widen. What
// DOES carry over is the hazard list, which is transport-independent (see AsyncReply and the finally
// block in ScreenshotCo).
using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // Returned by Dispatch when a coroutine owns the reply. Reference-compared in Pump, so it must
        // be a unique instance and must never be sent on the wire.
        static readonly JSONNode AsyncPending = new JSONClass();

        // Only ONE capture may be in flight. Not because the hub is careless -- its op queue already
        // serializes -- but because the bridge must not DEPEND on that: a second hub client, or a future
        // parallel lane, would otherwise interleave two HideMonitorUI/ShowMonitorUI pairs and leave the
        // user's UI hidden with no op left to restore it. Refuse the second one loudly instead.
        bool _captureBusy;
        int _captureBusyStartMs;

        // A stuck busy flag would deny EVERY future capture for the rest of the session, so it self-heals.
        // This is not theoretical: Unity does not reliably Dispose an abandoned coroutine's iterator, so a
        // coroutine parked on a yield when its MonoBehaviour is destroyed may never run its finally block
        // (VaM-engineer review MAJOR-3). Rather than trust that it does, bound how long "busy" may last.
        // The ceiling is far above any legal capture (120 settle frames + readback + encode).
        const int CaptureBusyMaxMs = 90000;

        // Outstanding deferred replies, so a teardown can still answer them instead of leaving the hub to
        // time out with no diagnosis. Main-thread only (Dispatch and coroutine steps both run there).
        readonly List<AsyncReply> _pendingReplies = new List<AsyncReply>();

        // Force-answer anything still in flight. Called from OnDestroy: best-effort, because the socket may
        // already be gone -- but clearing the flag and logging beats a silent hang either way.
        void DrainPendingCaptures(string why)
        {
            for (int i = 0; i < _pendingReplies.Count; i++)
            {
                try { _pendingReplies[i].Send(Err("internal", "the capture was abandoned: " + why)); }
                catch (Exception) { }
            }
            _pendingReplies.Clear();
            _captureBusy = false;
        }

        // Exactly-one-response guarantee for a deferred op.
        //
        // A coroutine can end in ways a synchronous op cannot: an exception out of MoveNext, the plugin
        // being destroyed, StopAllCoroutines. In every one of those the hub is left holding a request id
        // that will never be answered, and it can only discover that by timing out -- with no diagnosis.
        // So the reply is a first-class object with an idempotent Send, and the coroutine's finally block
        // always calls it. On the happy path that call is a no-op; on every abnormal path it is the only
        // thing that answers.
        sealed class AsyncReply
        {
            readonly VamMcpBridge _bridge;
            readonly string _requestId;
            bool _sent;

            public AsyncReply(VamMcpBridge bridge, string requestId)
            {
                _bridge = bridge;
                _requestId = requestId;
            }

            // Lets the starter distinguish "the coroutine never ran" from "it ran, failed early, and
            // already answered" -- the two look identical from StartCoroutine's return value alone.
            public bool Sent { get { return _sent; } }

            public void Send(JSONNode result)
            {
                if (_sent) return;
                _sent = true;
                _bridge._pendingReplies.Remove(this);
                _bridge.RespondTo(_requestId, result);
            }
        }

        // Is VaM's monitor UI actually on screen RIGHT NOW?
        //
        // This is the observable that makes `uiHidden` a measurement instead of a hope. Read from
        // Assembly-CSharp IL: HideMonitorUI() ends in MonitorUI.gameObject.SetActive(false), but it
        // EARLY-RETURNS -- doing nothing, throwing nothing -- when MonitorUI is null, when UIDisabled
        // is set, or when the UI is already inactive. So "the call did not throw" says nothing about
        // whether the UI is in the frame, and a caller diffing two captures needs the real state.
        bool MonitorUiVisible()
        {
            var sc = SuperController.singleton;
            if (sc == null || sc.MonitorUI == null) return false;
            try { return sc.MonitorUI.gameObject.activeSelf; }
            catch (Exception) { return false; }
        }

        // --- capture -----------------------------------------------------------------------------

        const int MaxSettleFrames = 120;
        // P6-06 burst bounds: 16 frames side by side is already wide; a burst holds the capture lane.
        const int MaxBurstFrames = 16;
        const int MaxBurstEvery = 30;
        const float DefaultBurstScale = 0.35f;   // ~2s at 60fps; a settle longer than the SLOW op window is a bug, not a request

        // Synchronous half of the screenshot op: everything checkable NOW is checked NOW, so a bad call
        // gets a precise error in the same frame instead of a generic one from inside a coroutine.
        // Returns AsyncPending once the coroutine owns the reply.
        JSONNode ScreenshotAsync(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            // The lane check LIVES IN BeginCapture, which every capture caller goes through. It used
            // to be duplicated here (before the parse, so a busy lane answered a frame sooner) --
            // but P3-42 made this op stop being the only entry point, and a busy-lane check with two
            // copies is one that can drift into two different answers. One check, one owner.

            string path = args["path"].Value;
            if (string.IsNullOrEmpty(path)) return Err("internal", "requires a 'path'");
            // Defense in depth. The hub validates this path against the P1-09 WriteScope before it ever
            // reaches us, and that remains the primary gate -- but the bridge is a writable surface on a
            // loopback socket, so it does not get to assume its only caller is a correct hub.
            string full = ResolveUnderSaves(path);
            if (full == null)
                return Err("permission_denied",
                    "path escapes Saves/: '" + path + "'. This is THIS PROJECT'S write "
                    + "scope (P1-09), not a VaM limitation -- VaM itself can write anywhere. The "
                    + "scope is deliberate: it is the boundary that stops an agent writing into "
                    + "AddonPackages or over the install. Write under Saves/ and copy out.");

            // Default 2, matching the sibling's PLAIN-screenshot default. The port originally used 0,
            // copied from the sibling's CAMERA call sites -- but those explicitly override to 0 because a
            // camera-only move changes no physics. A plain capture is not a camera move, so it gets the
            // couple of frames that let in-flight UI/anim settle (VaM-engineer review MAJOR-1). Two frames
            // is a token settle, not a drape: real cloth/hair settling needs an explicit larger value.
            int settle = args["settle"] != null && args["settle"].Value != "" ? args["settle"].AsInt : 2;
            if (settle < 0) settle = 0;
            if (settle > MaxSettleFrames) settle = MaxSettleFrames;

            // Both UI modes, per call (user decision 2026-07-26). Default TRUE = include the UI, which is
            // both the previous behaviour of this op and the choice that never touches what the user is
            // looking at. An agent that wants an unobstructed view of the scene passes includeUi=false.
            bool includeUi = args["includeUi"] == null || args["includeUi"].Value == ""
                ? true
                : _Truthy(args["includeUi"]);

            float scale = args["scale"] != null && args["scale"].Value != "" ? args["scale"].AsFloat : 0.5f;
            if (scale <= 0f || scale > 1f) scale = 0.5f;
            int quality = args["quality"] != null && args["quality"].Value != "" ? args["quality"].AsInt : 55;
            if (quality < 1) quality = 1;
            if (quality > 100) quality = 100;
            bool square = _Truthy(args["square"]);
            int size = args["size"] != null && args["size"].Value != "" ? args["size"].AsInt : 512;
            if (size < 16 || size > 4096) size = 512;

            // P6-06: a BURST of frames, one every `every`, for a defect that lasts a few frames.
            int burst = args["burst"] != null && args["burst"].Value != "" ? args["burst"].AsInt : 1;
            bool burstCapped = burst > MaxBurstFrames;
            if (burst < 1) burst = 1;
            if (burstCapped) burst = MaxBurstFrames;
            int every = args["every"] != null && args["every"].Value != "" ? args["every"].AsInt : 1;
            if (every < 1) every = 1;
            if (every > MaxBurstEvery) every = MaxBurstEvery;
            // Frames are composed side by side, so a burst defaults SMALL unless a scale was asked.
            if (burst > 1 && (args["scale"] == null || args["scale"].Value == ""))
                scale = DefaultBurstScale;

            return BeginCapture(requestId, path, full, settle, includeUi, scale, quality,
                                square, size, null, burst, every, burstCapped);
        }

        /// <summary>
        /// Claim the single capture lane and start the capture coroutine. Returns AsyncPending, or a
        /// typed error if the lane could not be taken.
        /// </summary>
        /// <remarks>
        /// SHARED with `save_look` (P3-42) rather than copied, and the lane discipline is exactly
        /// why. The flag and its clear must be PAIRED, and the clear lives in the coroutine's
        /// finally -- which never runs if the routine never starts. Setting the flag and failing to
        /// start would wedge the lane forever, and `queue_full` is retriable, so the hub would retry
        /// against a guard that can never clear itself (security review MAJOR-1). A second copy of
        /// that reasoning is a second chance to get it wrong.
        ///
        /// Ordering matters twice over: StartCoroutine runs the body SYNCHRONOUSLY up to the first
        /// yield, so a throw before that yield executes the finally DURING this call. Claiming the
        /// lane afterwards would re-claim it for an already-finished capture. Claim first, then
        /// release only if nothing actually ran (`started == null` and the reply is still unsent --
        /// an already-sent reply means the body ran and its finally cleaned up).
        ///
        /// CALLERS MUST HAVE SCOPED `fullPath` THEMSELVES. This helper does no path checking: the
        /// screenshot op resolves under Saves/, and save_look writes beside a .vap in a directory
        /// VaM itself named. Passing a caller-chosen path through here unscoped would be the hole.
        ///
        /// `extraContent` is merged into a successful reply, so an op whose capture is only PART of
        /// what it did (save_look also stored a preset) can answer with ONE message instead of
        /// discarding its own result.
        /// </remarks>
        JSONNode BeginCapture(string requestId, string relPath, string fullPath, int settle,
                              bool includeUi, float scale, int quality, bool square, int size,
                              List<KeyValuePair<string, JSONNode>> extraContent,
                              int burst = 1, int every = 1, bool burstCapped = false)
        {
            JSONNode busy = TryClaimCaptureLane();   // shared with zoom_shot (OffscreenOps.cs)
            if (busy != null) return busy;

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try
            {
                started = StartCoroutine(ScreenshotCo(reply, relPath, fullPath, settle, includeUi,
                                                      scale, quality, square, size, extraContent,
                                                      burst, every, burstCapped));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] capture coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                _captureBusy = false;
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        // NOTE C#5: a `yield return` may not sit inside a try that has a CATCH clause, so this method is
        // try/FINALLY only. That is why all the fallible parsing lives in ScreenshotAsync above: what
        // remains here either cannot throw or is individually guarded.
        IEnumerator ScreenshotCo(AsyncReply reply, string relPath, string fullPath,
                                 int settle, bool includeUi, float scale, int quality,
                                 bool square, int size,
                                 List<KeyValuePair<string, JSONNode>> extraContent,
                                 int burst = 1, int every = 1, bool burstCapped = false)
        {
            // !! TOGGLING THE UI MOVES THE CAMERA. Measured live 2026-07-26, root-caused in
            // Assembly-CSharp IL, and NORMALISED here -- see NormalizeMonitorRig in CameraOps.cs for the
            // full mechanism. In short: VaM shifts the desktop view sideways while its main HUD is open,
            // so hiding the UI for a clean shot silently relocates the viewpoint mid-op.
            //
            // Every capture therefore pins the rig to the same canonical position the camera ops measure
            // at, and restores the user's value in the finally. The normalisation happens AFTER the UI
            // hide, because it is the hide itself (via SyncMonitorRigPosition) that re-applies the
            // offset -- normalising first would be undone a line later.
            float rigPrevX = 0f;

            // WE hid it -- as distinct from "it is hidden". The difference is the whole restore policy:
            // if the USER had already hidden their monitor UI, HideMonitorUI() no-ops (see MonitorUiVisible)
            // and an unconditional ShowMonitorUI() in the finally would turn their UI back ON, changing the
            // state of the game they are sitting in front of. Restore only what this op actually changed.
            bool weHidIt = false;
            try
            {
                if (!includeUi && MonitorUiVisible())
                {
                    try { SuperController.singleton.HideMonitorUI(); }
                    catch (Exception) { }
                    weHidIt = !MonitorUiVisible();   // observed, not assumed from a non-throwing call
                    // SetActive(false) lands this frame, but the frame already being composited may still
                    // contain the UI. Burn one before settling.
                    yield return null;
                }
                // AFTER any hide (which is what re-syncs the offset), so the frame is rendered from the
                // same canonical viewpoint the camera ops measured at. Runs for includeUi=true too: a
                // capture with the UI showing would otherwise sit at the offset position while the
                // visibility report that justified it was computed at zero.
                rigPrevX = NormalizeMonitorRig();
                for (int i = 0; i < settle; i++) yield return null;

                if (burst > 1)
                {
                    // P6-06. Each frame read exactly like a single screenshot (backbuffer, end of
                    // frame), nothing frozen. Spacing: `every` ordinary resumes, then the end-of-frame
                    // wait -- so consecutive captures sit `every` frames apart.
                    var kept = new List<Texture2D>();
                    var paths = new JSONArray();
                    var numbers = new JSONArray();
                    float firstAt = 0f, lastAt = 0f;
                    int blanks = 0;
                    JSONNode failed = null;
                    string ext = Path.GetExtension(fullPath);
                    string stemFull = Path.Combine(Path.GetDirectoryName(fullPath) ?? "",
                                                   Path.GetFileNameWithoutExtension(fullPath));
                    string relNoExt = relPath.Substring(0, relPath.Length - ext.Length);
                    try
                    {
                        for (int f = 0; f < burst; f++)
                        {
                            if (f > 0) for (int k = 0; k < every; k++) yield return null;
                            yield return new WaitForEndOfFrame();
                            numbers.Add(new JSONData(Time.frameCount));
                            if (f == 0) firstAt = Time.realtimeSinceStartup;
                            lastAt = Time.realtimeSinceStartup;
                            string suffix = "_" + f.ToString("00") + ext;
                            Texture2D frameTex = null;
                            JSONNode fr = CaptureBackbufferToFile(relNoExt + suffix, stemFull + suffix,
                                                                  scale, quality, square, size,
                                                                  !MonitorUiVisible(),
                                                                  t => frameTex = t);
                            if (!_Truthy(fr["ok"])) { failed = fr; break; }
                            if (_Truthy(fr["content"]["blankFrame"])) blanks++;
                            paths.Add(fr["content"]["path"]);
                            kept.Add(frameTex);
                        }
                        reply.Send(failed ?? ComposeStrip(kept, relPath, fullPath, quality, paths,
                                                          numbers, firstAt, lastAt, blanks,
                                                          burstCapped, rigPrevX));
                    }
                    finally
                    {
                        for (int i = 0; i < kept.Count; i++)
                            if (kept[i] != null) UnityEngine.Object.Destroy(kept[i]);
                    }
                    yield break;
                }

                // The one line the whole coroutine exists for: ReadPixels before this reads a
                // half-composited frame.
                yield return new WaitForEndOfFrame();

                // Sampled at CAPTURE time, so the flag describes the image that was actually written --
                // including the case where the hide silently failed and the UI is still in the pixels.
                // Passed IN rather than patched onto the result afterwards: SimpleJSON's indexer returns a
                // lazy creator, never null, so a post-hoc res["content"][...] would silently graft a
                // content node onto an ERROR response too.
                // NOTE what this does and does not mean. It reports VaM's OWN MonitorUI state. It is
                // NOT "the frame contains no UI": third-party plugin overlays (UIAssist's clock/menu,
                // VPB's panel) render outside VaM's MonitorUI and survive HideMonitorUI untouched.
                // Which of those exist, where they sit, and whether they animate is per-install and
                // user-customised, so a "clean" capture is only as clean as the user's plugin set.
                // Consequence for anyone diffing captures: exclude regions by CONTROL BEHAVIOUR, never
                // by assuming what is in the frame.
                bool uiHidden = !MonitorUiVisible();
                JSONNode res = CaptureBackbufferToFile(relPath, fullPath, scale, quality, square, size,
                                                       uiHidden);
                var rc = res as JSONClass;
                if (rc != null && _Truthy(rc["ok"]))
                {
                    rc["content"]["monitorRigOffsetNormalized"].AsFloat = rigPrevX;
                    // Merged rather than replaced, and only on SUCCESS: a caller whose capture
                    // failed must not receive a reply that still carries its other results as if
                    // the whole op had worked.
                    //
                    // A LIST OF PAIRS rather than a JSONClass, deliberately: merging would need to
                    // enumerate the node's keys, and this plugin does not get to assume what VaM's
                    // SimpleJSON exposes for that. A pair list carries the same data and depends on
                    // nothing.
                    if (extraContent != null)
                        for (int i = 0; i < extraContent.Count; i++)
                            rc["content"][extraContent[i].Key] = extraContent[i].Value;
                }
                else if (extraContent != null)
                {
                    // The capture was the LAST step of an op that already did its main work
                    // (save_look / overwrite_look stored the preset). An error reply here would
                    // tell the caller the op failed -- and for overwrite_look invite a second
                    // overwrite that pushes the new look aside too (review of phase 6b, I3). It
                    // is the op's success, without a picture, as the synchronous branch says.
                    var ok = new JSONClass();
                    for (int i = 0; i < extraContent.Count; i++)
                        ok[extraContent[i].Key] = extraContent[i].Value;
                    ok["thumbnail"] = "failed";
                    ok["thumbnailError"] = res != null ? res["error"].Value : "capture failed";
                    res = Ok(ok);
                }
                reply.Send(res);
            }
            finally
            {
                // Put the user's view back BEFORE restoring the UI: showing the UI re-runs
                // SyncMonitorRigPosition, which would re-derive the offset anyway, and doing it in this
                // order means we never leave the rig somewhere we put it even if the show below fails.
                RestoreMonitorRig(rigPrevX);
                // A failed restore leaves the user staring at a game with no UI, so it must never be
                // swallowed silently (security review MAJOR-2). Log it, and confirm by EFFECT rather
                // than trusting the call: ShowMonitorUI can no-op the same way HideMonitorUI does.
                if (weHidIt)
                {
                    try { SuperController.singleton.ShowMonitorUI(); }
                    catch (Exception e)
                    {
                        Logger.LogError("[vam-mcp] ShowMonitorUI threw: " + e.Message
                                        + " -- the user's monitor UI may still be hidden.");
                    }
                    if (!MonitorUiVisible())
                        Logger.LogError("[vam-mcp] monitor UI is STILL hidden after ShowMonitorUI; "
                                        + "the user must re-enable it manually.");
                }
                _captureBusy = false;
                reply.Send(Err("internal", "ended without producing a result"));
            }
        }

        // MUST be called after `yield return new WaitForEndOfFrame()`: it reads the finished BACKBUFFER.
        // Reading the backbuffer (rather than rendering a camera manually) is load-bearing -- a manual
        // camera.Render() drops Person skin and yields the black-silhouette frame that P3-01 spike A
        // exists to catch.
        JSONNode CaptureBackbufferToFile(string relPath, string fullPath, float scale, int quality,
                                         bool square, int size, bool uiHidden,
                                         Action<Texture2D> keep = null)
        {
            Texture2D tex = null, small = null;
            try
            {
                int sw = Screen.width, sh = Screen.height;
                RenderTexture.active = null;   // read the SCREEN, not whatever RT was left active
                tex = new Texture2D(sw, sh, TextureFormat.RGB24, false);
                tex.ReadPixels(new Rect(0, 0, sw, sh), 0, 0, false);
                tex.Apply();

                Texture2D outTex = tex;
                int ow = sw, oh = sh;
                if (square)
                {
                    int side = Mathf.Min(sw, sh);
                    int outSz = size > 0 ? size : 512;
                    ow = outSz; oh = outSz;
                    var rt = RenderTexture.GetTemporary(outSz, outSz, 0);
                    var prevActive = RenderTexture.active;
                    try
                    {
                        float sx = (float)side / sw, sy = (float)side / sh;
                        Graphics.Blit(tex, rt, new Vector2(sx, sy),
                                      new Vector2((1f - sx) * 0.5f, (1f - sy) * 0.5f));
                        RenderTexture.active = rt;
                        small = new Texture2D(outSz, outSz, TextureFormat.RGB24, false);
                        small.ReadPixels(new Rect(0, 0, outSz, outSz), 0, 0, false);
                        small.Apply();
                        outTex = small;
                    }
                    finally { RenderTexture.active = prevActive; RenderTexture.ReleaseTemporary(rt); }
                }
                else if (scale < 0.999f)
                {
                    ow = Mathf.Max(16, (int)(sw * scale));
                    oh = Mathf.Max(16, (int)(sh * scale));
                    var rt = RenderTexture.GetTemporary(ow, oh, 0);
                    var prevActive = RenderTexture.active;
                    try
                    {
                        Graphics.Blit(tex, rt);
                        RenderTexture.active = rt;
                        small = new Texture2D(ow, oh, TextureFormat.RGB24, false);
                        small.ReadPixels(new Rect(0, 0, ow, oh), 0, 0, false);
                        small.Apply();
                        outTex = small;
                    }
                    finally { RenderTexture.active = prevActive; RenderTexture.ReleaseTemporary(rt); }
                }

                // BLANK-FRAME guard. A minimized or occluded window presents a flat/stale backbuffer while
                // every geometric report still says "all visible" -- the exact shape of a verify-by-effect
                // failure, where the op succeeds and the evidence is worthless. Sample a sparse grid and
                // flag a frame with essentially no luminance variance so the CALLER can refuse to grade it.
                bool blank = false;
                try
                {
                    int gx = 8, gy = 8, n = gx * gy;
                    float sum = 0f, sum2 = 0f;
                    for (int iy = 0; iy < gy; iy++)
                    {
                        for (int ix = 0; ix < gx; ix++)
                        {
                            Color px = outTex.GetPixel((ix + 1) * outTex.width / (gx + 1),
                                                       (iy + 1) * outTex.height / (gy + 1));
                            float l = px.r * 0.299f + px.g * 0.587f + px.b * 0.114f;
                            sum += l; sum2 += l * l;
                        }
                    }
                    float mean = sum / n;
                    blank = (sum2 / n - mean * mean) < 0.0005f;
                }
                catch (Exception) { }

                // Encode to match the requested EXTENSION. Writing JPEG bytes to a `.png` path is
                // simply wrong, and it silently broke two existing acceptance scripts that decode
                // their captures as PNG: the magic-byte check fails, the decoder returns zero
                // samples, and the guard then refuses to grade -- reporting a decode failure as if
                // it were a render failure (QA review MAJOR-2). PNG is lossless, so `quality` does
                // not apply to it; `format` is reported so the caller never has to infer it.
                bool wantPng = fullPath.EndsWith(".png", StringComparison.OrdinalIgnoreCase);
                byte[] bytes = wantPng ? outTex.EncodeToPNG() : outTex.EncodeToJPG(quality);
                string dir = Path.GetDirectoryName(fullPath);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                File.WriteAllBytes(fullPath, bytes);

                var content = new JSONClass();
                content["path"] = relPath.Replace('\\', '/');
                content["w"].AsInt = ow;
                content["h"].AsInt = oh;
                content["scale"].AsFloat = scale;
                content["format"] = wantPng ? "png" : "jpg";
                if (!wantPng) content["quality"].AsInt = quality;
                content["bytes"].AsInt = bytes.Length;
                // Tell the caller the shot is lossy, so "I could not read the detail" is distinguishable
                // from "the detail is not there". A PNG is only ever lossy via downscaling.
                content["preview"].AsBool = scale < 0.999f || (!wantPng && quality < 80);
                content["blankFrame"].AsBool = blank;
                // Report what actually happened, not what was asked for: HideMonitorUI can fail, and a
                // caller diffing two captures must not mistake leftover UI for scene content.
                content["uiHidden"].AsBool = uiHidden;
                if (keep != null)
                {
                    // Ownership passes to the caller (a burst composes its strip from these).
                    keep(outTex);
                    if (outTex == small) small = null; else tex = null;
                }
                return Ok(content);
            }
            catch (Exception e) { return Err("internal", e.Message); }
            finally
            {
                if (small != null) UnityEngine.Object.Destroy(small);
                if (tex != null) UnityEngine.Object.Destroy(tex);
            }
        }

        /// <summary>P6-06: the burst's frames side by side in ONE image, left to right.</summary>
        JSONNode ComposeStrip(List<Texture2D> frames, string relPath, string fullPath, int quality,
                              JSONArray paths, JSONArray numbers, float firstAt, float lastAt,
                              int blanks, bool burstCapped, float rigPrevX)
        {
            Texture2D strip = null;
            try
            {
                int fw = frames[0].width, fh = frames[0].height;
                strip = new Texture2D(fw * frames.Count, fh, TextureFormat.RGB24, false);
                for (int i = 0; i < frames.Count; i++)
                    strip.SetPixels(i * fw, 0, fw, fh, frames[i].GetPixels());
                strip.Apply();
                bool wantPng = fullPath.EndsWith(".png", StringComparison.OrdinalIgnoreCase);
                byte[] bytes = wantPng ? strip.EncodeToPNG() : strip.EncodeToJPG(quality);
                string dir = Path.GetDirectoryName(fullPath);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                File.WriteAllBytes(fullPath, bytes);

                var content = new JSONClass();
                content["strip"] = relPath.Replace('\\', '/');
                content["frames"] = paths;
                content["frameNumbers"] = numbers;
                content["frameW"].AsInt = fw;
                content["frameH"].AsInt = fh;
                content["w"].AsInt = fw * frames.Count;
                content["h"].AsInt = fh;
                content["intervalMs"] = FloatNode(frames.Count > 1
                    ? (lastAt - firstAt) * 1000f / (frames.Count - 1) : 0f);
                content["blankFrames"].AsInt = blanks;
                if (burstCapped) content["burstCappedTo"].AsInt = MaxBurstFrames;
                content["monitorRigOffsetNormalized"].AsFloat = rigPrevX;
                return Ok(content);
            }
            catch (Exception e) { return Err("internal", "burst strip: " + e.Message); }
            finally
            {
                if (strip != null) UnityEngine.Object.Destroy(strip);
            }
        }

        // --- path scope --------------------------------------------------------------------------

        string _vamRoot;

        string VamRoot()
        {
            if (string.IsNullOrEmpty(_vamRoot))
                _vamRoot = Path.GetFullPath(Path.Combine(Application.dataPath, ".."));
            return _vamRoot;
        }

        // Trees that must never be written even from inside Saves/ -- mirrors the hub's excluded set.
        static readonly string[] ExcludedDirs = { "AddonPackages", "BepInEx", "Cache", "VaM_Data" };

        // Reserved DOS device stems: "Saves\CON.jpg" stays textually in scope but opens a DEVICE.
        static readonly string[] ReservedDosNames = {
            "con", "prn", "aux", "nul",
            "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8", "com9",
            "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
            "conin$", "conout$", "clock$",
        };

        /// <summary>
        /// Both separators folded onto `sep`, so a caller's path means the same thing wherever this
        /// runs. VaM is Windows-only, where '/' and '\' are BOTH separators -- but this code is
        /// unit-tested on Linux, where a backslash is an ordinary filename character. There
        /// "Saves\BepInEx\x.jpg" is ONE filename: it does not start with "Saves/", and it does not
        /// split into segments, so the excluded-directory and reserved-name checks never see
        /// "BepInEx" at all. Folding both here means the scope checks read the path the caller
        /// actually wrote.
        ///
        /// `sep` is a PARAMETER rather than Path.DirectorySeparatorChar so the POSIX behaviour can
        /// be asserted from a Windows dev machine, which cannot otherwise observe it -- the same
        /// reason auth.owner_only_mode is its own function.
        /// </summary>
        internal static string NormalizeSeparators(string rel, char sep)
        {
            if (rel == null) return null;
            return rel.Replace('/', sep).Replace('\\', sep);
        }

        // Like ResolveUnderSaves but scoped to the whole INSTALL ROOT. Used by url params (P3-12),
        // which legitimately reference textures under AddonPackages/ and Custom/ -- trees the WRITE
        // scope excludes on purpose. Same lexical-only caveat as below.
        string ResolveUnderVamRoot(string rel)
        {
            try
            {
                string root = VamRoot();
                string full = Path.GetFullPath(
                    Path.Combine(root, NormalizeSeparators(rel, Path.DirectorySeparatorChar)));
                if (full.Equals(root, StringComparison.OrdinalIgnoreCase)) return full;
                if (full.StartsWith(root + Path.DirectorySeparatorChar,
                                    StringComparison.OrdinalIgnoreCase)) return full;
                return null;
            }
            catch (Exception) { return null; }
        }

        // Resolve a VaM-root-relative (or absolute) path and require it to land under Saves/.
        //
        // SCOPE OF THIS CHECK, stated honestly: it is LEXICAL. Path.GetFullPath normalizes text and
        // never touches the filesystem, so it does NOT resolve symlinks or directory junctions -- a
        // junction under Saves/ pointing outside it would pass here and be followed by the OS at
        // write time. The hub's WriteScope uses Python's Path.resolve(), which DOES follow links, and
        // it remains the authoritative gate; this one is defense in depth for the case the hub is
        // bypassed entirely (security review MAJOR-3/MINOR-4/5). .NET 3.5 has no realpath equivalent,
        // so closing that last gap here would mean hand-rolling reparse-point walking -- deliberately
        // not done; the limitation is documented rather than papered over.
        string ResolveUnderSaves(string rel)
        {
            try
            {
                string root = VamRoot();
                string savesRoot = Path.GetFullPath(Path.Combine(root, "Saves"));
                string full = Path.GetFullPath(
                    Path.Combine(root, NormalizeSeparators(rel, Path.DirectorySeparatorChar)));
                // Boundary-aware: "...\Saves_evil" must not pass merely for sharing a prefix with Saves.
                // The writable dir ITSELF is not a valid target -- matching the hub, which rejects it.
                if (!full.StartsWith(savesRoot + Path.DirectorySeparatorChar,
                                     StringComparison.OrdinalIgnoreCase)) return null;
                string tail = full.Substring(savesRoot.Length + 1);
                foreach (string seg in tail.Split(Path.DirectorySeparatorChar,
                                                  Path.AltDirectorySeparatorChar))
                {
                    if (seg.Length == 0) continue;
                    foreach (string bad in ExcludedDirs)
                        if (seg.Equals(bad, StringComparison.OrdinalIgnoreCase)) return null;
                    string stem = seg.Split('.')[0].Trim().TrimEnd('.').ToLowerInvariant();
                    foreach (string dev in ReservedDosNames)
                        if (stem == dev) return null;
                }
                return full;
            }
            catch (Exception) { return null; }
        }

        // SimpleJSON hands back VaM's quoted-string booleans ("true"/"false"), where AsBool is
        // unreliable and a naive truth test reads "false" as true. Same trap the hub guards with
        // _is_true.
        //
        // WHAT `AsBool` ACTUALLY DOES, from the IL (P3-40, dumped 2026-07-30 rather than assumed):
        //     Boolean.TryParse(Value, out b) ? b : !String.IsNullOrEmpty(Value)
        // So it is CORRECT for "true"/"false"/"True" and returns TRUE for every other non-empty
        // string -- "0" and "no" included. A caller disabling something with "0" would enable it.
        // That is why no argument in this plugin may be read with AsBool.
        // A boolean argument WITH A DEFAULT. Separate from `_Truthy` because an ABSENT argument and a
        // present-but-false one are different questions, and `recover` defaults to TRUE -- reading it
        // with plain `_Truthy` would silently disable load recovery whenever the caller said nothing.
        static bool _TruthyOr(JSONNode n, bool fallback)
        {
            if (n == null) return fallback;
            string raw = n.Value;
            if (string.IsNullOrEmpty(raw)) return fallback;
            return _Truthy(n);
        }

        static bool _Truthy(JSONNode n)
        {
            if (n == null) return false;
            string s = n.Value;
            if (string.IsNullOrEmpty(s)) return false;
            s = s.Trim().ToLowerInvariant();
            return s == "true" || s == "1" || s == "yes";
        }
    }
}
