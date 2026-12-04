// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-29: warn BEFORE loading a scene whose CustomUnityAsset comes from a non-enabled package.
//
// The sibling watched a CUA pointing at a large on-demand package make VPB mount the entire package
// during scene init, and VaM died NATIVELY -- no managed stacktrace, just a log that stops. That is
// why this runs before the load: for a process that died there is no "after" to report from.
//
// NOT RE-RUN HERE: the crash itself. The sibling already has that evidence, and deliberately
// crashing VaM to re-observe it would cost a session to prove something already established. These
// tests cover the GUARD -- that it fires on the risky shape, stays quiet otherwise, and can refuse.
using MVR.FileManagement;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class CuaPreflightTests
    {
        const string ScenePath = "Saves/scene/Env.json";
        const string Pkg = "Nial.AllScenes.1";
        const string VarPath = "C:/Games/VaMX/AllPackages/Nial.AllScenes.1.var";

        static string SceneWithCua(string assetUrl, string type = "CustomUnityAsset")
        {
            return "{\"atoms\":[{\"id\":\"Bed\",\"type\":\"" + type + "\",\"storables\":[{"
                + "\"id\":\"asset\",\"assetUrl\":\"" + assetUrl + "\"}]}]}";
        }

        static JSONNode Load(VamWorld w, string sceneJson, string strict = null)
        {
            return LoadAt(w, ScenePath, sceneJson, strict);
        }

        static JSONNode LoadAt(VamWorld w, string scenePath, string sceneJson, string strict = null)
        {
            FileManager.Stub_FileText[scenePath] = sceneJson;
            SuperController.singleton.isLoading = false;
            SuperController.singleton.LoadedSceneName = "Env";

            var args = Args.Of("path", scenePath, "timeout", "1.0");
            if (strict != null) args["strict"] = strict;
            var payload = new JSONClass();
            payload["tool"] = "load_scene";
            payload["arguments"] = args;

            w.Bridge.T_Dispatch(payload, "cua-1");
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            return w.Bridge.LastReply;
        }

        [Fact]
        public void CuaPreflightAdviceNamesTheBatchMount()
        {
            // G-037 item 5: the preflight's packages go to ONE mount_package call, in order.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, VarPath, false, 0);

                JSONNode risk = Load(w, SceneWithCua(Pkg + ":/Custom/Assets/bed.assetbundle"))
                    ["content"]["cuaRisk"];

                Assert.Contains("packages: [\"" + Pkg + "\"]", risk["advice"].Value);
            }
        }

        [Fact]
        public void ADisabledPackagesCuaIsFLAGGED()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, VarPath, false, 0);   // installed, NOT enabled

                JSONNode risk = Load(w, SceneWithCua(Pkg + ":/Custom/Assets/bed.assetbundle"))
                    ["content"]["cuaRisk"];

                Assert.Equal(Pkg, risk["packages"][0]["package"].Value);
                Assert.Equal("installed_but_disabled", risk["packages"][0]["state"].Value);
                Assert.Equal("Bed", risk["packages"][0]["atom"].Value);
            }
        }

        [Fact]
        public void AnUninstalledPackageIsADIFFERENTStateNotTheSameWord()
        {
            // "installed but disabled" and "absent" need different fixes -- enable versus obtain --
            // so collapsing them into one label would send the user down the wrong path.
            using (var w = new VamWorld())
            {
                JSONNode risk = Load(w, SceneWithCua(Pkg + ":/Custom/Assets/bed.assetbundle"))
                    ["content"]["cuaRisk"];

                Assert.Equal("not_installed", risk["packages"][0]["state"].Value);
            }
        }

        [Fact]
        public void AnENABLEDPackageProducesNO_WARNINGATALL()
        {
            // The direction that keeps the signal worth reading. A field that appears on every load
            // is one nobody looks at, so a clean scene must produce no `cuaRisk` key whatsoever.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, VarPath, true, 4);   // enabled

                JSONNode content = Load(w, SceneWithCua(Pkg + ":/Custom/Assets/bed.assetbundle"))
                    ["content"];

                // Asserted on the SERIALISED form: SimpleJSON returns a DEFAULT node for a missing
                // key, so a null check cannot tell absent from empty.
                Assert.DoesNotContain("cuaRisk", content.ToString(""));
            }
        }

        [Fact]
        public void ASceneWithNoCUAAtAllIsQuiet()
        {
            using (var w = new VamWorld())
            {
                JSONNode content = Load(w, "{\"atoms\":[{\"id\":\"Person\",\"type\":\"Person\"}]}")
                    ["content"];

                Assert.DoesNotContain("cuaRisk", content.ToString(""));
            }
        }

        [Fact]
        public void ALooseNonPackagedAssetIsNotFlagged()
        {
            // A path with no `pkg:/` prefix is a loose file on disk -- there is no package to
            // enable, so warning about it would be a false alarm with no action attached.
            using (var w = new VamWorld())
            {
                JSONNode content = Load(w, SceneWithCua("Custom/Assets/local/bed.assetbundle"))
                    ["content"];

                Assert.DoesNotContain("cuaRisk", content.ToString(""));
            }
        }

        [Fact]
        public void STRICTRefusesAndDoesNotLOADAtAll()
        {
            // The whole point of refusing: the crash happens DURING init, so the only way to avoid
            // it is to never start the load.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, VarPath, false, 0);
                SuperController.singleton.Stub_LoadedPath = null;

                JSONNode reply = Load(w, SceneWithCua(Pkg + ":/Custom/Assets/bed.assetbundle"),
                                      strict: "true");

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("precondition_failed", reply["category"].Value);
                Assert.Null(SuperController.singleton.Stub_LoadedPath);
                // The risk detail travels WITH the refusal, so the caller can act without a second
                // call to find out which package.
                Assert.Equal(Pkg, reply["content"]["cuaRisk"]["packages"][0]["package"].Value);
            }
        }

        [Fact]
        public void WithoutSTRICTTheSceneStillLOADS()
        {
            // Warn by default: the evidence is ONE large package, and refusing every scene with a
            // disabled-package CUA would block loads that work fine. Claiming a crash is certain
            // would be a stronger statement than the evidence supports.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, VarPath, false, 0);
                SuperController.singleton.Stub_LoadedPath = null;

                JSONNode reply = Load(w, SceneWithCua(Pkg + ":/Custom/Assets/bed.assetbundle"));

                Assert.True(reply["ok"].AsBool);
                Assert.Equal(ScenePath, SuperController.singleton.Stub_LoadedPath);
                Assert.Contains("crashed VaM natively", reply["content"]["cuaRisk"]["summary"].Value);
            }
        }

        // ---- UI gaps (d), 2026-11-20: `SELF:/` is the scene's OWN package ----
        // MacGruber's Benchmark scene references its CUA as "SELF:/..."; the preflight read that as a
        // package named "SELF" -> not_installed, a false alarm on every benchmark load. SELF is now
        // the scene's own package uid, checked like any other.
        const string BenchPkg = "MacGruber.Benchmark.5";
        const string BenchScene = BenchPkg + ":/Saves/scene/MacGruber/Benchmark/Benchmark.json";
        const string BenchVar = "C:/Games/VaMX/AddonPackages/MacGruber.Benchmark.5.var";

        static bool HasRisk(JSONNode reply)
        {
            return ((JSONClass)reply["content"]).HasKey("cuaRisk");
        }

        [Fact]
        public void SelfInAPackageSceneWhosePackageIsEnabledIsNotFlagged()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(BenchPkg, BenchVar, true, 4);
                JSONNode reply = LoadAt(w, BenchScene, SceneWithCua("SELF:/Custom/Assets/Bench.assetbundle"));
                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.False(HasRisk(reply), reply.ToString(""));
            }
        }

        [Fact]
        public void SelfInALooseSceneIsNotFlagged()
        {
            using (var w = new VamWorld())
            {
                JSONNode reply = Load(w, SceneWithCua("SELF:/Custom/Assets/Bench.assetbundle"));
                Assert.False(HasRisk(reply), reply.ToString(""));
            }
        }

        [Fact]
        public void SelfWhoseScenesOwnPackageIsDisabledIsFlaggedUnderItsRealName()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(BenchPkg, BenchVar, false, 0);
                JSONNode risk = LoadAt(w, BenchScene, SceneWithCua("SELF:/Custom/Assets/Bench.assetbundle"))
                    ["content"]["cuaRisk"];
                Assert.Equal(BenchPkg, risk["packages"][0]["package"].Value);
                Assert.Equal("installed_but_disabled", risk["packages"][0]["state"].Value);
            }
        }

        [Fact]
        public void SelfWhoseScenePackageDoesNotResolveIsNotFlagged()
        {
            // A .latest ref the lookup cannot place: the scene is being loaded FROM that package.
            using (var w = new VamWorld())
            {
                JSONNode reply = LoadAt(w, "MacGruber.Benchmark.latest:/Saves/scene/B.json",
                                        SceneWithCua("SELF:/Custom/Assets/Bench.assetbundle"));
                Assert.False(HasRisk(reply), reply.ToString(""));
            }
        }

        [Fact]
        public void AnotherMissingPackageIsStillFlaggedBesideSelf()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(BenchPkg, BenchVar, true, 4);
                string scene = "{\"atoms\":["
                    + "{\"id\":\"Bench\",\"type\":\"CustomUnityAsset\",\"storables\":[{\"id\":\"asset\","
                    + "\"assetUrl\":\"SELF:/Custom/Assets/Bench.assetbundle\"}]},"
                    + "{\"id\":\"Bed\",\"type\":\"CustomUnityAsset\",\"storables\":[{\"id\":\"asset\","
                    + "\"assetUrl\":\"" + Pkg + ":/Custom/Assets/bed.assetbundle\"}]}]}";
                JSONNode risk = LoadAt(w, BenchScene, scene)["content"]["cuaRisk"];
                Assert.Equal(1, risk["packages"].Count);
                Assert.Equal(Pkg, risk["packages"][0]["package"].Value);
                Assert.Equal("not_installed", risk["packages"][0]["state"].Value);
            }
        }

    }
}
