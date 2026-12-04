// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// User, 2026-11-12: "can MCP read info and error messages? The ones the user can read through the
// menu by opening the respective panels?" It could not (audit 03 rank 5 / plan P1-8), which hurt most
// on plugin reloads: a compile error the user sees in the Error Log was invisible to the agent.
// VaM keeps both logs as private strings on SuperController (IL: Error/Message append to `errorLog` /
// `msgLog`) and counts them publicly (errorCount / msgCount); `vam_log` reads exactly those.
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
                sc.Stub_Message("Loaded scene GothTrad");
                sc.Stub_Error("Compile of PossessionManager.cs failed");

                JSONNode r = Log(w, new JSONClass());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["errorCount"].AsInt);
                Assert.Equal(1, r["content"]["messageCount"].AsInt);
                Assert.Equal("Compile of PossessionManager.cs failed", r["content"]["errors"][0].Value);
                Assert.Equal("Loaded scene GothTrad", r["content"]["messages"][0].Value);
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
                Assert.Equal("error 4", r["content"]["errors"][0].Value);
                Assert.Equal("error 5", r["content"]["errors"][1].Value);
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
                Assert.Equal("new error A", r["content"]["errors"][0].Value);
                Assert.Equal("new error B", r["content"]["errors"][1].Value);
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
    }
}
