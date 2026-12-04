// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-035 (spec docs/superpowers/specs/2026-11-28-person-export-design.md): the Person export's
// WRITER -- plain data in, files out, on the export's writer thread. Nothing here touches a Unity
// object: the main thread copies what VaM holds (vertices, triangles, weights, bone matrices,
// pixels) into the records below, and this side formats and writes them, so a 20 MB body.json or
// a 4k PNG never holds VaM's frame.
//
// The files keep the prototype's keys and meanings (`vam-scene-builder/bepinex/ExportOps.cs`),
// because FairyTouch's `_model/vam_load.py` reads them by key. Two deliberate differences: numbers
// are fixed-point to 7 decimals with no culture (FixedText; the prototype's ToString("R") allocates
// per value on VaM's Mono), and strings are fully escaped (the prototype escaped only `"` and `\`,
// so a control character in a shape name made invalid JSON). Files are UTF-8 without a BOM: shape
// names may be Japanese and the consumer opens them as UTF-8.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Threading;

namespace VamMcp
{
    /// <summary>One submesh: its material name, the texture FILE stem ("" for none), the material's
    /// _Color (null when it has none), whether VaM draws it (body only; null = not written), and
    /// its triangles.</summary>
    internal sealed class ExportSubmesh
    {
        public string Material;
        public string Texture;
        public float[] Color;
        public bool? Enabled;
        public int[] Tris;
    }

    /// <summary>body.json. Arrays are flat: verts/normals/posed x,y,z per UV vertex; uv u,v;
    /// skinToWorld 16 floats row-major.</summary>
    internal sealed class ExportBody
    {
        public int NUV, NBase;
        public float[] Verts, Normals, Posed, Uv, SkinToWorld;
        public int[] UvToBase;
        public List<ExportSubmesh> Submeshes;
    }

    internal sealed class ExportBone
    {
        public string Name, Parent;
        public float[] Rest, RestRot, Posed;
    }

    /// <summary>One skin node: vertex indices, weights and each entry's source (0 per-axis mean,
    /// 1 general, 2 fully weighted).</summary>
    internal sealed class ExportWeightNode
    {
        public string Bone;
        public int[] V;
        public float[] W;
        public byte[] Src;
    }

    /// <summary>A clothing wrap (Renderer null: no `renderer` key, as the prototype wrote items) or
    /// a prop renderer, in world space.</summary>
    internal sealed class ExportPart
    {
        public string Name, Renderer;
        public float[] Verts, Uv;
        public List<ExportSubmesh> Submeshes;
    }

    /// <summary>One expression shape: the morphed-REST delta (I/D) and the SKINNED delta (PI/PD).</summary>
    internal sealed class ExportShape
    {
        public string Name;
        public int[] I, PI;
        public float[] D, PD;
    }

    /// <summary>A small streaming JSON writer: punctuation is the caller's, values are escaped and
    /// formatted here. Buffered; nothing allocates per number.</summary>
    internal sealed class JsonOut
    {
        internal const int Places = 7;
        readonly TextWriter _w;
        readonly char[] _buf = new char[8192];
        readonly FixedText _fmt = new FixedText();
        int _n;

        internal JsonOut(TextWriter w) { _w = w; }

        void Room(int need)
        {
            if (_n + need <= _buf.Length) return;
            _w.Write(_buf, 0, _n);
            _n = 0;
        }

        internal void Flush()
        {
            if (_n > 0) _w.Write(_buf, 0, _n);
            _n = 0;
            _w.Flush();
        }

        internal void Raw(string s)
        {
            for (int i = 0; i < s.Length; i++) { Room(1); _buf[_n++] = s[i]; }
        }

        internal void Prop(string key)
        {
            Str(key);
            Room(1);
            _buf[_n++] = ':';
        }

        internal void Str(string s)
        {
            Room(1);
            _buf[_n++] = '"';
            if (s != null)
                for (int i = 0; i < s.Length; i++)
                {
                    char c = s[i];
                    Room(6);
                    switch (c)
                    {
                        case '"': _buf[_n++] = '\\'; _buf[_n++] = '"'; break;
                        case '\\': _buf[_n++] = '\\'; _buf[_n++] = '\\'; break;
                        case '\n': _buf[_n++] = '\\'; _buf[_n++] = 'n'; break;
                        case '\r': _buf[_n++] = '\\'; _buf[_n++] = 'r'; break;
                        case '\t': _buf[_n++] = '\\'; _buf[_n++] = 't'; break;
                        case '\b': _buf[_n++] = '\\'; _buf[_n++] = 'b'; break;
                        case '\f': _buf[_n++] = '\\'; _buf[_n++] = 'f'; break;
                        default:
                            // Control characters AND everything past ASCII as an escape: the
                            // files are then pure ASCII, so a reader that opens them in the
                            // system code page (vam_load.py opens body.json with open() and no
                            // encoding: cp1252 on Windows) reads a non-ASCII name the same as a
                            // UTF-8 one (review M8).
                            if (c < 0x20 || c > 0x7E)
                            {
                                const string Hex = "0123456789abcdef";
                                _buf[_n++] = '\\'; _buf[_n++] = 'u';
                                _buf[_n++] = Hex[(c >> 12) & 15]; _buf[_n++] = Hex[(c >> 8) & 15];
                                _buf[_n++] = Hex[(c >> 4) & 15]; _buf[_n++] = Hex[c & 15];
                            }
                            else _buf[_n++] = c;
                            break;
                    }
                }
            Room(1);
            _buf[_n++] = '"';
        }

