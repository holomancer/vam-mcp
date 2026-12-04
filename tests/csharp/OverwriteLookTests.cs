// Refusal audit phase 6b (#63): "update my saved look 'Mia' with the new hair". save_look refuses
// an existing name and there was no overwrite and no delete, so the only route was a new name every
// time. overwrite_look (published only through the hub's two-call flow) replaces it, and the old
// .vap and its thumbnail are MOVED to Saves/vam_mcp/replaced/<time>/, never deleted.
using System.IO;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class OverwriteLookTests
    {
        const string Rel = "Custom/Atom/Person/Appearance/Preset_Mia.vap";

        static string Full(VamWorld w, string rel)
        {
            return Path.Combine(w.Root, rel.Replace('/', Path.DirectorySeparatorChar));
        }

        static void OldLook(VamWorld w)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(Full(w, Rel)));
            File.WriteAllText(Full(w, Rel), "OLD");
            File.WriteAllText(Full(w, "Custom/Atom/Person/Appearance/Preset_Mia.jpg"), "OLDJPG");
        }

        [Fact]
        public void SaveLookStillRefusesAndNamesTheOverwriteTool()
        {
            using (var w = new VamWorld())
            {
                var spy = SaveLookTests.T_Stage(w);
                spy.WriteTo = Full(w, Rel);
                OldLook(w);

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("vam_core_overwrite_look", r["error"].Value);
                Assert.Equal("OLD", File.ReadAllText(Full(w, Rel)));
            }
        }

        [Fact]
        public void OverwriteReplacesTheLookAndKeepsTheOldOneAside()
        {
            using (var w = new VamWorld())
            {
                var spy = SaveLookTests.T_Stage(w);
                spy.WriteTo = Full(w, Rel);
                OldLook(w);

                JSONNode r = w.Bridge.T_OverwriteLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.NotEqual("OLD", File.ReadAllText(Full(w, Rel)));
                string aside = r["content"]["movedAside"].Value;
                Assert.StartsWith("Saves/vam_mcp/replaced/", aside);
                Assert.EndsWith(Rel, aside);
                Assert.Equal("OLD", File.ReadAllText(Full(w, aside)));
                Assert.Equal("OLDJPG", File.ReadAllText(Full(w, aside.Replace(".vap", ".jpg"))));
            }
        }

        [Fact]
        public void AFailedStorePutsTheOldLookBack()
        {
            using (var w = new VamWorld())
            {
                var spy = SaveLookTests.T_Stage(w, storeWorks: false);
                spy.WriteTo = Full(w, Rel);
                OldLook(w);

                JSONNode r = w.Bridge.T_OverwriteLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("OLD", File.ReadAllText(Full(w, Rel)));
                Assert.Equal("OLDJPG", File.ReadAllText(Full(w, "Custom/Atom/Person/Appearance/Preset_Mia.jpg")));
            }
        }

        [Fact]
        public void WithAThumbnailTheReplyStillSaysWhereTheOldLookWent()
        {
            // Review of phase 6b, I3: the thumbnail reply is built by the capture coroutine.
            using (var w = new VamWorld())
            {
                var spy = SaveLookTests.T_Stage(w);
                spy.WriteTo = Full(w, Rel);
                OldLook(w);

                JSONNode immediate = w.Bridge.T_OverwriteLookOp(Args.Of("atom", "Person", "name", "Mia"));
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                Coro.RunToCompletion(
                    w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);

                JSONNode reply = w.Bridge.LastReply;
                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.StartsWith("Saves/vam_mcp/replaced/", reply["content"]["movedAside"].Value);
            }
        }

        [Fact]
        public void AFailedThumbnailAfterTheStoreIsASuccessWithoutAPicture()
        {
            // Review of phase 6b, I3: the preset is already replaced when the capture runs; an error
            // reply would make the agent overwrite again and push the new look aside too.
            using (var w = new VamWorld())
            {
                var spy = SaveLookTests.T_Stage(w);
                spy.WriteTo = Full(w, Rel);
                OldLook(w);
                try
                {
                    UnityEngine.Texture2D.Stub_OnReadPixels = () => { throw new System.Exception("GPU lost"); };
                    w.Bridge.T_OverwriteLookOp(Args.Of("atom", "Person", "name", "Mia"));
                    Coro.RunToCompletion(
                        w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
                }
                finally { UnityEngine.Texture2D.Stub_OnReadPixels = null; }

                JSONNode reply = w.Bridge.LastReply;
                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("failed", reply["content"]["thumbnail"].Value);
                Assert.StartsWith("Saves/vam_mcp/replaced/", reply["content"]["movedAside"].Value);
            }
        }

        [Fact]
        public void AStorableWithoutTheModalFreeStoreLeavesTheOldLookInPlace()
        {
            // Review of phase 6b, I4: this refusal came AFTER the move aside, so the user's preset
            // vanished from VaM's browser and sat only in replaced/.
            using (var w = new VamWorld())
            {
                var spy = SaveLookTests.T_Stage(w);
                spy.WriteTo = Full(w, Rel);
                OldLook(w);
                w.Controller.Stub_Atoms["Person"].Stub_Storables["AppearancePresets"]
                    .Stub_StringParams.Remove("StorePresetWithName");

                JSONNode r = w.Bridge.T_OverwriteLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("OLD", File.ReadAllText(Full(w, Rel)));
                Assert.False(Directory.Exists(Full(w, "Saves/vam_mcp/replaced")) &&
                    Directory.GetFiles(Full(w, "Saves/vam_mcp/replaced"), "*", SearchOption.AllDirectories).Length > 0);
            }
        }

        [Fact]
        public void OverwritingANameThatDoesNotExistJustSaves()
        {
            using (var w = new VamWorld())
            {
                var spy = SaveLookTests.T_Stage(w);
                spy.WriteTo = Full(w, Rel);

                JSONNode r = w.Bridge.T_OverwriteLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Null(r["content"]["movedAside"] as JSONData);
            }
        }
    }
}
