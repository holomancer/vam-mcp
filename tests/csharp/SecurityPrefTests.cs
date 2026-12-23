// vam_core_security_pref READS VaM's nine security preferences and changes none of them. Changing
// one is the user's own act in VaM's preferences: VaM guards these setters against calls from
// plugins (FileManager.AssertNotCalledFromPlugin), and this plugin must not work around that. Every
// value is read through UserPreferences' own public getter, without reflection.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class SecurityPrefTests
    {
        static readonly string[] Nine = {
            "enableWebBrowser", "allowNonWhitelistDomains", "enableWebBrowserProfile",
            "enableWebMisc", "enableHub", "enableHubDownloader", "enablePlugins",
            "allowPluginsNetworkAccess", "alwaysAllowPluginsDownloadedFromHub",
        };

        static JSONClass Args(string pref, string value)
        {
            var a = new JSONClass();
            if (pref != null) a["pref"] = pref;
            if (value != null) a["value"] = value;
            return a;
        }

        [Fact]
        public void WithNoArgumentsItReadsAllNine()
        {
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.enablePlugins = true;
                prefs.enableHub = true;
                prefs.Stub_UserSetsAllowPluginsNetworkAccess(true);
                UserPreferences.singleton = prefs;
                int savesBefore = prefs.Stub_SaveCount;

                JSONNode r = w.Bridge.T_SecurityPrefOp(Args(null, null));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode values = r["content"]["prefs"];
                foreach (string name in Nine)
                    Assert.True(values[name].Value.Length > 0, name + " missing from " + r.ToString(""));
                Assert.Equal(9, values.Count);
                Assert.True(values["enablePlugins"].AsBool);
                Assert.True(values["enableHub"].AsBool);
                Assert.True(values["allowPluginsNetworkAccess"].AsBool);
                Assert.False(values["enableWebBrowser"].AsBool);
                Assert.False(values["alwaysAllowPluginsDownloadedFromHub"].AsBool);
                Assert.Equal(savesBefore, prefs.Stub_SaveCount);   // a read saves nothing
            }
        }

        [Fact]
        public void NamingOnePreferenceReadsJustThatOne()
        {
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.enableHubDownloader = true;
                UserPreferences.singleton = prefs;

                JSONNode r = w.Bridge.T_SecurityPrefOp(Args("enableHubDownloader", null));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["prefs"].Count);
                Assert.True(r["content"]["prefs"]["enableHubDownloader"].AsBool);
            }
        }

        [Fact]
        public void PluginNetworkAccessIsReadThroughItsPublicGetter()
        {
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                UserPreferences.singleton = prefs;
                prefs.Stub_UserSetsAllowPluginsNetworkAccess(true);   // the user's own click

                JSONNode r = w.Bridge.T_SecurityPrefOp(Args("allowPluginsNetworkAccess", null));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["prefs"]["allowPluginsNetworkAccess"].AsBool);
            }
        }

        [Theory]
        [InlineData("enablePlugins", "true")]
        [InlineData("enablePlugins", "false")]
        [InlineData("allowPluginsNetworkAccess", "true")]
        [InlineData("enableHub", "false")]
        [InlineData(null, "true")]
        [InlineData("enableHub", "maybe")]
        public void ARequestToChangeAPreferenceIsRefusedAndChangesNothing(string pref, string value)
        {
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.enablePlugins = true;
                UserPreferences.singleton = prefs;
                int savesBefore = prefs.Stub_SaveCount;

                JSONNode r = w.Bridge.T_SecurityPrefOp(Args(pref, value));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Contains("user's own act", r["error"].Value);
                Assert.True(prefs.enablePlugins);
                Assert.False(prefs.enableHub);
                Assert.False(prefs.allowPluginsNetworkAccess);
                Assert.Equal(savesBefore, prefs.Stub_SaveCount);   // nothing set, nothing saved
            }
        }

        [Theory]
        [InlineData("termsOfUseAccepted")]   // not a preference this op reads
        [InlineData("enablePluginsOnLoad")]  // a near-miss name is not a security preference
        public void OnlyTheExactSecurityPreferencesAreRead(string pref)
        {
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = new UserPreferences();

                JSONNode r = w.Bridge.T_SecurityPrefOp(Args(pref, null));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("enablePlugins", r["error"].Value);  // it lists what it can read
            }
        }

        [Fact]
        public void WithoutVaMsPreferencesItSaysItIsNotLoaded()
        {
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = null;
                JSONNode r = w.Bridge.T_SecurityPrefOp(Args(null, null));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("indeterminate", r["category"].Value);
            }
        }
    }
}