        internal void Int(long v) { Room(24); _fmt.AppendLong(_buf, ref _n, v); }

        internal void Num(double v) { Room(48); _fmt.AppendFixed(_buf, ref _n, v, Places); }

        internal void Bool(bool v) { Raw(v ? "true" : "false"); }

        internal void Floats(float[] a)
        {
            Room(1); _buf[_n++] = '[';
            if (a != null)
                for (int i = 0; i < a.Length; i++)
                {
                    if (i > 0) { Room(1); _buf[_n++] = ','; }
                    Num(a[i]);
                }
            Room(1); _buf[_n++] = ']';
        }

        internal void Ints(int[] a)
        {
            Room(1); _buf[_n++] = '[';
            if (a != null)
                for (int i = 0; i < a.Length; i++)
                {
                    if (i > 0) { Room(1); _buf[_n++] = ','; }
                    Int(a[i]);
                }
            Room(1); _buf[_n++] = ']';
        }

        internal void Bytes(byte[] a)
        {
            Room(1); _buf[_n++] = '[';
            if (a != null)
                for (int i = 0; i < a.Length; i++)
                {
                    if (i > 0) { Room(1); _buf[_n++] = ','; }
                    Int(a[i]);
                }
            Room(1); _buf[_n++] = ']';
        }
    }

    /// <summary>The export's files, in the prototype's shape (key order kept).</summary>
    internal static class ExportJson
    {
        static readonly UTF8Encoding Utf8NoBom = new UTF8Encoding(false);

        /// <summary>Write one file through `fill`; returns its size in bytes.</summary>
        internal static long WriteFile(string fullPath, Action<JsonOut> fill)
        {
            using (var fs = new FileStream(fullPath, FileMode.Create, FileAccess.Write, FileShare.None, 65536))
            using (var sw = new StreamWriter(fs, Utf8NoBom, 65536))
            {
                var o = new JsonOut(sw);
                fill(o);
                o.Flush();
            }
            return new FileInfo(fullPath).Length;
        }

        static void Submeshes(JsonOut o, List<ExportSubmesh> subs)
        {
            o.Raw("[");
            if (subs != null)
                for (int i = 0; i < subs.Count; i++)
                {
                    ExportSubmesh s = subs[i];
                    if (i > 0) o.Raw(",");
                    o.Raw("{"); o.Prop("material"); o.Str(s.Material);
                    o.Raw(","); o.Prop("texture"); o.Str(s.Texture ?? "");
                    o.Raw(","); o.Prop("color");
                    if (s.Color != null) o.Floats(s.Color); else o.Raw("null");
                    if (s.Enabled.HasValue) { o.Raw(","); o.Prop("enabled"); o.Bool(s.Enabled.Value); }
                    o.Raw(","); o.Prop("tris"); o.Ints(s.Tris);
                    o.Raw("}");
                }
            o.Raw("]");
        }

        internal static void Body(JsonOut o, ExportBody b)
        {
            o.Raw("{"); o.Prop("nUV"); o.Int(b.NUV);
            o.Raw(","); o.Prop("nBase"); o.Int(b.NBase);
            o.Raw(","); o.Prop("verts"); o.Floats(b.Verts);
            o.Raw(","); o.Prop("normals"); o.Floats(b.Normals);
            o.Raw(","); o.Prop("posed"); o.Floats(b.Posed);
            o.Raw(","); o.Prop("uv"); o.Floats(b.Uv);
            o.Raw(","); o.Prop("uvToBase"); o.Ints(b.UvToBase);
            o.Raw(","); o.Prop("skinToWorld"); o.Floats(b.SkinToWorld);
            o.Raw(","); o.Prop("submeshes"); Submeshes(o, b.Submeshes);
            o.Raw("}");
        }

        internal static void Bones(JsonOut o, List<ExportBone> bones)
        {
            o.Raw("[");
            for (int i = 0; i < bones.Count; i++)
            {
                ExportBone b = bones[i];
                if (i > 0) o.Raw(",");
                o.Raw("{"); o.Prop("name"); o.Str(b.Name);
                o.Raw(","); o.Prop("parent"); o.Str(b.Parent ?? "");
                o.Raw(","); o.Prop("rest"); o.Floats(b.Rest);
                o.Raw(","); o.Prop("restRot"); o.Floats(b.RestRot);
                o.Raw(","); o.Prop("posed"); o.Floats(b.Posed);
                o.Raw("}");
            }
            o.Raw("]");
        }

