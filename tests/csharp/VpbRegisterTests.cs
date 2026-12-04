// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P8-11 (a): VPB's on-demand register grew a third flag. Live 2026-10-15 the bridge looked only for
// TryRegisterPackageOnDemand(string,bool) and so never called VPB at all ("not found"). The real
// loader is found by NAME among loaded assemblies, so these fakes carry other names and are handed to
// the lookup directly -- a fake named VPB.VamOnDemandLoader would change every mount test.
using Xunit;

namespace VamMcp.Tests
{
    public static class FakeVpbCurrent
    {
        public static string LastUid; public static bool LastPersist, LastBypass; public static int Calls;
        // VPB (github.com/gicstin/VPB, VamOnDemandLoader.cs) as of 2026-10:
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
            return null;   // already registered, deferred, or a recent failure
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
            // persistUidOverride=TRUE would write the uid into the user's scan_whitelist.json for good
            // (VPB: AddUidOverride + Save) -- a permanent change to their install on every mount.
            // VPB itself passes true only for script entry paths (P8-11 review I1).
            Assert.False(FakeVpbCurrent.LastPersist);
            Assert.False(FakeVpbCurrent.LastBypass);   // VPB's own default: its startup policy stands
            Assert.Equal("C:/AllPackages/A.B.1.var", path);
            Assert.Null(note);
        }

        [Fact]
        public void AnOlderVpbsTwoFlagOverloadStillWorks()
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
            // P8-11 review M4 (re-graded: the live gate reads it): VPB returns null when the package
            // is already registered or deferred. That must not read like "never asked".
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
