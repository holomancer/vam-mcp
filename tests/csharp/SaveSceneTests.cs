// save_scene writes the live scene to a file the CALLER names.
//
// The serialization is the one `checkpoint` uses (TrySerializeScene). The tests below concentrate
// on what differs: the destination, and the refusal to overwrite.
//
// Writing over an existing scene destroys work that is not ours and cannot be given back, so
// save_scene refuses. Overwriting is a SEPARATE wire op, so the hub's commit token binds to it: a
// token minted for a harmless save can never be redeemed for a destructive replace.
using System.IO;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class SaveSceneTests
    {
        static JSONClass SceneWith(params string[] atomIds)
        {
            var jc = new JSONClass();
            var atoms = new JSONArray();
            foreach (string id in atomIds)
            {
                var atom = new JSONClass();
                atom["id"] = id;
                atom["storables"] = new JSONArray();
                atoms.Add(atom);
            }
            jc["atoms"] = atoms;
            return jc;
        }

        static string Full(VamWorld w, string rel)
        {
            return Path.Combine(w.Root, rel.Replace('/', Path.DirectorySeparatorChar));
        }

        [Fact]
        public void ASaveWRITESTheSceneWhereTheCallerAskedFor()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person", "Cube");

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Mine.json"), false);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Saves/scene/Mine.json", r["content"]["scene"].Value);
                Assert.Equal(2, r["content"]["atoms"].AsInt);
                // BY EFFECT: the bytes are on disk, and they are the ones VaM produced.
                string path = Full(w, "Saves/scene/Mine.json");
                Assert.True(File.Exists(path));
                Assert.Contains("Person", File.ReadAllText(path));
                Assert.False(r["content"]["replaced"].AsBool);
            }
        }

        [Fact]
        public void ItUsesVaMsOwnSerializerRatherThanBuildingJsonItself()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/A.json"), false);
                Assert.Equal(1, w.Controller.Stub_SaveJSONCalls);
            }
        }

        [Fact]
        public void SavingOverAnEXISTINGFileIsREFUSEDAndLeavesItUNTOUCHED()
        {
            // The whole reason this op exists in two halves. The assertion that matters is not the
            // error code but the BYTES: an overwrite that "failed" after truncating the file would
            // still have destroyed the user's scene.
            using (var w = new VamWorld())
            {
                string rel = "Saves/scene/Precious.json";
                string path = Full(w, rel);
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                File.WriteAllText(path, "{\"atoms\":[{\"id\":\"IRREPLACEABLE\"}]}");
                w.Controller.Stub_SaveJSON = SceneWith("Person");

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", rel), false);

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("already exists", r["error"].Value);
                Assert.Contains("IRREPLACEABLE", File.ReadAllText(path));
                // And it did not even ASK VaM to serialize -- the refusal is before any work.
                Assert.Equal(0, w.Controller.Stub_SaveJSONCalls);
            }
        }

        [Theory]
        [InlineData("save_scene", false)]
        [InlineData("overwrite_scene", true)]
        public void TheWIREOpDecidesWhetherAnExistingSceneIsReplaced(string op, bool replaces)
        {
            // The two ops share one handler and differ only in the flag the op registry passes.
            // Through Dispatch, as a hub frame arrives: a registry slip that made save_scene
            // overwrite would destroy a user's scene without the two-call commit that the hub
            // requires for overwrite_scene.
            using (var w = new VamWorld())
            {
                string rel = "Saves/scene/Precious.json";
                string path = Full(w, rel);
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                File.WriteAllText(path, "{\"atoms\":[{\"id\":\"OLD\"}]}");
                w.Controller.Stub_SaveJSON = SceneWith("NEW");
                var payload = new JSONClass();
                payload["tool"] = op;
                payload["arguments"] = Args.Of("path", rel);

                JSONNode r = w.Bridge.T_Dispatch(payload, "d-1");

                Assert.Equal(replaces, r["ok"].AsBool);
                Assert.Equal(replaces ? "NEW" : "OLD",
                    File.ReadAllText(path).Contains("NEW") ? "NEW" : "OLD");
            }
        }

        [Fact]
        public void TheOVERWRITEOpREPLACESTheFileAndSAYSSo()
        {
            // Reachable only through the hub's two-call preview/commit (vam_core_overwrite_scene),
            // which is why the plugin exposes it as its own wire op rather than a boolean argument.
            using (var w = new VamWorld())
            {
                string rel = "Saves/scene/Precious.json";
                string path = Full(w, rel);
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                File.WriteAllText(path, "{\"atoms\":[{\"id\":\"OLD\"}]}");
                w.Controller.Stub_SaveJSON = SceneWith("NEW");

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", rel), true);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["replaced"].AsBool);
                string text = File.ReadAllText(path);
                Assert.Contains("NEW", text);
                Assert.DoesNotContain("OLD", text);
            }
        }

        [Fact]
        public void OverwritingSomethingThatDoesNotExistYetIsAPlainSaveAndSaysReplacedFalse()
        {
            // The other direction of `replaced`: it must report what HAPPENED, not merely echo the
            // op that was called. A caller reading replaced=true on every overwrite call would
            // learn nothing from it.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Fresh.json"), true);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(r["content"]["replaced"].AsBool);
            }
        }

        [Fact]
        public void APathOUTSIDETheWritableScopeIsREFUSED()
        {
            // Belt and braces with the hub's WriteScope check: a bridge that trusted the hub to
            // have scoped the path would write anywhere as soon as one path got past it.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");

                foreach (string bad in new[]
                         {
                             "AddonPackages/evil.json",
                             "Saves/scene/../../AddonPackages/evil.json",
                             "C:/Windows/evil.json",
                         })
                {
                    JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", bad), false);
                    Assert.False(r["ok"].AsBool, bad + " was not refused");
                    Assert.Equal("bad_request", r["category"].Value);
                }
                Assert.False(Directory.Exists(Path.Combine(w.Root, "AddonPackages")));
            }
        }

        [Fact]
        public void APathThatIsNotAJsonSceneIsREFUSED()
        {
            // A scene file VaM cannot load is not a saved scene. Refusing here beats writing a file
            // the caller then discovers is invisible to VaM's own browser.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Mine.txt"), false);
                Assert.False(r["ok"].AsBool);
                Assert.Contains(".json", r["error"].Value);
            }
        }

        [Fact]
        public void AMissingPathIsREFUSEDRatherThanDefaultedToSomeFilename()
        {
            // Guessing a destination for a caller who did not name one is how a scene ends up saved
            // somewhere nobody looks.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                JSONNode r = w.Bridge.T_SaveSceneOp(new JSONClass(), false);
                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void AnUnserializableStorableIsDROPPEDAndLOUDLYReported()
        {
            // The same mechanism as in checkpoint (TrySerializeScene), asserted HERE too because
            // the consequence differs: a checkpoint with a dropped storable is a partial UNDO,
            // while a SAVE with one is a file the user will keep and reload believing it complete.
            using (var w = new VamWorld())
            {
                var scene = new JSONClass();
                var atoms = new JSONArray();
                var atom = new JSONClass();
                atom["id"] = "Person";
                var storables = new JSONArray();
                var good = new JSONClass();
                good["id"] = "geometry";
                var bad = new JSONClass();
                bad["id"] = "plugin#0_Someone.Broken";
                bad.Stub_ToStringThrows = true;
                storables.Add(good);
                storables.Add(bad);
                atom["storables"] = storables;
                atoms.Add(atom);
                scene["atoms"] = atoms;
                w.Controller.Stub_SaveJSON = scene;

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Partial.json"), false);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Person/plugin#0_Someone.Broken", r["content"]["droppedStorables"][0].Value);
                Assert.Contains("INCOMPLETE SAVE", r["content"]["warning"].Value);
                Assert.True(File.Exists(Full(w, "Saves/scene/Partial.json")));
            }
        }

        [Fact]
        public void ACleanSaveCarriesNoDropWarning()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");
                JSONNode c = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Clean.json"), false)["content"];
                Assert.Equal("", c["warning"].Value);
                Assert.Equal(0, c["droppedStorables"].Count);
            }
        }

        [Fact]
        public void ASceneVaMCannotSerializeIsAnErrorAndNOFileIsLeftBehind()
        {
            // A zero-byte or half-written scene at the caller's chosen path would be worse than no
            // file: they would find it, load it, and get an empty world.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSONReturnsNull = true;

                JSONNode r = w.Bridge.T_SaveSceneOp(Args.Of("path", "Saves/scene/Nope.json"), false);

                Assert.False(r["ok"].AsBool);
                Assert.Contains("not serializable", r["error"].Value);
                Assert.False(File.Exists(Full(w, "Saves/scene/Nope.json")));
            }
        }

        [Fact]
        public void BothOpsAreReachableThroughDispatchUnderTheirOwnNames()
        {
            // The split only buys anything if the two names really are two wire ops -- the hub binds
            // its commit token to the wire tool, so `overwrite_scene` must not be a synonym.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_SaveJSON = SceneWith("Person");

                var save = new JSONClass();
                save["tool"] = "save_scene";
                save["arguments"] = Args.Of("path", "Saves/scene/D1.json");
                Assert.True(w.Bridge.T_Dispatch(save, "r1")["ok"].AsBool);

                var over = new JSONClass();
                over["tool"] = "overwrite_scene";
                over["arguments"] = Args.Of("path", "Saves/scene/D1.json");
                JSONNode r = w.Bridge.T_Dispatch(over, "r2");
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["replaced"].AsBool);
            }
        }
    }
}
