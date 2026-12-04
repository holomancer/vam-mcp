// G-035: the Person export's writer -- plain data in, the prototype's JSON files out, on any thread.
// The consumer (FairyTouch `_model/vam_load.py`) reads these files by key, so every key keeps the
// prototype's name and meaning; the numbers are fixed-point (7 decimals), culture-free.
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Threading;
using Xunit;

namespace VamMcp.Tests
{
    public class ExportWriterTests
    {
        static string Json(Action<JsonOut> fill)
        {
            var sw = new StringWriter();
            var o = new JsonOut(sw);
            fill(o);
            o.Flush();
            return sw.ToString();
        }

        static ExportSubmesh Sub(string mat, string tex, bool? enabled, params int[] tris)
        {
            return new ExportSubmesh
            {
                Material = mat, Texture = tex, Color = new[] { 1f, 0.5f, 0.25f, 1f },
                Enabled = enabled, Tris = tris
            };
        }

        [Fact]
        public void BodyHasThePrototypesKeysInOrder()
        {
            var b = new ExportBody
            {
                NUV = 2, NBase = 1,
                Verts = new[] { 0f, 1.5f, -0.25f, 0.1f, 1.6f, -0.2f },
                Normals = new[] { 0f, 0f, 1f, 0f, 0f, 1f },
                Posed = new[] { 1f, 2f, 3f, 4f, 5f, 6f },
                Uv = new[] { 0f, 0f, 1f, 1f },
                UvToBase = new[] { 0, -1 },
                SkinToWorld = new float[] { 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1 },
                Submeshes = new List<ExportSubmesh> { Sub("Torso", "t_4096_ab", true, 0, 1, 0) },
            };
            string s = Json(o => ExportJson.Body(o, b));

            Assert.StartsWith("{\"nUV\":2,\"nBase\":1,\"verts\":[0,1.5,-0.25,0.1,1.6,-0.2],"
                + "\"normals\":[0,0,1,0,0,1],\"posed\":[1,2,3,4,5,6],\"uv\":[0,0,1,1],"
                + "\"uvToBase\":[0,-1],\"skinToWorld\":[1,0,0,0,0,1,0,0,0,0,1,0,0,0,0,1],"
                + "\"submeshes\":[{\"material\":\"Torso\",\"texture\":\"t_4096_ab\","
                + "\"color\":[1,0.5,0.25,1],\"enabled\":true,\"tris\":[0,1,0]}]}", s);
            using (JsonDocument.Parse(s)) { }
        }

        [Fact]
        public void APartWithoutEnabledOrColorWritesNullColorAndNoEnabled()
        {
            var sub = new ExportSubmesh { Material = "m0", Texture = "", Color = null, Tris = new[] { 0, 1, 2 } };
            var p = new ExportPart
            {
                Name = "Hat", Renderer = "MeshRenderer", Verts = new[] { 1f, 2f, 3f }, Uv = new[] { 0.5f, 0.5f },
                Submeshes = new List<ExportSubmesh> { sub }
            };
            string s = Json(o => ExportJson.Part(o, p));
            Assert.Equal("{\"name\":\"Hat\",\"renderer\":\"MeshRenderer\",\"verts\":[1,2,3],\"uv\":[0.5,0.5],"
                + "\"submeshes\":[{\"material\":\"m0\",\"texture\":\"\",\"color\":null,\"tris\":[0,1,2]}]}", s);
        }

        [Fact]
        public void AClothingItemHasNoRendererKey()
        {
            var p = new ExportPart
            {
                Name = "Dress", Renderer = null, Verts = new float[0], Uv = new float[0],
                Submeshes = new List<ExportSubmesh>()
            };
            Assert.Equal("{\"name\":\"Dress\",\"verts\":[],\"uv\":[],\"submeshes\":[]}",
                         Json(o => ExportJson.Part(o, p)));
        }

        [Fact]
        public void BonesCarryRestRestRotAndPosed()
        {
            var bones = new List<ExportBone>
            {
                new ExportBone { Name = "hip", Parent = "", Rest = new[] { 0f, 1f, 0f },
                                 RestRot = new[] { 0f, 0f, 0f, 1f }, Posed = new float[16] },
            };
            string s = Json(o => ExportJson.Bones(o, bones));
            Assert.Equal("[{\"name\":\"hip\",\"parent\":\"\",\"rest\":[0,1,0],\"restRot\":[0,0,0,1],"
                + "\"posed\":[0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0]}]", s);
        }

        [Fact]
        public void WeightsCarryTheirSourceCodes()
        {
            var nodes = new List<ExportWeightNode>
            {
                new ExportWeightNode { Bone = "lThigh", V = new[] { 4, 9 }, W = new[] { 0.5f, 1f },
                                       Src = new byte[] { 0, 2 } },
            };
            string s = Json(o => ExportJson.Weights(o, nodes));
            Assert.Equal("{\"meta\":{\"indexing\":\"uv\",\"normalized\":false,\"src\":{\"0\":\"weights(axis-mean)\","
                + "\"1\":\"generalWeights\",\"2\":\"fullyWeightedVertices\"}},\"nodes\":[{\"bone\":\"lThigh\","
                + "\"v\":[4,9],\"w\":[0.5,1],\"src\":[0,2]}]}", s);
        }

