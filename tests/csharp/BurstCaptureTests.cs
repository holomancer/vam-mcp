// P6-06: burst capture -- N frames, one every k, for defects that last only a few frames.
//
// "It is visible, it's just so fast" (the user, about breasts clipping into a belly mid-motion). A
// single screenshot is one frame; freezing changes the motion. A burst records consecutive frames
// WITHOUT freezing anything, each read from the composited backbuffer at end of frame exactly like a
// normal screenshot, and composes them into ONE strip so they can be compared at a glance.
using System.Collections.Generic;
using System.IO;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class BurstCaptureTests
    {
        static JSONNode Burst(VamWorld w, params object[] kv)
        {
            var args = Args.Of(kv);
            JSONNode immediate = w.Bridge.T_ScreenshotAsync(args, "r");
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), immediate.ToString(""));
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
            return w.Bridge.LastReply;
        }

        [Fact]
        public void ABurstWritesEachFrameAndOneStrip()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Burst(w, "path", w.SavesPath("b/strip.jpg"), "burst", 4, "every", 2);
                JSONNode c = r["content"];

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(4, c["frames"].Count);
                for (int i = 0; i < 4; i++)
                    Assert.True(File.Exists(w.SavesPath("b/strip_0" + i + ".jpg")), "frame " + i);
                Assert.True(File.Exists(w.SavesPath("b/strip.jpg")), "the strip");
                Assert.EndsWith("b/strip.jpg", c["strip"].Value);
            }
        }

        [Fact]
        public void FramesAreTakenEVERYkFramesAndTheirFrameNumbersSaySo()
        {
            using (var w = new VamWorld())
            {
                JSONNode c = Burst(w, "path", w.SavesPath("s.jpg"), "burst", 3, "every", 3)["content"];
                JSONNode n = c["frameNumbers"];
                Assert.Equal(3, n.Count);
                Assert.Equal(3, n[1].AsInt - n[0].AsInt);
                Assert.Equal(3, n[2].AsInt - n[1].AsInt);
            }
        }

        [Fact]
        public void TheStripPlacesFramesSIDEBYSIDENotOnTopOfEachOther()
        {
            using (var w = new VamWorld())
            {
                Texture2D.Stub_SetPixelsCalls = new List<int[]>();
                JSONNode c = Burst(w, "path", w.SavesPath("s.jpg"), "burst", 3)["content"];
                int fw = c["frameW"].AsInt;

                Assert.Equal(3 * fw, c["w"].AsInt);
                var xs = new List<int>();
                foreach (int[] call in Texture2D.Stub_SetPixelsCalls) xs.Add(call[0]);
                Assert.Equal(new List<int> { 0, fw, 2 * fw }, xs);
                Texture2D.Stub_SetPixelsCalls = null;
            }
        }

        [Fact]
        public void ABurstIsCAPPEDAndSaysSo()
        {
            using (var w = new VamWorld())
            {
                JSONNode c = Burst(w, "path", w.SavesPath("s.jpg"), "burst", 99)["content"];
                Assert.Equal(16, c["frames"].Count);
                Assert.Equal("16", c["burstCappedTo"].Value);
            }
        }

        [Fact]
        public void ABurstOfOneIsAPlainScreenshotAndTheLaneIsReleased()
        {
            using (var w = new VamWorld())
            {
                JSONNode c = Burst(w, "path", w.SavesPath("one.jpg"), "burst", 1)["content"];
                Assert.Equal("", c["strip"].Value);
                Assert.True(File.Exists(w.SavesPath("one.jpg")));
                Assert.False(w.Bridge.T_CaptureBusy);
            }
        }
    }
}
