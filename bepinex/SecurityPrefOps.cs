// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Refusal audit phase 6c (#12, #13): set one of VaM's own security preferences. Every other route
// to them stays refused (the generic param tools, the UI tools), and this op is published only as
// vam_core_security_pref, which the user's MCP client gates BY NAME and vam_invoke refuses: the
// user is asked, in their client, about the exact preference and value, every time.
//
// GROUNDED, NOT GUESSED. The properties are UserPreferences' own bool PROPERTIES (Mono.Cecil on
// Assembly-CSharp, 2026-11-19); each setter sets the field, syncs both of VaM's toggles and calls
// SavePreferences, as the user's click does (it skips an unchanged value: nothing is saved then).
// Some setters also call FileManager.AssertNotCalledFromPlugin (enablePlugins,
// allowPluginsNetworkAccess, alwaysAllowPluginsDownloadedFromHub); the web/Hub ones do NOT.
// A typed switch, not reflection, so only these can ever be named.
// allowPluginsNetworkAccess's setter is PRIVATE: VaM changes it only through its own toggle, whose
// listener (UserPreferences.InitUI) calls that setter. So that one goes through the toggle -- the
// user's click itself (review of phase 6c, I2). termsOfUseAccepted is absent: accepting terms stays
// the user's own act.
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

        // VaM's own PRIVATE toggles for plugin network access: read here to set the setting the
        // way the user's click does, and in the UI tools to refuse them. READ-only (GetValue) of two
        // literal names, reviewed in source_lint's REFLECTION_ALLOWLIST.
        const System.Reflection.BindingFlags PrivateInstance =
            System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic;
        static readonly System.Reflection.FieldInfo NetworkToggleField =
            typeof(UserPreferences).GetField("allowPluginsNetworkAccessToggle", PrivateInstance);
        static readonly System.Reflection.FieldInfo NetworkToggleAltField =
            typeof(UserPreferences).GetField("allowPluginsNetworkAccessToggleAlt", PrivateInstance);

        internal static UnityEngine.UI.Toggle PrivateToggle(UserPreferences p,
                                                           System.Reflection.FieldInfo field)
        {
            if (p == null || field == null) return null;
            try { return field.GetValue(p) as UnityEngine.UI.Toggle; }
            catch (Exception) { return null; }
        }

        internal static UnityEngine.UI.Toggle NetworkAccessToggle(UserPreferences p)
        {
            return PrivateToggle(p, NetworkToggleField);
        }

        internal static UnityEngine.UI.Toggle NetworkAccessToggleAlt(UserPreferences p)
        {
            return PrivateToggle(p, NetworkToggleAltField);
        }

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

        static void SetSecurityPref(UserPreferences p, string name, bool value)
        {
            switch (name)
            {
                case "enableWebBrowser": p.enableWebBrowser = value; break;
                case "allowNonWhitelistDomains": p.allowNonWhitelistDomains = value; break;
                case "enableWebBrowserProfile": p.enableWebBrowserProfile = value; break;
                case "enableWebMisc": p.enableWebMisc = value; break;
                case "enableHub": p.enableHub = value; break;
                case "enableHubDownloader": p.enableHubDownloader = value; break;
                case "enablePlugins": p.enablePlugins = value; break;
                case "alwaysAllowPluginsDownloadedFromHub":
                    p.alwaysAllowPluginsDownloadedFromHub = value; break;
            }
        }

        JSONNode SecurityPrefOp(JSONNode args)
        {
            string name = args["pref"].Value ?? "";
            bool before;
            UserPreferences prefs = UserPreferences.singleton;
            if (Array.IndexOf(SecurityPrefNames, name) < 0)
                return Err("bad_request", "'" + name + "' is not one of VaM's "
                    + "security preferences this op sets: " + string.Join(", ", SecurityPrefNames)
                    + ". (Accepting VaM's terms of use stays the user's own act.)");
            string raw = (args["value"].Value ?? "").ToLowerInvariant();
            if (raw != "true" && raw != "false")
                return Err("bad_request", "'value' is true or false");
            if (prefs == null)
                return Err("indeterminate", "VaM's preferences are not loaded yet");
            GetSecurityPref(prefs, name, out before);
            bool want = raw == "true";
            if (name == "allowPluginsNetworkAccess")
            {
                UnityEngine.UI.Toggle t = NetworkAccessToggle(prefs);
                if (t == null)
                    return Err("indeterminate", "VaM's own toggle for plugin network "
                        + "access is not built yet (open VaM's preferences once); nothing was changed");
                try
                {
                    // The user's click: Unity's isOn setter fires the listener (InitUI) that calls
                    // VaM's private setter and saves. If the toggle was already showing `want` while
                    // the setting was not, no event fires -- so fire the listener as the click would.
                    t.isOn = want;
                    if (prefs.allowPluginsNetworkAccess != want) t.onValueChanged.Invoke(want);
                }
                catch (Exception e)
                {
                    return Err("provider_error", "VaM refused the change ("
                        + e.Message + "); it was not changed. Change it in VaM's preferences.");
                }
            }
            else
            try { SetSecurityPref(prefs, name, want); }
            catch (Exception e)
            {
                return Err("provider_error", "VaM refused the change ("
                    + e.Message + "); it was not changed. Change it in VaM's preferences.");
            }
            bool after;
            GetSecurityPref(prefs, name, out after);
            if (after != (raw == "true"))
                return Err("provider_error", "VaM did not take the change ('" + name
                    + "' still reads " + (after ? "true" : "false") + "). Change it in VaM's "
                    + "preferences.");
            var content = new JSONClass();
            content["pref"] = name;
            content["before"].AsBool = before;
            content["after"].AsBool = after;
            content["changed"].AsBool = before != after;
            content["saved"] = before != after
                ? "VaM's own setter saved the preferences, as the user's click does"
                : "it was already " + (after ? "on" : "off") + ": nothing changed or saved";
            return Ok(content);
        }
    }
}
