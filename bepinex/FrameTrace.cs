// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-036 (spec docs/superpowers/specs/2026-11-27-frame-trace-design.md): the frame trace's rows.
// One row per rendered frame: the frame number, wall seconds and SIMULATED seconds since the first
// row, and the world pose (position m, rotation quaternion) of a SOURCE and a TARGET, each with
// whether its GameObject was active. Preallocated parallel arrays, so taking a row allocates
// nothing; reused across runs that fit (Boehm never shrinks its heap).
//
// The CSV is written once, when the run ends, with a FIXED-POINT formatter into one reused char
// buffer -- no allocation per number, and no culture at all. The final review read VaM's own Mono
// mscorlib: `ToString("R")` clones a NumberFormatter, builds one or two strings and re-parses per
// value, ~0.4 GB of garbage for a 300 s trace on a heap that never shrinks; and the prototype's
// current-culture ToString wrote "1,5" on a comma-decimal locale.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.IO;
using UnityEngine;

namespace VamMcp
{
    /// <summary>What a finished trace shows beyond its rows: per-endpoint peak and p90 speed (m/s,
    /// nearest rank, as FrameStats), the median row interval and the rows after a gap over twice
    /// it (a hitch hole). Unreadable (fewer than two rows) is NaN / -1, never 0.</summary>
    internal struct TraceSummary
    {
        public float SourcePeakSpeed, SourceP90Speed, TargetPeakSpeed, TargetP90Speed;
        public double MedianDt, MaxGap;
        public int Gaps;
    }

    internal sealed class FrameTrace
    {
        internal const string Columns =
            "frame,t,st,sx,sy,sz,sqx,sqy,sqz,sqw,tx,ty,tz,tqx,tqy,tqz,tqw,sact,tact";
        const int Stride = 14;
        /// <summary>Decimal places: positions to the micron, quaternion parts to 1e-7, times to 100 ns.</summary>
        const int PosPlaces = 6, RotPlaces = 7, TimePlaces = 7;

        readonly int[] _frame;
        readonly double[] _t, _st;
        readonly float[] _pose;
        readonly bool[] _sAct, _tAct;
        readonly char[] _line = new char[512];
        // The shared formatter (FixedText.cs): one instance, so its digit buffer is this trace's.
        readonly FixedText _fmt = new FixedText();
        float[] _sSpeed, _tSpeed;
        double[] _dt;
        int _rows, _limit;
        double _sPath, _tPath;
        int _sInactive, _tInactive;
        Vector3 _sMin, _sMax, _tMin, _tMax;

        internal FrameTrace(int capacity)
        {
            if (capacity < 1) capacity = 1;
            _frame = new int[capacity];
            _t = new double[capacity];
            _st = new double[capacity];
            _pose = new float[capacity * Stride];
            _sAct = new bool[capacity];
            _tAct = new bool[capacity];
            _limit = capacity;
        }

        internal int Capacity { get { return _frame.Length; } }
        /// <summary>This run's row limit (at most Capacity: a reused buffer may be larger).</summary>
        internal int Limit { get { return _limit; } }
        internal int Rows { get { return _rows; } }
        internal bool Full { get { return _rows >= _limit; } }
        internal double Seconds { get { return _rows == 0 ? 0.0 : _t[_rows - 1]; } }
        internal double SourcePathM { get { return _sPath; } }
        internal double TargetPathM { get { return _tPath; } }
        internal int SourceInactiveRows { get { return _sInactive; } }
        internal int TargetInactiveRows { get { return _tInactive; } }
        internal Vector3 SourceRange { get { return Span(_sMin, _sMax); } }
        internal Vector3 TargetRange { get { return Span(_tMin, _tMax); } }

        static Vector3 Span(Vector3 lo, Vector3 hi) { return new Vector3(hi.x - lo.x, hi.y - lo.y, hi.z - lo.z); }

        internal void Reset() { Reset(_frame.Length); }

        internal void Reset(int limit)
        {
            _limit = limit < 1 ? 1 : limit > _frame.Length ? _frame.Length : limit;
            _rows = 0;
            _sPath = _tPath = 0.0;
            _sInactive = _tInactive = 0;
        }

        /// <summary>One row; false (nothing stored) when the buffer is full.</summary>
        internal bool Add(int frame, double t, double st, Vector3 sp, Quaternion sq, bool sActive,
                          Vector3 tp, Quaternion tq, bool tActive)
        {
            if (_rows >= _limit) return false;
            int o = _rows * Stride;
            if (_rows > 0)
            {
                int p = o - Stride;
                _sPath += Dist(_pose[p], _pose[p + 1], _pose[p + 2], sp);
                _tPath += Dist(_pose[p + 7], _pose[p + 8], _pose[p + 9], tp);
                Widen(ref _sMin, ref _sMax, sp);
                Widen(ref _tMin, ref _tMax, tp);
            }
            else
            {
                _sMin = _sMax = sp;
                _tMin = _tMax = tp;
            }
            _frame[_rows] = frame;
            _t[_rows] = t;
            _st[_rows] = st;
            _pose[o] = sp.x; _pose[o + 1] = sp.y; _pose[o + 2] = sp.z;
            _pose[o + 3] = sq.x; _pose[o + 4] = sq.y; _pose[o + 5] = sq.z; _pose[o + 6] = sq.w;
            _pose[o + 7] = tp.x; _pose[o + 8] = tp.y; _pose[o + 9] = tp.z;
            _pose[o + 10] = tq.x; _pose[o + 11] = tq.y; _pose[o + 12] = tq.z; _pose[o + 13] = tq.w;
            _sAct[_rows] = sActive;
            _tAct[_rows] = tActive;
            if (!sActive) _sInactive++;
            if (!tActive) _tInactive++;
            _rows++;
            return true;
        }

