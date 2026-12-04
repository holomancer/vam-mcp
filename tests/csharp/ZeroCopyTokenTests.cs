// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-07 zero-copy-paste, plugin side: the hub provisions a token to
// <vam_root>/claude_mcp/bridge_info.json and the plugin PREFERS it over its BepInEx config token.
//
// Behavioural, not source-level: VamWorld points Application.dataPath at a real temp directory, so
// VamRoot() resolves there and the file can actually be written and read.
using System.IO;
using Xunit;

namespace VamMcp.Tests
{
    public class ZeroCopyTokenTests
    {
        static string StoreDir(VamWorld w)
        {
            return Path.Combine(w.Root, "claude_mcp");
        }

        static void WriteBridgeInfo(VamWorld w, string body)
        {
            Directory.CreateDirectory(StoreDir(w));
            File.WriteAllText(Path.Combine(StoreDir(w), "bridge_info.json"), body);
        }

        [Fact]
        public void TheProvisionedTokenIsPREFERREDOverTheConfigOne()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConfigToken("from-config");
                WriteBridgeInfo(w, "{\"host\":\"127.0.0.1\",\"port\":8760,"
                    + "\"token\":\"from-bridge-info\",\"protocol\":\"1\"}");

                Assert.Equal("from-bridge-info", w.Bridge.T_HandshakeToken());
            }
        }

        [Fact]
        public void WithNoProvisionedFileTheCONFIGTokenIsStillUsed()
        {
            // The direction that keeps every existing install working: no file is the ORDINARY
            // case for anyone who never ran `vam-mcp configure`.
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConfigToken("from-config");
                Assert.Equal("from-config", w.Bridge.T_HandshakeToken());
            }
        }

        [Fact]
        public void AMALFORMEDBridgeInfoFallsBackRatherThanBreakingTheLink()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConfigToken("from-config");
                WriteBridgeInfo(w, "{ this is not json");

                Assert.Equal("from-config", w.Bridge.T_HandshakeToken());
            }
        }

        [Fact]
        public void AnEMPTYTokenInTheFileIsNotPreferred()
        {
            // An empty value is the plugin's own default state, so treating it as "provisioned"
            // would send a blank token and fail the handshake for no reason.
            using (var w = new VamWorld())
            {
                w.Bridge.T_SetConfigToken("from-config");
                WriteBridgeInfo(w, "{\"token\":\"\"}");

                Assert.Equal("from-config", w.Bridge.T_HandshakeToken());
            }
        }
    }
}
