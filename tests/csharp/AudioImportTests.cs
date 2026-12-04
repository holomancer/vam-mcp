// Task 13 item 2: audio_import -- put a sound file the hub copied under Saves/ into the scene's
// clip library, the way VaM's own Scene Audio panel does (NormalizePath + QueueClip), and answer
// once VaM has loaded it.
//
// What the tests pin: only a Saves/ sound file is ever queued; a clip NAME already in the library
// from a different file is refused rather than silently reused (VaM keys clips by file name and
// skips a second one); the reply waits for VaM's own `ready`/`error` and reports VaM's message.
using System.Collections.Generic;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class AudioImportTests
    {
        const string Wav = "Saves/vam_mcp/audio/moan_01.wav";

        static JSONClass Args_(string path, float timeout = 0f)
        {
            var a = new JSONClass();
            a["path"] = path;
            if (timeout > 0f) a["timeout"].AsFloat = timeout;
            return a;
        }

        static URLAudioClipManager Library(VamWorld w)
        {
            var mgr = new URLAudioClipManager();
            URLAudioClipManager.singleton = mgr;
            return mgr;
        }

        /// <summary>Start the op; if it deferred, run its coroutine; return the one reply.</summary>
        static JSONNode Run(VamWorld w, JSONClass args, string id = "a1")
        {
            JSONNode immediate = w.Bridge.T_AudioImportOp(args, id);
            if (!VamMcpBridge.T_IsAsyncPending(immediate)) return immediate;
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            Assert.Equal(1, w.Bridge.ReplyCountFor(id));
            return w.Bridge.LastReply;
        }

        static void AssertError(JSONNode r, string category)
        {
            Assert.Equal("false", r["ok"].Value);
            Assert.Equal(category, r["category"].Value);
        }

        [Fact]
        public void ASavesWavIsQueuedThroughVaMsOwnRouteAndRepliesOnceReady()
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                mgr.Stub_OnQueue = c => c.Stub_ReadyAfterFrames = 3;
                JSONNode r = Run(w, Args_(Wav));
                Assert.Equal("true", r["ok"].Value);
                JSONNode c = r["content"];
                Assert.Equal("moan_01.wav", c["uid"].Value);
                Assert.Equal(Wav, c["path"].Value);
                Assert.Equal("true", c["ready"].Value);
                Assert.Equal("false", c["already"].Value);
                // VaM's own normalizer was asked, and the clip went in through QueueClip with what it
                // returned -- once.
                Assert.Contains(Wav, w.Controller.Stub_NormalizedPaths);
                Assert.Equal(new List<string> { "QueueClip:" + Wav }, mgr.Stub_Mutations);
            }
        }

        [Theory]
        [InlineData("")]
        [InlineData("Custom/Sounds/moan.wav")]
        [InlineData("C:/Users/x/moan.wav")]
        [InlineData("Saves/../Custom/moan.wav")]
        [InlineData("Saves/vam_mcp/audio/notes.txt")]
        [InlineData("http://example.com/moan.wav")]
        public void AnythingButASavesSoundFileIsRefusedBeforeAnythingIsQueued(string path)
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                AssertError(Run(w, Args_(path)), "bad_request");
                Assert.Empty(mgr.Stub_Mutations);
            }
        }

        [Fact]
        public void ABackslashPathIsTheSameSavesPath()
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                mgr.Stub_OnQueue = c => c.Stub_ReadyAfterFrames = 1;
                JSONNode r = Run(w, Args_("Saves\\vam_mcp\\audio\\moan_01.wav"));
                Assert.Equal("true", r["ok"].Value);
                Assert.Equal(new List<string> { "QueueClip:" + Wav }, mgr.Stub_Mutations);
            }
        }

        [Fact]
        public void ASameNamedClipFromAnotherFileIsRefusedNotSilentlyReused()
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                mgr.Stub_Add(new URLAudioClip
                {
                    uid = "moan_01.wav",
                    url = "Custom/Sounds/moan_01.wav",
                    category = "web",
                    ready = true,
                });
                JSONNode r = Run(w, Args_(Wav));
                AssertError(r, "precondition_failed");
                Assert.Contains("Custom/Sounds/moan_01.wav", r["error"].Value);
                Assert.Empty(mgr.Stub_Mutations);
            }
        }

        [Fact]
        public void TheSameFileAgainIsReportedAlreadyAndNotQueued()
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                mgr.Stub_Add(new URLAudioClip
                {
                    uid = "moan_01.wav", url = Wav, category = "web", ready = true,
                });
                JSONNode r = Run(w, Args_(Wav));
                Assert.Equal("true", r["ok"].Value);
                Assert.Equal("true", r["content"]["already"].Value);
                Assert.Equal("true", r["content"]["ready"].Value);
                Assert.Empty(mgr.Stub_Mutations);
            }
        }

        [Fact]
        public void ALoadErrorRepliesWithVaMsOwnMessage()
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                mgr.Stub_OnQueue = c => c.Stub_ErrorAfterFrames(2, "Unsupported audio format");
                JSONNode r = Run(w, Args_(Wav));
                AssertError(r, "provider_error");
                Assert.Contains("Unsupported audio format", r["error"].Value);
            }
        }

        [Fact]
        public void AClipThatNeverLoadsTimesOutAsIndeterminate()
        {
            using (var w = new VamWorld())
            {
                Library(w);   // queued, never ready
                JSONNode r = Run(w, Args_(Wav, timeout: 1f));
                AssertError(r, "indeterminate");
                Assert.Contains("not loaded", r["error"].Value);
            }
        }

        [Fact]
        public void NoClipLibraryIsIndeterminate()
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager.singleton = null;
                AssertError(Run(w, Args_(Wav)), "indeterminate");
            }
        }

        // --- review of item 2 --------------------------------------------------------------------

        [Fact]
        public void AnEarlierImportThatFAILEDIsReportedAsTheFailureNotAsAlready()
        {
            // VaM never removes a clip that failed to load; a retry finds it under the same url.
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                var failed = new URLAudioClip { uid = "moan_01.wav", url = Wav, category = "web" };
                failed.Stub_ErrorAfterFrames(0, "Unsupported audio format");
                mgr.Stub_Add(failed);
                JSONNode r = Run(w, Args_(Wav));
                AssertError(r, "provider_error");
                Assert.Contains("Unsupported audio format", r["error"].Value);
                Assert.Empty(mgr.Stub_Mutations);
            }
        }

        [Fact]
        public void AnEarlierImportStillLOADINGIsWaitedForNotReportedReady()
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                var loading = new URLAudioClip { uid = "moan_01.wav", url = Wav, category = "web" };
                loading.Stub_ReadyAfterFrames = 4;
                mgr.Stub_Add(loading);
                JSONNode r = Run(w, Args_(Wav));
                Assert.Equal("true", r["ok"].Value);
                Assert.Equal("true", r["content"]["ready"].Value);
                Assert.Equal("true", r["content"]["already"].Value);
                Assert.Empty(mgr.Stub_Mutations);
            }
        }

        [Fact]
        public void AnEarlierImportThatNeverLoadsTimesOut()
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                mgr.Stub_Add(new URLAudioClip { uid = "moan_01.wav", url = Wav, category = "web" });
                AssertError(Run(w, Args_(Wav, timeout: 1f)), "indeterminate");
            }
        }

        [Theory]
        [InlineData("NaN")]
        [InlineData("Infinity")]
        [InlineData("-Infinity")]
        public void ANonFiniteTimeoutFallsBackToTheDefaultAndStillEnds(string timeout)
        {
            using (var w = new VamWorld())
            {
                Library(w);   // queued, never ready
                JSONClass args = Args_(Wav);
                args["timeout"] = timeout;
                JSONNode r = Run(w, args);
                AssertError(r, "indeterminate");
                Assert.Contains("20s", r["error"].Value);
            }
        }

        [Fact]
        public void AClipRemovedWhileLoadingIsSaidSoNotStillLoading()
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                mgr.Stub_OnQueue = c => c.Stub_RemovedAfterFrames = 2;
                JSONNode r = Run(w, Args_(Wav));
                AssertError(r, "precondition_failed");
                Assert.Contains("removed", r["error"].Value);
            }
        }

        [Fact]
        public void TheSameFileIsRecognisedByVaMsNormalizedPath()
        {
            // VaM stores the url NormalizePath returned; the comparison must use the same form.
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                w.Controller.Stub_NormalizeMap["Saves/vam_mcp/./audio/moan_01.wav"] = Wav;
                mgr.Stub_Add(new URLAudioClip
                {
                    uid = "moan_01.wav", url = Wav, category = "web", ready = true,
                });
                JSONNode r = Run(w, Args_("Saves/vam_mcp/./audio/moan_01.wav"));
                Assert.Equal("true", r["ok"].Value);
                Assert.Equal("true", r["content"]["already"].Value);
            }
        }

        [Fact]
        public void AColonInThePathIsRefused()
        {
            // VaM builds "file://" + url when the url holds ":/" -- a host name, not a file.
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                AssertError(Run(w, Args_("Saves/x:/moan.wav")), "bad_request");
                Assert.Empty(mgr.Stub_Mutations);
            }
        }

        [Fact]
        public void ReadyWithNoAudioIsAnErrorNotAnImport()
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                mgr.Stub_OnQueue = c => { c.Stub_ReadyAfterFrames = 1; c.Stub_SourceLength = 0f; };
                JSONNode r = Run(w, Args_(Wav));
                AssertError(r, "provider_error");
                Assert.Contains("no audio", r["error"].Value);
            }
        }

        [Fact]
        public void TheReplyCarriesTheClipsLength()
        {
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                mgr.Stub_OnQueue = c => { c.Stub_ReadyAfterFrames = 1; c.Stub_SourceLength = 2.5f; };
                JSONNode r = Run(w, Args_(Wav));
                Assert.Equal("2.5", r["content"]["lengthSeconds"].Value);
            }
        }

        [Fact]
        public void QueueClipRefusingIsAnErrorNotASilentSuccess()
        {
            // VaM's QueueClip returns null when it will not add the clip (its uid is taken, or the
            // path is empty). That must never read as an import.
            using (var w = new VamWorld())
            {
                URLAudioClipManager mgr = Library(w);
                mgr.Stub_RefuseQueue = true;
                JSONNode r = Run(w, Args_(Wav));
                Assert.Equal("false", r["ok"].Value);
                Assert.Contains("QueueClip", r["error"].Value);
            }
        }
    }
}
