// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Audit 2026-11-12, P0-10 (05 I8): VaM's SimpleJSON formats and parses floats with the CURRENT
// culture (IL: set_AsFloat = Single::ToString(), get_AsFloat = Single::TryParse(Value)). On a
// decimal-comma machine a hub-sent 0.05 could read as 5 -- a 5 cm move becoming 5 m. Whether VaM
// actually runs under the OS culture is the open question; `ping` now SAYS which culture the plugin
// is running under, so it can be answered on any machine without changing system settings.
using System.Globalization;
using System.Threading;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class CultureTests
    {
        static JSONNode Ping(VamWorld w)
        {
            var p = new JSONClass();
            p["tool"] = "ping";
            p["arguments"] = new JSONClass();
            JSONNode r = w.Bridge.T_Dispatch(p, "req-1");
            return r["content"] != null && r["content"]["ready"] != null ? r["content"] : r;
        }

        [Fact]
        public void PingReportsTheCultureTheGameRunsUnder()
        {
            var prev = Thread.CurrentThread.CurrentCulture;
            try
            {
                Thread.CurrentThread.CurrentCulture = new CultureInfo("de-DE");
                using (var w = new VamWorld())
                {
                    JSONNode c = Ping(w)["culture"];
                    Assert.Equal("de-DE", c["name"].Value);
                    Assert.Equal(",", c["decimalSeparator"].Value);
                }
            }
            finally { Thread.CurrentThread.CurrentCulture = prev; }
        }

        [Fact]
        public void TheInvariantCultureReportsAnEmptyNameNotAGuess()
        {
            var prev = Thread.CurrentThread.CurrentCulture;
            try
            {
                Thread.CurrentThread.CurrentCulture = CultureInfo.InvariantCulture;
                using (var w = new VamWorld())
                {
                    JSONNode c = Ping(w)["culture"];
                    Assert.Equal("", c["name"].Value);
                    Assert.True(c["invariant"].AsBool);
                    Assert.Equal(".", c["decimalSeparator"].Value);
                }
            }
            finally { Thread.CurrentThread.CurrentCulture = prev; }
        }
    }
}