        internal static void Weights(JsonOut o, List<ExportWeightNode> nodes)
        {
            o.Raw("{\"meta\":{\"indexing\":\"uv\",\"normalized\":false,\"src\":{\"0\":\"weights(axis-mean)\","
                  + "\"1\":\"generalWeights\",\"2\":\"fullyWeightedVertices\"}},\"nodes\":[");
            for (int i = 0; i < nodes.Count; i++)
            {
                ExportWeightNode n = nodes[i];
                if (i > 0) o.Raw(",");
                o.Raw("{"); o.Prop("bone"); o.Str(n.Bone);
                o.Raw(","); o.Prop("v"); o.Ints(n.V);
                o.Raw(","); o.Prop("w"); o.Floats(n.W);
                o.Raw(","); o.Prop("src"); o.Bytes(n.Src);
                o.Raw("}");
            }
            o.Raw("]}");
        }

        internal static void Part(JsonOut o, ExportPart p)
        {
            o.Raw("{"); o.Prop("name"); o.Str(p.Name);
            if (p.Renderer != null) { o.Raw(","); o.Prop("renderer"); o.Str(p.Renderer); }
            o.Raw(","); o.Prop("verts"); o.Floats(p.Verts);
            o.Raw(","); o.Prop("uv"); o.Floats(p.Uv);
            o.Raw(","); o.Prop("submeshes"); Submeshes(o, p.Submeshes);
            o.Raw("}");
        }

        internal static void Shapes(JsonOut o, List<ExportShape> shapes)
        {
            o.Raw("{");
            for (int i = 0; i < shapes.Count; i++)
            {
                ExportShape s = shapes[i];
                if (i > 0) o.Raw(",");
                o.Prop(s.Name);
                o.Raw("{"); o.Prop("i"); o.Ints(s.I);
                o.Raw(","); o.Prop("d"); o.Floats(s.D);
                o.Raw(","); o.Prop("pi"); o.Ints(s.PI);
                o.Raw(","); o.Prop("pd"); o.Floats(s.PD);
                o.Raw("}");
            }
            o.Raw("}");
        }
    }

    /// <summary>
    /// The export's writer thread: jobs run in the order queued, one at a time. A job that throws
    /// is recorded (label + error) and the next one still runs: a failed texture must not cost the
    /// body. Cancel drops what is still queued (the job running finishes). Inline runs each job at
    /// Enqueue, on the caller's thread -- the unit tier's way to step an export frame by frame.
    /// .NET 3.5: Queue + lock + ManualResetEvent (no BlockingCollection, no Task).
    /// </summary>
    internal sealed class ExportWorker
    {
        readonly Queue<KeyValuePair<string, Action>> _jobs = new Queue<KeyValuePair<string, Action>>();
        readonly List<string> _errors = new List<string>();
        readonly object _lock = new object();
        readonly ManualResetEvent _wake = new ManualResetEvent(false);
        Thread _thread;
        bool _cancel, _closing;
        int _pending;

        internal bool Inline { get; set; }

        internal int Pending { get { lock (_lock) return _pending; } }

        /// <summary>True while a job is queued or RUNNING (a job counts as pending until it
        /// returns): a cancelled worker stays busy until its running job ends (review I3), and an
        /// idle thread that has not exited yet is not busy (review round 2, M1).</summary>
        internal bool Busy { get { lock (_lock) return _pending > 0; } }

        internal string[] Errors() { lock (_lock) return _errors.ToArray(); }

        internal void Enqueue(string label, Action job)
        {
            if (Inline) { Run(label, job); return; }
            lock (_lock)
            {
                if (_cancel || _closing) return;
                _jobs.Enqueue(new KeyValuePair<string, Action>(label, job));
                _pending++;
                if (_thread == null)
                {
                    _thread = new Thread(Loop) { IsBackground = true, Name = "vam-mcp-export" };
                    _thread.Start();
                }
            }
            _wake.Set();
        }

        void Run(string label, Action job)
        {
            try { job(); }
            catch (Exception e)
            {
                lock (_lock) _errors.Add(label + ": " + e.GetType().Name + ": " + e.Message);
            }
        }

        void Loop()
        {
            while (true)
            {
                KeyValuePair<string, Action> next;
                lock (_lock)
                {
                    if (_cancel) { _pending -= _jobs.Count; _jobs.Clear(); }
                    if (_jobs.Count == 0)
                    {
                        if (_closing || _cancel) { _thread = null; return; }
                        _wake.Reset();
                        next = default(KeyValuePair<string, Action>);
                    }
                    else next = _jobs.Dequeue();
                }
                if (next.Value == null) { _wake.WaitOne(250); continue; }
                Run(next.Key, next.Value);
                lock (_lock) _pending--;
            }
        }

        /// <summary>Drop every queued job; the one running completes.</summary>
        internal void Cancel()
        {
            lock (_lock) _cancel = true;
            _wake.Set();
        }

        /// <summary>No more jobs: the thread exits once the queue is empty.</summary>
        internal void Close()
        {
            lock (_lock) _closing = true;
            _wake.Set();
        }
    }
}
