// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The pure statistics core behind vam_core_frames. Unity-free so it is
// tested directly. Per frame it stores only the frame time, its segment, a GC flag and its offset in
// the window (preallocated arrays: no allocation per frame); every other figure is accumulated. The
// expensive figures (percentiles, 1% low, worst frames) are computed only when asked for in full.
using System;
using System.Collections.Generic;
using SimpleJSON;

namespace VamMcp
{
    /// <summary>One frame's MeshVR.PerfMon statics (ms).</summary>
    public struct PerfSample
    {
        public float Total, Physics, Scripts, PreRender, Render, Wait;

        public PerfSample(float total, float physics, float scripts, float preRender, float render,
                          float wait)
        {
            Total = total; Physics = physics; Scripts = scripts;
            PreRender = preRender; Render = render; Wait = wait;
        }
    }

    public sealed class FrameStats
    {
        /// <summary>The fixed hitch buckets (strictly over, ms): 33/50/100 mirror VPB's st33/st50/st100,
        /// and 333 counts exactly what MacGruber's maximumDeltaTime rail hides.</summary>
        static readonly float[] Buckets = { 33f, 50f, 100f, 333f, 1000f };
        static readonly string[] BucketKeys = { "over33Ms", "over50Ms", "over100Ms", "over333Ms", "over1000Ms" };
        public const int MaxSegments = 64;

        /// <summary>Incremental figures of a window or a segment.</summary>
        sealed class Acc
        {
            public int Frames, Hitches, Gc;
            public double SumMs, SumFps;
            public float MaxMs;
            public readonly int[] Over = new int[5];
            public double Total, Physics, Scripts, PreRender, Render, Wait;

            public void Add(float ms, bool gc, PerfSample p, float hitchMs)
            {
                Frames++;
                SumMs += ms;
                if (ms > 0f) SumFps += 1000.0 / ms;
                if (ms > MaxMs) MaxMs = ms;
                if (ms > hitchMs) Hitches++;
                for (int b = 0; b < Buckets.Length; b++) if (ms > Buckets[b]) Over[b]++;
                if (gc) Gc++;
                Total += p.Total; Physics += p.Physics; Scripts += p.Scripts;
                PreRender += p.PreRender; Render += p.Render; Wait += p.Wait;
            }
        }

        sealed class Segment
        {
            public string Name;
            public int First = -1, Last = -1;   // frame indices, inclusive
            public bool Aborted;
            public readonly Acc Acc = new Acc();
        }

        readonly float[] _ms;
        readonly short[] _seg;
        readonly byte[] _gc;
        readonly float[] _at;
        readonly float _hitchMs;
        readonly Acc _window = new Acc();
        readonly Segment[] _segments = new Segment[MaxSegments];
        int _segmentCount;
        int _open = -1;
        readonly int[] _seriesFrames, _seriesHitches;
        readonly float[] _seriesMax;
        readonly double[] _seriesMs;
        int _seriesUsed;
        int _count;

        public FrameStats(int capacity, float hitchMs, int seriesSeconds)
        {
            _ms = new float[capacity];
            _seg = new short[capacity];
            _gc = new byte[capacity];
            _at = new float[capacity];
            _hitchMs = hitchMs;
            // +1: the run's last frame lands at or just past `seriesSeconds`.
            _seriesFrames = new int[Math.Max(1, seriesSeconds) + 1];
            _seriesHitches = new int[_seriesFrames.Length];
            _seriesMax = new float[_seriesFrames.Length];
            _seriesMs = new double[_seriesFrames.Length];
        }

        public int Count { get { return _count; } }
        public bool SegmentOpen { get { return _open >= 0 || _openNotKept; } }
        public int SegmentCount { get { return _segmentCount; } }
        /// <summary>Segments that started when the table was full; their frames are in no segment.</summary>
        public int SegmentsNotKept { get; private set; }
        bool _openNotKept;
        int _abortedNotKept;
        public int AbortedSegments
        {
            get
            {
                int n = _abortedNotKept;
                for (int i = 0; i < _segmentCount; i++) if (_segments[i].Aborted) n++;
                return n;
            }
        }

