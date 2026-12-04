// Refusal audit phase 6c (#12, #13): "turn on 'Allow plugins network access' so my TTS plugin works".
// Every route to VaM's security settings was refused, with no way to do what the user asked. The
// security_pref op sets one of VaM's own UserPreferences properties -- the setter is the user's own
// click (it syncs both toggles and saves the preferences) -- and is published only as a tool the
// user's client gates by name.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class SecurityPrefTests
    {
        static JSONClass Args(string pref, string value)
        {
            var a = new JSONClass();
            if (pref != null) a["pref"] = pref;
            if (value != null) a["value"] = value;
            return a;
        }

        [Fact]
        public void ItSetsThePreferenceAndReadsItBack()
        {
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                UserPreferences.singleton = prefs;

                JSONNode r = w.Bridge.T_SecurityPrefOp(Args("enablePlugins", "true"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(prefs.enablePlugins);
                Assert.False(r["content"]["before"].AsBool);
                Assert.True(r["content"]["after"].AsBool);
                Assert.Equal(1, prefs.Stub_SaveCount);  // the user's own click saves too
            }
        }

        [Theory]
        [InlineData("termsOfUseAccepted")]   // accepting terms stays the user's own act
        [InlineData("enablePluginsOnLoad")]  // a near-miss name is not a security preference
        [InlineData("")]
        public void OnlyTheExactSecurityPreferencesAreSet(string pref)
        {
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = new UserPreferences();

                JSONNode r = w.Bridge.T_SecurityPrefOp(Args(pref, "true"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("enablePlugins", r["error"].Value);  // it lists what it can set
            }
        }

        [Fact]
        public void PluginNetworkAccessGoesThroughVaMsOwnToggle()
        {
            // Review of phase 6c, I2: its setter is private, but the user's click path is VaM's own
            // toggle, whose listener (InitUI) calls that setter and saves. That is the route.
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                prefs.Stub_InitNetworkToggle();
                UserPreferences.singleton = prefs;

                JSONNode r = w.Bridge.T_SecurityPrefOp(Args("allowPluginsNetworkAccess", "true"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(prefs.allowPluginsNetworkAccess);
                Assert.True(prefs.Stub_NetworkToggle.isOn);
                Assert.Equal(1, prefs.Stub_SaveCount);
            }
        }

        [Fact]
        public void WithoutVaMsNetworkToggleNothingIsChanged()
        {
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();   // the preferences panel was never built
                UserPreferences.singleton = prefs;

                JSONNode r = w.Bridge.T_SecurityPrefOp(Args("allowPluginsNetworkAccess", "true"));

                Assert.False(r["ok"].AsBool);
                Assert.False(prefs.allowPluginsNetworkAccess);
            }
        }

        [Fact]
        public void SettingTheSameValueAgainSaysNothingChanged()
        {
            // Review of phase 6c, M5: VaM's setter skips an unchanged value, so nothing is saved.
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences();
                UserPreferences.singleton = prefs;

                JSONNode r = w.Bridge.T_SecurityPrefOp(Args("enableHub", "false"));

                Assert.True(r["ok"].AsBool);
                Assert.Equal("false", r["content"]["changed"].Value);
                Assert.Equal(0, prefs.Stub_SaveCount);
            }
        }

        [Fact]
        public void AChangeVaMDidNotTakeIsReportedAsNotChanged()
        {
            // The reply is read BACK from VaM, not echoed from the request (6c sweep survivor).
            using (var w = new VamWorld())
            {
                var prefs = new UserPreferences { Stub_IgnoreSets = true };
                UserPreferences.singleton = prefs;

                JSONNode r = w.Bridge.T_SecurityPrefOp(Args("enableHub", "true"));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Contains("did not take", r["error"].Value);
            }
        }

        [Fact]
        public void TheValueMustBeTrueOrFalse()
        {
            using (var w = new VamWorld())
            {
                UserPreferences.singleton = new UserPreferences();
                JSONNode r = w.Bridge.T_SecurityPrefOp(Args("enableHub", "maybe"));
                Assert.False(r["ok"].AsBool);
                Assert.Equal(0, UserPreferences.singleton.Stub_SaveCount);
            }
        }

        [Fact]
        public void WithoutVaMsPreferencesNothingIsSet()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = w.Bridge.T_SecurityPrefOp(Args("enableHub", "true"));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("indeterminate", r["category"].Value);
            }
        }
    }
}