        static void Widen(ref Vector3 lo, ref Vector3 hi, Vector3 v)
        {
            if (v.x < lo.x) lo.x = v.x; if (v.x > hi.x) hi.x = v.x;
            if (v.y < lo.y) lo.y = v.y; if (v.y > hi.y) hi.y = v.y;
            if (v.z < lo.z) lo.z = v.z; if (v.z > hi.z) hi.z = v.z;
        }

        static double Dist(float x, float y, float z, Vector3 b)
        {
            double dx = b.x - x, dy = b.y - y, dz = b.z - z;
            return Math.Sqrt(dx * dx + dy * dy + dz * dz);
        }

        /// <summary>Speeds, the median interval and the gaps. Run once, when the run ends: it
        /// sorts (into scratch arrays kept for the next run, never in the measured window).</summary>
        internal TraceSummary Summarise()
        {
            var s = new TraceSummary
            {
                SourcePeakSpeed = float.NaN, SourceP90Speed = float.NaN,
                TargetPeakSpeed = float.NaN, TargetP90Speed = float.NaN,
                MedianDt = double.NaN, MaxGap = double.NaN, Gaps = -1,
            };
            int n = _rows - 1;
            if (n < 1) return s;
            if (_dt == null || _dt.Length < n)
            {
                _dt = new double[_frame.Length];
                _sSpeed = new float[_frame.Length];
                _tSpeed = new float[_frame.Length];
            }
            int ns = 0;
            for (int i = 1; i <= n; i++)
            {
                double dt = _t[i] - _t[i - 1];
                _dt[i - 1] = dt;
                if (!(dt > 0.0)) continue;
                int o = i * Stride, p = o - Stride;
                _sSpeed[ns] = (float)(Dist3(p, o) / dt);
                _tSpeed[ns] = (float)(Dist3(p + 7, o + 7) / dt);
                ns++;
            }
            Array.Sort(_dt, 0, n);
            s.MedianDt = _dt[(n - 1) / 2];
            s.MaxGap = _dt[n - 1];
            int gaps = 0;
            for (int i = 0; i < n; i++) if (_dt[i] > 2.0 * s.MedianDt) gaps++;
            s.Gaps = gaps;
            if (ns > 0)
            {
                Array.Sort(_sSpeed, 0, ns);
                Array.Sort(_tSpeed, 0, ns);
                int rank = (int)Math.Ceiling(0.9 * ns) - 1;
                if (rank < 0) rank = 0;
                s.SourcePeakSpeed = _sSpeed[ns - 1];
                s.SourceP90Speed = _sSpeed[rank];
                s.TargetPeakSpeed = _tSpeed[ns - 1];
                s.TargetP90Speed = _tSpeed[rank];
            }
            return s;
        }

        double Dist3(int a, int b)
        {
            double dx = _pose[b] - _pose[a], dy = _pose[b + 1] - _pose[a + 1], dz = _pose[b + 2] - _pose[a + 2];
            return Math.Sqrt(dx * dx + dy * dy + dz * dz);
        }

        /// <summary>Write the header and every row; null on success, else why it failed.</summary>
        internal string WriteCsv(string fullPath)
        {
            try
            {
                string dir = Path.GetDirectoryName(fullPath);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                using (var w = new StreamWriter(fullPath, false))
                {
                    w.Write(Columns);
                    w.Write('\n');
                    for (int r = 0; r < _rows; r++)
                    {
                        int n = 0;
                        _fmt.AppendLong(_line, ref n, _frame[r]);
                        _line[n++] = ',';
                        _fmt.AppendFixed(_line, ref n, _t[r], TimePlaces);
                        _line[n++] = ',';
                        _fmt.AppendFixed(_line, ref n, _st[r], TimePlaces);
                        int o = r * Stride;
                        for (int k = 0; k < Stride; k++)
                        {
                            _line[n++] = ',';
                            int part = k % 7;   // 0-2 position, 3-6 quaternion, for each endpoint
                            _fmt.AppendFixed(_line, ref n, _pose[o + k], part < 3 ? PosPlaces : RotPlaces);
                        }
                        _line[n++] = ',';
                        _line[n++] = _sAct[r] ? '1' : '0';
                        _line[n++] = ',';
                        _line[n++] = _tAct[r] ? '1' : '0';
                        _line[n++] = '\n';
                        w.Write(_line, 0, n);
                    }
                }
                return null;
            }
            catch (Exception e)
            {
                return e.GetType().Name + ": " + e.Message;
            }
        }
    }
}
