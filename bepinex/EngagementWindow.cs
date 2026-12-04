// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-14 (a) window mode: the ANALYSIS of a run of engagement readings. Pure (no Unity calls), fed one
// reading at a time by the sampling coroutine in EngagementOps.cs, so every rule here is unit-tested
// with hand-staged timestamps. Spec: docs/superpowers/specs/2026-11-12-engagement-reading-design.md.
//
// TIME-WEIGHTED, not sample-counted: a reading stands for the interval until the next one (the last
// until the window ends). The sampler reads on frames, and frames are uneven -- a stall would
// otherwise over-weight whatever was true either side of it.
//
// ONE CLOCK for everything (review finding 2): a state change is judged by the same time the report
// charges for it -- from the first differing reading to the reading that reverts it (or to the end of
// the window). Counting readings instead made a single 0.5 s drop-out at 2 Hz a "flicker" while the
// report charged it 0.5 s out.
//
// UNREADABLE TIME (review finding 1) is never credited to the last state: Gap() closes the last
// reading's interval and the time until the next reading is reported as unreadableSeconds. Fractions
// are of the time that WAS read.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System.Collections.Generic;
using SimpleJSON;

namespace VamMcp
{
    public sealed class EngagementWindow
    {
        // Reversals are listed up to this many; the count is always the full count.
        const int MaxListedReversals = 64;
        // Readings land on float times: 0.70f - 0.55f is 0.14999998, and that must count as 0.15.
        const float TimeEpsilon = 1e-5f;

        readonly float _debounce, _reversalMin;
        readonly string[] _ladder;
        readonly float[] _ladderSeconds;

        bool _any;
        float _firstT, _prevT;
        bool _prevValid;            // the last mark was a reading (true) or a gap (false)
        bool _prevEngaged;
        bool[] _prevLadder;
        float _engagedSeconds, _readSeconds, _unreadSeconds;

        // Debounced engagement state: a change counts only once it has held for _debounce seconds.
        bool _stateKnown, _state;
        bool _candidate;
        float _candidateSince;
        int _pullOuts, _entries, _flickers;

        bool _haveDepth;
        float _depthMin, _depthMax;

        // Stroke tracking on engaged readings: 0 = direction unknown, +1 deepening, -1 withdrawing.
        bool _strokeOpen;
        int _dir;
        float _strokeStart, _ext, _extT;
        int _reversalCount;
        readonly List<JSONClass> _reversals = new List<JSONClass>();

        public EngagementWindow(float debounceSeconds, float reversalMinM, string[] ladderNames)
        {
            _debounce = debounceSeconds;
            _reversalMin = reversalMinM;
            _ladder = ladderNames ?? new string[0];
            _ladderSeconds = new float[_ladder.Length];
        }

        /// <summary>One reading at time t (seconds, any origin). ladderActive is aligned with the
        /// ladder names given to the constructor; null = no ladder reading this time.</summary>
        /// <summary>Write a float only when it is finite (review of the deferred-minors batch, M2). JSON
        /// cannot carry NaN or Infinity, and the hub's self-check refuses them, so one blown-up value
        /// turned a working call -- a STOP included -- into an error. An ABSENT key says "not measured";
        /// writing 0 would be a lie. Shared with MotionOps.</summary>
        public static void PutFinite(JSONClass o, string key, float v)
        {
            if (!float.IsNaN(v) && !float.IsInfinity(v)) o[key].AsFloat = v;
        }

        public void Add(float t, bool engaged, float depth, bool[] ladderActive)
        {
            Mark(t);
            _prevValid = true;
            _prevEngaged = engaged;
            _prevLadder = ladderActive;

            if (!_stateKnown) { _stateKnown = true; _state = engaged; }
            else Debounce(t, engaged);

            // A disengaged reading has no measured depth. It does NOT end the stroke by itself -- a
            // flicker is not a pull-out (review finding 3); a CONFIRMED pull-out ends it (Confirm).
            if (!engaged) return;
            if (!_haveDepth) { _haveDepth = true; _depthMin = _depthMax = depth; }
            if (depth < _depthMin) _depthMin = depth;
            if (depth > _depthMax) _depthMax = depth;
            Stroke(t, depth);
        }

        /// <summary>The landmarks could not be read at time t: the last reading's interval ends here
        /// and the time until the next reading is unreadable. A pending change and the stroke are
        /// dropped -- nothing is known about them across the gap.</summary>
        public void Gap(float t)
        {
            Mark(t);
            _prevValid = false;
            _candidate = false;
            _strokeOpen = false;
        }

        void Mark(float t)
        {
            if (!_any)
            {
                _any = true;
                _firstT = t;
            }
            else
            {
                Credit(t - _prevT);
            }
            _prevT = t;
        }

        void Credit(float dt)
        {
            if (dt <= 0f) return;
            if (!_prevValid) { _unreadSeconds += dt; return; }
            _readSeconds += dt;
            if (_prevEngaged) _engagedSeconds += dt;
            if (_prevLadder == null) return;
            for (int i = 0; i < _ladderSeconds.Length && i < _prevLadder.Length; i++)
                if (_prevLadder[i]) _ladderSeconds[i] += dt;
        }

        bool HeldLongEnough(float t)
        {
            return t - _candidateSince + TimeEpsilon >= _debounce;
        }

