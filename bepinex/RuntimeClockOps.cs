// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp P7-05: HOW FAST IS VaM RUNNING -- measured on the main thread, reported in the heartbeat.
//
// THE FAILURE: physics settles in SIMULATED time, and VaM's simulation falls behind the wall clock
// whenever frames are slow. Desktop physics runs 72 Hz with at most 2 steps per rendered frame
// (UserPreferences.SyncPhysics sets maximumDeltaTime), so at the ~10-15 fps VaM renders while
// unfocused the sim ran at ~40% of real time (live 2026-10-09) and every wall-clock wait an agent
// chose was ~2.4x too short. Nothing on the surface said so.
//
// Only the MAIN thread may read Unity's clocks, and the heartbeat is sent from the CONNECTION
// thread, so Update() measures over a rolling window and publishes a snapshot under a lock.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // Long enough that one slow frame is not "the frame rate", short enough to follow a change
        // of focus within a heartbeat or two.
        const float RuntimeClockWindowSec = 1f;
        // A measurement older than this many windows means the MAIN thread has stopped ticking (a
        // scene-load freeze, a stalled plugin) while the connection thread keeps sending heartbeats.
        const float RuntimeClockStaleWindows = 3f;

        // When the last window was PUBLISHED, on a clock that is safe to read from the connection
        // thread (Unity's clocks are main-thread only). Injectable for the unit tier.
        Func<double> _rcNow = () =>
            (double)System.Diagnostics.Stopwatch.GetTimestamp() / System.Diagnostics.Stopwatch.Frequency;
        double _rcPublishedAt;

        readonly object _runtimeLock = new object();
        float _rcRealStart = -1f, _rcSimStart;
        int _rcFrames;
        // The last COMPLETED window. Absent (fps < 0) until one has completed: a rate from two
        // frames is noise presented as a measurement.
        float _rcFps = -1f, _rcSpeed = -1f;
        bool _rcFocused = true;
        // Spec 2026-11-20 (perf request 1, bonus): Unity's heap figures, sampled with the window on
        // the MAIN thread (Unity's Profiler is main-thread API) and sent with the heartbeat. A
        // figure Unity cannot give (0, or a throw) is -1 here and left OUT of the payload.
        long _rcMonoUsed = -1, _rcMonoHeap = -1, _rcAllocated = -1, _rcReserved = -1;
        // Perf request G (spec 2026-11-20 vr-status, perf-review ruling 1): Unity's own XR state,
        // built on the MAIN thread with the window and never changed after it is published, so the
        // connection thread can send the same node until the next window replaces it.
        JSONClass _rcXr;

        /// <summary>Unity's XR state now. Each read is guarded alone: a read that throws (no XR
        /// runtime) leaves only its own field out. Main thread only.</summary>
        static JSONClass XrSnapshot()
        {
            var x = new JSONClass();
            XrBool(x, "enabled", () => UnityEngine.XR.XRSettings.enabled);
            XrText(x, "loadedDeviceName", () => UnityEngine.XR.XRSettings.loadedDeviceName);
            XrBool(x, "isDeviceActive", () => UnityEngine.XR.XRSettings.isDeviceActive);
            XrBool(x, "isPresent", () => UnityEngine.XR.XRDevice.isPresent);
            XrText(x, "model", () => UnityEngine.XR.XRDevice.model);
            XrFloat(x, "refreshRate", () => UnityEngine.XR.XRDevice.refreshRate);
            XrText(x, "userPresence", () => UnityEngine.XR.XRDevice.userPresence.ToString());
            XrInt(x, "eyeTextureWidth", () => UnityEngine.XR.XRSettings.eyeTextureWidth);
            XrInt(x, "eyeTextureHeight", () => UnityEngine.XR.XRSettings.eyeTextureHeight);
            XrFloat(x, "eyeTextureResolutionScale",
                    () => UnityEngine.XR.XRSettings.eyeTextureResolutionScale);
            return x;
        }

        static void XrBool(JSONClass x, string key, Func<bool> read)
        {
            try { x[key] = read() ? "true" : "false"; }
            catch (Exception) { }
        }

        static void XrText(JSONClass x, string key, Func<string> read)
        {
            try
            {
                string v = read();
                if (v != null) x[key] = v;
            }
            catch (Exception) { }
        }

        static void XrFloat(JSONClass x, string key, Func<float> read)
        {
            try { x[key] = FloatNode(read()); }
            catch (Exception) { }
        }

        static void XrInt(JSONClass x, string key, Func<int> read)
        {
            try { x[key] = read().ToString(System.Globalization.CultureInfo.InvariantCulture); }
            catch (Exception) { }
        }

        static long HeapFigure(Func<long> read)
        {
            try
            {
                long v = read();
                return v > 0 ? v : -1;
            }
            catch (Exception)
            {
                return -1;
            }
        }

        void TickRuntimeClock()
        {
            float real = Time.realtimeSinceStartup;
            float sim = Time.time;
            if (_rcRealStart < 0f)
            {
                _rcRealStart = real;
                _rcSimStart = sim;
                _rcFrames = 0;
                return;
            }
            _rcFrames++;
            float span = real - _rcRealStart;
            if (span < RuntimeClockWindowSec) return;
            float fps = _rcFrames / span;
            float speed = (sim - _rcSimStart) / span;
            bool focused = Application.isFocused;
            long monoUsed = HeapFigure(UnityEngine.Profiling.Profiler.GetMonoUsedSizeLong);
            long monoHeap = HeapFigure(UnityEngine.Profiling.Profiler.GetMonoHeapSizeLong);
            long allocated = HeapFigure(UnityEngine.Profiling.Profiler.GetTotalAllocatedMemoryLong);
            long reserved = HeapFigure(UnityEngine.Profiling.Profiler.GetTotalReservedMemoryLong);
            JSONClass xr = XrSnapshot();
            lock (_runtimeLock)
            {
                _rcXr = xr;
                _rcFps = fps;
                _rcSpeed = speed;
                _rcFocused = focused;
                _rcMonoUsed = monoUsed;
                _rcMonoHeap = monoHeap;
                _rcAllocated = allocated;
                _rcReserved = reserved;
                _rcPublishedAt = _rcNow();
            }
            _rcRealStart = real;
            _rcSimStart = sim;
            _rcFrames = 0;
        }

        static void AddHeapFigure(JSONClass p, string key, long value)
        {
            // A string, as SimpleJSON sends every number: a long past int range must not be cut.
            if (value > 0) p[key] = value.ToString(System.Globalization.CultureInfo.InvariantCulture);
        }

        /// <summary>The heartbeat's payload. Safe to call from the connection thread.</summary>
        JSONClass RuntimeStatusPayload()
        {
            var p = new JSONClass();
            lock (_runtimeLock)
            {
                if (_rcFps < 0f) return p;
                // Review of P7-05: say how OLD the measurement is, and withhold the numbers once it
                // is stale -- re-sending "60 fps" about a frozen game is a plausible lie.
                double ago = _rcNow() - _rcPublishedAt;
                p["measuredAgoSec"] = FloatNode((float)ago);
                if (ago > RuntimeClockStaleWindows * RuntimeClockWindowSec) return p;
                p["fps"] = FloatNode(_rcFps);
                p["physicsSpeed"] = FloatNode(_rcSpeed);
                p["focused"].AsBool = _rcFocused;
                AddHeapFigure(p, "monoUsedBytes", _rcMonoUsed);
                AddHeapFigure(p, "monoHeapBytes", _rcMonoHeap);
                AddHeapFigure(p, "allocatedBytes", _rcAllocated);
                AddHeapFigure(p, "reservedBytes", _rcReserved);
                if (_rcXr != null) p["xr"] = _rcXr;
            }
            return p;
        }
    }
}
