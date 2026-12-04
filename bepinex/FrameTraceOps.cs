// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-036 (spec docs/superpowers/specs/2026-11-27-frame-trace-design.md): `frames start {trace}` --
// a raw per-frame trace of a SOURCE (a [CameraRig] device, any rigidbody, a controller) against a
// TARGET, for latency cross-correlation (Possession Manager's live build loop).
//
// WHEN A ROW IS TAKEN, and why. SteamVR.dll's SteamVR_Behaviour updates device poses in Update,
// LateUpdate, FixedUpdate AND Application.onBeforeRender (Cecil, 2026-11-27), and a body follows its
// controller through physics and LateUpdate. A row taken in our Update (where the prototype took
// it) can hold a pose that is replaced before the frame is drawn, in an order relative to VaM's own
// scripts nobody specifies -- a bias of up to a frame in the very number the trace exists to
// measure. So a coroutine takes the row at END OF FRAME: after all of that, and after the render,
// so both poses are the ones DRAWN. Frame TIMES stay measured in Update (FrameOps).
//
// The endpoints resolve through VaM's own RigidbodyNameToRigidbody first (a plain rbMap lookup,
// IL) -- the lookup Possession Manager's links use, so the trace follows the very body a link
// follows -- then Atom:controller, then an atom's main controller.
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
        /// <summary>A trace run's longest window: 165,001 rows (about 11 MB) at the 500 FPS floor.</summary>
        internal const float TraceMaxSeconds = 300f;
        const string TraceDir = "Saves/vam_mcp/traces";
        const string CameraRigPrefix = "[CameraRig]:";

        internal const string TraceMeansWhat =
            "one row per rendered frame, taken at END of frame (after LateUpdate, the VR before-render "
            + "pose update and the render: the poses that were drawn); t = seconds since the first row "
            + "on the frame clock; positions in metres and rotations as quaternions, both in world "
            + "space; st = SIMULATED seconds (game time: behind t when VaM runs slow, e.g. "
            + "unfocused); sact/tact = 0 where that endpoint's GameObject or atom was off. A destroyed "
            + "endpoint ends the run (trace-gone; `lost` names it). A path near 0 means that "
            + "endpoint never moved (or the device was not tracked)";

        sealed class TraceEndpoint
        {
            public string Spec, Kind, Name;
            public Transform T;
            public Atom Atom;
            public Rigidbody Rb;            // the resolved rigidbody, when it was one
            public FreeControllerV3 Fc;     // the controller it is, or whose own body it is
        }

        FrameTrace _traceBuf;          // reused by every trace run that fits
        bool _traceRun;                // this run records a trace
        bool _traceHasT0, _traceWriteTried, _traceWritten;
        bool _traceTestThrow;          // unit tier only: make the next row fail
        double _traceT0, _traceSim0;
        int _traceGen;
        string _tracePath, _traceFull, _traceWriteError, _traceLost;
        JSONClass _traceLinkStart, _traceLinkEnd;
        TraceEndpoint _traceSrc, _traceTgt;
        WaitForEndOfFrame _traceEof;

        /// <summary>Parse and resolve a start's `trace`; null when it is fine (or absent), else the
        /// refusal. Commits nothing: `TraceBegin` does, once the whole start has been accepted.</summary>
        JSONNode TraceCheck(JSONNode trace, float seconds, out TraceEndpoint src, out TraceEndpoint tgt,
                            out string path, out string full)
        {
            src = null; tgt = null; path = null; full = null;
            if (!(trace is JSONClass)) return Err("bad_request", "'trace' must be {source, target}");
            string s = trace["source"].Value, t = trace["target"].Value;
            if (s == "" || t == "")
                return Err("bad_request", "trace needs both 'source' and 'target' (e.g. "
                    + "'[CameraRig]:LeftHand' and 'Person:hip')");
            if (seconds > TraceMaxSeconds)
                return Err("bad_request", "with a trace 'maxSeconds' is at most " + TraceMaxSeconds
                    + " (its rows are preallocated)");
            path = trace["path"].Value;
            full = path == "" ? null : ResolveUnderSaves(path);
            string root = ResolveUnderSaves(TraceDir + "/x");
            root = root == null ? null : Path.GetDirectoryName(root) + Path.DirectorySeparatorChar;
            if (full == null || root == null
                || !full.StartsWith(root, StringComparison.OrdinalIgnoreCase)
                || !full.EndsWith(".csv", StringComparison.OrdinalIgnoreCase))
                return Err("permission_denied", "a trace is written by the hub under " + TraceDir
                    + "/ as a .csv (was '" + path + "')");
            SuperController sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            src = ResolveTraceEndpoint(sc, s);
            if (src == null) return TraceNotFound(sc, "source", s);
            tgt = ResolveTraceEndpoint(sc, t);
            if (tgt == null) return TraceNotFound(sc, "target", t);
            return null;
        }

        /// <summary>Rigidbody first (VaM's own rbMap: devices and "Atom:rigidbody"), then
        /// "Atom:controller" (bare or suffixed), then "Atom" (its main controller).</summary>
        TraceEndpoint ResolveTraceEndpoint(SuperController sc, string spec)
        {
            int colon = spec.LastIndexOf(':');
            Rigidbody rb = sc.RigidbodyNameToRigidbody(spec);
            if (rb != null && rb.transform != null)
            {
                bool device = spec.StartsWith(CameraRigPrefix, StringComparison.Ordinal);
                FreeControllerV3 own = device || rb.gameObject == null
                    ? null : rb.gameObject.GetComponent<FreeControllerV3>();
                return new TraceEndpoint
                {
                    Spec = spec,
                    Kind = device ? "device" : own != null ? "controller" : "body",
                    Name = rb.name,
                    T = rb.transform,
                    Atom = device || colon <= 0 ? null : sc.GetAtomByUid(spec.Substring(0, colon)),
                    Rb = rb,
                    Fc = own,
                };
            }
            Atom atom = sc.GetAtomByUid(colon > 0 ? spec.Substring(0, colon) : spec);
            if (atom == null) return null;
            FreeControllerV3 fc = ResolveController(atom, colon > 0 ? spec.Substring(colon + 1) : "");
            if (fc == null) return null;
            return new TraceEndpoint
            {
                Spec = spec, Kind = "controller", Name = fc.name, T = fc.transform, Atom = atom, Fc = fc,
            };
        }

        static JSONNode TraceNotFound(SuperController sc, string which, string spec)
        {
            var rigs = new JSONArray();
            var listed = new System.Text.StringBuilder();
            string[] names = sc.rigidbodyNames;
            if (names != null)
                foreach (string n in names)
                {
                    if (n == null || !n.StartsWith(CameraRigPrefix, StringComparison.Ordinal)) continue;
                    rigs.Add(n);
                    if (listed.Length > 0) listed.Append(", ");
                    listed.Append(n);
                }
            var detail = new JSONClass();
            detail["cameraRig"] = rigs;
            return Err("not_found", "trace " + which + " '" + spec + "' is neither a rigidbody VaM "
                + "can link to ('Atom:rigidbody', or a device: "
                + (listed.Length > 0 ? listed.ToString() : "none in this VaM session") + ") nor a "
                + "controller ('Atom:controller' or 'Atom')", detail);
        }

        /// <summary>Commit a checked trace to the run that is starting (or clear it: no trace).</summary>
        void TraceBegin(bool on, TraceEndpoint src, TraceEndpoint tgt, string path, string full, int framesCapacity)
        {
            _traceGen++;
            _traceRun = on;
            _traceHasT0 = false;
            _traceWriteTried = false;
            _traceWritten = false;
            _traceWriteError = null;
            _traceLost = null;
            _traceTestThrow = false;
            _traceSrc = src;
            _traceTgt = tgt;
            _tracePath = path;
            _traceFull = full;
            _traceLinkStart = TraceLink(tgt, src);
            _traceLinkEnd = null;
            if (!on) return;
            int rows = framesCapacity + 1;   // the first frame gets a row; the frame clock's first tick does not
            if (_traceBuf == null || _traceBuf.Capacity < rows) _traceBuf = new FrameTrace(rows);
            _traceBuf.Reset(rows);
            if (_traceEof == null) _traceEof = new WaitForEndOfFrame();
            StartCoroutine(TraceLoop(_traceGen));
        }

        IEnumerator TraceLoop(int gen)
        {
            while (_framesRunning && _traceRun && gen == _traceGen)
            {
                yield return _traceEof;
                if (!_framesRunning || gen != _traceGen) yield break;
                SampleTrace();
            }
        }

        static bool TraceGone(TraceEndpoint e)
        {
            return e.T == null || (e.Atom != null && e.Atom.destroyed);
        }

        static bool TraceActive(TraceEndpoint e)
        {
            return (e.Atom == null || e.Atom.on) && e.T.gameObject.activeInHierarchy;
        }

        /// <summary>One row: what the coroutine runs at end of frame.</summary>
        void SampleTrace()
        {
            if (!_framesRunning || !_traceRun) return;
            try
            {
                if (_traceTestThrow) throw new InvalidOperationException("staged trace failure");
                bool srcGone = TraceGone(_traceSrc);
                if (srcGone || TraceGone(_traceTgt))
                {
                    _traceLost = srcGone ? "source" : "target";
                    FramesStop("trace-gone");
                    return;
                }
                double now = FramesClock();
                if (!_traceHasT0) { _traceHasT0 = true; _traceT0 = now; _traceSim0 = Time.time; }
                Transform s = _traceSrc.T, t = _traceTgt.T;
                if (!_traceBuf.Add(Time.frameCount, now - _traceT0, (double)Time.time - _traceSim0,
                                   s.position, s.rotation, TraceActive(_traceSrc),
                                   t.position, t.rotation, TraceActive(_traceTgt)))
                    FramesStop("capacity");
            }
            catch (Exception e)
            {
                // Lesson G-17: the full stack, and nothing may escape the coroutine -- an exception
                // out of here kills it silently while the frames run goes on with a stalled trace.
                Logger.LogError("[vam-mcp] frames: the trace stopped on an error: " + e);
                try { FramesStop("error: " + e.GetType().Name + ": " + e.Message); }
                catch (Exception inner) { Logger.LogError("[vam-mcp] frames: stopping failed too: " + inner); }
            }
        }

        /// <summary>Lesson T-10: what a controller target is linked to, and whether that is the
        /// traced source -- so a link that was never made cannot pass as a direct link in a
        /// link-vs-Embody comparison. Null for a body or device target (it has no link).</summary>
        static JSONClass TraceLink(TraceEndpoint target, TraceEndpoint source)
        {
            if (target == null || target.Fc == null) return null;
            FreeControllerV3 fc = target.Fc;
            Rigidbody to = fc.linkToRB;
            var c = new JSONClass();
            c["linkedTo"] = to == null ? "" : to.name;
            c["toSource"].AsBool = to != null && source != null && source.Rb != null
                && ReferenceEquals(to, source.Rb);
            c["positionState"] = fc.currentPositionState.ToString();
            c["rotationState"] = fc.currentRotationState.ToString();
            return c;
        }

        /// <summary>Called from FramesStop, whatever ended the run: write the file once.</summary>
        void TraceEnd()
        {
            if (!_traceRun || _traceWriteTried) return;
            _traceWriteTried = true;
            if (!TraceGone(_traceTgt)) _traceLinkEnd = TraceLink(_traceTgt, _traceSrc);
            _traceWriteError = _traceBuf.WriteCsv(_traceFull);
            _traceWritten = _traceWriteError == null;
            if (!_traceWritten)
                Logger.LogError("[vam-mcp] frames: the trace could not be written: " + _traceWriteError);
        }

        /// <summary>The report's `trace` object, or null for a run without one.</summary>
        JSONClass TraceReport()
        {
            if (!_traceRun) return null;
            var c = new JSONClass();
            c["source"] = _traceSrc.Spec;
            c["sourceKind"] = _traceSrc.Kind;
            c["sourceName"] = _traceSrc.Name;
            c["target"] = _traceTgt.Spec;
            c["targetKind"] = _traceTgt.Kind;
            c["targetName"] = _traceTgt.Name;
            c["rows"].AsInt = _traceBuf.Rows;
            c["capacity"].AsInt = _traceBuf.Limit;
            c["capped"].AsBool = _traceBuf.Full;
            if (_traceLost != null) c["lost"] = _traceLost;
            EngagementWindow.PutFinite(c, "seconds", (float)_traceBuf.Seconds);
            EngagementWindow.PutFinite(c, "sourcePathM", (float)_traceBuf.SourcePathM);
            EngagementWindow.PutFinite(c, "targetPathM", (float)_traceBuf.TargetPathM);
            c["sourceInactiveRows"].AsInt = _traceBuf.SourceInactiveRows;
            c["targetInactiveRows"].AsInt = _traceBuf.TargetInactiveRows;
            if (_traceBuf.Rows > 0)
            {
                c["sourceRangeM"] = VecNode(_traceBuf.SourceRange);
                c["targetRangeM"] = VecNode(_traceBuf.TargetRange);
            }
            if (_traceLinkStart != null) c["targetLinkStart"] = _traceLinkStart;
            if (_traceLinkEnd != null) c["targetLinkEnd"] = _traceLinkEnd;
            if (_traceWriteTried)
            {
                // The end-of-run figures (a sort): once, never in the window being measured.
                TraceSummary sum = _traceBuf.Summarise();
                EngagementWindow.PutFinite(c, "sourcePeakSpeedMps", sum.SourcePeakSpeed);
                EngagementWindow.PutFinite(c, "sourceP90SpeedMps", sum.SourceP90Speed);
                EngagementWindow.PutFinite(c, "targetPeakSpeedMps", sum.TargetPeakSpeed);
                EngagementWindow.PutFinite(c, "targetP90SpeedMps", sum.TargetP90Speed);
                EngagementWindow.PutFinite(c, "medianFrameS", (float)sum.MedianDt);
                EngagementWindow.PutFinite(c, "maxGapS", (float)sum.MaxGap);
                c["gaps"].AsInt = sum.Gaps;
            }
            c["path"] = _tracePath;
            c["written"].AsBool = _traceWritten;
            if (_traceWriteError != null) c["writeError"] = _traceWriteError;
            c["columns"] = FrameTrace.Columns;
            c["meansWhat"] = TraceMeansWhat;
            JSONArray notes = TraceNotes();
            if (notes.Count > 0) c["notes"] = notes;
            return c;
        }

        /// <summary>Below this summed travel an endpoint did not move (1 mm over the whole run).</summary>
        internal const double TraceStillM = 0.001;

        /// <summary>The archived ledger's rule, "log every plausible handle and report which one
        /// MOVED": a still endpoint is named, with what it was, so a trace of the handle while the
        /// body moved (or of an untracked device) never passes as a lag.</summary>
        JSONArray TraceNotes()
        {
            var notes = new JSONArray();
            if (_traceBuf.Rows < 2) return notes;
            if (_traceBuf.SourcePathM < TraceStillM) notes.Add(StillNote("source", _traceSrc));
            if (_traceBuf.TargetPathM < TraceStillM) notes.Add(StillNote("target", _traceTgt));
            return notes;
        }

        static string StillNote(string which, TraceEndpoint e)
        {
            string why = e.Kind == "device"
                ? "is the device tracked, and was it moved?"
                : e.Kind == "controller"
                    ? "a controller is a handle; to see the body it drives follow, trace its rigidbody "
                      + "(e.g. 'Atom:hip', see vam_core_list_body_parts)"
                    : which == "target"
                        ? "a body that does not follow its source is not linked to it"
                        : "nothing moved this body during the run";
            return which + " '" + e.Spec + "' never moved (" + e.Kind + " '" + e.Name + "'): " + why;
        }

        /// <summary>The start reply's `trace`: the report plus where each endpoint was.</summary>
        JSONClass TraceStartReport()
        {
            JSONClass c = TraceReport();
            if (c == null) return null;
            c["sourceStart"] = VecNode(_traceSrc.T.position);
            c["targetStart"] = VecNode(_traceTgt.T.position);
            return c;
        }
    }
}
