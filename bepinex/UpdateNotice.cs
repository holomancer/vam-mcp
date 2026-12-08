// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Update channel (spec 2026-11-27, 7.2): the bridge's own small part of a plugin update.
//
// THE LOADED MARKER. Once per start, in Awake, the bridge writes `<VaM>/vam-mcp/loaded.json` =
// {"version": "<its BepInPlugin version>"}. The hub reads it for `vam_health.versions.plugin_running`
// and to tell "VaM started but the plugin it installed did not load" (a new DLL that fails to load
// runs no code at all, so the marker staying at the old version IS the signal).
//
// No reflection (MVRScript/BepInEx sandbox rules, AGENTS.md): the version is a constant beside the
// attribute, pinned equal to it by a test. No JSON library: the only value written is that constant,
// digits and dots. A failure to write is one log line and nothing else: the marker is a report,
// never a reason for the bridge not to run.
using System;
using System.IO;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        //: The `[BepInPlugin]` version, as a constant the marker can use. MUST equal the attribute's
        //: literal (release_check and the update check read that literal); a test pins the two.
        internal const string PluginVersion = "1.0.1";

        //: `<VaM>/vam-mcp`: the update channel's folder (the hub's `plugin_update.FOLDER`).
        internal const string UpdateFolder = "vam-mcp";
        internal const string LoadedMarkerName = "loaded.json";

        internal static string LoadedMarkerJson()
        {
            return "{\"version\": \"" + PluginVersion + "\"}";
        }

        string UpdateFolderPath()
        {
            return Path.Combine(VamRoot(), UpdateFolder);
        }

        void WriteLoadedMarker()
        {
            try
            {
                string dir = UpdateFolderPath();
                Directory.CreateDirectory(dir);
                WriteWhole(Path.Combine(dir, LoadedMarkerName), LoadedMarkerJson());
            }
            catch (Exception e)
            {
                Log("could not write the loaded marker for the update check: " + e.Message);
            }
        }

        /// <summary>Review M1: write `text` to a temp file beside `path`, then swap it in whole
        /// (File.Replace over an existing file, File.Move otherwise). A reader sees the old file or
        /// the new one, never an empty or half-written one with a fresh mtime.</summary>
        static void WriteWhole(string path, string text)
        {
            string tmp = path + ".tmp";
            File.WriteAllText(tmp, text);
            try
            {
                if (File.Exists(path)) File.Replace(tmp, path, null);
                else File.Move(tmp, path);
            }
            catch
            {
                try { File.Delete(tmp); } catch (Exception) { }
                throw;
            }
        }

        // --- the one line in VaM's message log (spec 7.4.2) ------------------------------------

        //: Where the bridge remembers the last version and state it announced, so a reconnect or a
        //: VaM restart never repeats the line.
        internal const string AnnouncedName = "announced.json";
        //: The longest `latestRelease` believed (the hub sends no longer one either).
        internal const int MaxReleaseChars = 20;

        //: The news the hub last sent. Written on the connection thread (a new object only when the
        //: news CHANGES), read on the main thread: a lone reference, so `volatile`.
        volatile UpdateNotice _updateNotice;
        //: Main thread only: the notice already handled, and what was last said.
        UpdateNotice _noticeSeen;
        bool _announcedRead;
        string _announcedVersion;
        string _announcedState;

        /// <summary>Connection thread: keep `latestRelease` + `updateState` from a verified hub's
        /// heartbeat, if both are well-formed. Anything else is ignored, never echoed.</summary>
        void NoteUpdateStatus(SimpleJSON.JSONNode payload)
        {
            if (payload == null) return;
            string state = UpdateText.KnownState(payload["updateState"].Value);
            if (state == null) return;
            string version = payload["latestRelease"].Value;
            if (!LooksLikeVersion(version, MaxReleaseChars)) return;
            UpdateNotice current = _updateNotice;
            if (current != null && current.Version == version && ReferenceEquals(current.State, state))
                return;
            _updateNotice = new UpdateNotice(version, state);
        }

        /// <summary>Main thread, once per frame (Update): say new news once. Waits for
        /// SuperController, like the setup screen: before it exists LogMessage goes to Unity's own
        /// log, which no VaM user reads. Allocates nothing unless there is something new.</summary>
        void ObserveUpdateNotice()
        {
            UpdateNotice n = _updateNotice;
            if (n == null || ReferenceEquals(n, _noticeSeen)) return;
            if (SuperController.singleton == null) return;
            _noticeSeen = n;
            // Review I3: news can be up to a minute old. Never tell this bridge to install or
            // restart for a version it already is (or is newer than), nor that a version failed to
            // load when it IS that version. Dropped news is not remembered either.
            if (!AboutAnotherBuild(n)) return;
            if (!_announcedRead)
            {
                ReadAnnounced();
                _announcedRead = true;
            }
            if (n.Version == _announcedVersion && n.State == _announcedState) return;
            string line = UpdateText.For(n.State, n.Version);
            if (line == null) return;
            SuperController.LogMessage(line);
            _announcedVersion = n.Version;
            _announcedState = n.State;
            WriteAnnounced();
        }

        /// <summary>Is this news about a build other than the one running? "failed" names the
        /// version that did NOT load, so it is wrong only when this bridge is that version; the
        /// other states announce a version to move to, so it must be newer than this one.</summary>
        internal static bool AboutAnotherBuild(UpdateNotice n)
        {
            if (ReferenceEquals(n.State, UpdateText.Failed)) return n.Version != PluginVersion;
            return SetupText.CompareVersions(n.Version, PluginVersion) > 0;
        }

        void ReadAnnounced()
        {
            try
            {
                string path = Path.Combine(UpdateFolderPath(), AnnouncedName);
                if (!File.Exists(path)) return;
                SimpleJSON.JSONNode doc = SimpleJSON.JSON.Parse(File.ReadAllText(path));
                if (doc == null) return;
                string version = doc["version"].Value;
                string state = UpdateText.KnownState(doc["state"].Value);
                if (state == null || !LooksLikeVersion(version, MaxReleaseChars)) return;
                _announcedVersion = version;
                _announcedState = state;
            }
            catch (Exception) { }   // no memory: the line is said once more, never worse
        }

        void WriteAnnounced()
        {
            try
            {
                string dir = UpdateFolderPath();
                Directory.CreateDirectory(dir);
                // A fixed writer: both values passed LooksLikeVersion / KnownState.
                WriteWhole(Path.Combine(dir, AnnouncedName),
                    "{\"version\": \"" + _announcedVersion + "\", \"state\": \"" + _announcedState + "\"}");
            }
            catch (Exception e)
            {
                Log("could not remember the update notice: " + e.Message);
            }
        }

        /// <summary>Digits and interior dots only, at most `maxChars`: the shape of every version
        /// the hub may put in front of a VaM user, and the reason it cannot put anything else.</summary>
        internal static bool LooksLikeVersion(string value, int maxChars)
        {
            if (string.IsNullOrEmpty(value)) return false;
            if (value.Length > maxChars) return false;
            bool afterDot = true; // start as if after a dot, so a LEADING dot is rejected
            for (int i = 0; i < value.Length; i++)
            {
                char c = value[i];
                if (c == '.')
                {
                    if (afterDot) return false; // leading dot, or ".."
                    afterDot = true;
                    continue;
                }
                if (c < '0' || c > '9') return false;
                afterDot = false;
            }
            return !afterDot; // a trailing dot is not a version
        }
    }

    internal sealed class UpdateNotice
    {
        internal readonly string Version;
        internal readonly string State;

        internal UpdateNotice(string version, string state)
        {
            Version = version;
            State = state;
        }
    }

    /// <summary>The words. Fixed here and ASCII; the only outside value is a version that passed
    /// LooksLikeVersion.</summary>
    internal static class UpdateText
    {
        internal const string Available = "available";
        internal const string Staged = "staged";
        internal const string Applied = "applied";
        internal const string Failed = "failed";

        /// <summary>The state as one of the constants above (so it compares by reference), or
        /// null for anything else.</summary>
        internal static string KnownState(string state)
        {
            switch (state)
            {
                case Available: return Available;
                case Staged: return Staged;
                case Applied: return Applied;
                case Failed: return Failed;
                default: return null;
            }
        }

        internal static string For(string state, string version)
        {
            switch (state)
            {
                case Available:
                    // Review of #310, I2: the release zip ships no `vam-mcp` command, so this names
                    // the agent's tool and spells the zip's own command, run from the VaM folder.
                    return "VaM MCP " + version + " is available. To install it, ask your AI app to "
                        + "update VaM MCP (its vam_mcp_update tool), or with VaM closed run "
                        + RunFromVaMFolder("update --apply") + ".";
                case Staged:
                    return "VaM MCP " + version + " is downloaded and waiting. Close VaM: it is "
                        + "installed while VaM is closed, and loads when VaM starts again.";
                case Applied:
                    return "VaM MCP " + version + " is installed. Restart VaM to load it.";
                case Failed:
                    return "VaM MCP " + version + " was installed but did not load in VaM. To put "
                        + "the previous one back, ask your AI app to roll VaM MCP back (its "
                        + "vam_mcp_update tool), or with VaM closed run "
                        + RunFromVaMFolder("update --rollback") + ".";
                default:
                    return null;
            }
        }

        /// <summary>A vam-mcp command as a person types it in the VaM folder: the release zip's own
        /// Python and boot.py (it has no `vam-mcp` command), or `vam-mcp` where it was installed
        /// another way. Fixed text: nothing the hub or the network sent.</summary>
        internal static string RunFromVaMFolder(string args)
        {
            return @"`vam-mcp\python\python.exe vam-mcp\boot.py " + args + "` (or `vam-mcp " + args
                + "` if VaM MCP was installed with pip or uvx)";
        }
    }
}
