// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// VPB's on-demand register has two shapes: TryRegisterPackageOnDemand(string,bool) in older
// versions, and one with a third flag. A bridge that looked only for the first would find nothing
// and never call a current VPB. The real loader is found by NAME among loaded assemblies, so these
// fakes carry other names and are handed to the register call directly -- a fake named
// VPB.VamOnDemandLoader would make ping report VPB as present in every other test.
using Xunit;

namespace VamMcp.Tests
{
    public static class FakeVpbCurrent
    {
        public static string LastUid; public static bool LastPersist, LastBypass; public static int Calls;
        // The current signature in VPB (github.com/gicstin/VPB, VamOnDemandLoader.cs):
        public static string TryRegisterPackageOnDemand(string uid, bool persistUidOverride = false,
                                                        bool bypassStartupDefer = false)
        {
            Calls++; LastUid = uid; LastPersist = persistUidOverride; LastBypass = bypassStartupDefer;
            return "C:/AllPackages/" + uid + ".var";
        }
    }

    public static class FakeVpbOld
    {
        public static string LastUid; public static bool LastPersist; public static int Calls;
        public static string TryRegisterPackageOnDemand(string uid, bool persistUidOverride)
        {
            Calls++; LastUid = uid; LastPersist = persistUidOverride;
            return "C:/AllPackages/" + uid + ".var";
        }
    }

    public static class FakeVpbNone { }

    public static class FakeVpbDeclines
    {
        public static string TryRegisterPackageOnDemand(string uid, bool persistUidOverride = false,
                                                        bool bypassStartupDefer = false)
        {
            return null;   // one of several reasons: already registered, deferred, a recent failure
        }
    }

    public class VpbRegisterTests
    {
        [Fact]
        public void TheCurrentThreeFlagOverloadIsCalled_StartupDeferNotBypassed()
        {
            FakeVpbCurrent.Calls = 0;
            string note;
            string path = VamMcpBridge.T_VpbRegisterWith(typeof(FakeVpbCurrent), "A.B.1", out note);

            Assert.Equal(1, FakeVpbCurrent.Calls);
            Assert.Equal("A.B.1", FakeVpbCurrent.LastUid);
            // persistUidOverride=TRUE can write the uid into the user's scan_whitelist.json for
            // good (VPB: AddUidOverride + Save, for a package its whitelist does not cover) -- a
            // permanent change to their install. VPB itself asks for that only for a package it
            // loads a plugin from, so a mount passes false.
            Assert.False(FakeVpbCurrent.LastPersist);
            Assert.False(FakeVpbCurrent.LastBypass);   // VPB's own default: its startup policy stands
            Assert.Equal("C:/AllPackages/A.B.1.var", path);
            Assert.Null(note);
        }

        [Fact]
        public void AnOlderVpbsTwoFlagOverloadIsCalled()
        {
            FakeVpbOld.Calls = 0;
            string note;
            string path = VamMcpBridge.T_VpbRegisterWith(typeof(FakeVpbOld), "A.B.1", out note);

            Assert.Equal(1, FakeVpbOld.Calls);
            Assert.False(FakeVpbOld.LastPersist);
            Assert.Equal("C:/AllPackages/A.B.1.var", path);
        }

        [Fact]
        public void AVpbThatDeclinesIsReportedAsCalledNotAsAbsent()
        {
            // VPB returns null for several reasons, among them a package that is already registered
            // or one it defers. That must not read like "never asked".
            string note;
            Assert.Null(VamMcpBridge.T_VpbRegisterWith(typeof(FakeVpbDeclines), "A.B.1", out note));
            Assert.Contains("declined", note);
        }

        [Fact]
        public void AVpbWithNeitherOverloadSaysSo()
        {
            string note;
            Assert.Null(VamMcpBridge.T_VpbRegisterWith(typeof(FakeVpbNone), "A.B.1", out note));
            Assert.Contains("TryRegisterPackageOnDemand", note);
        }
    }
}
