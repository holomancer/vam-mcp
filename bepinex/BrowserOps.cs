// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Refusal audit phase 2b (#14): open a web page in a WebBrowser or WebPanel atom. Every other route
// keeps refusing a web address in a url param; this op is published only as vam_core_browser, which
// the user's MCP client gates BY NAME (vam_invoke refuses it), so the user is asked about the exact
// address, every time.
//
// GROUNDED, NOT GUESSED (Mono.Cecil + IL on Assembly-CSharp, 2026-11-19). A browser atom's storable
// "BrowserGUI" is a VRWebBrowser. Its address is the registered JSONStorableUrl "url": the `url`
// property setter is `urlJSON.val = value`, and that param's callback, SyncUrl, is the address bar's
// own path. SyncUrl applies VaM's own two gates: with UserPreferences.enableWebBrowser off it logs an
// error and OPENS VaM's main menu on the Security tab; when CheckWhitelistDomain(url) is false (and
// non-whitelisted domains are off) it blanks the page to about:blank. A file: address skips the site
// list. This op asks both questions FIRST and changes nothing when VaM would refuse, naming the
// route, so a refused page never pops VaM's menu or blanks the browser.
//
// VaM'S SITE CHECK IS SPOOFABLE (review of 2b, I1; live-confirmed 2026-11-19). ExtractTopDomain
// strips a lowercase scheme and "/.*", then takes the FIRST match of \.([^\.]+\.[^\.]+): the 2nd and
// 3rd labels, never stopping at '?' or '#'. So "https://x.virtamate.com.example.com/" and
// "http://2130706433?.virtamate.com" read as virtamate.com while the browser loads another site.
// This op ALSO asks VaM's check about the site it parsed itself (its last two labels, and the port),
// so the list means what the user thinks it means.
using System;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        const string BrowserStorable = "BrowserGUI";
        const string BrowserUrlParam = "url";

        /// <summary>A parsed address this op may open.</summary>
        internal sealed class BrowserAddress
        {
            public string Url;      // the scheme lowercased, the rest as given
            public string Scheme;   // "https", "http" or "file"
            public string Host = "";
            public string Port = "";
            public bool IsFile { get { return Scheme == "file"; } }
            /// <summary>The site as VaM's list holds one: the last two labels, and the port.</summary>
            public string SiteKey
            {
                get
                {
                    string[] labels = Host.Split('.');
                    string site = labels.Length >= 2
                        ? labels[labels.Length - 2] + "." + labels[labels.Length - 1] : Host;
                    return Port.Length > 0 ? site + ":" + Port : site;
                }
            }
        }

        /// <summary>Why `url` is not an address this op opens (null when it is, with `addr` set):
        /// an absolute http:// or https:// address with a site name and an optional port 1-65535,
        /// no user name or password; or a local page, file:///&lt;drive&gt;:/... Printable ASCII only
        /// (a space is %20; a non-ASCII site name is written in its xn-- form), so what the user's
        /// prompt shows is what loads. Hand-parsed rather than System.Uri, whose Mono-2.0 behaviour
        /// (VaM) and .NET behaviour (the tests) differ.</summary>
        internal static string BrowserUrlError(string url, out BrowserAddress addr)
        {
            addr = null;
            const string Shape = "give a web page address starting with https:// (or http://), "
                + "e.g. https://hub.virtamate.com/, or a page on this computer as "
                + "file:///C:/folder/page.html";
            if (string.IsNullOrEmpty(url)) return "no address: " + Shape;
            int siteEnd = SiteEnd(url);
            for (int i = 0; i < url.Length; i++)
            {
                char c = url[i];
                if (c < ' ' || c == '\u007F')
                    return "'" + url + "' has a control character: " + Shape;
                if (c == ' ') return "'" + url + "' has a space: write it as %20";
                if (c == '\\') return "'" + url + "' has a backslash: use '/'";
                if (c > '\u007E')
                    return i < siteEnd
                        ? "'" + url + "' has a non-ASCII site name: write it in its xn-- form"
                        : "'" + url + "' has a non-ASCII character: percent-encode it (e.g. %C3%A4)";
            }
            string lower = url.ToLowerInvariant();
            if (lower.StartsWith("file:", StringComparison.Ordinal)) return FileAddressError(url, out addr);
            string scheme;
            if (lower.StartsWith("https://", StringComparison.Ordinal)) scheme = "https";
            else if (lower.StartsWith("http://", StringComparison.Ordinal)) scheme = "http";
            else return "'" + url + "' is not a web page address: " + Shape;
            int start = scheme.Length + 3;
            string authority = url.Substring(start, siteEnd - start);
            if (authority.IndexOf('@') >= 0)
                return "'" + url + "' carries a user name or password; give the address without "
                    + "them (the user signs in on the page itself)";
            if (authority.StartsWith("[", StringComparison.Ordinal))
                return "'" + url + "' is an IPv6 address, which this tool does not open; use the "
                    + "site's name";
            string host = authority, port = "";
            int colon = authority.IndexOf(':');
            if (colon >= 0)
            {
                host = authority.Substring(0, colon);
                port = authority.Substring(colon + 1);
                int n;
                if (port.Length == 0 || port.Length > 5 || !int.TryParse(port, out n) || n < 1
                    || n > 65535 || port[0] == '+' || port[0] == '-')
                    return "'" + url + "' has a bad port: a port is a number from 1 to 65535";
            }
            if (host.Length == 0) return "'" + url + "' names no site: " + Shape;
            foreach (string label in host.Split('.'))
            {
                if (label.Length == 0)
                    return "'" + url + "' has an unusual site name (an empty part between dots)";
                foreach (char c in label)
                    if (!(c >= 'a' && c <= 'z') && !(c >= 'A' && c <= 'Z') && !(c >= '0' && c <= '9')
                        && c != '-' && c != '_')
                        return "'" + url + "' has an unusual site name ('" + c + "'): a site name "
                            + "is letters, digits, '-', '_' and dots";
            }
            addr = new BrowserAddress
            {
                Url = scheme + url.Substring(scheme.Length),
                Scheme = scheme,
                Host = host.ToLowerInvariant(),
                Port = port,
            };
            return null;
        }

        /// <summary>Where the site part of an http(s) address ends (the first '/', '?' or '#'
        /// after "://"), or 0 when it is not one.</summary>
        static int SiteEnd(string url)
        {
            int s = url.IndexOf("://", StringComparison.Ordinal);
            if (s < 0) return 0;
            s += 3;
            int end = url.Length;
            foreach (char stop in new[] { '/', '?', '#' })
            {
                int i = url.IndexOf(stop, s);
                if (i >= 0 && i < end) end = i;
            }
            return end;
        }

        /// <summary>A local page: file:///&lt;drive&gt;:/..., never a network share (Windows would
        /// offer the user's credentials to that server) or a Windows device name.</summary>
        static string FileAddressError(string url, out BrowserAddress addr)
        {
            addr = null;
            string lower = url.ToLowerInvariant();
            if (lower.StartsWith("file://", StringComparison.Ordinal)
                && !lower.StartsWith("file:///", StringComparison.Ordinal))
                return "'" + url + "' is a network share, not a page on this computer; copy the "
                    + "page onto a local drive";
            if (!lower.StartsWith("file:///", StringComparison.Ordinal))
                return "'" + url + "' needs a drive: a page on this computer is "
                    + "file:///C:/folder/page.html";
            string path = url.Substring(8);
            if (path.StartsWith("/", StringComparison.Ordinal))
                return "'" + url + "' is a network share, not a page on this computer; copy the "
                    + "page onto a local drive";
            if (path.Length < 3 || !char.IsLetter(path[0]) || path[1] != ':' || path[2] != '/'
                || path.IndexOf(':', 2) >= 0)
                return "'" + url + "' needs a drive: a page on this computer is "
                    + "file:///C:/folder/page.html";
            foreach (string seg in path.Split('/'))
            {
                string stem = seg.Split('.')[0].Trim().TrimEnd('.').ToLowerInvariant();
                foreach (string dev in ReservedDosNames)
                    if (stem == dev)
                        return "'" + url + "' names a Windows device ('" + seg + "'), not a page";
            }
            addr = new BrowserAddress { Url = "file:///" + path, Scheme = "file" };
            return null;
        }

        /// <summary>The bridge op `browser` {atom, url}: open a page in a WebBrowser or
        /// WebPanel atom, through VaM's own address param, after VaM's own two gates.</summary>
        internal JSONNode BrowserNavigateOp(JSONNode args)
        {
            const string Which = "a WebBrowser or WebPanel atom has one (vam_core_add_atom adds "
                + "either)";
            string uid = args["atom"].Value ?? "";
            if (uid.Length == 0)
                return Err("bad_request", "name the browser atom to open the page in; "
                    + Which);
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "VaM is not ready yet");
            Atom atom = sc.GetAtomByUid(uid);
            if (atom == null)
                return Err("item_missing", "no atom '" + uid + "' in the scene; " + Which);
            JSONStorable st = atom.GetStorableByID(BrowserStorable);
            if (!(st is VRWebBrowser) || st.GetUrlJSONParam(BrowserUrlParam) == null)
                return Err("bad_request", "atom '" + atom.uid + "' has no web browser; "
                    + Which);
            BrowserAddress addr;
            string urlErr = BrowserUrlError(args["url"].Value ?? "", out addr);
            if (urlErr != null) return Err("bad_request", urlErr + ". Nothing changed.");

            UserPreferences prefs = UserPreferences.singleton;
            if (prefs == null)
                return Err("indeterminate", "VaM's preferences are not ready yet; nothing "
                    + "changed");
            if (!prefs.enableWebBrowser)
                return Err("precondition_failed", "VaM's web browser is turned off (User "
                    + "Preferences > Security), so VaM would not open the page. Turning on "
                    + "enableWebBrowser is the user's own act in VaM's preferences "
                    + "(vam_core_security_pref reads it). Nothing changed.");
            if (!addr.IsFile)
            {
                bool vamSays = prefs.CheckWhitelistDomain(addr.Url);
                bool siteSays = prefs.CheckWhitelistDomain(addr.Scheme + "://" + addr.SiteKey + "/");
                if (!vamSays || !siteSays)
                    return Err("precondition_failed", "'" + addr.Host + "' is not on "
                        + "VaM's list of allowed sites"
                        + (vamSays ? " (the address only looks like a listed site to VaM's own "
                            + "check, which reads part of it)" : "")
                        + ", and VaM blocks other sites. When the user asks for it, they can add '"
                        + addr.SiteKey + "' to whitelist_domains.json in the VaM folder (VaM reads "
                        + "it when it starts), or turn allowNonWhitelistDomains on for every site "
                        + "in VaM's preferences (vam_core_security_pref reads it). "
                        + "Nothing changed.");
            }

            string before = st.GetUrlParamValue(BrowserUrlParam) ?? "";
            st.SetUrlParamValue(BrowserUrlParam, addr.Url);
            string after = st.GetUrlParamValue(BrowserUrlParam) ?? "";
            if (after != addr.Url) return NoEffectErr(BrowserUrlParam, addr.Url, after);

            var content = new JSONClass();
            content["atom"] = atom.uid;
            content["url"] = addr.Url;
            content["before"] = before;
            content["after"] = after;
            content["changed"].AsBool = before != after;
            // Live 2026-11-19: until the new page commits, VaM's browser loop writes the page it
            // still shows back into the param, so a re-read can briefly show the OLD address.
            content["note"] = "VaM loads the page itself; it can take a moment to appear (until "
                + "then BrowserGUI.url may still read the old page), and a site may redirect: "
                + "read BrowserGUI.url again for where it landed";
            return Ok(content);
        }

        /// <summary>For a url param refused as a web address: a browser's own address param has a
        /// route (vam_core_browser); any other url param takes files only.</summary>
        static string BrowserRouteHint(JSONStorable owner, string paramName)
        {
            if (owner is VRWebBrowser && paramName == BrowserUrlParam)
                return ". To open a web page in this browser, use vam_core_browser (the user's "
                    + "client asks them)";
            return "";
        }
    }
}
