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
//
// THE UPDATE CONTROLS (1.2 spec B1-B4, D-092). A 1.2 hub's status heartbeat says it answers a press
// in VaM (`updateControls: 1`), the two switches as it applies them (`autoUpdate`, `updateCheck`)
// and the answer to the last press (`updateResult`, one word of a fixed list). Only from such a hub
// does the bridge draw Update now, Check now and the switches, and only to it does a press send
// `update_requested`: a 1.0-1.1 hub logs an event it does not know as a traceback (Review Focus 4).
// Every word drawn is fixed here; the only outside value is a version that passed LooksLikeVersion.
using System;
using System.IO;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        //: The `[BepInPlugin]` version, as a constant the marker can use. MUST equal the attribute's
        //: literal (release_check and the update check read that literal); a test pins the two.
        internal const string PluginVersion = "1.2.0";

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
        //: VaM restart never repeats the line. 1.2 adds keys beside `version` and `state` (Not now,
        //: and what the compact panel was last opened for); the 1.1 reader reads those two and
        //: nothing else, so the file stays its file too.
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

        /// <summary>Connection thread, every heartbeat of a verified hub: keep `latestRelease` +
        /// `updateState` if both are well-formed, and (1.2) what it says about the controls.
        /// Anything else is ignored, never echoed.</summary>
        void NoteUpdateStatus(SimpleJSON.JSONNode payload)
        {
            if (payload == null) return;
            bool offered = payload["updateControls"].Value == "1";
            string state = UpdateText.KnownState(payload["updateState"].Value);
            string version = payload["latestRelease"].Value;
            if (state == null || !LooksLikeVersion(version, MaxReleaseChars))
            {
                state = null;
                version = null;
            }
            if (state != null)
            {
                UpdateNotice current = _updateNotice;
                if (current == null || current.Version != version || !ReferenceEquals(current.State, state)
                    || current.Controls != offered)
                    _updateNotice = new UpdateNotice(version, state, offered);
            }
            NoteUpdateControls(payload, offered, version, state);
            // Last: a press counts as answered only once what this heartbeat said can be read.
            _hubBeats++;
        }

        /// <summary>Main thread, once per frame (Update): say new news once, and open the compact
        /// update panel when it is due. Waits for SuperController, like the setup screen: before it
        /// exists LogMessage goes to Unity's own log, which no VaM user reads. Allocates nothing
        /// unless there is something new.</summary>
        void ObserveUpdateNotice()
        {
            if (SuperController.singleton == null) return;
            UpdateNotice n = _updateNotice;
            if (n != null && !ReferenceEquals(n, _noticeSeen)) SayNotice(n);
            ObserveUpdatePanel();
        }

        void SayNotice(UpdateNotice n)
        {
            _noticeSeen = n;
            // Review I3: news can be up to a minute old. Never tell this bridge to install or
            // restart for a version it already is (or is newer than), nor that a version failed to
            // load when it IS that version. Dropped news is not remembered either.
            if (!AboutAnotherBuild(n)) return;
            EnsureAnnouncedRead();
            if (n.Version == _announcedVersion && n.State == _announcedState) return;
            string line = UpdateText.For(n.State, n.Version, n.Controls);
            if (line == null) return;
            SuperController.LogMessage(line);
            _announcedVersion = n.Version;
            _announcedState = n.State;
            WriteAnnounced();
        }

        internal static bool AboutAnotherBuild(UpdateNotice n)
        {
            return AboutAnotherBuild(n.Version, n.State);
        }

        /// <summary>Is this news about a build other than the one running? "failed" names the
        /// version that did NOT load, so it is wrong only when this bridge is that version;
        /// "restarting" is about the HUB, which may be behind a plugin already at that version
        /// (D-092); the other states announce a version to move to, so it must be newer.</summary>
        internal static bool AboutAnotherBuild(string version, string state)
        {
            if (ReferenceEquals(state, UpdateText.Restarting)) return true;
            if (ReferenceEquals(state, UpdateText.Failed)) return version != PluginVersion;
            return SetupText.CompareVersions(version, PluginVersion) > 0;
        }

        void EnsureAnnouncedRead()
        {
            if (_announcedRead) return;
            ReadAnnounced();
            _announcedRead = true;
        }

        /// <summary>Each part on its own: a tampered or missing key is ignored, never echoed, and
        /// costs only its own memory.</summary>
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
                if (state != null && LooksLikeVersion(version, MaxReleaseChars))
                {
                    _announcedVersion = version;
                    _announcedState = state;
                }
                string notNow = doc["notNow"].Value;
                if (LooksLikeVersion(notNow, MaxReleaseChars)) _notNowVersion = notNow;
                string shownVersion = doc["panelVersion"].Value;
                string shownState = UpdateText.KnownState(doc["panelState"].Value);
                if (shownState != null && LooksLikeVersion(shownVersion, MaxReleaseChars))
                {
                    _panelShownVersion = shownVersion;
                    _panelShownState = shownState;
                }
            }
            catch (Exception) { }   // no memory: the line is said once more, never worse
        }

        void WriteAnnounced()
        {
            try
            {
                string dir = UpdateFolderPath();
                Directory.CreateDirectory(dir);
                // A fixed writer: every value passed LooksLikeVersion / KnownState. `version` and
                // `state` first, as the 1.1 writer put them.
                string json = "{";
                if (_announcedVersion != null)
                    json += Field("version", _announcedVersion) + ", " + Field("state", _announcedState);
                if (_notNowVersion != null)
                    json += (json.Length > 1 ? ", " : "") + Field("notNow", _notNowVersion);
                if (_panelShownVersion != null)
                    json += (json.Length > 1 ? ", " : "") + Field("panelVersion", _panelShownVersion)
                        + ", " + Field("panelState", _panelShownState);
                WriteWhole(Path.Combine(dir, AnnouncedName), json + "}");
            }
            catch (Exception e)
            {
                Log("could not remember the update notice: " + e.Message);
            }
        }

        static string Field(string key, string value)
        {
            return "\"" + key + "\": \"" + value + "\"";
        }

        // --- the update controls (1.2 spec B1-B4) -----------------------------------------------

        //: `update_requested`'s modes and switches (spec B3): the hub's dispatch accepts these words
        //: and no others (tests/fixtures/wire/events/update_requested_*.json are this builder's bytes).
        internal const string UpdateRequestedEvent = "update_requested";
        internal const string UpdateModeCheck = "check";
        internal const string UpdateModeApply = "apply";
        internal const string UpdateModeSet = "set";
        internal const string SettingAutoUpdate = "auto_update";
        internal const string SettingUpdateCheck = "update_check";

        //: What the last verified heartbeat said about the controls; null when the hub offered none
        //: (a 1.0-1.1 hub) or there is no link. Written on the connection thread, read on the main
        //: one: a lone reference, so `volatile`.
        volatile UpdateStatus _updateStatus;
        //: Verified heartbeats heard (connection thread writes, main thread reads). D-092: a press
        //: is answered by the first heartbeat after it, whatever that says.
        volatile int _hubBeats;
        //: Main thread: Update was pressed at beat `_pressBeat`, and no heartbeat has come since.
        bool _pressPending;
        //: Main thread: the link the pending press went to. The press ends with it (final review
        //: M5): a link that ended before the hub read the press can never answer it.
        HubLink _pressLink;
        //: Tests only: run between a press's read of the controls and its write (final review
        //: M5). Null in the plugin: one null check, no allocation.
        Action _midPress;
        int _pressBeat;
        int _pressAtMs;
        //: How long Update waits for the heartbeat that answers a press (D-092) before it comes
        //: back anyway: a hub that dropped the press, or a beat lost on the way, must not leave it
        //: disabled for the session. The hub sends a heartbeat when something it carries changes
        //: (an answer, the news, the AI-session count), not on a timer, so this is the only bound.
        internal const int PressAnswerMs = 120000;
        //: Main thread: the version Not now closed the panel for (kept in announced.json).
        string _notNowVersion;
        //: Main thread: the (version, state) the compact panel last opened for (kept in
        //: announced.json): spec B4, once per version and state, a VaM restart included.
        string _panelShownVersion, _panelShownState;
        //: Main thread: the (version, state) the compact panel is open for now; null: closed.
        string _panelVersion, _panelState;
        //: What OnGUI draws from, read on its Layout pass like the link state.
        UpdateStatus _guiUpdate;
        bool _guiUpdateBusy, _guiUpdatePanel;

        void NoteUpdateControls(SimpleJSON.JSONNode payload, bool offered, string version, string state)
        {
            if (!offered)
            {
                _updateStatus = null;
                return;
            }
            int auto = WireSwitch(payload["autoUpdate"]);
            int check = WireSwitch(payload["updateCheck"]);
            string result = UpdateText.KnownResult(payload["updateResult"].Value);
            // D-093: the text "true". VaM's SimpleJSON keeps a JSON true as that text (no bool
            // node), so the JSON string "true" counts too; only a proven hub's heartbeat gets
            // here (security wave B, M6).
            bool rolledBack = payload["updateRolledBack"].Value == "true";
            // The link this heartbeat came on (the read loop's own, set before its first frame):
            // a press goes to that link only (final review M5). A kept status is always this
            // link's: NoteLinkEnded clears it before the next link's first heartbeat.
            HubLink link = _link;
            UpdateStatus current = _updateStatus;
            if (current != null && current.Says(version, state, auto, check, result, rolledBack)) return;
            _updateStatus = new UpdateStatus(version, state, auto, check, result, rolledBack, link);
        }

        /// <summary>A switch as the hub stated it: 1 on, 0 off, -1 for anything but a JSON bool
        /// (not drawn: a guess could show the person the opposite of what the hub does).</summary>
        static int WireSwitch(SimpleJSON.JSONNode n)
        {
            string raw = n == null ? null : n.Value;
            if (raw != "true" && raw != "false") return -1;
            return _Truthy(n) ? 1 : 0;
        }

        internal static SimpleJSON.JSONClass UpdateRequestPayload(string mode, string setting, bool on)
        {
            var p = new SimpleJSON.JSONClass();
            p["event"] = UpdateRequestedEvent;
            p["mode"] = mode;
            if (mode == UpdateModeSet)
            {
                p["setting"] = setting;
                // VaM's SimpleJSON has no JSON bool to write: this is the text it writes for one,
                // which the hub accepts as well as a bool (D-092).
                p["on"] = on ? "true" : "false";
            }
            return p;
        }

        /// <summary>A press: send `update_requested`, only to a hub whose last heartbeat offered
        /// the controls (Review Focus 4), whatever drew the button. False when nothing was sent:
        /// no controls, or no open link (Send writes nothing then, and says nothing).</summary>
        bool SendUpdateRequest(string mode, string setting, bool on)
        {
            return SendUpdateRequestOn(mode, setting, on) != null;
        }

        /// <summary>The press itself; returns the link it went to, or null. ONE read of the
        /// controls, and the write goes to the link THEY came on, never to whatever link is
        /// current by then (final review M5): if that link ended and a new one proved itself
        /// in between -- a 1.1 hub that offers no controls -- the press does not reach it. A
        /// write to the ended link's closed socket throws and is logged, as any lost write.</summary>
        HubLink SendUpdateRequestOn(string mode, string setting, bool on)
        {
            UpdateStatus s = _updateStatus;
            if (s == null || s.Link == null || _stream == null) return null;
            if (_midPress != null) _midPress();
            try
            {
                SendOn(s.Link, Wire.Event(UpdateRequestPayload(mode, setting, on)));
                return s.Link;
            }
            catch (Exception e)
            {
                Log("could not send the update request: " + e.Message);
                return null;
            }
        }

        /// <summary>Update now: one press, then disabled until the hub answers (D-092: the next
        /// heartbeat, not a changed value), or for PressAnswerMs at most. The beat is read BEFORE
        /// the send: a hub on this machine can answer before the write returns, and that answer
        /// must still count.</summary>
        void PressUpdate()
        {
            int beat = _hubBeats;
            HubLink on = SendUpdateRequestOn(UpdateModeApply, null, false);
            if (on == null) return;
            _pressLink = on;
            _pressBeat = beat;
            _pressAtMs = _clockMs();
            _pressPending = true;
        }

        /// <summary>Not now: the compact panel stays closed for this version, a VaM restart
        /// included; a newer version opens it again, and so does "failed" (NotNowCovers).</summary>
        void NotNow(string version)
        {
            EnsureAnnouncedRead();
            _notNowVersion = version;
            _panelVersion = null;
            _panelState = null;
            WriteAnnounced();
        }

        /// <summary>Does Not now keep the panel shut for this news? For its version, except
        /// "failed" (review minor 6): that one says how to put the previous version back, so a Not
        /// now given to the version's earlier news never hides it. It can be closed itself; the
        /// panel's own memory of (version, state) then keeps it shut.</summary>
        bool NotNowCovers(string version, string state)
        {
            return version == _notNowVersion && !ReferenceEquals(state, UpdateText.Failed);
        }

        /// <summary>Main thread, each frame: open the compact panel for news it has not opened
        /// for (spec B4). Only while no AI app is attached, and once that has HELD like the setup
        /// panel's states (a hub restart reads 0 for a moment); an attached app tells the person
        /// itself (server instruction 10). Drawing still follows the live count.</summary>
        void ObserveUpdatePanel()
        {
            UpdateStatus s = _updateStatus;
            // D-093: never by itself for a version the person rolled back from (the setup screen
            // still offers it), and that news does not spend the panel either.
            if (s == null || !s.News || s.RolledBack) return;
            if (s.Version == _panelVersion && ReferenceEquals(s.State, _panelState)) return;
            if (_setup.State != SetupState.NoAiApp || CurrentSetupState() != SetupState.NoAiApp) return;
            EnsureAnnouncedRead();
            if (NotNowCovers(s.Version, s.State)) return;
            if (s.Version == _panelShownVersion && ReferenceEquals(s.State, _panelShownState)) return;
            _panelVersion = s.Version;
            _panelState = s.State;
            _panelShownVersion = s.Version;
            _panelShownState = s.State;
            WriteAnnounced();
        }

        /// <summary>OnGUI's Layout pass: what this frame draws. The beat is read before the
        /// status, so a press is never re-enabled beside the status from before its answer.</summary>
        void ReadUpdateForGui()
        {
            int beats = _hubBeats;
            UpdateStatus s = _updateStatus;
            _guiUpdate = s;
            // Answered (any heartbeat since), or unanswered for PressAnswerMs. Subtraction, not
            // comparison: the tick counter wraps. The clock is read only while a press waits.
            // Or its link ended (M5): `_link` is a lone volatile reference, read only while a
            // press waits.
            if (_pressPending
                && (beats != _pressBeat || !ReferenceEquals(_link, _pressLink)
                    || unchecked(_clockMs() - _pressAtMs) >= PressAnswerMs))
            {
                _pressPending = false;
                _pressLink = null;
            }
            _guiUpdateBusy = _pressPending || (s != null && ReferenceEquals(s.Result, UpdateText.Started));
            _guiUpdatePanel = s != null && s.News && s.Version == _panelVersion
                && ReferenceEquals(s.State, _panelState);
        }

        /// <summary>The Update section: the state line, the answer to the last press, the
        /// buttons, and (in the setup window) the two switches. `compact`: the panel of its own.
        /// Every string is fixed or was built once with the status (no per-frame text).</summary>
        void DrawUpdateSection(bool compact)
        {
            UpdateStatus s = _guiUpdate;
            if (s == null) return;
            if (!compact) GUILayout.Label(UpdateText.SectionTitle, _titleStyle, NoOptions);
            GUILayout.Label(s.Line, _textStyle, NoOptions);
            if (s.ResultLine != null) GUILayout.Label(s.ResultLine, _textStyle, NoOptions);
            GUILayout.BeginHorizontal(NoOptions);
            if (s.CanUpdate)
            {
                if (_guiUpdateBusy) GUILayout.Label(UpdateText.UpdatingLabel, _textStyle, NoOptions);
                else if (GUILayout.Button(UpdateText.UpdateNowLabel, _buttonStyle, NoOptions)) PressUpdate();
            }
            if (!compact && GUILayout.Button(UpdateText.CheckNowLabel, _buttonStyle, NoOptions))
                SendUpdateRequest(UpdateModeCheck, null, false);
            if (s.News && !NotNowCovers(s.Version, s.State)
                && GUILayout.Button(UpdateText.NotNowLabel, _buttonStyle, NoOptions))
                NotNow(s.Version);
            if (compact && GUILayout.Button(UpdateText.SettingsLabel, _buttonStyle, NoOptions)) _setup.RequestOpen();
            GUILayout.EndHorizontal();
            if (compact) return;
            DrawSwitch(s.AutoUpdate, SettingAutoUpdate, s.AutoOnLine, UpdateText.AutoUpdateOff,
                UpdateText.TurnAutoUpdateOff, UpdateText.TurnAutoUpdateOn);
            DrawSwitch(s.UpdateCheck, SettingUpdateCheck, UpdateText.UpdateCheckOn, UpdateText.UpdateCheckOff,
                UpdateText.TurnUpdateCheckOff, UpdateText.TurnUpdateCheckOn);
        }

        /// <summary>A switch: what it is now, and a button that asks the hub for the other
        /// value. A label and a button rather than a toggle: VaM's referenced IMGUI has no toggle
        /// that takes the panel's font, and a default-size toggle is unreadable at 4K. Not drawn
        /// when the hub did not say (-1).</summary>
        void DrawSwitch(int value, string setting, string onText, string offText, string turnOff, string turnOn)
        {
            if (value < 0) return;
            bool on = value == 1;
            GUILayout.BeginHorizontal(NoOptions);
            GUILayout.Label(on ? onText : offText, _textStyle, NoOptions);
            GUILayout.FlexibleSpace();
            if (GUILayout.Button(on ? turnOff : turnOn, _buttonStyle, NoOptions))
                SendUpdateRequest(UpdateModeSet, setting, !on);
            GUILayout.EndHorizontal();
        }

        //: A fixed id, like the setup window's: IMGUI keys a window's position and focus on it.
        const int UpdateWindowId = 0x564D4355;  // "VMCU"
        Rect _updateRect;
        //: Whether the previous OnGUI call drew the panel (a newly shown one comes to the front).
        bool _updateShown, _updateShownBefore;
        GUI.WindowFunction _drawUpdateContent;
        GUILayoutOption[] _updateOptions;
        float _updateOptionsWidth;

        /// <summary>Spec B4: the compact update panel. Where the setup window opens (left, 12% of
        /// the height; the two are never drawn together), on the same opaque fill, dragged by its
        /// heading, and kept off VaM's own UI like the setup window.</summary>
        void DrawUpdatePanel()
        {
            EnsureSetupStyles();
            float width = Math.Min(Screen.width - 32f, _styleFs * 28f);
            if (_updateRect.width != width)
                _updateRect = new Rect(_updateRect.width == 0f ? 16f : _updateRect.x,
                    _updateRect.width == 0f ? Screen.height * 0.12f : _updateRect.y, width, 0f);
            _updateRect.x = Mathf.Clamp(_updateRect.x, 0f, Math.Max(0f, Screen.width - width));
            float tall = Math.Max(4f * _styleFs, _updateRect.height);
            _updateRect.y = Mathf.Clamp(_updateRect.y, 0f, Math.Max(0f, Screen.height - tall));
            if (_drawUpdateContent == null) _drawUpdateContent = DrawUpdateContent;
            if (_updateOptions == null || _updateOptionsWidth != width)
            {
                _updateOptions = new[] { GUILayout.Width(width) };
                _updateOptionsWidth = width;
            }
            _updateRect = GUILayout.Window(UpdateWindowId, _updateRect, _drawUpdateContent, "", _windowStyle,
                _updateOptions);
            if (!_updateShownBefore) GUI.BringWindowToFront(UpdateWindowId);
            KeepClickOffVam(_updateRect);
            _updateShown = true;
        }

        void DrawUpdateContent(int id)
        {
            GUILayout.Label(PanelHeading, _headingStyle, NoOptions);
            GUILayout.Space(_styleFs * 0.25f);
            DrawUpdateSection(true);
            GUI.DragWindow(new Rect(0f, 0f, 10000f, _styleFs * 1.6f));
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
        //: The hub that sent it offers the update controls, so the line may name Update now.
        internal readonly bool Controls;

        internal UpdateNotice(string version, string state, bool controls)
        {
            Version = version;
            State = state;
            Controls = controls;
        }
    }

    /// <summary>One verified heartbeat's update controls (1.2 spec B2), with what the panel draws
    /// worked out once, here, on the connection thread: OnGUI only reads it.</summary>
    internal sealed class UpdateStatus
    {
        //: The news (both null when nothing is behind, or it was not well-formed).
        internal readonly string Version;
        internal readonly string State;
        //: 1 on, 0 off, -1 not stated.
        internal readonly int AutoUpdate;
        internal readonly int UpdateCheck;
        //: The answer to the last press (an UpdateText constant), or null.
        internal readonly string Result;
        //: News about another build than this one (the log line's own-build filter).
        internal readonly bool News;
        //: Update now can act on it: a release to install, or a hub waiting to restart into one.
        internal readonly bool CanUpdate;
        internal readonly string Line;
        internal readonly string ResultLine;
        //: D-093: the news names a version the person rolled back from, so the compact panel
        //: does not open by itself for it (the setup screen still shows it).
        internal readonly bool RolledBack;
        //: The auto-update line when it is on: it waits while the daily check is off (D-093).
        internal readonly string AutoOnLine;

        //: The link whose heartbeat said all this: a press goes to it alone (final review M5).
        internal readonly VamMcpBridge.HubLink Link;

        internal UpdateStatus(string version, string state, int auto, int check, string result,
            bool rolledBack, VamMcpBridge.HubLink link)
        {
            Link = link;
            Version = version;
            State = state;
            AutoUpdate = auto;
            UpdateCheck = check;
            Result = result;
            RolledBack = rolledBack;
            // Only a check the hub said is off: one it did not state (-1) is not taken for off.
            AutoOnLine = check == 0 ? UpdateText.AutoUpdateWaits : UpdateText.AutoUpdateOn;
            News = state != null && VamMcpBridge.AboutAnotherBuild(version, state);
            CanUpdate = News && (ReferenceEquals(state, UpdateText.Available)
                || ReferenceEquals(state, UpdateText.Restarting));
            Line = News ? UpdateText.Short(state, version) : UpdateText.NothingWaiting;
            ResultLine = UpdateText.ResultText(result);
        }

        internal bool Says(string version, string state, int auto, int check, string result,
            bool rolledBack)
        {
            return Version == version && ReferenceEquals(State, state) && AutoUpdate == auto
                && UpdateCheck == check && ReferenceEquals(Result, result) && RolledBack == rolledBack;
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
        //: D-092: the hub has the release and restarts into it once idle.
        internal const string Restarting = "restarting";

        // `updateResult` (1.2 spec B3, F2; wire.UPDATE_RESULTS): the hub's answer to a press.
        // "failed" is the same word as the state above, and the same constant.
        internal const string Checked = "checked";
        internal const string UpToDate = "up_to_date";
        internal const string Busy = "busy";
        internal const string RateLimited = "rate_limited";
        internal const string EnvOverride = "env_override";
        internal const string Saved = "saved";
        internal const string HubFirst = "hub_first";
        internal const string Started = "started";

        internal const string SectionTitle = "Updates";
        internal const string UpdateNowLabel = "Update now";
        internal const string CheckNowLabel = "Check now";
        internal const string NotNowLabel = "Not now";
        internal const string UpdatingLabel = "Updating...";
        //: The compact panel's way to the setup window, where the switches are.
        internal const string SettingsLabel = "Update settings";
        internal const string AutoUpdateOn = "Auto-update is on: new releases install by themselves.";
        internal const string AutoUpdateOff = "Auto-update is off: new releases wait for you.";
        //: D-093: the hub sends auto_update as stored; with the daily check off it installs nothing.
        internal const string AutoUpdateWaits =
            "Auto-update is on, but waits for the daily check: nothing installs while the check is off.";
        internal const string UpdateCheckOn = "The daily update check is on.";
        internal const string UpdateCheckOff =
            "The daily update check is off: VaM MCP does not look for new releases.";
        internal const string TurnAutoUpdateOn = "Turn auto-update on";
        internal const string TurnAutoUpdateOff = "Turn auto-update off";
        internal const string TurnUpdateCheckOn = "Turn the check on";
        internal const string TurnUpdateCheckOff = "Turn the check off";
        //: The state line when nothing is behind.
        internal const string NothingWaiting =
            "No update is waiting. This plugin is VaM MCP " + VamMcpBridge.PluginVersion + ".";
        //: Where the setup screen is, as a person finds it.
        const string WhereTheButtonIs = "press " + UpdateNowLabel + " in VaM MCP's setup screen (F1, then "
            + VamMcpBridge.OpenSetupLabel + " under VaM MCP)";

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
                case Restarting: return Restarting;
                default: return null;
            }
        }

        /// <summary>An `updateResult` word as its constant, or null for anything outside the
        /// list (ignored: no text is drawn for it).</summary>
        internal static string KnownResult(string word)
        {
            switch (word)
            {
                case Checked: return Checked;
                case UpToDate: return UpToDate;
                case Busy: return Busy;
                case RateLimited: return RateLimited;
                case Failed: return Failed;
                case EnvOverride: return EnvOverride;
                case Saved: return Saved;
                case HubFirst: return HubFirst;
                case Started: return Started;
                default: return null;
            }
        }

        /// <summary>What the panel says for an answer, or null for none.</summary>
        internal static string ResultText(string result)
        {
            switch (result)
            {
                case Checked:
                    return "Checked for a new release: the line above says what was found.";
                case UpToDate:
                    return "VaM MCP is up to date.";
                case Busy:
                    return "VaM MCP is busy with another update or check. Try again in a minute.";
                case RateLimited:
                    return "Asked too recently. Try again in a few minutes.";
                case Failed:
                    return "That did not work. The VaM MCP server's log says why.";
                case EnvOverride:
                    // Review minor 8: a hub a 1.1 proxy started has no VAM_MCP_FILE_KEYS, so a
                    // value the file supplied reads as the environment's (D-090).
                    return "That switch cannot be changed here: an environment variable sets it "
                        + "(VAM_MCP_AUTO_UPDATE or VAM_MCP_UPDATE_CHECK, where your AI app starts "
                        + "VaM MCP), or VaM MCP was started by an older version; restart your AI app.";
                case Saved:
                    return "Saved.";
                case HubFirst:
                    return "The VaM MCP server must be updated first, and it cannot update itself (it "
                        + "was not installed from the release zip). Update it the way you installed "
                        + "it, then press " + UpdateNowLabel + " again.";
                case Started:
                    return "Update started. The line above changes when it is done.";
                default:
                    return null;
            }
        }

        /// <summary>The panel's state line: short, as the buttons beside it say what to do.</summary>
        internal static string Short(string state, string version)
        {
            switch (state)
            {
                case Available:
                    return "VaM MCP " + version + " is available.";
                case Staged:
                    return "VaM MCP " + version + " is downloaded. Close VaM to install it; it loads "
                        + "when VaM starts again.";
                case Applied:
                    return "VaM MCP " + version + " is installed. Restart VaM to load it.";
                case Failed:
                    return "VaM MCP " + version + " was installed but did not load in VaM. VaM's "
                        + "message log says how to put the previous one back.";
                case Restarting:
                    return "The VaM MCP server has " + version + " and restarts into it once nothing "
                        + "is using it. " + UpdateNowLabel + " asks it to restart as soon as nothing is "
                        + "using it.";
                default:
                    return null;
            }
        }

        /// <summary>The message-log line, from a hub that offers the update controls.</summary>
        internal static string For(string state, string version)
        {
            return For(state, version, true);
        }

        /// <summary>The message-log line. `controls`: the hub offers the update controls, so the
        /// line names the setup screen's Update button (spec B4); without them there is no such
        /// button, and the line says only what a 1.1 bridge said.</summary>
        internal static string For(string state, string version, bool controls)
        {
            switch (state)
            {
                case Available:
                    // Review of #310, I2: the release zip ships no `vam-mcp` command, so this names
                    // the agent's tool and spells the zip's own command, run from the VaM folder.
                    return "VaM MCP " + version + " is available. To install it, "
                        + (controls ? WhereTheButtonIs + ", " : "")
                        + "ask your AI app to update VaM MCP (its vam_mcp_update tool), or with VaM "
                        + "closed run " + RunFromVaMFolder("update --apply") + ".";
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
                case Restarting:
                    return "The VaM MCP server has installed VaM MCP " + version + " and restarts into "
                        + "it by itself once no AI app or call is using it."
                        + (controls ? " To ask it to restart as soon as nothing is using it, "
                            + WhereTheButtonIs + "." : "");
                default:
                    return null;
            }
        }

        /// <summary>A vam-mcp command as a person types it in the VaM folder: the release zip's own
        /// Python and boot.py (it has no `vam-mcp` command), or `vam-mcp` where it was installed
        /// with pip (uvx puts no command on PATH). Fixed text: nothing the hub or the network sent.</summary>
        internal static string RunFromVaMFolder(string args)
        {
            return @"`vam-mcp\python\python.exe vam-mcp\boot.py " + args + "` (or `vam-mcp " + args
                + "` if you installed VaM MCP with pip)";
        }
    }
}
