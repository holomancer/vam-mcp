// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// `frames` start/status/stop. A collector that runs INSIDE VaM, one sample
// per rendered frame from the bridge's Update(), so a 30-60 s (or a full 11-minute) window is
// not bound by the hub's op lane. Frame time is the WALL CLOCK between ticks (a Stopwatch,
// never clamped); the statistics live in FrameStats (pure, preallocated). Same lifecycle as the
// motion driver (single state, mode switch, report, stop causes, try/catch-once).
using System;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        internal const float FramesMaxSeconds = 1200f;
        internal const float FramesDefaultSeconds = 300f;
        internal const float FramesDefaultHitchMs = 50f;
        internal const int FramesWorst = 20;
        /// <summary>How many of the newest per-second points a RUNNING status carries.</summary>
        internal const int FramesSeriesTail = 10;
        /// <summary>The capacity floor in FPS: VaM's cap is 300, but with vsync on
        /// targetFrameRate is ignored and a >300 Hz monitor sets the rate.</summary>
        internal const int FramesFloorFps = 500;

        internal const string FramesUnits =
            "frame times are milliseconds of WALL CLOCK between rendered frames (never clamped, unlike "
            + "deltaTime's 0.333 s rail); perfMon figures are the means of MeshVR.PerfMon's own per-frame "
            + "times in ms -- totalTimeMs is its main-thread preRender + render time, not the frame time "
            + "(on a GPU-bound scene fps is far below 1000/totalTimeMs); fps = frames / seconds; "
            + "fpsMeanPerFrame = the mean of 1000/frameMs (MacGruber's form, unclamped); PerfMon's timer "
            + "resolution decays with VaM's uptime (uptimeS)";

        FrameStats _frames;
        // Segments (MacGruber): the bound storable's StartScene param and EndScene action, OUR wrappers,
        // and what each wrapper last wrapped (put back on stop only if the field still holds ours).
        Atom _fsAtom;
        string _fsAtomUid, _fsStorableId;
        JSONStorable _fsStorable;
        JSONStorableString _fsParam;
        JSONStorableAction _fsAction;
        JSONStorableString.SetStringCallback _fsStartWrapper, _fsStartInner;
        JSONStorableAction.ActionCallback _fsEndWrapper, _fsEndInner;
        bool _fsWrappedOnce;
        int _fsRewraps;
        bool _framesRunning, _framesHasLast;
        string _framesStopReason;
        float _framesMaxSeconds, _framesEndUptime;
        double _framesT0, _framesLast, _framesEnd;
        double _framesStartUtc;
        int _framesLastGc, _framesLoading, _framesCapacity, _fsCleared;
        JSONClass _framesFinal;          // the report once the run ended, computed once
        bool _framesTestThrow;           // unit tier only: make the next tick fail

        /// <summary>The frame clock. Time.realtimeSinceStartup is a FLOAT (~1 ms steps
        /// after a couple of hours of uptime, which steps p50/p99 at 300 FPS); the Stopwatch is a
        /// double wall clock. Virtual so the unit tier stages it.</summary>
        internal virtual double FramesClock()
        {
            return System.Diagnostics.Stopwatch.GetTimestamp() / (double)System.Diagnostics.Stopwatch.Frequency;
        }

        /// <summary>Test seam: the next tick throws (the try/catch-once path).</summary>
        internal void T_FramesBreak() { _framesTestThrow = true; }

        /// <summary>Test seam: one rendered frame, exactly what Update runs.</summary>
        public void T_FramesTick() { TickFrames(); }

        JSONNode FramesOp(JSONNode args)
        {
            string mode = args["mode"].Value;
            switch (mode)
            {
                case "start": return FramesStart(args);
                case "status": return Ok(FramesReport());
                case "stop":
                    // The hub's lease-release stop names itself (as motion's does); anything else is "stopped".
                    if (_framesRunning)
                        FramesStop(args["reason"].Value == "lease-released" ? "lease-released" : "stopped");
                    return Ok(FramesReport());
                default:
                    return Err("bad_request", "'mode' must be start, status or stop (was '" + mode + "')");
            }
        }

        JSONNode FramesStart(JSONNode args)
        {
            if (_framesRunning)
                return Err("precondition_failed",
                    "a run is already collecting; stop it first (status shows it)");
            float hitch = args["hitchMs"] != null && args["hitchMs"].Value != ""
                ? args["hitchMs"].AsFloat : FramesDefaultHitchMs;
            float seconds = args["maxSeconds"] != null && args["maxSeconds"].Value != ""
                ? args["maxSeconds"].AsFloat : FramesDefaultSeconds;
            if (!(hitch > 0f) || float.IsInfinity(hitch))
                return Err("bad_request", "'hitchMs' must be a number of milliseconds above 0");
            if (!(seconds > 0f) || seconds > FramesMaxSeconds)
                return Err("bad_request",
                    "'maxSeconds' must be above 0 and at most " + FramesMaxSeconds);

            JSONNode seg = args["segments"];
            bool bind = seg is JSONClass;
            Atom atom = null;
            JSONStorableString param = null;
            JSONStorableAction action = null;
            if (bind)
            {
                string why = ResolveSegments(seg, out atom, out param, out action);
                if (why != null) return Err("bad_request", "segments: " + why);
            }

            // A trace is checked and resolved before anything starts; started once the whole start is accepted.
            bool traced = Supplied(args["trace"]);
            TraceEndpoint src = null, tgt = null;
            string tracePath = null, traceFull = null;
            if (traced)
            {
                JSONNode refusal = TraceCheck(args["trace"], seconds, out src, out tgt, out tracePath, out traceFull);
                if (refusal != null) return refusal;
            }

            // Size for the higher of the target frame rate and FramesFloorFps (500; VaM's own cap is 300).
            int fps = Math.Max(Application.targetFrameRate, FramesFloorFps);
            // x1.1 margin, in decimal steps (fps * seconds * 1.1 in floats rounds 3300 up to 3301).
            _framesCapacity = (int)Math.Ceiling(fps * (double)seconds * 11.0 / 10.0);
            _frames = new FrameStats(_framesCapacity, hitch, (int)Math.Ceiling(seconds));
            _framesMaxSeconds = seconds;
            _framesRunning = true;
            _framesHasLast = false;
            _framesStopReason = null;
            _framesLoading = 0;
            _fsRewraps = 0;
            _fsCleared = 0;
            _fsWrappedOnce = false;
            _framesFinal = null;
            _framesTestThrow = false;
            TraceBegin(traced, src, tgt, tracePath, traceFull, _framesCapacity);
            if (bind)
            {
                _fsAtom = atom;
                _fsAtomUid = atom.uid;
                _fsStorableId = seg["storable"].Value;
                _fsStorable = atom.GetStorableByID(_fsStorableId);
                _fsParam = param;
                _fsAction = action;
                _fsStartWrapper = v =>
                {
                    if (_framesRunning && !string.IsNullOrEmpty(v)) _frames.StartSegment(v);
                    if (_fsStartInner != null) _fsStartInner(v);
                };
                _fsEndWrapper = () =>
                {
                    if (_framesRunning) _frames.EndSegment(false);
                    if (_fsEndInner != null) _fsEndInner();
                };
                RewrapSegments();
            }
            else
            {
                _fsAtom = null;
                _fsParam = null;
                _fsAction = null;
            }

            var c = new JSONClass();
            c["started"].AsBool = true;
            c["capacity"].AsInt = _framesCapacity;
            EngagementWindow.PutFinite(c, "maxSeconds", seconds);
            EngagementWindow.PutFinite(c, "hitchMs", hitch);
            JSONClass traceStart = TraceStartReport();
            if (traceStart != null) c["trace"] = traceStart;
            string traceEnds = traceStart != null ? ", an endpoint gone (trace-gone)" : "";
            string segmentEnds = bind ? ", the segment source gone (segments-gone)" : "";
            c["meansWhat"] = "collecting one sample per rendered frame (wall clock between frames, the "
                + "PerfMon times, a GC flag) until stop, maxSeconds, a full buffer" + traceEnds + segmentEnds
                + ", the VaM lease being released or a lost hub link; "
                + "status while running gives the cheap figures, stop gives percentiles and the worst frames";
            return Ok(c);
        }

        void TickFrames()
        {
            if (!_framesRunning) return;
            try
            {
                if (_framesTestThrow) throw new InvalidOperationException("staged tick failure");
                double now = FramesClock();
                if (!HubConnected()) { FramesStop("link-lost"); return; }
                int gcNow = GC.CollectionCount(0);
                if (!_framesHasLast)
                {
                    _framesHasLast = true;
                    _framesLast = now;
                    _framesT0 = now;
                    _framesLastGc = gcNow;
                    // The worst frames' UTC is this epoch + their offset from this same tick.
                    _framesStartUtc = (DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0,
                        DateTimeKind.Utc)).TotalSeconds;
                    return;
                }
                float ms = (float)((now - _framesLast) * 1000.0);
                _framesLast = now;
                bool gc = gcNow != _framesLastGc;
                _framesLastGc = gcNow;
                SuperController sc = SuperController.singleton;
                if (sc != null && sc.isLoading) _framesLoading++;
                if (_fsParam != null)
                {
                    // Identity, not Unity's `!=` (a destroyed atom == null there, so a
                    // removed atom read as "still here"); and the plugin storable too -- a reloaded
                    // plugin is a NEW storable under the same id, and the old one records nothing.
                    if (sc == null || _fsAtom == null
                        || !ReferenceEquals(sc.GetAtomByUid(_fsAtomUid), _fsAtom)
                        || !ReferenceEquals(_fsAtom.GetStorableByID(_fsStorableId), _fsStorable))
                    {
                        FramesStop("segments-gone");
                        return;
                    }
                    RewrapSegments();
                }
                var perf = new PerfSample(MeshVR.PerfMon.totalTime, MeshVR.PerfMon.physicsTime,
                    MeshVR.PerfMon.scriptsTime, MeshVR.PerfMon.preRenderTime, MeshVR.PerfMon.renderTime,
                    MeshVR.PerfMon.waitTime);
                if (!_frames.Add(ms, gc, perf, (float)(now - _framesT0))) { FramesStop("capacity"); return; }
                if (now - _framesT0 >= _framesMaxSeconds) FramesStop("max-seconds");
            }
            catch (Exception e)
            {
                FramesStop("error: " + e.GetType().Name + ": " + e.Message);
                Logger.LogError("[vam-mcp] frames: the collector stopped on an error: " + e.Message);
            }
        }

        void FramesStop(string reason)
        {
            if (!_framesRunning) return;
            _framesRunning = false;
            _framesStopReason = reason;
            _framesEndUptime = Time.realtimeSinceStartup;
            _framesEnd = _framesHasLast ? FramesClock() : _framesT0;
            // A run that ends inside a segment (max-seconds on a run as long as MacGruber's ~671 s
            // benchmark, a stop, a lost link) leaves that segment PARTIAL -- marked, never passed
            // as full.
            if (_frames != null && _frames.SegmentOpen) _frames.EndSegment(true);
            UnwrapSegments();
            TraceEnd();   // whatever ended the run, the rows are written
        }

        /// <summary>Resolve the segment binding; the reason it cannot be bound, or null.</summary>
        static string ResolveSegments(JSONNode seg, out Atom atom, out JSONStorableString param,
                                      out JSONStorableAction action)
        {
            atom = null; param = null; action = null;
            string atomUid = seg["atom"].Value, storableId = seg["storable"].Value;
            string startParam = seg["startParam"].Value, endAction = seg["endAction"].Value;
            if (atomUid == "" || storableId == "" || startParam == "" || endAction == "")
                return "give atom, storable, startParam and endAction";
            SuperController sc = SuperController.singleton;
            atom = sc != null ? sc.GetAtomByUid(atomUid) : null;
            if (atom == null) return "no atom '" + atomUid + "' in the scene";
            JSONStorable st = atom.GetStorableByID(storableId);
            if (st == null) return "atom '" + atomUid + "' has no storable '" + storableId + "'";
            param = st.GetStringJSONParam(startParam);
            if (param == null) return "storable '" + storableId + "' has no string param '" + startParam + "'";
            action = st.GetAction(endAction);
            if (action == null) return "storable '" + storableId + "' has no action '" + endAction + "'";
            return null;
        }

        /// <summary>MacGruber's runner ASSIGNS its callbacks at each run's start and NULLS
        /// them at its cleanup, so whenever a bound field is not our wrapper, wrap what is there now.
        /// A callback going from set to null with a segment open is an abort (ESC/HUD): that segment
        /// is closed as aborted.</summary>
        void RewrapSegments()
        {
            bool cleared = false;
            if (_fsParam.setCallbackFunction != _fsStartWrapper)
            {
                JSONStorableString.SetStringCallback now = _fsParam.setCallbackFunction;
                if (_fsWrappedOnce && _fsStartInner != null && now == null) cleared = true;   // see below
                _fsStartInner = now;
                _fsParam.setCallbackFunction = _fsStartWrapper;
                if (_fsWrappedOnce) _fsRewraps++;
            }
            if (_fsAction.actionCallback != _fsEndWrapper)
            {
                JSONStorableAction.ActionCallback now = _fsAction.actionCallback;
                if (_fsWrappedOnce && _fsEndInner != null && now == null) cleared = true;
                _fsEndInner = now;
                _fsAction.actionCallback = _fsEndWrapper;
                if (_fsWrappedOnce) _fsRewraps++;
            }
            _fsWrappedOnce = true;
            if (cleared)
            {
                // Counted whether or not a segment is open: an abort BETWEEN subscenes leaves none
                // open, and the count (vs. MacGruber's one cleanup per run) shows that the
                // benchmark's set was cut short.
                _fsCleared++;
                if (_frames.SegmentOpen) _frames.EndSegment(true);
            }
        }

        /// <summary>Put back what we last wrapped -- only where the field still holds our wrapper.</summary>
        void UnwrapSegments()
        {
            if (_fsParam == null) return;
            if (_fsParam.setCallbackFunction == _fsStartWrapper) _fsParam.setCallbackFunction = _fsStartInner;
            if (_fsAction.actionCallback == _fsEndWrapper) _fsAction.actionCallback = _fsEndInner;
            _fsParam = null;
            _fsAction = null;
            _fsAtom = null;
            _fsStorable = null;
        }

        JSONClass FramesReport()
        {
            var c = new JSONClass();
            if (_frames == null)
            {
                c["noRun"].AsBool = true;
                c["running"].AsBool = false;
                return c;
            }
            bool full = !_framesRunning;
            if (full && _framesFinal != null) return _framesFinal;   // computed once
            c["running"].AsBool = _framesRunning;
            if (_framesStopReason != null) c["stopReason"] = _framesStopReason;
            double end = _framesRunning ? FramesClock() : _framesEnd;
            EngagementWindow.PutFinite(c, "elapsedS", _framesHasLast ? (float)(end - _framesT0) : 0f);
            EngagementWindow.PutFinite(c, "uptimeS", _framesRunning ? Time.realtimeSinceStartup : _framesEndUptime);
            c["capacity"].AsInt = _framesCapacity;
            c["window"] = _frames.Window(full);
            c["segments"] = _frames.Segments(full);
            c["series"] = full ? _frames.Series() : _frames.Series(FramesSeriesTail);
            c["seriesPoints"].AsInt = _frames.SeriesPoints;
            if (full) c["worstFrames"] = _frames.WorstFrames(FramesWorst, _framesStartUtc);
            c["loadingFrames"].AsInt = _framesLoading;
            c["rewraps"].AsInt = _fsRewraps;
            int aborted = _frames.AbortedSegments;
            c["abortedSegments"].AsInt = aborted;
            if (_frames.SegmentsNotKept > 0) c["segmentsNotKept"].AsInt = _frames.SegmentsNotKept;
            c["aborted"].AsBool = aborted > 0;
            c["callbacksCleared"].AsInt = _fsCleared;
            JSONClass trace = TraceReport();
            if (trace != null) c["trace"] = trace;
            if (full) _framesFinal = c;
            c["units"] = FramesUnits;
            return c;
        }
    }
}
