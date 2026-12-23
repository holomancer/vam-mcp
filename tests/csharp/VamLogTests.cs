// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The two logs a user reads in VaM's own message and error panels. A plugin's compile error shows
// up there, so an agent that reloads a plugin needs them. VaM keeps both as private strings on
// SuperController (Error/Message append to `errorLog` / `msgLog`) and counts them publicly
// (errorCount / msgCount); `vam_log` reads exactly those.
using System.Reflection;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class VamLogTests
    {
        static JSONNode Log(VamWorld w, JSONClass args)
        {
            var p = new JSONClass();
            p["tool"] = "vam_log";
            p["arguments"] = args;
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        [Fact]
        public void BothLogsAreReturnedWithTheirCounts()
        {
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.Stub_Message("Loaded scene Example");
                sc.Stub_Error("Compile of Sample.cs failed");

                JSONNode r = Log(w, new JSONClass());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["errorCount"].AsInt);
                Assert.Equal(1, r["content"]["messageCount"].AsInt);
                Assert.Equal("!> Compile of Sample.cs failed", r["content"]["errors"][0].Value);
                Assert.Equal("Loaded scene Example", r["content"]["messages"][0].Value);
            }
        }

        [Fact]
        public void WhichNarrowsToOneLog()
        {
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.Stub_Message("m");
                sc.Stub_Error("e");

                JSONNode r = Log(w, Args.Of("which", "errors"));

                Assert.Equal(1, r["content"]["errors"].Count);
                // SimpleJSON hands back a placeholder for a missing key, so check the wire text.
                Assert.DoesNotContain("\"messages\"", r["content"].ToString(""));
            }
        }

        [Fact]
        public void LimitKeepsTheNEWESTLines()
        {
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                for (int i = 1; i <= 5; i++) sc.Stub_Error("error " + i);

                JSONNode r = Log(w, Args.Of("which", "errors", "limit", "2"));

                Assert.Equal(2, r["content"]["errors"].Count);
                Assert.Equal("!> error 4", r["content"]["errors"][0].Value);
                Assert.Equal("!> error 5", r["content"]["errors"][1].Value);
                Assert.True(r["content"]["truncated"].AsBool);
            }
        }

        [Fact]
        public void AfterCountReturnsOnlyWhatIsNewSinceThen()
        {
            // The reload loop: read errorCount, reload the plugin, ask only for what appeared since.
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.Stub_Error("old error");
                int before = sc.errorCount;
                sc.Stub_Error("new error A");
                sc.Stub_Error("new error B");

                JSONNode r = Log(w, Args.Of("which", "errors", "afterErrorCount", before.ToString()));

                Assert.Equal(2, r["content"]["errors"].Count);
                Assert.Equal("!> new error A", r["content"]["errors"][0].Value);
                Assert.Equal("!> new error B", r["content"]["errors"][1].Value);
            }
        }

        [Fact]
        public void NothingNewIsAnEmptyListNotAnError()
        {
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.Stub_Error("old");

                JSONNode r = Log(w, Args.Of("which", "errors", "afterErrorCount", sc.errorCount.ToString()));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["errors"].Count);
            }
        }

        [Fact]
        public void AnUnknownWhichIsABadRequest()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Log(w, Args.Of("which", "warnings"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void AnErrorWithSeveralLinesIsReturnedWholeAfterACount()
        {
            // VaM counts errors, not lines: a compile error with its details is ONE.
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.Stub_Error("old error");
                int before = sc.errorCount;
                sc.Stub_Error("Compile of Sample.cs failed. Errors:\n[CS1002]: ; expected in line 7");

                JSONNode r = Log(w, Args.Of("which", "errors", "afterErrorCount", before.ToString()));

                Assert.Equal(2, r["content"]["errors"].Count);
                Assert.Equal("!> Compile of Sample.cs failed. Errors:", r["content"]["errors"][0].Value);
                Assert.Equal("[CS1002]: ; expected in line 7", r["content"]["errors"][1].Value);
            }
        }

        [Fact]
        public void AMessageWithSeveralLinesIsReturnedWholeAfterACountFromAnEarlierRead()
        {
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.Stub_Message("old");
                int before = Log(w, Args.Of("which", "messages"))["content"]["messageCount"].AsInt;
                sc.Stub_Message("Loaded:\n- one\n- two");

                JSONNode r = Log(w, Args.Of("which", "messages", "afterMessageCount", before.ToString()));

                Assert.Equal(3, r["content"]["messages"].Count);
                Assert.Equal("Loaded:", r["content"]["messages"][0].Value);
            }
        }

        [Fact]
        public void ALogVaMHasTrimmedSinceTheCountIsMarkedAsPossiblyCut()
        {
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.Stub_Message("a");
                int before = Log(w, Args.Of("which", "messages"))["content"]["messageCount"].AsInt;
                sc.Stub_Message("b");
                sc.Stub_Message("c");
                typeof(SuperController).GetField("msgLog", BindingFlags.NonPublic | BindingFlags.Instance)
                    .SetValue(sc, "\nc");

                JSONNode r = Log(w, Args.Of("which", "messages", "afterMessageCount", before.ToString()));

                Assert.Equal(1, r["content"]["messages"].Count);
                Assert.True(r["content"]["truncated"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void EveryMessageSinceTheStartIsNotMarkedAsCut()
        {
            using (var w = new VamWorld())
            {
                SuperController.singleton.Stub_Message("a");
                SuperController.singleton.Stub_Message("b");

                JSONNode r = Log(w, Args.Of("which", "messages", "afterMessageCount", "0"));

                Assert.Equal(2, r["content"]["messages"].Count);
                Assert.False(r["content"]["truncated"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void MessagesSinceACountThatCannotBePlacedAreMarkedAsPossiblyCut()
        {
            // No read reported count 1 (or VaM has trimmed the log since), so where the new messages
            // start is not known: the first lines of the newest one may be missing.
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.Stub_Message("old");
                sc.Stub_Message("Loaded:\n- one\n- two");

                JSONNode r = Log(w, Args.Of("which", "messages", "afterMessageCount", "1"));

                Assert.Equal(1, r["content"]["messages"].Count);
                Assert.True(r["content"]["truncated"].AsBool, r.ToString(""));
            }
        }
    }
}
