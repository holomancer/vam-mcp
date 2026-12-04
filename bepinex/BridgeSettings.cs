// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The settings in BepInEx/config/vam.mcp.bridge.cfg, and which of them the F1 settings window
// (BepInEx Configuration Manager) shows.
using System;
using BepInEx.Configuration;

namespace VamMcp
{
    /// <summary>Configuration Manager's own convention: it reads a tag of any class with THIS NAME,
    /// field by field, so a plugin declares its own copy and takes no dependency on the manager.</summary>
    internal sealed class ConfigurationManagerAttributes
    {
        public bool? Browsable;
        public bool? HideDefaultButton;
        public string DispName;
        public Action<ConfigEntryBase> CustomDrawer;
    }

    public partial class VamMcpBridge
    {
        internal const string HubHost = "127.0.0.1";
        internal const string SetupAutoOpenLabel = "Open by itself when something is missing";
        internal const string OpenSetupLabel = "Open setup screen";

        // Why each of the others is hidden (the owner's audit, 2026-12-04):
        //   token           a secret setup writes; shown, it lands in screenshots and streams, and
        //                   one stray keystroke breaks the link
        //   port            must match the hub; `vam-mcp configure --port` changes both together
        //   enabled         read only when VaM starts, so unticking it in F1 did nothing
        //   heartbeatMs, maxOpsPerFrame, stallMs   developer tuning; wrong values hang or
        //                   quarantine things
        //   allowUnregisterPackage   a test fixture that breaks VaM's package index on purpose
        internal static ConfigDescription HiddenSetting(string text)
        {
            return new ConfigDescription(text, null, new ConfigurationManagerAttributes { Browsable = false });
        }
    }
}
