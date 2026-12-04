// Refusal audit phase 2b (#14): "open the Hub in that browser panel". Every route refused a web
// address in a url param with no way to do what the user asked. the browser op writes a
// WebBrowser/WebPanel atom's address through VaM's own param (BrowserGUI.url, a VRWebBrowser),
// after VaM's own two gates -- the web browser setting and the domain whitelist -- so a page VaM
// would refuse changes nothing and names the setting instead. It is published only as a tool the
// user's client gates by name, so the URL is in the user's prompt.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class BrowserOpsTests
    {
        const string Uid = "WebBrowser";
        const string Old = "https://hub.virtamate.com/";

        static JSONStorableUrl Browser(VamWorld w, bool isBrowser = true)
        {
            var atom = new Atom { uid = Uid };
            JSONStorable st = isBrowser ? new VRWebBrowser() : new JSONStorable();
            st.Stub_SetStoreId("BrowserGUI");
            st.containingAtom = atom;
            var url = new JSONStorableUrl { val = Old };
            st.Stub_UrlParams["url"] = url;
            st.Stub_Json["url"] = Old;
            atom.Stub_Storables["BrowserGUI"] = st;
            w.Controller.Stub_Atoms[Uid] = atom;
            return url;
        }

        // VaM's real whitelist_domains.json starts with these (2026-11-19), ports included.
        static readonly string[] Sites = { "virtamate.com", "google.com", "llmserve.com:8080" };

        static UserPreferences Prefs(bool web = true, bool anyDomain = false, string[] sites = null)
        {
            var p = new UserPreferences();
            p.enableWebBrowser = web;
            p.allowNonWhitelistDomains = anyDomain;
            foreach (string s in sites ?? Sites) p.Stub_WhitelistDomains.Add(s);
            p.Stub_SaveCount = 0;
            UserPreferences.singleton = p;
            return p;
        }

        static JSONNode Go(VamWorld w, string url, string atom = Uid)
        {
            // Through Dispatch: the op is only useful if the wiring reaches it.
            var p = new JSONClass();
            p["tool"] = "browser";
            p["arguments"] = Args.Of("atom", atom, "url", url);
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        static void AssertNothingChanged(JSONNode r, JSONStorableUrl url, string category)
        {
            Assert.False(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
            Assert.Equal(category, r["category"].Value);
            Assert.Equal(Old, url.val);
        }

        [Fact]
        public void ItOpensTheAddressThroughVaMsOwnParamAndReadsItBack()
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs();

                JSONNode r = Go(w, "https://hub.virtamate.com/resources/");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
                Assert.Equal("https://hub.virtamate.com/resources/", url.val);
                Assert.Equal(Old, r["content"]["before"].Value);
                Assert.Equal("https://hub.virtamate.com/resources/", r["content"]["after"].Value);
                Assert.Equal("true", r["content"]["changed"].Value);
            }
        }

        [Fact]
        public void TheSameAddressAgainChangesNothingAndSaysSo()
        {
            using (var w = new VamWorld())
            {
                Browser(w);
                Prefs();

                JSONNode r = Go(w, Old);

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
                Assert.Equal("false", r["content"]["changed"].Value);
            }
        }

        [Fact]
        public void AnUppercaseSchemeIsWrittenLowercaseSoVaMsSiteCheckReadsIt()
        {
            // Review of 2b, M1: VaM's ExtractTopDomain strips only a lowercase "https://"; an
            // uppercase one reads as the site "HTTPS:" and was refused, with advice to turn the
            // whole site list off.
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs();

                JSONNode r = Go(w, "HTTPS://hub.virtamate.com/x");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
                Assert.Equal("https://hub.virtamate.com/x", url.val);
            }
        }

        [Fact]
        public void ASiteListedWithItsPortOpens()
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs();

                JSONNode r = Go(w, "http://llmserve.com:8080/chat");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
                Assert.Equal("http://llmserve.com:8080/chat", url.val);
            }
        }

        [Fact]
        public void AnUnderscoreInASiteNameIsAccepted()
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs();

                JSONNode r = Go(w, "https://my_site.virtamate.com/");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
            }
        }

        [Theory]
        // Review of 2b, I1 (live-confirmed 2026-11-19): VaM's site check reads the 2nd and 3rd
        // labels and never stops at '?' or '#', so these all pass VaM's own check while the
        // browser loads another site. The op also checks the site it parsed.
        [InlineData("https://x.virtamate.com.example.com/login")]
        [InlineData("http://2130706433?.virtamate.com")]
        [InlineData("http://localhost:8188?.virtamate.com")]
        [InlineData("http://0x7f000001?.virtamate.com")]
        public void AnAddressThatOnlyLooksListedToVaMIsRefused(string spoof)
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                UserPreferences p = Prefs();
                Assert.True(p.CheckWhitelistDomain(spoof));   // VaM's own check is fooled

                JSONNode r = Go(w, spoof);

                AssertNothingChanged(r, url, "precondition_failed");
                Assert.Contains("allowNonWhitelistDomains", r["error"].Value);
            }
        }

        [Fact]
        public void AnAddressVaMsOwnCheckWouldBlankIsRefusedEvenWhenItsSiteIsListed()
        {
            // The other half of the double check: VaM reads a.b.virtamate.com as the site
            // 'b.virtamate' and would blank the page, though the real site (virtamate.com) is listed.
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                UserPreferences p = Prefs();
                Assert.False(p.CheckWhitelistDomain("https://a.b.virtamate.com/"));
                Assert.True(p.CheckWhitelistDomain("https://virtamate.com/"));

                JSONNode r = Go(w, "https://a.b.virtamate.com/");

                AssertNothingChanged(r, url, "precondition_failed");
            }
        }

        [Fact]
        public void AnAtomWithoutABrowserIsRefusedNamingTheBrowserAtoms()
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w, isBrowser: false);
                Prefs();

                JSONNode r = Go(w, "https://hub.virtamate.com/");

                AssertNothingChanged(r, url, "bad_request");
                Assert.Contains("WebBrowser", r["error"].Value);
            }
        }

        [Theory]
        [InlineData("Nope", "item_missing")]
        [InlineData("", "bad_request")]
        public void AMissingAtomSaysSoWithoutOfferingAScope(string atom, string category)
        {
            // Review of 2b, M5: the generic resolver suggests scope='session'/'scene', which this
            // tool does not take.
            using (var w = new VamWorld())
            {
                Browser(w);
                Prefs();

                JSONNode r = Go(w, "https://hub.virtamate.com/", atom: atom);

                Assert.False(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal(category, r["category"].Value);
                Assert.Contains("WebBrowser", r["error"].Value);
                Assert.DoesNotContain("scope", r["error"].Value);
            }
        }

        [Theory]
        [InlineData("javascript:alert(1)", "not a web page address")]
        [InlineData("data:text/html,hi", "not a web page address")]
        [InlineData("ftp://example.com/a", "not a web page address")]
        [InlineData("hub.virtamate.com", "not a web page address")]   // a bare host
        [InlineData("", "no address")]
        [InlineData("https://", "names no site")]
        [InlineData("https://example.com/a b", "%20")]
        [InlineData("https://example.com/\nx", "control character")]
        [InlineData("https://example.com\\x", "backslash")]
        [InlineData("https://example.com:abc/", "port")]
        [InlineData("https://example.com:/", "port")]
        [InlineData("https://example.com:0/", "port")]
        [InlineData("https://example.com:65536/", "port")]
        [InlineData("https://ex%61mple.com/", "unusual site name")]
        [InlineData("https://[::1]/", "IPv6")]
        [InlineData("https://ex\u00e4mple.com/", "xn--")]          // a non-ASCII site name
        [InlineData("https://example.com/\u202Eevil", "non-ASCII")] // a bidi control
        [InlineData("https://example.com/\u200B", "non-ASCII")]     // a zero-width space
        public void OnlyAWebPageAddressIsOpened(string bad, string why)
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs();

                JSONNode r = Go(w, bad);

                AssertNothingChanged(r, url, "bad_request");
                Assert.Contains(why, r["error"].Value);
            }
        }

        [Fact]
        public void AnAddressWithAUserNameOrPasswordIsRefusedSayingWhy()
        {
            // Review of 2b, I4: the old theory passed on any message, since each echoes the url.
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs();

                JSONNode r = Go(w, "https://user:pw@hub.virtamate.com/");

                AssertNothingChanged(r, url, "bad_request");
                Assert.Contains("user name or password", r["error"].Value);
            }
        }

        [Fact]
        public void ALocalPageOpensAsAFileAddress()
        {
            // Review of 2b, I2: VaM's browser opens file: addresses without its site list, and no
            // other route works ('C:/x.html' in a url param is read by VaM's site check as the
            // site 'C:' and blanked). The client still asks about the exact path.
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs(sites: new string[0]);

                JSONNode r = Go(w, "file:///C:/pages/a.html");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
                Assert.Equal("file:///C:/pages/a.html", url.val);
            }
        }

        [Theory]
        [InlineData("file://server/share/a.html", "network share")]
        [InlineData("file:////server/share/a.html", "network share")]
        [InlineData("file:///pages/a.html", "drive")]
        [InlineData("file:/C:/a.html", "drive")]
        [InlineData("file:///C:/CON.html", "device")]
        public void ALocalPageMustBeAFileOnThisMachine(string bad, string why)
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs();

                JSONNode r = Go(w, bad);

                AssertNothingChanged(r, url, "bad_request");
                Assert.Contains(why, r["error"].Value);
            }
        }

        [Fact]
        public void WithVaMsWebBrowserOffNothingChangesAndTheSettingIsNamed()
        {
            // VaM's own SyncUrl would log an error and OPEN its main menu on the Security tab.
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                UserPreferences p = Prefs(web: false);

                JSONNode r = Go(w, "https://hub.virtamate.com/x");

                AssertNothingChanged(r, url, "precondition_failed");
                Assert.Contains("vam_core_security_pref", r["error"].Value);
                Assert.Contains("enableWebBrowser", r["error"].Value);
                Assert.Equal(0, p.Stub_SaveCount);
            }
        }

        [Fact]
        public void WithVaMsWebBrowserOffALocalPageDoesNotOpenEither()
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs(web: false);

                JSONNode r = Go(w, "file:///C:/pages/a.html");

                AssertNothingChanged(r, url, "precondition_failed");
                Assert.Contains("enableWebBrowser", r["error"].Value);
            }
        }

        [Fact]
        public void ADomainVaMWouldBlankIsRefusedNamingBothRoutes()
        {
            // VaM's own SyncUrl would blank the page to about:blank with its own message. Review of
            // 2b, M2: the narrower route (one site on VaM's list) comes before the whole list off.
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs();

                JSONNode r = Go(w, "https://example.com/");

                AssertNothingChanged(r, url, "precondition_failed");
                Assert.Contains("example.com", r["error"].Value);
                Assert.Contains("whitelist_domains.json", r["error"].Value);
                Assert.Contains("allowNonWhitelistDomains", r["error"].Value);
            }
        }

        [Fact]
        public void WithNonWhitelistedDomainsAllowedAnyHostOpens()
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs(anyDomain: true, sites: new string[0]);

                JSONNode r = Go(w, "https://example.com/");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString(""));
                Assert.Equal("https://example.com/", url.val);
            }
        }

        [Fact]
        public void WithoutVaMsPreferencesNothingChanges()
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                UserPreferences.singleton = null;

                JSONNode r = Go(w, "https://hub.virtamate.com/x");

                AssertNothingChanged(r, url, "indeterminate");
            }
        }

        [Fact]
        public void AnAddressVaMDidNotTakeIsNotReportedAsOpened()
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                url.Stub_Transform = (incoming, current) => current;
                Prefs();

                JSONNode r = Go(w, "https://hub.virtamate.com/x");

                AssertNothingChanged(r, url, "readback_mismatch");
            }
        }

        [Fact]
        public void TheGenericUrlRefusalOnABrowserNamesTheBrowserTool()
        {
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs();
                var p = new JSONClass();
                p["tool"] = "set_param";
                p["arguments"] = Args.Of("atom", Uid, "storable", "BrowserGUI", "param", "url",
                                         "value", "https://example.com/");

                JSONNode r = w.Bridge.T_Dispatch(p, "req-1");

                AssertNothingChanged(r, url, "permission_denied");
                Assert.Contains("vam_core_browser", r["error"].Value);
            }
        }

        [Fact]
        public void TheStorableJsonUrlRefusalOnABrowserNamesTheBrowserTool()
        {
            // Review of 2b, I3: this call site's hint had no test.
            using (var w = new VamWorld())
            {
                JSONStorableUrl url = Browser(w);
                Prefs();
                var args = Args.Of("mode", "restore", "atom", Uid, "storable", "BrowserGUI");
                var json = new JSONClass();
                json["url"] = "https://example.com/";
                args["json"] = json;
                var p = new JSONClass();
                p["tool"] = "storable_json";
                p["arguments"] = args;

                JSONNode r = w.Bridge.T_Dispatch(p, "req-1");

                AssertNothingChanged(r, url, "permission_denied");
                Assert.Contains("vam_core_browser", r["error"].Value);
            }
        }

        [Fact]
        public void TheGenericUrlRefusalElsewhereDoesNotNameTheBrowserTool()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Panel" };
                var st = new JSONStorable();
                st.Stub_UrlParams["url"] = new JSONStorableUrl { val = "" };
                atom.Stub_Storables["Image"] = st;
                w.Controller.Stub_Atoms["Panel"] = atom;
                var p = new JSONClass();
                p["tool"] = "set_param";
                p["arguments"] = Args.Of("atom", "Panel", "storable", "Image", "param", "url",
                                         "value", "https://example.com/a.png");

                JSONNode r = w.Bridge.T_Dispatch(p, "req-1");

                Assert.False(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.DoesNotContain("vam_core_browser", r["error"].Value);
            }
        }
    }
}
