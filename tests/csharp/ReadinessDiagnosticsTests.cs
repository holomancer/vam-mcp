// `ping` says whether VaM is ready and, when it isn't, what the state is.
//
// A VaM launched with no scene, an ordinary way to start it, has an empty `LoadedSceneName` for
// good, and so does one whose first load has not committed a name yet. The first is an idle game to
// drive, the second must be waited out. So Ready() tells them apart by whether a load is pending.
//
// The fields beside `ready` (isLoading, sawLoadingSinceStart, loadsCompleted, framesSinceLastLoad)
// make the state readable instead of inferred. They are not a second implementation of the gate: a
// diagnostic that recomputes the thing it describes can agree with itself while both are wrong.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class ReadinessDiagnosticsTests
    {
        static JSONNode Ping(VamWorld w)
        {
            var payload = new JSONClass();
            payload["tool"] = "ping";
            payload["arguments"] = new JSONClass();
            return w.Bridge.T_Dispatch(payload, "req-1")["content"];
        }

        // --- the gate itself --------------------------------------------------------------------

        [Fact]
        public void AVaMThatHasNEVERLoadedAnythingBecomesREADY()
        {
            // Its scene name stays empty for good, so a gate on the name alone would report an
            // idle, healthy game as not ready forever.
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = false;
                SuperController.singleton.LoadedSceneName = "";
                w.Bridge.T_ObserveFrame();          // VaM becomes available
                Time.frameCount += 60;              // ...and the settle window passes

                Assert.True(Ping(w)["ready"].AsBool);
            }
        }

        [Fact]
        public void ButNotBeforeItHasSETTLEDAfterVaMAppears()
        {
            // The never-loaded branch must not pass on the very first frame SuperController exists,
            // or "ready" would cover VaM's own startup -- exactly what the settle window is for.
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = false;
                SuperController.singleton.LoadedSceneName = "";
                w.Bridge.T_ObserveFrame();

                Assert.False(Ping(w)["ready"].AsBool);
            }
        }

        [Fact]
        public void AnUNCOMMITTEDSceneLoadIsNOTReady()
        {
            // A load has STARTED (isLoading went true) but no name has committed yet: a change made
            // here is silently reverted when the load finishes. The scene name is as empty as in
            // the never-loaded case, and the answer is the opposite.
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = true;
                SuperController.singleton.LoadedSceneName = "";
                w.Bridge.T_ObserveFrame();          // observes the load starting
                SuperController.singleton.isLoading = false;   // the tail before it commits
                w.Bridge.T_ObserveFrame();
                Time.frameCount += 60;

                Assert.False(Ping(w)["ready"].AsBool);
            }
        }

        [Fact]
        public void ANewSceneThatEmptiesTheNameAgainDoesNotWEDGEReadyFalseForever()
        {
            // Why the flag means "pending" and is not a latch: VaM's own "New Scene" completes a
            // load and leaves `LoadedSceneName` empty. With a permanent "a load has happened"
            // latch, ready would be stuck false for the rest of the session, on an idle game.
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = true;
                SuperController.singleton.LoadedSceneName = "";
                w.Bridge.T_ObserveFrame();
                SuperController.singleton.isLoading = false;
                SuperController.singleton.onSceneLoadedHandlers();   // the load COMPLETED
                Time.frameCount += 60;

                Assert.True(Ping(w)["ready"].AsBool);
                // ...and the session-long diagnostic still records that a load happened.
                Assert.True(Ping(w)["sawLoadingSinceStart"].AsBool);
            }
        }

        [Fact]
        public void PingSaysWHETHERVaMIsMidLoadRatherThanOnlyThatItIsNotReady()
        {
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = true;
                SuperController.singleton.LoadedSceneName = "";

                JSONNode c = Ping(w);

                Assert.False(c["ready"].AsBool);
                Assert.True(c["isLoading"].AsBool);
            }
        }

        [Fact]
        public void ANeverLoadedVaMIsDISTINGUISHABLEFromOneMidLoad()
        {
            // Both report an empty scene name, and the right response differs completely: one is a
            // healthy idle game, the other a load that must be waited out. `sawLoadingSinceStart`
            // is the field that separates them, so it is asserted in BOTH directions here: a field
            // that is always false would pass a one-sided test.
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = false;
                SuperController.singleton.LoadedSceneName = "";
                w.Bridge.T_ObserveFrame();

                Assert.False(Ping(w)["sawLoadingSinceStart"].AsBool);

                SuperController.singleton.isLoading = true;
                w.Bridge.T_ObserveFrame();
                SuperController.singleton.isLoading = false;
                w.Bridge.T_ObserveFrame();

                // Latched: the load is OVER, and the ping that arrives afterwards can still tell.
                Assert.True(Ping(w)["sawLoadingSinceStart"].AsBool);
            }
        }

        [Fact]
        public void UNITYSOwnFrameIsWhatObservesVaMNotJustTheHelper()
        {
            // The other readiness tests drive the observation directly, so they would pass with the
            // ObserveFrame() call missing from Update. This one goes through the real Update.
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = true;

                w.Bridge.T_UpdateForReal();

                Assert.True(Ping(w)["sawLoadingSinceStart"].AsBool);
            }
        }

        [Fact]
        public void ACompletedLoadIsCOUNTEDAndItsSettleWindowIsREPORTED()
        {
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = false;
                SuperController.singleton.LoadedSceneName = "Scene";
                w.Bridge.T_ObserveFrame();

                // -1, not 0: no load has completed, so there is no window to be inside. A zero here
                // would read as "a load just landed this very frame", which is the opposite claim.
                Assert.Equal("0", Ping(w)["loadsCompleted"].Value);
                Assert.Equal("-1", Ping(w)["framesSinceLastLoad"].Value);

                // Fired through VaM's OWN handler list, which the plugin subscribed to in
                // ObserveFrame above -- not by poking the counter, which would test nothing.
                SuperController.singleton.onSceneLoadedHandlers();
                Time.frameCount += 7;

                JSONNode c = Ping(w);
                Assert.Equal("1", c["loadsCompleted"].Value);
                Assert.Equal("7", c["framesSinceLastLoad"].Value);
            }
        }
    }
}
