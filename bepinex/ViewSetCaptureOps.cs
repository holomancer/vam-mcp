// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// View-set CAPTURE. `camera mode:view-set` scores N angles in one call; with `path` it also
// CAPTURES each known angle and composes ONE strip of them -- inside the call, because the hub
// restores the user's view (auto_reset) the moment the call returns.
//
// Nothing here is new machinery. The capture lane, the backbuffer read, the canonical monitor-rig
// normalisation, the UI hide/restore policy and the strip are the screenshot burst's own
// (CaptureOps.cs); the scoring is view-set's own row builder. What this file adds is ORDER: score and
// place angle i, wait for the end of that frame, read it; then the next angle.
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
        // While a capture is placing the camera, a reset that arrives must stop it.
        bool _viewSetCapturing;
        bool _viewSetAbort;

        /// <summary>Everything a view-set needs after CameraOpCore has returned.</summary>
        sealed class ViewSetSpec
        {
            public List<string> Names;
            public List<Vector3> Keys;
            public Vector3 LookAt;
            public string LookAtSource;
            public float Pitch, Fov, Margin, Radius;
            // The fov the call SETS (NaN: none). Fov above is the one fitted with.
            public float RequestedFov = float.NaN;
            public List<Atom> Subjects;
            // A COPY. CameraOp clears _camIgnore when it returns -- before a capture coroutine has
            // placed a single angle -- so the coroutine re-applies this around each placement.
            public List<Atom> Ignore;
            public JSONArray Ignored;
            // A subject shot is fitted PER ANGLE (the aim recentres in each camera plane);
            // null when the key points were given. FacingYaw turns the angle names to the
            // subject's front.
            public SubjectShot Shot;
            public Atom SubjectAtom;
            public bool SubjectFit;
            public float TopFrac = 1f;
            public float FacingYaw;
            public string Facing;
            public bool FacingFallback;
            public bool ReportFacing;
            public bool TopFracGiven;
            // Search each not-all-visible angle; a fixed distance (NaN: fit).
            public bool AutoSearch;
            public float Distance = float.NaN;
            // Focus each angle's depth of field (every option reaches every angle).
            public bool Dof;
            public float Aperture = float.NaN;
            public JSONArray Dropped;   // Unresolved `subjects` uids
            // The op's placement rules, re-applied around each placement like Ignore.
            public bool Avoid = true;
            public bool ExactRot;
            public Quaternion Rot;
        }

        // Re-apply a spec's per-op state (CameraOp clears it when it returns, before a capture
        // routine places anything).
        void ApplySpecRules(ViewSetSpec s)
        {
            _camIgnore.Clear();
            _camIgnore.AddRange(s.Ignore);
            _camAvoid = s.Avoid;
            _camExactRot = s.ExactRot;
            _camRot = s.Rot;
        }

        void ClearSpecRules()
        {
            _camIgnore.Clear();
            ResetPlaceRules();
        }

        sealed class ViewSetTally
        {
            public int Clear;
            public string Best;
            public int BestVis = -1;
        }

        /// <summary>Score one angle: place the camera there and report what it sees. An unknown
        /// angle name is reported and skipped, never silently substituted.</summary>
        JSONClass ViewSetRow(ViewSetSpec s, int i, ViewSetTally t, out bool known)
        {
            string name = s.Names[i];
            float ay, ap;
            string angleErr = AngleFor(name, s.Pitch, out ay, out ap);
            known = angleErr == null;
            var row = new JSONClass();
            row["angle"] = name ?? "";
            if (!known)
            {
                row["error"] = angleErr;
                return row;
            }
            ay += s.FacingYaw;
            Func<float, JSONClass> placeAt = y => PlaceViewSetAngle(s, y, ap);
            JSONClass r = placeAt(ay);
            // An angle that does not see every key point is searched with the SAME placement
            // (subject fit, key-point fit or fixed distance); the winner is re-placed, so a
            // capture that follows reads the yaw the row reports.
            if (s.AutoSearch && r["ok"].AsBool && !r["allVisible"].AsBool)
            {
                r = AutoSearchYaw(ay, r, placeAt);
                row["autoSearched"].AsBool = true;
                row["searchSucceeded"].AsBool = r["allVisible"].AsBool;
                // A yaw sweep cannot clear an overhead ceiling or floor.
                if (!r["allVisible"].AsBool)
                    row["searchHint"] = "no yaw at this pitch sees every key point; an overhead "
                        + "ceiling or floor blocks every yaw -- change the pitch or the distance";
                if (r["searchFinalPlacementFailed"].AsBool)
                {
                    row["searchFinalPlacementFailed"].AsBool = true;
                    row["cameraLeftAtYaw"].AsFloat = r["cameraLeftAtYaw"].AsFloat;
                }
            }
            if (s.Dof)
            {
                string focusName;
                Vector3 aim = s.SubjectFit ? Vec(r["subjectFitLookAt"]) : s.LookAt;
                Vector3 focus = DofFocus(s.Shot, s.SubjectAtom, aim, out focusName);
                ApplyDof(row, focus, focusName, s.Aperture);
            }
            row["yaw"].AsFloat = r["angleYaw"].AsFloat;
            row["pitch"].AsFloat = ap;
            if (Supplied(r["fitDistance"])) row["fitDistance"].AsFloat = r["fitDistance"].AsFloat;
            else row["distance"].AsFloat = r["angleDistance"].AsFloat;
            if (s.SubjectFit)
            {
                row["lookAt"] = r["subjectFitLookAt"];
                if (s.TopFracGiven || s.Shot.Thirds) row["croppedParts"].AsInt = r["croppedParts"].AsInt;
                if (s.Shot.Thirds) row["leadRoom"].AsBool = r["leadRoom"].AsBool;
            }
            row["visibleKeyPoints"].AsInt = r["visibleKeyPoints"].AsInt;
            if (r["visibleThroughIgnored"].AsInt > 0)
                row["visibleThroughIgnored"].AsInt = r["visibleThroughIgnored"].AsInt;
            row["totalKeyPoints"].AsInt = r["totalKeyPoints"].AsInt;
            row["allVisible"].AsBool = r["allVisible"].AsBool;
            row["pulledInForOcclusion"].AsBool = r["pulledInForOcclusion"].AsBool;
            // Where this angle's camera stood, and why it is not where computed.
            if (r["requested"] is JSONClass) row["requested"] = r["requested"];
            if (r["placed"] is JSONClass) row["placed"] = r["placed"];
            row["adjusted"].AsBool = r["adjusted"].AsBool;
            row["adjustments"] = r["adjustments"] is JSONArray ? r["adjustments"] : new JSONArray();
            if (r["embedded"].AsBool)
            {
                row["embedded"].AsBool = true;
                if (Given(r, "embeddedInAtom")) row["embeddedInAtom"] = r["embeddedInAtom"].Value;
            }
            if (r["aboveCeiling"].AsBool)
            {
                row["aboveCeiling"].AsBool = true;
                if (Given(r, "ceilingAtom")) row["ceilingAtom"] = r["ceilingAtom"].Value;
            }
            row["noClearShot"].AsBool = r["noClearShot"].AsBool;
            if (r["blockedBy"] != null && r["blockedBy"].Value != "")
                row["blockedBy"] = r["blockedBy"].Value;
            if (r["blockedByAtom"] != null && r["blockedByAtom"].Value != "")
                row["blockedByAtom"] = r["blockedByAtom"].Value;
            if (r["allVisible"].AsBool) t.Clear++;
            if (r["visibleKeyPoints"].AsInt > t.BestVis)
            {
                t.BestVis = r["visibleKeyPoints"].AsInt;
                t.Best = name;
            }
            return row;
        }

        // Place one angle at `yaw`: the subject fit, the key-point fit, or a fixed distance.
        // The report carries the yaw and distance it used (angleYaw / angleDistance), so a searched
        // angle reports its winner's.
        JSONClass PlaceViewSetAngle(ViewSetSpec s, float yaw, float pitch)
        {
            JSONClass r;
            float d;
            if (s.SubjectFit)
            {
                r = PlaceSubjectShot(s.Shot, yaw, pitch, s.Fov, s.Margin, s.TopFrac, s.Radius,
                                     s.Subjects, s.Distance);
                d = Supplied(r["fitDistance"]) ? r["fitDistance"].AsFloat : s.Distance;
            }
            else
            {
                bool fit = float.IsNaN(s.Distance);
                d = fit ? FitDistance(s.Keys, s.LookAt, yaw, pitch, s.Fov, s.Margin) : s.Distance;
                r = PlaceAndReport(OrbitPosition(s.LookAt, yaw, pitch, d), s.LookAt, s.Radius,
                                   s.Subjects, s.Keys, s.Shot != null ? s.Shot.Names : null);
                if (fit) r["fitDistance"].AsFloat = d;
            }
            r["angleYaw"].AsFloat = yaw;
            r["angleDistance"].AsFloat = d;
            return r;
        }

        JSONClass ViewSetSummary(ViewSetSpec s, JSONArray results, ViewSetTally t)
        {
            var vs = new JSONClass();
            vs["mode"] = "view-set";
            vs["angles"] = results;
            vs["clearAngles"].AsInt = t.Clear;
            if (t.Best != null) vs["best"] = t.Best;
            // The camera is left wherever the LAST scored angle put it. Say so rather than leaving a
            // caller to assume it returned somewhere sensible.
            vs["cameraLeftAt"] = s.Names.Count > 0 ? (s.Names[s.Names.Count - 1] ?? "") : "";
            vs["castSaturated"].AsBool = _castSaturated;
            vs["avoid"].AsBool = s.Avoid;
            ReportFov(vs, s.RequestedFov);
            ReportAim(vs, s.LookAt, s.LookAtSource, s.Ignored);
            // Each angle aims at its own fitted box (row lookAt); there is no one aim point.
            if (s.SubjectFit) vs.Remove("lookAt");
            ReportSubject(vs, s.Shot, s.SubjectAtom);
            if (s.ReportFacing) ReportFacing(vs, s.Facing, s.FacingYaw, s.FacingFallback);
            if (s.TopFracGiven) vs["topFrac"].AsFloat = s.TopFrac;
            if (s.Shot != null && s.Shot.Thirds) vs["thirdsApplied"].AsBool = true;
            if (!float.IsNaN(s.Distance)) vs["distance"].AsFloat = s.Distance;
            if (s.Dropped != null && s.Dropped.Count > 0) vs["droppedTargets"] = s.Dropped;
            return vs;
        }

        /// <summary>The synchronous half: everything checkable now, then the lane and the routine.
        /// Nothing moves before every check has passed.</summary>
        JSONNode BeginViewSetCapture(JSONNode args, string requestId, ViewSetSpec s)
        {
            CaptureTarget target;
            JSONNode bad = ParseCaptureTarget(args, out target);
            if (bad != null) return bad;
            int known = 0;
            for (int i = 0; i < s.Names.Count; i++)
            {
                float y, p;
                if (AngleFor(s.Names[i], s.Pitch, out y, out p) == null) known++;
            }
            if (known > MaxViewSetCaptures)
                return Err("bad_request", "mode 'view-set': at most " + MaxViewSetCaptures
                    + " angles can be captured (" + known + " asked)");
            return StartCameraCapture(requestId, s.RequestedFov,
                reply => ViewSetCaptureCo(reply, s, target, null, 0f));
        }

        /// <summary>`path` on any move but view-set -- the move runs inside the capture
        /// lane as one row and its frame is written at `path` (no strip, no suffix).</summary>
        JSONNode BeginMoveCapture(JSONNode args, string requestId, List<Atom> ignore, float fov,
                                  Func<float, JSONNode> move)
        {
            CaptureTarget target;
            JSONNode bad = ParseCaptureTarget(args, out target);
            if (bad != null) return bad;
            // The fov the user had before the lane applies the requested one: a move that cannot
            // place puts it back.
            float before = SuperController.singleton.monitorCameraFOV;
            var s = new ViewSetSpec { Names = new List<string>(), Ignore = ignore, RequestedFov = fov,
                                      Avoid = _camAvoid, ExactRot = _camExactRot, Rot = _camRot };
            return StartCameraCapture(requestId, fov,
                reply => ViewSetCaptureCo(reply, s, target, move, before));
        }

        sealed class CaptureTarget
        {
            public string Path, Full;
            public bool IncludeUi;
            public float Scale;
            public int Quality;
        }

        JSONNode ParseCaptureTarget(JSONNode args, out CaptureTarget t)
        {
            t = new CaptureTarget();
            t.Path = args["path"].Value;
            // Defence in depth: the hub scopes `path` first, but the bridge is a
            // writable surface on a socket and does not assume its only caller is a correct hub.
            t.Full = ResolveUnderSaves(t.Path);
            if (t.Full == null)
                return Err("permission_denied", "path escapes Saves/: '" + t.Path
                    + "'. Write under Saves/ and copy out.");
            t.IncludeUi = args["includeUi"] == null || args["includeUi"].Value == ""
                ? true : _Truthy(args["includeUi"]);
            t.Scale = args["scale"] != null && args["scale"].Value != ""
                ? args["scale"].AsFloat : DefaultBurstScale;
            if (!(t.Scale > 0f && t.Scale <= 1f)) t.Scale = DefaultBurstScale;
            t.Quality = args["quality"] != null && args["quality"].Value != ""
                ? args["quality"].AsInt : 55;
            if (t.Quality < 1) t.Quality = 1;
            if (t.Quality > 100) t.Quality = 100;
            return null;
        }

        // Claim the lane, snapshot the view, set the fov, start the routine. AsyncPending, or the
        // refusal (nothing moved).
        JSONNode StartCameraCapture(string requestId, float fov, Func<AsyncReply, IEnumerator> routine)
        {
            JSONNode busy = TryClaimCaptureLane();
            if (busy != null) return busy;
            // The snapshot is taken once per displacement, at the first view move. Here that
            // move would happen inside the routine AFTER it normalised VaM's UI-open rig offset
            // (and maybe hid the UI), recording the view without the offset -- so every later reset
            // would land shifted. Take it now, from the user's view as it is.
            // The fov, set now that the lane is ours and before anything is placed.
            JSONNode refused = null;
            bool ready = false;
            try
            {
                EnsureViewSnapshot();
                if (!float.IsNaN(fov)) refused = ApplyFov(fov);
                ready = refused == null;
            }
            finally { if (!ready) _captureBusy = false; }
            if (refused != null) return refused;
            _viewSetCapturing = true;
            _viewSetAbort = false;
            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            _captureReply = reply;
            Coroutine started = null;
            try
            {
                started = StartCoroutine(routine(reply));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] camera capture failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                ReleaseCaptureLane(reply);
                _viewSetCapturing = false;
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        // try/FINALLY only: C# forbids a yield inside a try that has a catch.
        // `single`: one move instead of the angles, its frame written at the path itself.
        IEnumerator ViewSetCaptureCo(AsyncReply reply, ViewSetSpec s, CaptureTarget target,
                                     Func<float, JSONNode> single, float fovBefore)
        {
            string relPath = target.Path, fullPath = target.Full;
            bool includeUi = target.IncludeUi;
            float scale = target.Scale;
            int quality = target.Quality;
            float rigPrevX = 0f;
            bool weHidIt = false;
            var kept = new List<Texture2D>();
            // Set when a reset stopped the capture. The finally sends it, because only the finally
            // puts the view back and so knows whether that worked.
            string stopped = null;
            JSONClass stoppedContent = null;
            // Another script can move the rig in this same frame, after the placement and before the
            // frame renders. Camera.onPreCull runs after every script's update, so the view is put
            // back there, through the rig as a placement does. The frame that renders is this one, or
            // the next when the placement follows an end-of-frame wait. The hold ends by itself after
            // that, because Unity need not run a stopped coroutine's finally.
            Camera view = SuperController.singleton.MonitorCenterCamera;
            Transform rig = SuperController.singleton.navigationRig;
            int heldFrame = -2;
            var heldAt = new Vector3();
            var heldAim = new Quaternion();
            Camera.CameraCallback hold = c =>
            {
                if (Time.frameCount > heldFrame + 1 || c != view) return;
                rig.position += heldAt - view.transform.position;
                view.transform.rotation = heldAim;
                RememberWhereWeLeftTheRig();
            };
            Action holdThisView = () =>
            {
                heldAt = view.transform.position;
                heldAim = view.transform.rotation;
                heldFrame = Time.frameCount;
            };
            Camera.onPreCull += hold;
            try
            {
                // The screenshot op's UI policy, unchanged: hide only when asked, restore only what
                // we hid, and normalise the rig AFTER the hide (the hide re-applies the offset).
                if (!includeUi && MonitorUiVisible())
                {
                    try { SuperController.singleton.HideMonitorUI(); }
                    catch (Exception) { }
                    weHidIt = !MonitorUiVisible();
                    yield return null;
                }
                rigPrevX = NormalizeMonitorRig();

                if (single != null)
                {
                    if (_viewSetAbort)
                    {
                        // A reset during the UI-hide yield stops it before it moves.
                        stopped = "stopped by a reset before the move";
                        stoppedContent = new JSONClass();
                        yield break;
                    }
                    JSONNode moved;
                    ApplySpecRules(s);
                    try { moved = single(fovBefore); }
                    finally { ClearSpecRules(); }
                    if (!_Truthy(moved["ok"]))
                    {
                        reply.Send(moved);
                        yield break;
                    }
                    // The frame rendered from THIS placement -- the one the report describes.
                    holdThisView();
                    yield return new WaitForEndOfFrame();
                    JSONClass mc = (JSONClass)moved["content"];
                    if (_viewSetAbort)
                    {
                        mc["aborted"].AsBool = true;
                        mc["captured"].AsBool = false;
                        stopped = "stopped by a reset before the view was captured";
                        stoppedContent = mc;
                        yield break;
                    }
                    mc["frameNumber"].AsInt = Time.frameCount;
                    Texture2D one = null;
                    JSONNode shotRep = CaptureBackbufferToFile(relPath, fullPath, scale, quality, false,
                                                               512, !MonitorUiVisible(), x => one = x);
                    if (one != null) kept.Add(one);   // destroyed in the finally
                    if (!_Truthy(shotRep["ok"]))
                    {
                        reply.Send(Err("internal", "the capture failed ("
                            + shotRep["error"].Value + "); content is the placed move", mc));
                        yield break;
                    }
                    mc["captured"].AsBool = true;
                    // uiHidden is VaM's own UI only; another plugin's overlay can remain.
                    foreach (string k in new[] { "w", "h", "blankFrame", "uiHidden" })
                        mc[k] = shotRep["content"][k];
                    mc["image"] = shotRep["content"]["path"];
                    mc["monitorRigOffsetNormalized"].AsFloat = rigPrevX;
                    reply.Send(Ok(mc));
                    yield break;
                }

                string ext = Path.GetExtension(fullPath);
                string stemFull = Path.Combine(Path.GetDirectoryName(fullPath) ?? "",
                                               Path.GetFileNameWithoutExtension(fullPath));
                string relNoExt = relPath.Substring(0, relPath.Length - ext.Length);
                var tally = new ViewSetTally();
                var results = new JSONArray();
                var paths = new JSONArray();
                var numbers = new JSONArray();
                float firstAt = 0f, lastAt = 0f;
                int blanks = 0;
                JSONNode failed = null;
                bool aborted = false;
                for (int i = 0; i < s.Names.Count; i++)
                {
                    if (_viewSetAbort) { aborted = true; break; }
                    bool known;
                    ApplySpecRules(s);
                    JSONClass row;
                    try { row = ViewSetRow(s, i, tally, out known); }
                    finally { ClearSpecRules(); }
                    results.Add(row);
                    if (!known) continue;

                    // The frame rendered from THIS placement -- the one the row just reported.
                    holdThisView();
                    yield return new WaitForEndOfFrame();
                    if (_viewSetAbort) { aborted = true; break; }
                    if (kept.Count == 0) firstAt = Time.realtimeSinceStartup;
                    lastAt = Time.realtimeSinceStartup;
                    numbers.Add(new JSONData(Time.frameCount));
                    // Which frame this angle was read on: consecutive angles on consecutive frames
                    // is the evidence that each image shows its own placement.
                    row["frameNumber"].AsInt = Time.frameCount;
                    // Only KNOWN names reach here; a numeric one ("45/10") is made a file name.
                    string suffix = "_" + AngleFileName(s.Names[i]) + ext;
                    Texture2D tex = null;
                    JSONNode fr = CaptureBackbufferToFile(relNoExt + suffix, stemFull + suffix, scale,
                                                          quality, false, 512, !MonitorUiVisible(),
                                                          x => tex = x);
                    if (!_Truthy(fr["ok"])) { failed = fr; break; }
                    if (_Truthy(fr["content"]["blankFrame"])) blanks++;
                    row["image"] = fr["content"]["path"];
                    paths.Add(fr["content"]["path"]);
                    kept.Add(tex);
                }

                JSONClass vs = ViewSetSummary(s, results, tally);
                if (aborted)
                {
                    vs["aborted"].AsBool = true;
                    vs["captured"].AsBool = false;
                    stopped = "mode 'view-set': stopped by a reset before every angle was captured";
                    stoppedContent = vs;
                    yield break;
                }
                if (failed != null)
                {
                    reply.Send(Err("internal", "mode 'view-set': capture failed at an angle ("
                        + failed["error"].Value + "); content holds the rows scored so far", vs));
                    yield break;
                }
                if (kept.Count == 0)
                {
                    vs["captured"].AsBool = false;   // no known angle: nothing to capture
                    reply.Send(Ok(vs));
                    yield break;
                }
                JSONNode strip = ComposeStrip(kept, relPath, fullPath, quality, paths, numbers,
                                              firstAt, lastAt, blanks, false, rigPrevX);
                if (!_Truthy(strip["ok"]))
                {
                    reply.Send(strip);
                    yield break;
                }
                vs["captured"].AsBool = true;
                foreach (string k in new[] { "strip", "frameW", "frameH", "w", "h", "blankFrames",
                                             "frameNumbers", "intervalMs" })
                    vs[k] = strip["content"][k];
                vs["monitorRigOffsetNormalized"].AsFloat = rigPrevX;
                reply.Send(Ok(vs));
            }
            finally
            {
                Camera.onPreCull -= hold;
                for (int i = 0; i < kept.Count; i++)
                    if (kept[i] != null) UnityEngine.Object.Destroy(kept[i]);
                ClearSpecRules();
                RestoreMonitorRig(rigPrevX);
                _viewSetCapturing = false;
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
                if (_viewSetAbort)
                {
                    // After the rig offset is back and the UI is shown (which moves the view sideways), so
                    // the view lands where the user had it.
                    _viewSetAbort = false;
                    JSONNode back = ResetView();
                    if (stopped != null)
                    {
                        // ResetView keeps its snapshot exactly when the view did not come back.
                        bool restored = !_viewSnapshotTaken;
                        stoppedContent["viewRestored"].AsBool = restored;
                        reply.Send(Err("indeterminate", stopped + "; " + (restored
                            ? "the user's view is restored" : back["content"]["reason"].Value),
                            stoppedContent));
                    }
                }
                ReleaseCaptureLane(reply);
                reply.Send(Err("internal", "view-set capture ended without producing a result"));
            }
        }
    }
}