        /// <summary>One frame. False (and nothing kept) when the arrays are full.</summary>
        public bool Add(float ms, bool gc, PerfSample perf, float atSeconds)
        {
            if (_count >= _ms.Length) return false;
            _ms[_count] = ms;
            _seg[_count] = (short)_open;
            _gc[_count] = gc ? (byte)1 : (byte)0;
            _at[_count] = atSeconds;
            _window.Add(ms, gc, perf, _hitchMs);
            if (_open >= 0)
            {
                Segment s = _segments[_open];
                if (s.First < 0) s.First = _count;
                s.Last = _count;
                s.Acc.Add(ms, gc, perf, _hitchMs);
            }
            // The run ends on the first frame past its length, however long that frame was: a hitch
            // of seconds there belongs to the last bucket.
            int second = Math.Min((int)Math.Floor(atSeconds), _seriesFrames.Length - 1);
            if (second >= 0)
            {
                _seriesFrames[second]++;
                _seriesMs[second] += ms;
                if (ms > _seriesMax[second]) _seriesMax[second] = ms;
                if (ms > _hitchMs) _seriesHitches[second]++;
                if (second + 1 > _seriesUsed) _seriesUsed = second + 1;
            }
            _count++;
            return true;
        }

        /// <summary>A segment starts; when one is open it stops being the open one, as MacGruber's
        /// StartScene does. False when the segment table is full: no segment is open then, so the
        /// new one's frames are not credited to the one before.</summary>
        public bool StartSegment(string name)
        {
            if (_segmentCount >= MaxSegments)
            {
                _open = -1;
                SegmentsNotKept++;
                _openNotKept = true;
                return false;
            }
            _segments[_segmentCount] = new Segment { Name = name ?? "" };
            _open = _segmentCount++;
            return true;
        }

        public void EndSegment(bool aborted)
        {
            if (_openNotKept)
            {
                _openNotKept = false;
                if (aborted) _abortedNotKept++;
            }
            if (_open < 0) return;
            _segments[_open].Aborted = aborted;
            _open = -1;
        }

        public JSONNode Window(bool full)
        {
            return Report(_window, full ? Slice(-1) : null);
        }

        public JSONArray Segments(bool full)
        {
            var arr = new JSONArray();
            for (int i = 0; i < _segmentCount; i++)
            {
                Segment s = _segments[i];
                JSONClass o = Report(s.Acc, full ? Slice(i) : null);
                o["name"] = s.Name;
                if (s.Aborted) o["aborted"].AsBool = true;
                if (i == _open) o["open"].AsBool = true;
                arr.Add(o);
            }
            return arr;
        }

        public int SeriesPoints { get { return _seriesUsed; } }

        /// <summary>The per-second series -- all of it, or only its newest `lastN` points (a running
        /// status: polling it for 20 minutes must not rebuild 1200 points each time).</summary>
        public JSONArray Series(int lastN = int.MaxValue)
        {
            var arr = new JSONArray();
            int from = Math.Max(0, _seriesUsed - lastN);
            for (int i = from; i < _seriesUsed; i++)
            {
                var o = new JSONClass();
                o["second"].AsInt = i;
                o["frames"].AsInt = _seriesFrames[i];
                if (_seriesFrames[i] > 0)
                {
                    EngagementWindow.PutFinite(o, "maxMs", _seriesMax[i]);
                    if (_seriesMs[i] > 0)
                        EngagementWindow.PutFinite(o, "fps", (float)(_seriesFrames[i] / (_seriesMs[i] / 1000.0)));
                }
                o["hitches"].AsInt = _seriesHitches[i];
                arr.Add(o);
            }
            return arr;
        }

