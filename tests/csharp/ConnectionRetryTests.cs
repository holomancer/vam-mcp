// What the plugin does when the hub is NOT there: a throttled log line, and a label in-game, so
// that a user who installed the plugin and never started the hub gets a signal without a log full
// of one repeated sentence.
//
// How OFTEN it retries and how often it SAYS SO are separate questions with separate answers:
// backing off alone would still log every attempt, and throttling alone would still dial every 2s.
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class ConnectionRetryTests
    {
        const string Refused = "No connection could be made because the target machine refused it.";

        /// <summary>A bridge with a clock the test drives.</summary>
        static VamMcpBridge Bridged(VamWorld w, out int[] clock)
        {
            clock = new int[] { 1000000 };
            int[] captured = clock;
            w.Bridge.T_SetClock(delegate { return captured[0]; });
            return w.Bridge;
        }

        static string[] ConnectionLines(VamWorld w)
        {
            var found = new System.Collections.Generic.List<string>();
            foreach (string m in w.Bridge.Logger.Stub_Messages)
                if (m.Contains("connection error")) found.Add(m);
            return found.ToArray();
        }

        [Fact]
        public void TheFIRSTFailureIsLoggedImmediately()
        {
            // Quiet-by-default would be worse than noisy: the first failure is the one that tells a
            // user their setup is not working.
            using (var w = new VamWorld())
            {
                int[] clock;
                VamMcpBridge b = Bridged(w, out clock);

                b.T_LogConnectionFailure(Refused);

                Assert.Single(ConnectionLines(w));
                Assert.Contains(Refused, ConnectionLines(w)[0]);
            }
        }

        [Fact]
        public void IDENTICAL_REPEATS_WITHIN_THE_COOLDOWN_ARE_NOT_LOGGED()
        {
            // Unthrottled, a retry every 2s is about 30 lines a minute of one sentence.
            using (var w = new VamWorld())
            {
                int[] clock;
                VamMcpBridge b = Bridged(w, out clock);

                for (int i = 0; i < 30; i++)
                {
                    b.T_LogConnectionFailure(Refused);
                    clock[0] += 2000; // as if retrying every 2s
                }

                // 30 failures over ~60s must not be 30 lines: one, or two if the run crosses the
                // cooldown.
                Assert.InRange(ConnectionLines(w).Length, 1, 2);
            }
        }

        [Fact]
        public void AFTER_THE_COOLDOWN_IT_LOGS_AGAIN_AND_SAYS_HOW_MANY_IT_SWALLOWED()
        {
            // Quiet is not silent. A line that stands for 40 others has to say so, or the log is
            // tidier and less honest.
            using (var w = new VamWorld())
            {
                int[] clock;
                VamMcpBridge b = Bridged(w, out clock);

                b.T_LogConnectionFailure(Refused); // logged
                for (int i = 0; i < 40; i++) b.T_LogConnectionFailure(Refused); // suppressed
                clock[0] += 61000; // past the 60s cooldown
                b.T_LogConnectionFailure(Refused);

                string[] lines = ConnectionLines(w);
                Assert.Equal(2, lines.Length);
                Assert.Contains("+40 identical", lines[1]);
            }
        }

        [Fact]
        public void A_CHANGED_MESSAGE_LOGS_AT_ONCE_WHATEVER_THE_COOLDOWN()
        {
            // "refused" becoming "host unreachable" is NEW INFORMATION. Suppressing it to keep a
            // promise about volume would be the wrong trade -- the throttle is about repetition, not
            // about a quota.
            using (var w = new VamWorld())
            {
                int[] clock;
                VamMcpBridge b = Bridged(w, out clock);

                b.T_LogConnectionFailure(Refused);
                b.T_LogConnectionFailure("No such host is known.");  // same instant, different text

                string[] lines = ConnectionLines(w);
                Assert.Equal(2, lines.Length);
                Assert.Contains("No such host", lines[1]);
            }
        }

        [Fact]
        public void THE_SUPPRESSED_COUNT_RESETS_so_a_later_line_does_not_double_count()
        {
            using (var w = new VamWorld())
            {
                int[] clock;
                VamMcpBridge b = Bridged(w, out clock);

                b.T_LogConnectionFailure(Refused);
                b.T_LogConnectionFailure(Refused);   // +1 suppressed
                clock[0] += 61000;
                b.T_LogConnectionFailure(Refused);   // reports +1, then resets
                clock[0] += 61000;
                b.T_LogConnectionFailure(Refused);   // must NOT still say +1

                string[] lines = ConnectionLines(w);
                Assert.Equal(3, lines.Length);
                Assert.Contains("+1 identical", lines[1]);
                Assert.DoesNotContain("identical", lines[2]);
            }
        }

        [Fact]
        public void A_LOGGED_REPEAT_TELLS_THE_USER_THE_CURRENT_RETRY_INTERVAL()
        {
            // The point of saying it: after backoff the interval is no longer the 2s a reader might
            // assume, and "why has it not reconnected yet" is the obvious next question.
            using (var w = new VamWorld())
            {
                int[] clock;
                VamMcpBridge b = Bridged(w, out clock);

                b.T_LogConnectionFailure(Refused);
                b.T_LogConnectionFailure(Refused);
                clock[0] += 61000;
                b.T_LogConnectionFailure(Refused);

                Assert.Contains("retrying every", ConnectionLines(w)[1]);
            }
        }

        // --- the in-game indicator ------------------------------------------------------------

        [Fact]
        public void THE_INDICATOR_IS_DRAWN_WHILE_DISCONNECTED()
        {
            // Without it, a user with no hub would have no sign short of reading a log file.
            using (var w = new VamWorld())
            {
                GUI.Stub_Reset();
                w.Bridge.T_SetConnected(false);

                w.Bridge.T_OnGUI();

                Assert.Single(GUI.Stub_Labels);
                Assert.Contains("VaM MCP: Connecting", GUI.Stub_Labels[0]);
            }
        }

        [Fact]
        public void IT_IS_NOT_DRAWN_ONCE_CONNECTED_which_is_what_keeps_it_OUT_OF_SCREENSHOTS()
        {
            // A CORRECTNESS requirement, not restraint. Our own OnGUI overlay is NOT hidden by the
            // capture path's `includeUi=false` (that only hides VaM's own HUD), so a label on
            // screen while a frame is read would be burned into the screenshot. While the link is
            // down nothing can be asking for one, because the request would come over that link.
            // OnGUI also draws nothing while a capture runs, which the next test covers.
            using (var w = new VamWorld())
            {
                GUI.Stub_Reset();
                w.Bridge.T_SetConnected(true);

                w.Bridge.T_OnGUI();

                Assert.Empty(GUI.Stub_Labels);
            }
        }

        [Fact]
        public void IT_IS_SUPPRESSED_MID_CAPTURE_EVEN_IF_THE_LINK_JUST_DROPPED()
        {
            // The one window the argument above does not cover: a capture already in flight when
            // the connection dies.
            using (var w = new VamWorld())
            {
                GUI.Stub_Reset();
                w.Bridge.T_SetConnected(false);
                w.Bridge.T_SetCaptureBusy(true);

                w.Bridge.T_OnGUI();

                Assert.Empty(GUI.Stub_Labels);
            }
        }

        [Fact]
        public void THE_INDICATOR_REPORTS_THE_CURRENT_RETRY_INTERVAL()
        {
            using (var w = new VamWorld())
            {
                GUI.Stub_Reset();
                w.Bridge.T_SetConnected(false);
                w.Bridge.T_SetReconnectDelayMs(30000);

                w.Bridge.T_OnGUI();

                Assert.Contains("30s", GUI.Stub_Labels[0]);
            }
        }

        [Fact]
        public void THE_BASE_DELAY_IS_TWO_SECONDS()
        {
            // Backoff must not make a hub that starts alongside VaM feel broken: the FIRST wait is
            // short, and only repeated failure stretches it.
            using (var w = new VamWorld())
            {
                Assert.Equal(2000, w.Bridge.T_ReconnectDelayMs);
            }
        }
    }
}
