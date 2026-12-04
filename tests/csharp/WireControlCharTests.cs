// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Final review (UI gaps) I1: VaM's SimpleJSON escapes only \\ " \b \t \n \f \r and writes every other
// C0 control character RAW (IL of JSONNode.Escape; the stub mirrors it). Python's json.loads is
// strict and rejects a raw control character in a string, and a WireError is connection-fatal --
// so one plugin Text holding \x01 or an ANSI \x1b dropped the shared VaM link. The frame encoder now
// writes every remaining raw C0 character as \u00XX.
using System.Text;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class WireControlCharTests
    {
        static string Body(byte[] framed)
        {
            return Encoding.UTF8.GetString(framed, 4, framed.Length - 4);
        }

        [Fact]
        public void ARawControlCharacterIsWrittenAsAUnicodeEscape()
        {
            var payload = new JSONClass();
            payload["text"] = "a\u0001b\u001b[31mred\u001f";
            string body = Body(Wire.Encode(Wire.Response("r1", payload)));

            foreach (char c in body)
                Assert.False(c < 0x20 && c != '\t' && c != '\n' && c != '\r',
                             "raw control character U+" + ((int)c).ToString("X4") + " in " + body);
            Assert.Contains("a\\u0001b\\u001b[31mred\\u001f", body);
        }

        [Fact]
        public void TheEscapesSimpleJsonAlreadyWritesAreUnchanged()
        {
            var payload = new JSONClass();
            payload["text"] = "tab\there\r\nnext \"q\" back\\slash";
            string body = Body(Wire.Encode(Wire.Response("r1", payload)));

            Assert.Contains("tab\\there\\r\\nnext \\\"q\\\" back\\\\slash", body);
        }
    }
}