        void Debounce(float t, bool engaged)
        {
            if (engaged == _state)
            {
                if (!_candidate) return;
                // The other state lasted from _candidateSince until now: judge it by that time.
                _candidate = false;
                if (!HeldLongEnough(t)) { _flickers++; return; }
                Confirm(!engaged);
                // The confirmed state just changed, so THIS reading is the first of a change back.
                _candidate = true;
                _candidateSince = t;
                return;
            }
            if (!_candidate) { _candidate = true; _candidateSince = t; }
            if (HeldLongEnough(t)) { _candidate = false; Confirm(engaged); }
        }

        void Confirm(bool newState)
        {
            _state = newState;
            if (newState) { _entries++; return; }
            _pullOuts++;
            _strokeOpen = false;   // a pull-out ends the stroke
        }

        void Stroke(float t, float depth)
        {
            if (!_strokeOpen)
            {
                _strokeOpen = true;
                _dir = 0;
                _strokeStart = depth;
                return;
            }
            if (_dir == 0)
            {
                if (depth - _strokeStart >= _reversalMin) { _dir = 1; _ext = depth; _extT = t; }
                else if (_strokeStart - depth >= _reversalMin) { _dir = -1; _ext = depth; _extT = t; }
                return;
            }
            if (_dir > 0)
            {
                if (depth > _ext) { _ext = depth; _extT = t; }
                else if (_ext - depth >= _reversalMin) { Reverse("deepest"); _dir = -1; _ext = depth; _extT = t; }
            }
            else
            {
                if (depth < _ext) { _ext = depth; _extT = t; }
                else if (depth - _ext >= _reversalMin) { Reverse("shallowest"); _dir = 1; _ext = depth; _extT = t; }
            }
        }

        void Reverse(string kind)
        {
            _reversalCount++;
            if (_reversals.Count >= MaxListedReversals) return;
            var e = new JSONClass();
            e["kind"] = kind;
            EngagementWindow.PutFinite(e, "depth", _ext);
            EngagementWindow.PutFinite(e, "atSeconds", _extT - _firstT);
            _reversals.Add(e);
        }

        /// <summary>A SNAPSHOT as of ``endTime``: the last reading is credited up to it and a pending change
        /// judged there, on COPIES -- nothing here changes the window (deferred minor, review of P1-14 b: a
        /// report for an earlier time used to rewind the clock, and the next reading double-counted).</summary>
        public JSONClass Report(float endTime)
        {
            var r = new JSONClass();
            if (!_any) return r;
            float engagedSeconds = _engagedSeconds, readSeconds = _readSeconds, unreadSeconds = _unreadSeconds;
            var ladderSeconds = (float[])_ladderSeconds.Clone();
            float dt = endTime - _prevT;
            if (dt > 0f)
            {
                if (!_prevValid) unreadSeconds += dt;
                else
                {
                    readSeconds += dt;
                    if (_prevEngaged) engagedSeconds += dt;
                    if (_prevLadder != null)
                        for (int k = 0; k < ladderSeconds.Length && k < _prevLadder.Length; k++)
                            if (_prevLadder[k]) ladderSeconds[k] += dt;
                }
            }
            int pullOuts = _pullOuts, entries = _entries;
            bool candidate = _candidate;
            // The last reading stands until the window ends, so a pending change is judged there too.
            if (candidate && _prevValid && HeldLongEnough(endTime))
            {
                candidate = false;
                if (_state) pullOuts++; else entries++;   // confirming the change AWAY from _state
            }
            float total = endTime - _firstT;
            EngagementWindow.PutFinite(r, "windowSeconds", total);
            EngagementWindow.PutFinite(r, "readSeconds", readSeconds);
            EngagementWindow.PutFinite(r, "unreadableSeconds", unreadSeconds);
            EngagementWindow.PutFinite(r, "engagedSeconds", engagedSeconds);
            // Fractions are of the time that was READ; with none read there is no fraction (not 0).
            if (readSeconds > 0f) EngagementWindow.PutFinite(r, "engagedFraction", engagedSeconds / readSeconds);
            r["pullOuts"].AsInt = pullOuts;
            r["entries"].AsInt = entries;
            r["flickers"].AsInt = _flickers;
            EngagementWindow.PutFinite(r, "debounceSeconds", _debounce);
            if (candidate) r["unconfirmedChangeAtEnd"].AsBool = true;
            if (_haveDepth)
            {
                EngagementWindow.PutFinite(r, "depthMin", _depthMin);
                EngagementWindow.PutFinite(r, "depthMax", _depthMax);
            }
            var rev = new JSONArray();
            foreach (JSONClass e in _reversals) rev.Add(e);
            r["reversals"] = rev;
            r["reversalCount"].AsInt = _reversalCount;
            if (_reversalCount > _reversals.Count) r["reversalsTruncated"].AsBool = true;
            EngagementWindow.PutFinite(r, "reversalMinM", _reversalMin);
            var lt = new JSONArray();
            for (int i = 0; i < _ladder.Length; i++)
            {
                var e = new JSONClass();
                e["name"] = _ladder[i];
                EngagementWindow.PutFinite(e, "activeSeconds", ladderSeconds[i]);
                if (readSeconds > 0f) EngagementWindow.PutFinite(e, "activeFraction", ladderSeconds[i] / readSeconds);
                lt.Add(e);
            }
            r["ladderTime"] = lt;
            return r;
        }
    }
}
