// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam_core_security_pref: READ VaM's own security preferences. It changes none of them, in either
// direction: switching one on or off is the user's own act in VaM's preferences. (An earlier
// version set them, and reached a private toggle with System.Reflection to do it for the one whose
// setter is private; VaM guards three of these setters with FileManager.AssertNotCalledFromPlugin,
// so that worked around a guard VaM put there on purpose. The Hub's security screening rejected
// it, and the owner ruled the agent may only read.)
//
// GROUNDED, NOT GUESSED. Each value is read through UserPreferences' own public bool property
// getter (Mono.Cecil on Assembly-CSharp): typed, one case per name, no reflection. Only these nine
// can ever be named. termsOfUseAccepted is absent: it is not a security setting the agent reports.
using System;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        internal static readonly string[] SecurityPrefNames = {
            "enableWebBrowser", "allowNonWhitelistDomains", "enableWebBrowserProfile",
            "enableWebMisc", "enableHub", "enableHubDownloader", "enablePlugins",
            "allowPluginsNetworkAccess", "alwaysAllowPluginsDownloadedFromHub",
        };

        static bool GetSecurityPref(UserPreferences p, string name, out bool value)
        {
            value = false;
            switch (name)
            {
                case "enableWebBrowser": value = p.enableWebBrowser; return true;
                case "allowNonWhitelistDomains": value = p.allowNonWhitelistDomains; return true;
                case "enableWebBrowserProfile": value = p.enableWebBrowserProfile; return true;
                case "enableWebMisc": value = p.enableWebMisc; return true;
                case "enableHub": value = p.enableHub; return true;
                case "enableHubDownloader": value = p.enableHubDownloader; return true;
                case "enablePlugins": value = p.enablePlugins; return true;
                case "allowPluginsNetworkAccess": value = p.allowPluginsNetworkAccess; return true;
                case "alwaysAllowPluginsDownloadedFromHub":
                    value = p.alwaysAllowPluginsDownloadedFromHub; return true;
                default: return false;
            }
        }

        const string SecurityPrefUserOnly =
            "Changing a security setting is the user's own act in VaM's preferences.";

        JSONNode SecurityPrefOp(JSONNode args)
        {
            // Any 'value' is a request to CHANGE a setting: refused, whatever it says, and nothing
            // is read or set. (The published schema has no such argument; this holds on the wire.)
            if (args != null && (args["value"].Value ?? "").Length > 0)
                return Err("permission_denied", "vam_core_security_pref only reads VaM's security "
                    + "settings; it does not change them. " + SecurityPrefUserOnly);

            string name = args == null ? "" : (args["pref"].Value ?? "");
            if (name.Length > 0 && Array.IndexOf(SecurityPrefNames, name) < 0)
                return Err("bad_request", "'" + name + "' is not one of VaM's security "
                    + "preferences this op reads: " + string.Join(", ", SecurityPrefNames) + ".");

            UserPreferences prefs = UserPreferences.singleton;
            if (prefs == null)
                return Err("indeterminate", "VaM's preferences are not loaded yet");

            var values = new JSONClass();
            foreach (string n in SecurityPrefNames)
            {
                if (name.Length > 0 && n != name) continue;
                bool v;
                GetSecurityPref(prefs, n, out v);
                values[n].AsBool = v;
            }
            var content = new JSONClass();
            content["prefs"] = values;
            content["note"] = SecurityPrefUserOnly;
            return Ok(content);
        }
    }
}
