// Why is `ready` false? Until 2026-08-07 the answer was unobtainable from the hub side.
//
// THE INCIDENT. A VaM launched with no scene argument -- an ordinary way to start it -- reported
// `ready: false` FOREVER. The game was fine: 78 fps, benchmark complete, the link authenticated, and
// `ping` itself answering. `Ready()` refuses while `LoadedSceneName` is empty, and on a VaM that has
// never loaded anything it is empty for good. Diagnosing that took a focus test and three probe
// scripts, because every ping said the same single word and none of them said which clause was
// holding it.
//
// These fields are the INPUTS to Ready(), reported so the state is readable rather than inferred.
// They are deliberately NOT a second implementation of the gate: a diagnostic that recomputes the
// thing it describes can agree with itself while both are wrong.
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

        // --- the GATE itself (fixed 2026-08-07 on the measurement above) ------------------------

        [Fact]
        public void AVaMThatHasNEVERLoadedAnythingBecomesREADY()
        {
            // THE BUG. Launching VaM with no scene is an ordinary thing to do, and `ready` stayed
            // false FOREVER for it -- so the hub refused to act on a game that was idle, healthy and
            // answering. Measured live at 83 fps with every flag flat for three minutes.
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
        public void AnUNCOMMITTEDSceneLoadIsStillNOTReady()
        {
            // P1-06b PRESERVED, and this is the test that keeps the fix honest. A load has STARTED
            // (isLoading went true) but no name has committed yet: acting here is silently reverted
            // when the load finishes. Same empty scene name as the case above, opposite answer --
            // which is why the fix needed a real distinguisher rather than dropping the check.
            using (var w = new VamWorld())
            {
                SuperController.singleton.isLoading = true;
                SuperController.singleton.LoadedSceneName = "";
                w.Bridge.T_ObserveFrame();          // observes the load starting
                SuperController.singleton.isLoading = false;   // the ~7s tail before it commits
                w.Bridge.T_ObserveFrame();
                Time.frameCount += 60;

                Assert.False(Ping(w)["ready"].AsBool);
            }
        }

        [Fact]
        public void ANewSceneThatEmptiesTheNameAgainDoesNotWEDGEReadyFalseForever()
        {
            // WHY THE FLAG IS PENDING RATHER THAN A LATCH. VaM's own "New Scene" completes a load
            // and leaves `LoadedSceneName` empty -- so a permanent "a load has happened" latch would
            // re-create the original bug one step later: ready stuck false for the rest of the
            // session, on an idle game, with no way back.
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
            // THE WHOLE POINT. Both report an empty scene name and both report ready:false, and the
            // right response differs completely: one is a healthy idle game an agent should be
            // driving, the other is a load that must be waited out. `sawLoadingSinceStart` is what
            // separates them, so it is asserted in BOTH directions here -- a field that is always
            // false would pass a one-sided test.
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
            // A MUTATION SURVIVED HERE and this test is why it no longer does: deleting the
            // ObserveFrame() call from Update left every readiness test green, because they all
            // drove the observation directly. The wiring was the untested part -- the same shape as
            // the composition-root bug where a dependency every hand-built test supplied was the one
            // the real entry point forgot. So this goes through the REAL Update.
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

                // Fired through VaM's OWN handler list, which the plugin subscribed to in Update
                // above -- not by poking the counter, which would test nothing.
                SuperController.singleton.onSceneLoadedHandlers();
                Time.frameCount += 7;

                JSONNode c = Ping(w);
                Assert.Equal("1", c["loadsCompleted"].Value);
                Assert.Equal("7", c["framesSinceLastLoad"].Value);
            }
        }
    }
}
