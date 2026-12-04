// G-035: export_person -- a Person's finished body, weights, bones, clothing, props, textures and
// expression shapes written under Saves/vam_mcp/exports/<name>/, the scene put back as it was.
//
// The staged Person's "snapshot" follows its morphs (Stub_OnSnap): a pose-control fist morph moves
// vertex 0's REST position, Mouth Open Wide moves vertex 1's rest a little and -- through its
// "bone formula" -- vertex 2's POSED position only. That split is the lesson E-11 defect: a rest
// delta alone missed the jaw.
using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class ExportOpsTests
    {
        const string Rel = "Saves/vam_mcp/exports/e1";

        sealed class Staged
        {
            public Atom Atom;
            public DAZCharacterSelector Dcs;
            public DAZCharacterRun Run;
            public DAZMergedSkinV2 Skin;
            public DAZMorph Fist, Glute, Jaw, Smile;
            public Texture2D Tex;
            public Rigidbody Head;
            public JSONStorableBool AutoExp;
            public JSONStorableStringChooser Look;
            public int Snaps;
            public Action OnSnap;
        }

        static Vector3 V(float x, float y, float z) { return new Vector3(x, y, z); }

        static readonly Vector3[] Base = { V(0f, 1f, 0f), V(0f, 1.6f, 0.1f), V(0f, 1.55f, 0.12f), V(0f, 1f, 0f) };

        static Staged Stage(VamWorld w)
        {
            var s = new Staged();
            var atom = new Atom { uid = "Person", type = "Person" };
            var dcs = new DAZCharacterSelector();
            atom.Stub_Storables["geometry"] = dcs;
            s.Fist = dcs.Stub_AddMorph(1, "Hand Fist", "Hand Fist", "Pose/Hands");
            s.Fist.isPoseControl = true;
            s.Fist.jsonFloat.val = 0.7f;
            s.Glute = dcs.Stub_AddMorph(1, "Glute Bend Fix", "Glute Bend Fix", "Pose");
            s.Glute.jsonFloat.val = 0.5f;
            s.Jaw = dcs.Stub_AddMorph(1, "Mouth Open Wide", "Mouth Open Wide", "Pose/Head");
            s.Jaw.isPoseControl = true;
            s.Smile = dcs.Stub_AddMorph(2, "Pkg.1:/Custom/Atom/Person/Morphs/female/Smile.vmi", "Smile", "Expressions");

            var run = new DAZCharacterRun();
            var skin = new DAZMergedSkinV2();
            run.skin = skin;
            var mesh = new Mesh { vertices = (Vector3[])Base.Clone(), uv = new[] { new Vector2(0, 0), new Vector2(1, 0), new Vector2(1, 1), new Vector2(0, 1) } };
            mesh.Stub_Triangles.Add(new[] { 0, 1, 2, 0, 2, 3 });
            skin.Stub_Mesh = mesh;
            s.Tex = new Texture2D(2, 2, TextureFormat.RGBA32, false) { name = "V5BreeTorsoM" };
            s.Tex.Stub_Pixels = new[] { new Color32(1, 2, 3, 255), new Color32(4, 5, 6, 255), new Color32(7, 8, 9, 255), new Color32(10, 11, 12, 255) };
            var mat = new Material((Shader)null) { name = "Torso" };
            mat.Stub_Textures["_MainTex"] = s.Tex;
            mat.Stub_HasColor = true;
            mat.color = new Color { r = 1f, g = 0.9f, b = 0.8f, a = 1f };
            skin.dazMesh = new DAZMesh
            {
                numBaseVertices = 3, uvVertToBaseVert = new Dictionary<int, int> { { 3, 0 } },
                materials = new[] { mat }, materialNames = new[] { "Torso" },
            };
            skin.materialsEnabled = new[] { true };
            skin.nodes = new[]
            {
                new DAZSkinV2Node
                {
                    name = "hip",
                    weights = new[] { new DAZSkinV2VertexWeights { vertex = 0, xweight = 0.3f, yweight = 0.6f, zweight = 0.9f } },
                    fullyWeightedVertices = new[] { 1, 2, 3 },
                },
            };
            var hip = new DAZBone { name = "hip", morphedWorldPosition = V(0f, 1f, 0f),
                                    morphedLocalToWorldMatrix = Matrix4x4.TRS(V(0f, 1f, 0f), new Quaternion(0, 0, 0, 1), Vector3.one) };
            var head = new DAZBone { name = "head", parentBone = hip, morphedWorldPosition = V(0f, 1.6f, 0f),
                                     morphedLocalToWorldMatrix = Matrix4x4.TRS(V(0f, 1.6f, 0f), new Quaternion(0, 0, 0, 1), Vector3.one) };
            skin.root = new DAZBones { dazBones = new[] { hip, head } };
            atom.Stub_Children.Add(run);

            s.Head = new Rigidbody { name = "head", position = V(0f, 1.6f, 0f), transform = new Transform() };
            atom.linkableRigidbodies = new[] { s.Head };

            var auto = new JSONStorable();
            s.AutoExp = new JSONStorableBool { val = true };
            auto.Stub_BoolParams["enabled"] = s.AutoExp;
            atom.Stub_Storables["AutoExpressions"] = auto;
            var eyes = new JSONStorable();
            s.Look = new JSONStorableStringChooser { val = "Player" };
            eyes.Stub_ChooserParams["lookMode"] = s.Look;
            atom.Stub_Storables["Eyes"] = eyes;

            s.Atom = atom; s.Dcs = dcs; s.Run = run; s.Skin = skin;
            run.Stub_OnSnap = () =>
            {
                s.Snaps++;
                if (s.OnSnap != null) s.OnSnap();
                var rest = (Vector3[])Base.Clone();
                rest[0] = rest[0] + V(0f, s.Fist.jsonFloat.val * 0.01f, 0f);
                rest[1] = rest[1] + V(0f, -s.Jaw.jsonFloat.val * 0.002f, 0f);
                var posed = new Vector3[rest.Length];
                for (int i = 0; i < rest.Length; i++) posed[i] = rest[i] + V(0f, 0f, 1f);
                posed[2] = posed[2] + V(0f, -s.Jaw.jsonFloat.val * 0.03f, 0f);   // only the BONE moves it
                run.snappedMorphedUVVertices = rest;
                run.snappedSkinnedVertices = posed;
                run.snappedMorphedUVNormals = new[] { V(0, 0, 1), V(0, 0, 1), V(0, 0, 1), V(0, 0, 1) };
            };
            w.Controller.Stub_Atoms["Person"] = atom;
            return s;
        }

        static JSONNode Export(VamWorld w, JSONClass a, out JSONNode immediate)
        {
            if (a["atom"] == null || a["atom"].Value == "") a["atom"] = "Person";
            if (a["path"] == null || a["path"].Value == "") a["path"] = Rel;
            int before = w.Bridge.Stub_StartedCoroutines.Count;
            immediate = w.Bridge.T_ExportPersonOp(a);
            if (!VamMcpBridge.T_IsAsyncPending(immediate)) return immediate;
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[before]);
            return w.Bridge.LastReply;
        }

        static JSONNode Export(VamWorld w, JSONClass a)
        {
            JSONNode immediate;
            return Export(w, a, out immediate);
        }

        static JSONClass Shapes(params object[] kv)
        {
            var c = new JSONClass();
            for (int i = 0; i + 2 < kv.Length; i += 3)
            {
                var m = c[(string)kv[i]] as JSONClass ?? new JSONClass();
                m[(string)kv[i + 1]] = Convert.ToString(kv[i + 2], System.Globalization.CultureInfo.InvariantCulture);
                c[(string)kv[i]] = m;
            }
            return c;
        }

        static JSONArray List(params string[] items)
        {
            var a = new JSONArray();
            foreach (string s in items) a.Add(new JSONData(s));
            return a;
        }

        static string Dir(VamWorld w) { return Path.Combine(w.Root, "Saves", "vam_mcp", "exports", "e1"); }

        static JsonDocument Read(VamWorld w, string file)
        {
            return JsonDocument.Parse(File.ReadAllText(Path.Combine(Dir(w), file)));
        }

        // --- refusals ---------------------------------------------------------------------------

        [Fact]
        public void AnAtomThatIsNotAPersonIsRefused()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_Atoms["Cube"] = new Atom { uid = "Cube", type = "Cube" };
                JSONNode r = Export(w, Args.Of("atom", "Cube"));
                Assert.Equal("not_found", r["category"].Value);
            }
        }

        [Theory]
        [InlineData("Saves/vam_mcp/traces/e1")]
        [InlineData("Saves/vam_mcp/exports/a/b")]
        [InlineData("Saves/vam_mcp/exports/..")]
        [InlineData("Saves/vam_mcp/exports/e1.partial")]
        [InlineData("Saves/other/e1")]
        [InlineData("Saves_evil/vam_mcp/exports/e1")]
        public void APathOutsideTheExportRootIsRefused(string path)
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode r = Export(w, Args.Of("path", path));
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.False(w.Bridge.T_ExportBusy);
            }
        }

        [Fact]
        public void AnExistingExportIsNeverOverwritten()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                Directory.CreateDirectory(Dir(w));
                File.WriteAllText(Path.Combine(Dir(w), "mine.txt"), "keep");
                JSONNode r = Export(w, Args.Of());
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Equal("keep", File.ReadAllText(Path.Combine(Dir(w), "mine.txt")));
                Assert.Equal(0, s.Snaps);
            }
        }

        [Fact]
        public void ASecondExportWhileOneRunsIsRefused()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode first = w.Bridge.T_ExportPersonOp(Args.Of("atom", "Person", "path", Rel));
                Assert.True(VamMcpBridge.T_IsAsyncPending(first));
                JSONNode second = w.Bridge.T_ExportPersonOp(Args.Of("atom", "Person", "path", Rel + "b"));
                Assert.Equal("queue_full", second["category"].Value);
            }
        }

        [Theory]
        [InlineData("zero", "{\"a\":1}")]
        [InlineData("shapes", "[1]")]
        [InlineData("shapes", "{\"s\":{\"m\":\"x\"}}")]
        [InlineData("shapes", "{\"s\":{}}")]
        [InlineData("props", "{\"a\":1}")]
        public void AMalformedListIsRefusedBeforeAnythingChanges(string key, string json)
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                var a = Args.Of();
                a[key] = JSON.Parse(json);
                JSONNode r = Export(w, a);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, s.Snaps);
            }
        }

        // --- a whole export ---------------------------------------------------------------------

        [Fact]
        public void AFullExportWritesEveryFileAndRenamesThePartialFolder()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode r = Export(w, Args.Of());
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(Directory.Exists(Dir(w)));
                Assert.False(Directory.Exists(Dir(w) + ".partial"));
                foreach (string f in new[] { "body.json", "bones.json", "weights.json", "shapes.json", "export.json" })
                    Assert.True(File.Exists(Path.Combine(Dir(w), f)), f);
                JSONNode c = r["content"];
                Assert.Equal(Rel, c["path"].Value);
                Assert.Equal(4, c["nUV"].AsInt);
                Assert.Equal(3, c["nBase"].AsInt);
                Assert.Equal(0, c["uvToBaseMissing"].AsInt);
                Assert.Equal(2, c["bones"].AsInt);
                Assert.Equal("per-axis mean", c["weightSource"].Value);
                Assert.Equal(1, c["textures"]["written"].AsInt);
                Assert.Equal("worker", c["textures"]["encoder"].Value);
                Assert.True(c["totalBytes"].AsInt > 0);
                Assert.Equal(0, c["notHeldCount"].AsInt);
            }
        }

        [Fact]
        public void BodyJsonIsTheRestAndPosedSnapshotWithUvToBase()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                Assert.True(Export(w, Args.Of())["ok"].AsBool);
                using (JsonDocument d = Read(w, "body.json"))
                {
                    JsonElement b = d.RootElement;
                    Assert.Equal(4, b.GetProperty("nUV").GetInt32());
                    Assert.Equal(1.007f, b.GetProperty("verts")[1].GetSingle(), 5);   // fist 0.7 * 1 cm on vertex 0
                    Assert.Equal(1f, b.GetProperty("posed")[2].GetSingle(), 5);       // world z offset
                    Assert.Equal(new[] { 0, 1, 2, 0 }, JsonSerializer.Deserialize<int[]>(b.GetProperty("uvToBase").GetRawText()));
                    JsonElement sub = b.GetProperty("submeshes")[0];
                    Assert.Equal("Torso", sub.GetProperty("material").GetString());
                    Assert.True(sub.GetProperty("enabled").GetBoolean());
                    Assert.StartsWith("V5BreeTorsoM_2_", sub.GetProperty("texture").GetString());
                }
            }
        }

        [Fact]
        public void WeightsAreTheAxisMeanPlusTheFullyWeightedVertices()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                Assert.True(Export(w, Args.Of())["ok"].AsBool);
                using (JsonDocument d = Read(w, "weights.json"))
                {
                    JsonElement n = d.RootElement.GetProperty("nodes")[0];
                    Assert.Equal("hip", n.GetProperty("bone").GetString());
                    Assert.Equal(new[] { 0, 1, 2, 3 }, JsonSerializer.Deserialize<int[]>(n.GetProperty("v").GetRawText()));
                    Assert.Equal(0.6f, n.GetProperty("w")[0].GetSingle(), 5);
                    Assert.Equal(new[] { 0, 2, 2, 2 }, JsonSerializer.Deserialize<int[]>(n.GetProperty("src").GetRawText()));
                }
            }
        }

        [Fact]
        public void GeneralWeightsAreUsedWhenTheSkinHasThem()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                s.Skin.hasGeneralWeights = true;
                s.Skin.nodes[0].generalWeights = new[] { new DAZSkinV2GeneralVertexWeights { vertex = 0, weight = 0.25f } };
                JSONNode r = Export(w, Args.Of());
                Assert.Equal("general", r["content"]["weightSource"].Value);
                using (JsonDocument d = Read(w, "weights.json"))
                {
                    JsonElement n = d.RootElement.GetProperty("nodes")[0];
                    Assert.Equal(0.25f, n.GetProperty("w")[0].GetSingle(), 5);
                    Assert.Equal(1, n.GetProperty("src")[0].GetInt32());
                }
            }
        }

        [Fact]
        public void BonesCarryTheirParentAndRest()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                Assert.True(Export(w, Args.Of())["ok"].AsBool);
                using (JsonDocument d = Read(w, "bones.json"))
                {
                    JsonElement head = d.RootElement[1];
                    Assert.Equal("head", head.GetProperty("name").GetString());
                    Assert.Equal("hip", head.GetProperty("parent").GetString());
                    Assert.Equal(1.6f, head.GetProperty("rest")[1].GetSingle(), 5);
                    Assert.Equal(16, head.GetProperty("posed").GetArrayLength());
                    Assert.Equal(4, head.GetProperty("restRot").GetArrayLength());
                }
            }
        }

        [Fact]
        public void TheManifestRecordsScaleFramesFilesAndTheFace()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                Assert.True(Export(w, Args.Of())["ok"].AsBool);
                using (JsonDocument d = Read(w, "export.json"))
                {
                    JsonElement m = d.RootElement;
                    Assert.Equal("vam-mcp-person-export/1", m.GetProperty("format").GetString());
                    Assert.Equal("Person", m.GetProperty("atom").GetString());
                    Assert.True(m.GetProperty("files").GetArrayLength() >= 5);
                    Assert.True(m.GetProperty("stillFace").GetProperty("AutoExpressions.enabled").GetProperty("before").GetBoolean());
                    Assert.False(m.GetProperty("stillFace").TryGetProperty("Eyes.lookMode", out _));
                    Assert.Equal("no storable", m.GetProperty("stillFace").GetProperty("EyelidControl.blinkEnabled").GetProperty("why").GetString());
                }
            }
        }

        // --- the rest body (E-08) and the restore discipline (E-09, E-10) ------------------------

        [Fact]
        public void RestZeroesOnlyActivePoseControls()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                float fistDuring = -1f, gluteDuring = -1f;
                s.OnSnap = () => { if (s.Snaps == 1) { fistDuring = s.Fist.jsonFloat.val; gluteDuring = s.Glute.jsonFloat.val; } };
                JSONNode r = Export(w, Args.Of("rest", true));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0f, fistDuring);
                Assert.Equal(0.5f, gluteDuring);
                Assert.Equal(1, r["content"]["zeroed"].AsInt);   // the jaw was already 0: not listed
                Assert.Equal(0.7f, s.Fist.jsonFloat.val);         // put back
                using (JsonDocument d = Read(w, "body.json"))
                    Assert.Equal(1f, d.RootElement.GetProperty("verts")[1].GetSingle(), 5);
            }
        }

        [Fact]
        public void AMorphListedTwiceIsRecordedOnceAndComesBackToItsOriginal()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                var a = Args.Of();
                a["zero"] = List("Glute Bend Fix", "Glute Bend Fix");
                JSONNode r = Export(w, a);
                Assert.True(r["ok"].AsBool);
                Assert.Equal(1, r["content"]["zeroed"].AsInt);
                Assert.Equal(0.5f, s.Glute.jsonFloat.val);
            }
        }

        [Fact]
        public void ExportRestoresAMorphInBothZeroAndAShapeToItsOriginal()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                var a = Args.Of();
                a["zero"] = List("Glute Bend Fix");
                a["shapes"] = Shapes("bend", "Glute Bend Fix", 1);
                JSONNode r = Export(w, a);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0.5f, s.Glute.jsonFloat.val);
                Assert.Equal(0, r["content"]["notHeldCount"].AsInt);
            }
        }

        [Fact]
        public void AMorphNamedTwiceInOneShapeComesBackToItsOriginal()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                s.Smile.jsonFloat.val = 0.2f;
                var a = Args.Of();
                // The display name and the uid of ONE morph: two entries in one shape, put back
                // newest first so it ends at the value before the first.
                a["shapes"] = Shapes("smile", "Smile", 1, "smile", "Pkg.1:/Custom/Atom/Person/Morphs/female/Smile.vmi", 0.5);
                JSONNode r = Export(w, a);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0.2f, s.Smile.jsonFloat.val);
                // The second key won while the shape was set, which is reported; nothing is left
                // changed after it.
                Assert.Equal(1, r["content"]["notHeldCount"].AsInt);
                Assert.Contains("shape:smile/Smile want=1 now=0.5", r["content"]["notHeld"][0].Value);
            }
        }

        [Fact]
        public void AThrowMidShapePutsEveryMorphAndTheFaceBack()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                s.OnSnap = () => { if (s.Snaps == 3) throw new InvalidOperationException("boom"); };
                var a = Args.Of("rest", true);
                a["shapes"] = Shapes("open", "Mouth Open Wide", 1);
                Assert.Throws<InvalidOperationException>(() => Export(w, a));
                Assert.Equal(0.7f, s.Fist.jsonFloat.val);
                Assert.Equal(0f, s.Jaw.jsonFloat.val);
                Assert.True(s.AutoExp.val);
                Assert.Equal("Player", s.Look.val);
                Assert.False(s.Run.doSnap);
                Assert.False(w.Bridge.T_ExportBusy);
                Assert.False(w.Bridge.LastReply["ok"].AsBool);
            }
        }

        [Fact]
        public void TheFaceIsHeldDuringTheExportAndPutBackAfter()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                bool autoDuring = true;
                string lookDuring = null;
                s.OnSnap = () => { autoDuring = s.AutoExp.val; lookDuring = s.Look.val; };
                JSONNode r = Export(w, Args.Of());
                Assert.True(r["ok"].AsBool);
                Assert.False(autoDuring);
                Assert.Equal("Player", lookDuring);   // the gaze is left to the camera
                Assert.True(s.AutoExp.val);
                Assert.Equal("Player", s.Look.val);
                Assert.Equal("true", r["content"]["faceHeld"]["AutoExpressions.enabled"]["held"].Value);
            }
        }

        [Fact]
        public void StillFaceFalseLeavesTheFaceAlone()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                bool autoDuring = false;
                s.OnSnap = () => { autoDuring = s.AutoExp.val; };
                Assert.True(Export(w, Args.Of("stillFace", false))["ok"].AsBool);
                Assert.True(autoDuring);
            }
        }

        [Fact]
        public void AZeroedMorphThatDoesNotHoldIsReported()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                // Something else (a plugin) keeps driving it.
                Time.Stub_FrameAdvanced = () => { if (s.Snaps == 0) s.Glute.jsonFloat.val = 0.5f; };
                var a = Args.Of();
                a["zero"] = List("Glute Bend Fix");
                JSONNode r = Export(w, a);
                Time.Stub_FrameAdvanced = null;
                Assert.True(r["ok"].AsBool);
                Assert.Contains("zero:Glute Bend Fix", r["content"]["notHeld"][0].Value);
            }
        }

        [Fact]
        public void AShapeMorphThatDoesNotTakeItsValueIsReported()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                // Something else keeps the smile at 0 while the shape is applied.
                Time.Stub_FrameAdvanced = () => { if (s.Smile.jsonFloat.val > 0f) s.Smile.jsonFloat.val = 0f; };
                var a = Args.Of();
                a["shapes"] = Shapes("smile", "Pkg.1:/Custom/Atom/Person/Morphs/female/Smile.vmi", 1);
                JSONNode r = Export(w, a);
                Time.Stub_FrameAdvanced = null;
                Assert.True(r["ok"].AsBool);
                Assert.Contains("shape:smile/", r["content"]["notHeld"][0].Value);
            }
        }

        // --- names (E-12) ---------------------------------------------------------------------

        [Fact]
        public void AnAmbiguousNameChangesNothingAndIsUnresolved()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                DAZMorph twin = s.Dcs.Stub_AddMorph(3, "Other.2:/Custom/Smile.vmi", "Smile", "Expressions");
                float during = -1f;
                s.OnSnap = () => { if (s.Snaps == 3) during = s.Smile.jsonFloat.val + twin.jsonFloat.val; };
                var a = Args.Of();
                a["shapes"] = Shapes("smile", "Smile", 1);
                JSONNode r = Export(w, a);
                Assert.True(r["ok"].AsBool);
                Assert.Equal(0f, during);
                Assert.Contains("ambiguous", r["content"]["unresolved"][0].Value);
                Assert.Contains("Other.2:/Custom/Smile.vmi", r["content"]["unresolved"][0].Value);
            }
        }

        [Fact]
        public void AUidResolvesExactlyAndABogusNameIsCounted()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                float during = -1f;
                s.OnSnap = () => { if (s.Snaps == 3) during = s.Smile.jsonFloat.val; };
                var a = Args.Of();
                a["shapes"] = Shapes("smile", "Pkg.1:/Custom/Atom/Person/Morphs/female/Smile.vmi", 1, "smile", "Nope", 1);
                JSONNode r = Export(w, a);
                Assert.Equal(1f, during);
                Assert.Equal(1, r["content"]["unresolvedCount"].AsInt);
                Assert.Contains("smile/Nope: not found", r["content"]["unresolved"][0].Value);
                Assert.Equal(0f, s.Smile.jsonFloat.val);
            }
        }

        // --- shapes (E-11) ----------------------------------------------------------------------

        [Fact]
        public void AShapeStoresTheRestDeltaAndTheSkinnedDeltaBeside()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                var a = Args.Of();
                a["shapes"] = Shapes("open", "Mouth Open Wide", 1);
                JSONNode r = Export(w, a);
                Assert.Equal(1, r["content"]["shapes"]["written"].AsInt);
                using (JsonDocument d = Read(w, "shapes.json"))
                {
                    JsonElement o = d.RootElement.GetProperty("open");
                    Assert.Equal(new[] { 1 }, JsonSerializer.Deserialize<int[]>(o.GetProperty("i").GetRawText()));
                    Assert.Equal(-0.002f, o.GetProperty("d")[1].GetSingle(), 6);
                    // The jaw (vertex 2) moved ONLY in the skinned delta.
                    Assert.Equal(new[] { 1, 2 }, JsonSerializer.Deserialize<int[]>(o.GetProperty("pi").GetRawText()));
                    Assert.Equal(-0.03f, o.GetProperty("pd")[4].GetSingle(), 6);
                }
            }
        }

        [Fact]
        public void APosedDeltaUnderATenthOfAMillimetreIsJitterAndDropped()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                // 0.05 mm on the posed vertex 3 only: noise between two snaps.
                s.OnSnap = () => { };
                var a = Args.Of();
                a["shapes"] = Shapes("tiny", "Smile", 1);
                s.Run.Stub_OnSnap += () =>
                {
                    if (s.Smile.jsonFloat.val > 0f)
                    {
                        var p = s.Run.snappedSkinnedVertices;
                        p[3] = p[3] + V(0f, 0.00005f, 0f);
                    }
                };
                Export(w, a);
                using (JsonDocument d = Read(w, "shapes.json"))
                    Assert.Equal(0, d.RootElement.GetProperty("tiny").GetProperty("pi").GetArrayLength());
            }
        }

        [Fact]
        public void BaselineJitterIsMeasuredBetweenTwoSnaps()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                s.Run.Stub_OnSnap += () =>
                {
                    if (s.Snaps == 2) { var p = s.Run.snappedSkinnedVertices; p[0] = p[0] + V(0.0004f, 0f, 0f); }
                };
                JSONNode r = Export(w, Args.Of());
                Assert.Equal(0.0004f, r["content"]["baselineJitterM"].AsFloat, 6);
            }
        }

        [Fact]
        public void ASnapshotThatIsNotUvIndexedStopsTheExport()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                s.Run.Stub_OnSnap += () => { s.Run.snappedSkinnedVertices = new Vector3[3]; };
                JSONNode r = Export(w, Args.Of("rest", true));
                Assert.False(r["ok"].AsBool);
                Assert.Contains("UV-vertex indexed", r["error"].Value);
                Assert.Equal(0.7f, s.Fist.jsonFloat.val);
                Assert.True(Directory.Exists(Dir(w) + ".partial"));
                Assert.False(Directory.Exists(Dir(w)));
            }
        }

        // --- early ends (E-21) ------------------------------------------------------------------

        [Fact]
        public void TheDeadlineEndsTheExportRestored()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                s.OnSnap = () => { Time.frameCount += 60 * 200; };   // 200 s pass in one snapshot
                JSONNode r = Export(w, Args.Of("rest", true, "timeout", 10));
                Assert.Equal("timeout", r["category"].Value);
                Assert.Equal("timeout", r["content"]["reason"].Value);
                Assert.Equal("true", r["content"]["restored"].Value);
                Assert.Equal(0.7f, s.Fist.jsonFloat.val);
                Assert.Equal(Rel + ".partial", r["content"]["partial"].Value);
            }
        }

        [Fact]
        public void ALostHubLinkEndsTheExportRestored()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                s.OnSnap = () => { w.Bridge.Stub_HubConnected = false; };
                JSONNode r = Export(w, Args.Of("rest", true));
                Assert.Equal("vam_not_connected", r["category"].Value);
                Assert.Equal(0.7f, s.Fist.jsonFloat.val);
            }
        }

        [Fact]
        public void AnAtomRemovedMidExportEndsItRestored()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                s.OnSnap = () => { w.Controller.Stub_Atoms.Remove("Person"); };
                var a = Args.Of("rest", true);
                a["shapes"] = Shapes("open", "Mouth Open Wide", 1);
                JSONNode r = Export(w, a);
                Assert.Equal("indeterminate", r["category"].Value);
                Assert.Equal("atom-gone", r["content"]["reason"].Value);
                Assert.Equal(1, s.Snaps);           // no shape snap after the atom went
                Assert.Equal(0f, s.Jaw.jsonFloat.val);   // the shape never set its morph
                Assert.Equal(0.7f, s.Fist.jsonFloat.val);
            }
        }

        // --- clothing (E-14), props (E-15, E-17), textures (E-16) -------------------------------

        static DAZSkinWrap Wear(Staged s, string item, string wrapName, Vector3[] meshVerts)
        {
            var it = new DAZClothingItem { displayName = item, active = true };
            var wrap = new DAZSkinWrap { name = wrapName };
            var m = new Mesh { vertices = meshVerts, uv = new Vector2[meshVerts.Length] };
            m.Stub_Triangles.Add(new[] { 0, 1, 2 });
            wrap.Mesh = m;
            wrap.dazMesh = new DAZMesh { materialNames = new[] { "Cloth" } };
            it.Stub_Children.Add(wrap);
            s.Dcs.clothingItems = new[] { it };
            return wrap;
        }

        [Fact]
        public void AWornItemIsWrittenFromItsCpuWrapVertices()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                DAZSkinWrap wrap = Wear(s, "Dress", "DressWrap", new Vector3[3]);
                wrap.Stub_SetDrawVerts(new[] { V(1, 2, 3), V(4, 5, 6), V(7, 8, 9) });
                JSONNode r = Export(w, Args.Of());
                Assert.Equal("cpu", r["content"]["clothing"][0]["via"].Value);
                using (JsonDocument d = Read(w, "items/Dress_DressWrap.json"))
                {
                    Assert.Equal("Dress", d.RootElement.GetProperty("name").GetString());
                    Assert.Equal(9, d.RootElement.GetProperty("verts").GetArrayLength());
                    Assert.False(d.RootElement.TryGetProperty("renderer", out _));
                }
            }
        }

        [Fact]
        public void AGpuWrapBufferIsTruncatedToTheMesh()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                DAZSkinWrap wrap = Wear(s, "Dress", "DressWrap", new Vector3[3]);
                var pad = new Vector3[256];
                for (int i = 0; i < pad.Length; i++) pad[i] = V(i + 1, 0, 0);
                wrap.Stub_SetDrawBuffer(new ComputeBuffer { Stub_Data = pad });
                JSONNode r = Export(w, Args.Of());
                Assert.Equal("gpu", r["content"]["clothing"][0]["via"].Value);
                Assert.Equal(3, r["content"]["clothing"][0]["verts"].AsInt);
            }
        }

        [Fact]
        public void AGpuBufferWithTheWrongStrideIsSkippedAndSaysWhy()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                DAZSkinWrap wrap = Wear(s, "Dress", "DressWrap", new Vector3[3]);
                wrap.Stub_SetDrawBuffer(new ComputeBuffer { Stub_Data = new Vector3[256], Stub_Stride = 16 });
                JSONNode r = Export(w, Args.Of());
                Assert.True(r["ok"].AsBool);
                Assert.Contains("stride 16", r["content"]["clothing"][0]["skipped"].Value);
                Assert.False(File.Exists(Path.Combine(Dir(w), "items", "Dress_DressWrap.json")));
            }
        }

        static Atom Hat(VamWorld w, Staged s, bool linked)
        {
            var hat = new Atom { uid = "Jessie_hat", type = "CustomUnityAsset" };
            var fc = new FreeControllerV3 { name = "control" };
            if (linked) fc.linkToRB = s.Head;
            hat.freeControllers = new[] { fc };
            var rd = new MeshRenderer { name = "hat_mesh" };
            var mf = new MeshFilter();
            var m = new Mesh { vertices = new[] { V(0, 0, 0), V(1, 0, 0), V(0, 1, 0) }, uv = new Vector2[3] };
            m.Stub_Triangles.Add(new[] { 0, 1, 2 });
            mf.sharedMesh = m;
            rd.gameObject.Stub_AddComponent(mf);
            rd.transform.position = V(0f, 2f, 0f);
            rd.sharedMaterials = new[] { new Material((Shader)null) { name = "felt" } };
            hat.Stub_Children.Add(rd);
            w.Controller.Stub_Atoms["Jessie_hat"] = hat;
            return hat;
        }

        [Fact]
        public void AHeadLinkedCuaIsExportedWithoutBeingListed()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                Hat(w, s, true);
                JSONNode r = Export(w, Args.Of());
                JSONNode p = r["content"]["props"][0];
                Assert.Equal("Jessie_hat", p["atom"].Value);
                Assert.Contains("Person:head", p["why"].Value);
                using (JsonDocument d = Read(w, "props/Jessie_hat_0.json"))
                {
                    Assert.Equal("MeshRenderer", d.RootElement.GetProperty("renderer").GetString());
                    Assert.Equal(2f, d.RootElement.GetProperty("verts")[1].GetSingle(), 5);   // world space
                }
            }
        }

        [Fact]
        public void AnUnlinkedAtomIsNotAPropAndLinkedPropsFalseSkipsTheSearch()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                Hat(w, s, false);
                Assert.Equal(0, Export(w, Args.Of())["content"]["props"].Count);
            }
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                Hat(w, s, true);
                Assert.Equal(0, Export(w, Args.Of("linkedProps", false))["content"]["props"].Count);
            }
        }

        [Fact]
        public void ADisabledRendererIsSkippedWithItsReason()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                Atom hat = Hat(w, s, false);
                ((Renderer)hat.Stub_Children[0]).enabled = false;
                var a = Args.Of();
                a["props"] = List("Jessie_hat", "Ghost");
                JSONNode r = Export(w, a);
                Assert.Contains("disabled", r["content"]["props"][0]["skipped"][0].Value);
                Assert.Contains("props/Ghost: no such atom", r["content"]["unresolved"][0].Value);
            }
        }

        [Fact]
        public void ASkinnedPropTakesTheMatrixThatMatchesItsBounds()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                var bag = new Atom { uid = "Bag", type = "CustomUnityAsset" };
                var smr = new SkinnedMeshRenderer { name = "bag" };
                var shared = new Mesh { vertices = new Vector3[3], uv = new Vector2[3] };
                shared.Stub_Triangles.Add(new[] { 0, 1, 2 });
                smr.sharedMesh = shared;
                smr.Stub_Baked = new[] { V(0, 0, 0), V(1, 0, 0), V(0, 1, 0) };
                smr.transform.position = V(5f, 0f, 0f);
                // The transform carries a 2x scale the bake already applied: world bounds are 1 m.
                var scaled = Matrix4x4.TRS(V(5f, 0f, 0f), new Quaternion(0, 0, 0, 1), V(2f, 2f, 2f));
                smr.transform.Stub_LocalToWorld = scaled;
                smr.bounds = new Bounds(V(5.5f, 0.5f, 0f), V(1f, 1f, 0f));
                bag.Stub_Children.Add(smr);
                w.Controller.Stub_Atoms["Bag"] = bag;
                var a = Args.Of();
                a["props"] = List("Bag");
                Export(w, a);
                using (JsonDocument d = Read(w, "props/Bag_0.json"))
                    Assert.Equal(6f, d.RootElement.GetProperty("verts")[3].GetSingle(), 5);   // no-scale matrix
            }
        }

        [Fact]
        public void WithoutDeflateUnitysEncoderIsUsedAndSaysSo()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                w.Bridge.Stub_DeflateWorks = false;
                int before = Texture2D.Stub_EncodePngCalls;
                JSONNode r = Export(w, Args.Of());
                Assert.Equal("unity", r["content"]["textures"]["encoder"].Value);
                Assert.Equal(before + 1, Texture2D.Stub_EncodePngCalls);
            }
        }

        [Fact]
        public void TexturesFalseWritesNoPng()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode r = Export(w, Args.Of("textures", false));
                Assert.Equal("skipped", r["content"]["textures"]["encoder"].Value);
                Assert.Empty(Directory.GetFiles(Path.Combine(Dir(w), "tex")));
            }
        }

        [Fact]
        public void TwoTexturesSharingAPrefixGetTwoFiles()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                string prefix = new string('a', 40);
                var t1 = new Texture2D(2, 2, TextureFormat.RGBA32, false) { name = prefix + "_one" };
                var t2 = new Texture2D(2, 2, TextureFormat.RGBA32, false) { name = prefix + "_two" };
                var m1 = new Material((Shader)null) { name = "a" };
                m1.Stub_Textures["_MainTex"] = t1;
                var m2 = new Material((Shader)null) { name = "b" };
                m2.Stub_Textures["_DiffuseTex"] = t2;
                s.Skin.dazMesh.materials = new[] { m1, m2 };
                s.Skin.dazMesh.materialNames = new[] { "A", "B" };
                s.Skin.Stub_Mesh.Stub_Triangles.Add(new[] { 0, 1, 2 });
                JSONNode r = Export(w, Args.Of());
                Assert.True(r["ok"].AsBool, r.ToString(""));
                string[] pngs = Directory.GetFiles(Path.Combine(Dir(w), "tex"), "*.png");
                Assert.Equal(2, pngs.Length);
                // The hash of the FULL name tells them apart, not the duplicate counter.
                foreach (string f in pngs) Assert.DoesNotMatch(@"_2\.png$", f);
            }
        }

        [Fact]
        public void TheTextureIsBlittedThroughAnSrgbTargetAndEncodedByTheWorker()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                // A NON-square texture with distinct pixels: a width/height swap or a row-order slip
                // in the read-back is then visible in the decoded file.
                var px = new Color32[6];
                for (int i = 0; i < 6; i++) px[i] = new Color32((byte)(40 * i), (byte)(250 - i), (byte)i, 255);
                var tex = new Texture2D(3, 2, TextureFormat.RGBA32, false) { name = "Wide" };
                tex.Stub_Pixels = px;
                s.Skin.dazMesh.materials[0].Stub_Textures["_MainTex"] = tex;
                int unityBefore = Texture2D.Stub_EncodePngCalls;
                JSONNode r = Export(w, Args.Of());
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(RenderTextureReadWrite.sRGB, RenderTexture.Stub_LastReadWrite);
                Assert.Equal(0, RenderTexture.Stub_Temporaries);
                Assert.Equal(unityBefore, Texture2D.Stub_EncodePngCalls);
                string[] pngs = Directory.GetFiles(Path.Combine(Dir(w), "tex"), "*.png");
                Assert.Single(pngs);
                int pw, ph;
                byte[] rgba = PngWriterTests.Decode(File.ReadAllBytes(pngs[0]), out pw, out ph);
                Assert.Equal(3, pw);
                Assert.Equal(2, ph);
                // PNG top row = texture row 1.
                Assert.Equal(new byte[] { px[3].r, px[3].g, px[3].b, px[3].a }, new ArraySegment<byte>(rgba, 0, 4).ToArray());
                Assert.Equal(new byte[] { px[0].r, px[0].g, px[0].b, px[0].a }, new ArraySegment<byte>(rgba, 12, 4).ToArray());
            }
        }

        [Fact]
        public void ATextureThatFailsIsListedAndTheRestIsWritten()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                s.Tex.Stub_ThrowOnBlit = true;
                JSONNode r = Export(w, Args.Of());
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Contains("texture released", r["content"]["textures"]["failed"][0].Value);
                Assert.True(File.Exists(Path.Combine(Dir(w), "body.json")));
                Assert.Equal(0, RenderTexture.Stub_Temporaries);
            }
        }

        [Fact]
        public void APropRendererThatThrowsIsSkippedAndTheOthersAreWritten()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                Atom hat = Hat(w, s, true);
                var smr = new SkinnedMeshRenderer { name = "broken" };
                smr.sharedMesh = new Mesh { vertices = new Vector3[3], uv = new Vector2[3] };
                smr.Stub_Baked = null;   // the bake gives no vertices: the loop throws
                hat.Stub_Children.Add(smr);
                JSONNode r = Export(w, Args.Of());
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode p = r["content"]["props"][0];
                Assert.Equal(1, p["files"].Count);
                Assert.Contains("broken: threw", p["skipped"][0].Value);
                Assert.True(File.Exists(Path.Combine(Dir(w), "props", "Jessie_hat_0.json")));
            }
        }

        [Fact]
        public void AShapeMorphReDrivenAfterItsRestoreIsReportedNotHeld()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                bool wasSet = false;
                // A plugin that drives the smile to 0.3 as soon as the shape lets go of it.
                Time.Stub_FrameAdvanced = () =>
                {
                    if (s.Smile.jsonFloat.val > 0.9f) wasSet = true;
                    else if (wasSet && s.Smile.jsonFloat.val == 0f) s.Smile.jsonFloat.val = 0.3f;
                };
                var a = Args.Of();
                a["shapes"] = Shapes("smile", "Pkg.1:/Custom/Atom/Person/Morphs/female/Smile.vmi", 1);
                JSONNode r = Export(w, a);
                Time.Stub_FrameAdvanced = null;
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Contains("restore:Smile now=0.3", r["content"]["notHeld"][0].Value);
            }
        }

        [Fact]
        public void TheFaceAnimatorsStayHeldUntilTheMorphsAreChecked()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                // AutoExpressions drives the fist morph whenever it is on: released before the
                // morph check, it would read as a morph that did not go back.
                Time.Stub_FrameAdvanced = () => { if (s.AutoExp.val) s.Fist.jsonFloat.val = 0.4f; };
                JSONNode r = Export(w, Args.Of("rest", true));
                Time.Stub_FrameAdvanced = null;
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["notHeldCount"].AsInt);
                Assert.True(s.AutoExp.val);
            }
        }

        [Fact]
        public void AFaceParamTurnedOffAgainAfterTheRestoreIsReported()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                bool wasHeld = false;
                // Something turns AutoExpressions off again once the export has put it back on.
                Time.Stub_FrameAdvanced = () =>
                {
                    if (!s.AutoExp.val) wasHeld = true;
                    else if (wasHeld) s.AutoExp.val = false;
                };
                JSONNode r = Export(w, Args.Of());
                Time.Stub_FrameAdvanced = null;
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Contains("face:AutoExpressions.enabled now=false want=true", r["content"]["notHeld"][0].Value);
            }
        }

        [Fact]
        public void AnExistingNameIsRefusedAsSuchEvenWhileTheLastWriterFinishes()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                Directory.CreateDirectory(Dir(w));
                var gate = new System.Threading.ManualResetEvent(false);
                var worker = new ExportWorker();
                worker.Enqueue("slow file", () => gate.WaitOne(5000));
                w.Bridge.T_SetLastExportWorker(worker);
                Assert.Equal("precondition_failed", w.Bridge.T_ExportPersonOp(Args.Of("atom", "Person", "path", Rel))["category"].Value);
                gate.Set();
            }
        }

        [Fact]
        public void TheNextExportWaitsForTheLastOnesWriterToFinish()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                var gate = new System.Threading.ManualResetEvent(false);
                var started = new System.Threading.ManualResetEvent(false);
                var worker = new ExportWorker();
                worker.Enqueue("slow file", () => { started.Set(); gate.WaitOne(5000); });
                Assert.True(started.WaitOne(5000));
                w.Bridge.Stub_NextExportWorker = worker;
                s.OnSnap = () => { Time.frameCount += 60 * 200; };   // ends early: timeout
                Assert.Equal("timeout", Export(w, Args.Of("timeout", 10))["category"].Value);
                Assert.False(w.Bridge.T_ExportBusy);
                s.OnSnap = null;
                JSONNode again = w.Bridge.T_ExportPersonOp(Args.Of("atom", "Person", "path", Rel));
                Assert.Equal("queue_full", again["category"].Value);
                gate.Set();
                for (int i = 0; i < 500 && worker.Busy; i++) System.Threading.Thread.Sleep(10);
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_ExportPersonOp(Args.Of("atom", "Person", "path", Rel))));
            }
        }

        [Fact]
        public void TheReplyPathIsTheCheckedFolderNotTheCallersText()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                JSONNode r = Export(w, Args.Of("path", "Saves\\vam_mcp\\exports\\x\\..\\e1"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(Rel, r["content"]["path"].Value);
            }
        }

        [Theory]
        [InlineData("e1", true)]
        [InlineData("a.b-c_9", true)]
        [InlineData("e1.", false)]
        [InlineData(".e1", false)]
        [InlineData("e1.partial", false)]
        [InlineData("e 1", false)]
        [InlineData("", false)]
        public void TheNameRule(string name, bool ok)
        {
            Assert.Equal(ok, VamMcpBridge.ExportNameOk(name));
        }

        [Fact]
        public void TheManifestIsTyped()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                Assert.True(Export(w, Args.Of("rest", true))["ok"].AsBool);
                using (JsonDocument d = Read(w, "export.json"))
                {
                    JsonElement m = d.RootElement;
                    Assert.Equal(JsonValueKind.False, m.GetProperty("physicsFrozen").ValueKind);
                    Assert.Equal(JsonValueKind.Number, m.GetProperty("baselineJitterM").ValueKind);
                    Assert.Equal(JsonValueKind.Number, m.GetProperty("zeroed")[0].GetProperty("before").ValueKind);
                    Assert.Equal(JsonValueKind.Number, m.GetProperty("textures").GetProperty("files")[0].GetProperty("bytes").ValueKind);
                    Assert.Equal(JsonValueKind.Number, m.GetProperty("files")[0].GetProperty("bytes").ValueKind);
                }
            }
        }

        [Fact]
        public void TheRealWriterThreadProducesTheSameFiles()
        {
            string inline;
            using (var w = new VamWorld())
            {
                Stage(w);
                Assert.True(Export(w, Args.Of())["ok"].AsBool);
                inline = File.ReadAllText(Path.Combine(Dir(w), "body.json"));
            }
            using (var w = new VamWorld())
            {
                Stage(w);
                w.Bridge.Stub_ThreadedExport = true;
                int before = w.Bridge.Stub_StartedCoroutines.Count;
                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_ExportPersonOp(Args.Of("atom", "Person", "path", Rel))));
                var co = w.Bridge.Stub_StartedCoroutines[before];
                for (int i = 0; i < 20000 && co.MoveNext(); i++)
                {
                    Time.frameCount++;
                    if (w.Bridge.LastExportWorker != null && w.Bridge.LastExportWorker.Pending > 0)
                        System.Threading.Thread.Sleep(1);
                }
                Assert.True(w.Bridge.LastReply["ok"].AsBool, w.Bridge.LastReply.ToString(""));
                Assert.True(File.Exists(Path.Combine(Dir(w), "export.json")));
                Assert.Equal(inline, File.ReadAllText(Path.Combine(Dir(w), "body.json")));
            }
        }

        [Fact]
        public void AStalePartialFolderIsReplaced()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                Directory.CreateDirectory(Dir(w) + ".partial");
                File.WriteAllText(Path.Combine(Dir(w) + ".partial", "old.json"), "{}");
                Assert.True(Export(w, Args.Of())["ok"].AsBool);
                Assert.False(File.Exists(Path.Combine(Dir(w), "old.json")));
            }
        }

        // --- G-041: a morph VaM drives every frame is `driven`, not `notHeld` ---------------------

        const string DrivenBy = " -- VaM drives it: ";

        /// <summary>A built-in pose control at 0.3 that a soft-body driver (on) keeps at 0.31 every
        /// frame -- Breast Impact / Glute UpDown2 on a live Person (G-041).</summary>
        static DAZMorph StageVamDriven(Staged s, string name, out SetDAZMorph driver)
        {
            DAZMorph m = s.Dcs.Stub_AddMorph(1, name, name, "Pose");
            m.morphName = name;
            m.isPoseControl = true;
            m.jsonFloat.val = 0.3f;
            driver = new SetDAZMorphFromLocalDistance
            {
                morph1Name = name, morphBank = s.Dcs.morphBank1, enabled = true, name = name + "Driver",
            };
            s.Atom.Stub_Children.Add(driver);
            return m;
        }

        /// <summary>Per frame: VaM writes each driven morph (only while its driver is on), a plugin
        /// writes the others.</summary>
        static Action Every(params Action[] writes)
        {
            return () => { foreach (Action a in writes) a(); };
        }

        static JSONNode ExportWhile(VamWorld w, JSONClass a, Action perFrame)
        {
            Action prior = Time.Stub_FrameAdvanced;
            Time.Stub_FrameAdvanced = perFrame;
            try { return Export(w, a); }
            finally { Time.Stub_FrameAdvanced = prior; }
        }

        static List<string> Lines(JSONNode list)
        {
            var l = new List<string>();
            for (int i = 0; i < list.Count; i++) l.Add(list[i].Value);
            return l;
        }

        [Fact]
        public void APoseControlVamDrivesEveryFrameIsDrivenNotNotHeld()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                JSONNode r = ExportWhile(w, Args.Of("rest", true),
                    () => { if (d.isActiveAndEnabled) breast.jsonFloat.val = 0.31f; });
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal(0, c["notHeldCount"].AsInt);
                List<string> driven = Lines(c["driven"]);
                Assert.Equal(2, c["drivenCount"].AsInt);
                Assert.Equal("zero:Breast Impact now=0.31" + DrivenBy + "SetDAZMorphFromLocalDistance 'Breast ImpactDriver'", driven[0]);
                Assert.Equal("restore:Breast Impact now=0.31 want=0.3" + DrivenBy + "SetDAZMorphFromLocalDistance 'Breast ImpactDriver'", driven[1]);
                // The export itself did what it always did: the driven pose control was zeroed too,
                // and the plain one is back at its value.
                Assert.Equal(2, c["zeroed"].AsInt);
                Assert.Equal(0.7f, s.Fist.jsonFloat.val);
                Assert.Equal(1, c["vamDrivenMorphs"].AsInt);
                Assert.Equal(1, c["vamDrivenBy"]["component"].AsInt);
                Assert.Equal("0", c["vamDrivenBy"]["eyelid"].Value);
                Assert.Equal("0", c["vamDrivenBy"]["formula"].Value);
            }
        }

        [Fact]
        public void AMorphAPluginDrivesStaysNotHeldBesideADrivenOne()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                var a = Args.Of("rest", true);
                a["zero"] = List("Glute Bend Fix");
                JSONNode r = ExportWhile(w, a, Every(
                    () => breast.jsonFloat.val = 0.31f,
                    () => { if (s.Snaps == 0) s.Glute.jsonFloat.val = 0.5f; }));   // a plugin, not VaM
                Assert.True(r["ok"].AsBool, r.ToString(""));
                List<string> notHeld = Lines(r["content"]["notHeld"]);
                Assert.Single(notHeld);
                Assert.Equal("zero:Glute Bend Fix now=0.5", notHeld[0]);
                Assert.All(Lines(r["content"]["driven"]), l => Assert.Contains("Breast Impact", l));
            }
        }

        [Fact]
        public void ADriverThatIsOffDrivesNothing()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                d.enabled = false;   // off: VaM's DoUpdate returns early (isOn false)
                // ... so whatever keeps re-driving the morph is not VaM's driver: the real signal.
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () => breast.jsonFloat.val = 0.31f);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(2, r["content"]["notHeldCount"].AsInt);
                Assert.Equal("0", r["content"]["drivenCount"].Value);   // present, and 0
                Assert.Equal(0, r["content"]["vamDrivenMorphs"].AsInt);
            }
        }

        [Fact]
        public void ADriverOnAnInactiveObjectDrivesNothing()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                d.gameObject.SetActive(false);
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () => breast.jsonFloat.val = 0.31f);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("0", r["content"]["drivenCount"].Value);   // present, and 0
                Assert.Equal(2, r["content"]["notHeldCount"].AsInt);
            }
        }

        [Fact]
        public void TheDriverResolvesItsMorphThroughItsAltBankLikeVamDoes()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph glute = StageVamDriven(s, "Glute UpDown2", out d);
                // SetDAZMorph.InitMorphs: morphBank first, then morphBankAlt, then morphBankAlt2.
                d.morphBank = new DAZMorphBank { morphs = new List<DAZMorph>() };
                d.morphBankAlt = null;
                d.morphBankAlt2 = s.Dcs.morphBank1;
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () => glute.jsonFloat.val = 0.31f);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["notHeldCount"].AsInt);
                Assert.Equal(2, r["content"]["drivenCount"].AsInt);
            }
        }

        [Fact]
        public void APackageMorphOfTheSameNameIsNotTheBuiltInADriverDrives()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                // A package morph carrying the built-in's DAZ name: GetBuiltInMorph never returns it.
                DAZMorph pkg = s.Dcs.Stub_AddMorph(1, "Pkg.1:/x/Breast Impact.vmi", "Breast Impact", "Pose");
                pkg.morphName = "Breast Impact";
                pkg.packageUid = "Pkg.1";
                pkg.isPoseControl = true;
                pkg.jsonFloat.val = 0.3f;
                s.Atom.Stub_Children.Add(new SetDAZMorphFromLocalDistance
                    { morph1Name = "Breast Impact", morphBank = s.Dcs.morphBank1, enabled = true, name = "D" });
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () => pkg.jsonFloat.val = 0.31f);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(2, r["content"]["notHeldCount"].AsInt);
                Assert.Equal("0", r["content"]["drivenCount"].Value);   // present, and 0
            }
        }

        static DAZMeshEyelidControl StageEyelids(Staged s, bool look, out DAZMorph topDown, out DAZMorph bottomDown)
        {
            topDown = s.Dcs.Stub_AddMorph(1, "Eyelids Top Down Left", "Eyelids Top Down Left", "Pose/Head/Eyes");
            topDown.morphName = "Eyelids Top Down Left";
            bottomDown = s.Dcs.Stub_AddMorph(1, "Eyelids Bottom Down Left", "Eyelids Bottom Down Left", "Pose/Head/Eyes");
            bottomDown.morphName = "Eyelids Bottom Down Left";
            foreach (DAZMorph m in new[] { topDown, bottomDown }) { m.isPoseControl = true; m.jsonFloat.val = 0.2f; }
            var ec = new DAZMeshEyelidControl
            {
                morphBank = s.Dcs.morphBank1, enabled = true,
                LeftTopEyelidDownMorphName = "Eyelids Top Down Left",
                LeftBottomEyelidDownMorphName = "Eyelids Bottom Down Left",
            };
            ec.Stub_BoolParams["blinkEnabled"] = new JSONStorableBool { val = true };
            ec.Stub_BoolParams["eyelidLookMorphsEnabled"] = new JSONStorableBool { val = look };
            s.Atom.Stub_Storables["EyelidControl"] = ec;
            return ec;
        }

        [Theory]
        [InlineData(false)]
        [InlineData(true)]
        public void EyelidControlDrivesTopDownEveryFrameAndTheLookMorphsOnlyWithItsFlag(bool look)
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                DAZMorph top, bottom;
                StageEyelids(s, look, out top, out bottom);
                JSONNode r = ExportWhile(w, Args.Of("rest", true), Every(
                    () => top.jsonFloat.val = 0.25f,
                    () => bottom.jsonFloat.val = 0.25f));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                List<string> driven = Lines(r["content"]["driven"]);
                List<string> notHeld = Lines(r["content"]["notHeld"]);
                Assert.Contains("zero:Eyelids Top Down Left now=0.25" + DrivenBy + "EyelidControl (every update)", driven);
                string bottomZero = "zero:Eyelids Bottom Down Left now=0.25";
                Assert.Equal(look ? 2 : 1, r["content"]["vamDrivenBy"]["eyelid"].AsInt);
                if (look)
                {
                    Assert.Contains(bottomZero + DrivenBy + "EyelidControl (eyelidLookMorphsEnabled)", driven);
                    Assert.Equal(0, r["content"]["notHeldCount"].AsInt);
                }
                else
                {
                    Assert.Contains(bottomZero, notHeld);
                    Assert.DoesNotContain(driven, l => l.Contains("Bottom Down"));
                }
            }
        }

        [Fact]
        public void ADriverNamedTwiceForOneMorphIsNamedOnce()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                DAZMorph top, bottom;
                // Both top-down names resolve to the one morph: one driver, said once.
                StageEyelids(s, false, out top, out bottom).RightTopEyelidDownMorphName = "Eyelids Top Down Left";
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () => top.jsonFloat.val = 0.25f);
                Assert.Equal("zero:Eyelids Top Down Left now=0.25" + DrivenBy + "EyelidControl (every update)",
                             r["content"]["driven"][0].Value);
            }
        }

        [Fact]
        public void AnEyelidControlThatIsOffDrivesNothing()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                DAZMorph top, bottom;
                StageEyelids(s, true, out top, out bottom).enabled = false;
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () => top.jsonFloat.val = 0.25f);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("0", r["content"]["drivenCount"].Value);   // present, and 0
                Assert.Contains("zero:Eyelids Top Down Left now=0.25", Lines(r["content"]["notHeld"]));
            }
        }

        [Fact]
        public void AMorphAnotherMorphsFormulaDrivesNamesItsSource()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                DAZMorph child = s.Dcs.Stub_AddMorph(1, "Mouth Smile L", "Mouth Smile L", "Pose/Head");
                child.isPoseControl = true;
                child.jsonFloat.val = 0.4f;
                child.SetDriven(true, "Smile Master", true);
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () => child.jsonFloat.val = 0.4f);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["notHeldCount"].AsInt);
                Assert.Equal("zero:Mouth Smile L now=0.4" + DrivenBy + "formula of 'Smile Master'",
                             r["content"]["driven"][0].Value);
                Assert.Equal(1, r["content"]["vamDrivenBy"]["formula"].AsInt);
                Assert.Equal("0", r["content"]["vamDrivenBy"]["component"].Value);
            }
        }

        [Fact]
        public void TwoDriversOfOneMorphAreBothNamed()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                breast.SetDriven(true, "Breast Master", true);
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () => breast.jsonFloat.val = 0.31f);
                Assert.Equal("zero:Breast Impact now=0.31" + DrivenBy
                             + "formula of 'Breast Master' + SetDAZMorphFromLocalDistance 'Breast ImpactDriver'",
                             r["content"]["driven"][0].Value);
            }
        }

        [Fact]
        public void AShapeValueVamOverrodeStaysNotHeldWithItsDriverNamed()
        {
            // Review round 1, I1: the caller ASKED for that value and the shape's deltas are not of
            // it -- a real failure of the shape, explained by the driver, never "expected".
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                var a = Args.Of();
                a["shapes"] = Shapes("bounce", "Breast Impact", 1);
                JSONNode r = ExportWhile(w, a, () => breast.jsonFloat.val = 0.31f);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["notHeldCount"].AsInt);
                Assert.Equal("shape:bounce/Breast Impact want=1 now=0.31" + DrivenBy
                             + "SetDAZMorphFromLocalDistance 'Breast ImpactDriver'", r["content"]["notHeld"][0].Value);
                // Its restore line: it went back to its value before (VaM drives the same 0.31).
                Assert.Equal("0", r["content"]["drivenCount"].Value);
            }
        }

        [Fact]
        public void AZeroListValueVamOverrodeStaysNotHeldAndItsRestoreIsDriven()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                var a = Args.Of();
                a["zero"] = List("Breast Impact");   // asked for by name, not by `rest`
                JSONNode r = ExportWhile(w, a, () => breast.jsonFloat.val = 0.31f);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                string by = DrivenBy + "SetDAZMorphFromLocalDistance 'Breast ImpactDriver'";
                Assert.Equal(new List<string> { "zero:Breast Impact now=0.31" + by }, Lines(r["content"]["notHeld"]));
                // Putting back a value VaM keeps moving is not the caller's to get: expected.
                Assert.Equal(new List<string> { "restore:Breast Impact now=0.31 want=0.3" + by }, Lines(r["content"]["driven"]));
            }
        }

        [Fact]
        public void AMorphBothRestAndTheZeroListTouchIsAskedFor()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                var a = Args.Of("rest", true);
                a["zero"] = List("Breast Impact");
                JSONNode r = ExportWhile(w, a, () => breast.jsonFloat.val = 0.31f);
                Assert.StartsWith("zero:Breast Impact now=0.31" + DrivenBy, r["content"]["notHeld"][0].Value);
            }
        }

        [Fact]
        public void TheDriversAreReadAfterTheFaceHoldHasSettled()
        {
            // Review round 1, I3: a face animator that switches its SetDAZMorph off a frame AFTER
            // stillFace holds it must not count as driving -- read in the same frame, it would, and
            // a plugin re-driving that morph after the restore would hide in `driven`.
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph smile = StageVamDriven(s, "Smile Open", out d);
                bool wasZero = false;
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () =>
                {
                    if (!s.AutoExp.val) d.enabled = false;           // a frame after the hold
                    if (d.enabled) smile.jsonFloat.val = 0.31f;
                    if (smile.jsonFloat.val == 0f) wasZero = true;
                    else if (wasZero && smile.jsonFloat.val == 0.3f) smile.jsonFloat.val = 0.5f;   // a plugin
                });
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new List<string> { "restore:Smile Open now=0.5 want=0.3" }, Lines(r["content"]["notHeld"]));
                Assert.Equal("0", r["content"]["drivenCount"].Value);
            }
        }

        [Fact]
        public void AFormulaFlagIsReadBeforeTheZeroingCanClearIt()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                DAZMorph child = s.Dcs.Stub_AddMorph(1, "Mouth Smile L", "Mouth Smile L", "Pose/Head");
                child.isPoseControl = true;
                child.jsonFloat.val = 0.4f;
                child.SetDriven(true, "Smile Master", true);
                // VaM's next morph pass, after the zeroing, clears the flag while the master still
                // writes the child: it is a formula child all the same.
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () =>
                {
                    child.SetDriven(false, "", true);
                    child.jsonFloat.val = 0.4f;
                });
                Assert.Equal(0, r["content"]["notHeldCount"].AsInt);
                Assert.Contains("formula of 'Smile Master'", r["content"]["driven"][0].Value);
            }
        }

        [Fact]
        public void ADriverScanThatThrowsLeavesEveryLineInNotHeldAndSaysWhy()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                s.Dcs.morphBank1.Stub_ThrowOnBuiltIn = true;
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () => breast.jsonFloat.val = 0.31f);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal(2, c["notHeldCount"].AsInt);
                Assert.Equal(0, c["drivenCount"].AsInt);
                Assert.Equal(-1, c["vamDrivenMorphs"].AsInt);
                Assert.Contains("built-in lookup failed", c["driverScanError"].Value);
            }
        }

        [Fact]
        public void AFormulaScanThatThrowsKeepsItsOwnReason()
        {
            // Review round 2, M3: the component scan must not run on (and re-report) a failed one.
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                s.Glute.Stub_ThrowOnIsDriven = true;
                JSONNode r = ExportWhile(w, Args.Of("rest", true), () => breast.jsonFloat.val = 0.31f);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal("InvalidOperationException: isDriven failed", c["driverScanError"].Value);
                Assert.Equal("failed", c["driverScan"].Value);
                Assert.Equal(-1, c["vamDrivenMorphs"].AsInt);
                Assert.Equal(2, c["notHeldCount"].AsInt);
            }
        }

        [Fact]
        public void AnEndBeforeTheComponentScanSaysOnlyFormulasWereRead()
        {
            // Review round 2, M2: ended in the settle frames, the map holds formulas only -- said so.
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                DAZMorph child = s.Dcs.Stub_AddMorph(1, "Mouth Smile L", "Mouth Smile L", "Pose/Head");
                child.isPoseControl = true;
                child.jsonFloat.val = 0.4f;
                child.SetDriven(true, "Smile Master", true);
                Action prior = Time.Stub_FrameAdvanced;
                Time.Stub_FrameAdvanced = () => w.Bridge.Stub_HubConnected = false;
                try { Export(w, Args.Of("rest", true)); }
                finally { Time.Stub_FrameAdvanced = prior; w.Bridge.Stub_HubConnected = true; }
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.False(w.Bridge.LastReply["ok"].AsBool);
                Assert.Equal("formulas only (the export ended before the component scan)", c["driverScan"].Value);
                Assert.Equal(1, c["vamDrivenMorphs"].AsInt);
                Assert.Equal(1, c["vamDrivenBy"]["formula"].AsInt);
            }
        }

        [Fact]
        public void ACompleteScanSaysSo()
        {
            using (var w = new VamWorld())
            {
                Stage(w);
                Assert.Equal("complete", Export(w, Args.Of())["content"]["driverScan"].Value);
            }
        }

        [Fact]
        public void TheManifestListsDrivenBesideNotHeld()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                Assert.True(ExportWhile(w, Args.Of("rest", true), () => breast.jsonFloat.val = 0.31f)["ok"].AsBool);
                using (JsonDocument doc = Read(w, "export.json"))
                {
                    JsonElement m = doc.RootElement;
                    Assert.Equal(2, m.GetProperty("driven").GetArrayLength());
                    Assert.StartsWith("zero:Breast Impact", m.GetProperty("driven")[0].GetString());
                    Assert.Equal(0, m.GetProperty("notHeld").GetArrayLength());
                    Assert.Equal(1, m.GetProperty("vamDrivenMorphs").GetInt32());
                }
            }
        }

        [Fact]
        public void AnEarlyEndReportsDrivenToo()
        {
            using (var w = new VamWorld())
            {
                Staged s = Stage(w);
                SetDAZMorph d;
                DAZMorph breast = StageVamDriven(s, "Breast Impact", out d);
                s.OnSnap = () => { if (s.Snaps == 3) throw new InvalidOperationException("boom"); };
                var a = Args.Of("rest", true);
                a["shapes"] = Shapes("open", "Mouth Open Wide", 1);
                Action prior = Time.Stub_FrameAdvanced;
                Time.Stub_FrameAdvanced = () => breast.jsonFloat.val = 0.31f;
                try { Assert.Throws<InvalidOperationException>(() => Export(w, a)); }
                finally { Time.Stub_FrameAdvanced = prior; }
                JSONNode c = w.Bridge.LastReply["content"];
                Assert.False(w.Bridge.LastReply["ok"].AsBool);
                // The zero check's line; the finally's restore check runs in the same frame as the
                // restore, before VaM re-drives it, so it finds it back.
                Assert.Equal(0, c["notHeldCount"].AsInt);
                Assert.Equal(1, c["drivenCount"].AsInt);
                Assert.Contains("zero:Breast Impact", c["driven"][0].Value);
            }
        }
    }
}