        /// <summary>The `n` longest frames, longest first: ms, UTC, segment, whether a GC ran.</summary>
        public JSONArray WorstFrames(int n, double startUtcEpoch)
        {
            var idx = new List<int>(_count);
            for (int i = 0; i < _count; i++) idx.Add(i);
            idx.Sort((a, b) => _ms[b] != _ms[a] ? _ms[b].CompareTo(_ms[a]) : a.CompareTo(b));
            var arr = new JSONArray();
            for (int k = 0; k < idx.Count && k < n; k++)
            {
                int i = idx[k];
                var o = new JSONClass();
                EngagementWindow.PutFinite(o, "ms", _ms[i]);
                o["utc"] = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)
                    .AddSeconds(startUtcEpoch + _at[i]).ToString("yyyy-MM-ddTHH:mm:ss.fffZ",
                        System.Globalization.CultureInfo.InvariantCulture);
                if (_seg[i] >= 0) o["segment"] = _segments[_seg[i]].Name;
                o["gc"].AsBool = _gc[i] != 0;
                arr.Add(o);
            }
            return arr;
        }

        /// <summary>A copy of the frame times of the window (-1) or of one segment.</summary>
        float[] Slice(int segment)
        {
            if (segment < 0)
            {
                var all = new float[_count];
                Array.Copy(_ms, all, _count);
                return all;
            }
            Segment s = _segments[segment];
            if (s.First < 0) return new float[0];
            var list = new List<float>();
            for (int i = s.First; i <= s.Last; i++) if (_seg[i] == segment) list.Add(_ms[i]);
            return list.ToArray();
        }

        static JSONClass Report(Acc a, float[] sorted)
        {
            var o = new JSONClass();
            o["frames"].AsInt = a.Frames;
            EngagementWindow.PutFinite(o, "seconds", (float)(a.SumMs / 1000.0));
            if (a.Frames > 0)
            {
                EngagementWindow.PutFinite(o, "fps", (float)(a.Frames / (a.SumMs / 1000.0)));
                EngagementWindow.PutFinite(o, "fpsMeanPerFrame", (float)(a.SumFps / a.Frames));
                EngagementWindow.PutFinite(o, "meanMs", (float)(a.SumMs / a.Frames));
                EngagementWindow.PutFinite(o, "maxMs", a.MaxMs);
                var perf = new JSONClass();
                EngagementWindow.PutFinite(perf, "totalTimeMs", (float)(a.Total / a.Frames));
                EngagementWindow.PutFinite(perf, "physicsTimeMs", (float)(a.Physics / a.Frames));
                EngagementWindow.PutFinite(perf, "scriptsTimeMs", (float)(a.Scripts / a.Frames));
                EngagementWindow.PutFinite(perf, "preRenderTimeMs", (float)(a.PreRender / a.Frames));
                EngagementWindow.PutFinite(perf, "renderTimeMs", (float)(a.Render / a.Frames));
                EngagementWindow.PutFinite(perf, "waitTimeMs", (float)(a.Wait / a.Frames));
                o["perfMon"] = perf;
            }
            o["hitches"].AsInt = a.Hitches;
            for (int b = 0; b < Buckets.Length; b++) o[BucketKeys[b]].AsInt = a.Over[b];
            o["gcCollections"].AsInt = a.Gc;
            if (sorted != null && sorted.Length > 0)
            {
                Array.Sort(sorted);
                EngagementWindow.PutFinite(o, "p50Ms", Rank(sorted, 0.50));
                EngagementWindow.PutFinite(o, "p95Ms", Rank(sorted, 0.95));
                EngagementWindow.PutFinite(o, "p99Ms", Rank(sorted, 0.99));
                int worst = Math.Max(1, (int)Math.Floor(sorted.Length * 0.01));
                double secs = 0;
                for (int i = sorted.Length - worst; i < sorted.Length; i++) secs += sorted[i] / 1000.0;
                if (secs > 0) EngagementWindow.PutFinite(o, "low1PctFps", (float)(worst / secs));
            }
            return o;
        }

        /// <summary>Nearest-rank percentile of an ascending array.</summary>
        static float Rank(float[] sorted, double p)
        {
            int rank = (int)Math.Ceiling(p * sorted.Length);
            if (rank < 1) rank = 1;
            return sorted[rank - 1];
        }
    }
}
