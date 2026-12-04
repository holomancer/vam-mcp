// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Update channel (spec 7.2): the bridge says which build of it loaded, once per start, in
// `<VaM>/vam-mcp/loaded.json`. The hub reads it for `vam_health.versions.plugin_running` and to tell
// "VaM started but the installed plugin did not load".
using System;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class UpdateMarkerTests
    {
        static string MarkerPath(VamWorld w)
        {
            return Path.Combine(Path.Combine(w.Root, "vam-mcp"), "loaded.json");
        }

        [Fact]
        public void THE_MARKER_NAMES_THE_PLUGINS_OWN_VERSION()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_WriteLoadedMarker();
                JSONNode doc = JSON.Parse(File.ReadAllText(MarkerPath(w)));
                Assert.Equal(VamMcpBridge.PluginVersion, doc["version"].Value);
            }
        }

        [Fact]
        public void AWAKE_WRITES_THE_MARKER_EVEN_FOR_A_BRIDGE_THE_USER_DISABLED()
        {
            // The marker says "this build LOADED". A disabled bridge loaded too, and Awake returns
            // at the `bridge / enabled` check: written after it, the marker would be missing and
            // the hub would read a working update as "did not load". (Disabled is also what keeps
            // this test from dialing the hub's real port.)
            using (var w = new VamWorld())
            {
                w.Bridge.Config.Stub_Values["bridge.enabled"] = false;
                w.Bridge.T_Awake();
                Assert.True(w.Bridge.T_Disabled);
                Assert.Equal(VamMcpBridge.LoadedMarkerJson(), File.ReadAllText(MarkerPath(w)));
            }
        }

        [Fact]
        public void THE_CONSTANT_IS_THE_BEPINPLUGIN_ATTRIBUTES_VERSION()
        {
            // The update check reads the attribute's bytes from the DLL; the marker uses the
            // constant (no reflection in the plugin). They must be the same string.
            CustomAttributeData attr = null;
            foreach (CustomAttributeData a in CustomAttributeData.GetCustomAttributes(typeof(VamMcpBridge)))
                if (a.AttributeType == typeof(BepInEx.BepInPlugin)) attr = a;
            Assert.NotNull(attr);
            Assert.Equal(VamMcpBridge.PluginVersion, (string)attr.ConstructorArguments[2].Value);
        }

        [Fact]
        public void A_SECOND_START_OVERWRITES_IT()
        {
            using (var w = new VamWorld())
            {
                Directory.CreateDirectory(Path.GetDirectoryName(MarkerPath(w)));
                File.WriteAllText(MarkerPath(w), "{\"version\": \"0.0.0\", \"junk\": true}");
                w.Bridge.T_WriteLoadedMarker();
                Assert.Equal(VamMcpBridge.LoadedMarkerJson(), File.ReadAllText(MarkerPath(w)));
            }
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool CreateHardLinkW(string newLink, string existing, IntPtr security);

        [Fact]
        public void THE_MARKER_IS_REPLACED_WHOLE_NEVER_REWRITTEN_IN_PLACE()
        {
            // Review M1: a truncate-then-write lets the hub read an empty marker with a fresh
            // mtime. A whole-file replace never shows a reader half a file. A hard link tells
            // the two apart: a rewrite in place shows through it, a replace does not.
            using (var w = new VamWorld())
            {
                string dir = Path.GetDirectoryName(MarkerPath(w));
                Directory.CreateDirectory(dir);
                string other = Path.Combine(dir, "other.json");
                File.WriteAllText(other, "{\"version\": \"9.9.9\"}");
                Assert.True(CreateHardLinkW(MarkerPath(w), other, IntPtr.Zero));
                w.Bridge.T_WriteLoadedMarker();
                Assert.Equal(VamMcpBridge.LoadedMarkerJson(), File.ReadAllText(MarkerPath(w)));
                Assert.Equal("{\"version\": \"9.9.9\"}", File.ReadAllText(other));
                Assert.Empty(Directory.GetFiles(dir, "*.tmp"));
            }
        }

        [Fact]
        public void A_FIRST_MARKER_IS_WRITTEN_TOO_and_leaves_no_temp_file()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.T_WriteLoadedMarker();
                Assert.Equal(VamMcpBridge.LoadedMarkerJson(), File.ReadAllText(MarkerPath(w)));
                Assert.Empty(Directory.GetFiles(Path.GetDirectoryName(MarkerPath(w)), "*.tmp"));
            }
        }

        [Fact]
        public void A_MARKER_THAT_CANNOT_BE_WRITTEN_IS_ONE_LOG_LINE_AND_NOTHING_ELSE()
        {
            using (var w = new VamWorld())
            {
                // A FILE where the folder should be: the write must fail, and must not throw.
                File.WriteAllText(Path.Combine(w.Root, "vam-mcp"), "in the way");
                int before = w.Bridge.Logger.Stub_Messages.Count;
                w.Bridge.T_WriteLoadedMarker();
                Assert.Equal(before + 1, w.Bridge.Logger.Stub_Messages.Count);
                Assert.Contains("loaded marker", w.Bridge.Logger.Stub_Messages[before]);
            }
        }
    }
}