        [Fact]
        public void ShapesCarryRestAndPosedDeltas()
        {
            var shapes = new List<ExportShape>
            {
                new ExportShape { Name = "open", I = new[] { 3 }, D = new[] { 0f, -0.01f, 0f },
                                  PI = new[] { 3, 7 }, PD = new[] { 0f, -0.02f, 0f, 0f, -0.03f, 0.001f } },
            };
            string s = Json(o => ExportJson.Shapes(o, shapes));
            Assert.Equal("{\"open\":{\"i\":[3],\"d\":[0,-0.01,0],\"pi\":[3,7],\"pd\":[0,-0.02,0,0,-0.03,0.001]}}", s);
        }

        [Fact]
        public void NonAsciiIsEscapedSoTheFileIsAscii()
        {
            string s = Json(o => o.Str("\u53e3 \u00e9"));
            Assert.Equal("\"\\u53e3 \\u00e9\"", s);
        }

        [Fact]
        public void StringsAreEscapedAndUnicodeSurvives()
        {
            string name = "a\"b\\c\nd\te\u0001 \u53e3\u958b\u3051";
            var shapes = new List<ExportShape>
            {
                new ExportShape { Name = name, I = new int[0], D = new float[0], PI = new int[0], PD = new float[0] },
            };
            string s = Json(o => ExportJson.Shapes(o, shapes));
            using (JsonDocument d = JsonDocument.Parse(s))
            {
                var e = d.RootElement.EnumerateObject();
                e.MoveNext();
                Assert.Equal(name, e.Current.Name);
            }
        }

        [Fact]
        public void NumbersAreWrittenAtSevenDecimalsUnderACommaCulture()
        {
            System.Globalization.CultureInfo before = Thread.CurrentThread.CurrentCulture;
            try
            {
                Thread.CurrentThread.CurrentCulture = new System.Globalization.CultureInfo("de-DE");
                string s = Json(o => o.Floats(new[] { 1.23456789f, -0.00000004f, 2f }));
                Assert.Equal("[1.2345679,0,2]", s);
            }
            finally { Thread.CurrentThread.CurrentCulture = before; }
        }

        [Fact]
        public void ANaNIsWrittenAsNaNNeverZero()
        {
            Assert.Equal("[NaN]", Json(o => o.Floats(new[] { float.NaN })));
        }

        [Fact]
        public void AFileIsAsciiWithoutABomAndItsSizeIsReported()
        {
            string dir = Path.Combine(Path.GetTempPath(), "vam-mcp-export-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(dir);
            try
            {
                string f = Path.Combine(dir, "shapes.json");
                long n = ExportJson.WriteFile(f, o => o.Str("\u53e3"));
                byte[] bytes = File.ReadAllBytes(f);
                Assert.Equal(bytes.Length, n);
                Assert.Equal((byte)'"', bytes[0]);
                Assert.Equal("\"\\u53e3\"", Encoding.ASCII.GetString(bytes));
            }
            finally { Directory.Delete(dir, true); }
        }

        [Fact]
        public void TheWorkerRunsJobsInOrderAndKeepsGoingAfterAThrow()
        {
            var w = new ExportWorker();
            var seen = new List<int>();
            w.Enqueue("one", () => { lock (seen) seen.Add(1); });
            w.Enqueue("bad", () => { throw new IOException("disk full"); });
            w.Enqueue("three", () => { lock (seen) seen.Add(3); });
            for (int i = 0; i < 500 && w.Pending > 0; i++) Thread.Sleep(10);
            w.Close();

            Assert.Equal(0, w.Pending);
            Assert.Equal(new[] { 1, 3 }, seen.ToArray());
            string[] errors = w.Errors();
            Assert.Single(errors);
            Assert.Contains("bad", errors[0]);
            Assert.Contains("disk full", errors[0]);
        }

        [Fact]
        public void ACancelledWorkerDropsWhatIsQueued()
        {
            var w = new ExportWorker();
            var gate = new ManualResetEvent(false);
            var started = new ManualResetEvent(false);
            int ran = 0;
            w.Enqueue("block", () => { started.Set(); gate.WaitOne(5000); Interlocked.Increment(ref ran); });
            w.Enqueue("dropped", () => Interlocked.Increment(ref ran));
            // Cancel only once "block" is RUNNING (review I5: a cancel before the thread dequeued
            // it dropped both, and the test flaked).
            Assert.True(started.WaitOne(5000));
            w.Cancel();
            Assert.True(w.Busy, "a cancelled worker is busy until its running job ends");
            gate.Set();
            for (int i = 0; i < 500 && w.Busy; i++) Thread.Sleep(10);
            w.Close();
            Assert.Equal(1, ran);
            Assert.Equal(0, w.Pending);
            Assert.False(w.Busy);
        }

        [Fact]
        public void AnInlineWorkerRunsAtEnqueue()
        {
            var w = new ExportWorker { Inline = true };
            int ran = 0;
            w.Enqueue("x", () => ran++);
            Assert.Equal(1, ran);
            Assert.Equal(0, w.Pending);
        }
    }
}
