// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Spec 9b: the in-VaM setup screen.
//
// WHY. Someone who installs only the VaM half (this plugin) used to get one line at the bottom-left,
// "vam-mcp: waiting for the hub", and nothing else: no word on what vam-mcp is, what is missing, or
// how to get it. The bridge already tells the link states apart, so it can say which half is missing
// and how to install it.
//
// WHAT IT CAN TELL, and what it says for each:
//   NoHub    nothing answers on the hub's port      -> the AI half is not running or not installed
//   Refused  the hub hung up on us, or did not prove -> the two halves do not match (or another
//                                                       program holds the port)
//   Skew     the hub acked on another protocol      -> the two halves are different versions
//   NoAiApp  linked, and the hub says 0 AI sessions  -> the hub runs, but no AI app uses it
//   Linked   linked, and an AI app is attached      -> nothing: the screen goes away
//   UpdateOnly the hub PROVED itself on another     -> VaM is not connected, but can still take
//            protocol and said updateOnly (D-094)      updates: only the update controls are live
// `Unknown` is before the first attempt has an outcome, so nothing flashes up at startup.
//
// A STATE MUST HOLD before it opens the panel or reaches the message log (HoldMs). Some are
// momentary by nature: a hub restart drops the count to 0 a moment before the link drops, a daemon
// announces 0 before the session that spawned it attaches. Without the hold each of those would pop
// the panel and write a whole message to VaM's log. DRAWING does not wait: OnGUI checks the LIVE
// state, so the moment an AI app attaches nothing is drawn -- its first screenshot must be clean.
//
// VR (the spike, recorded in the spec): IMGUI draws on the desktop window only, never in a headset.
// A world-space uGUI panel parented into VaM's rig could not be checked without a headset in this
// run, and VaM's message log is already its own panel that shows in VR. So every change INTO a state
// that needs help also writes the same words to the message log, once.
//
// The words are fixed here, ASCII, and never come from the network: the only outside values are a
// protocol version HubTrust has checked is digits and dots, the update-only hub's version (checked
// the same way), and the port from our own config.
using System;
using System.Collections.Generic;
using System.Text;
using System.Threading;
using UnityEngine;

namespace VamMcp
{
    public enum SetupState { Unknown, Linked, NoHub, Refused, Skew, NoAiApp, UpdateOnly }

    internal sealed class SetupStep
    {
        internal readonly string Text;
        //: What the Copy button puts on the clipboard; null when the step has nothing to copy.
        internal readonly string Copy;
        //: "N. text", built once: OnGUI draws it several times a frame.
        internal readonly string Numbered;

        internal SetupStep(int number, string text, string copy)
        {
            Text = text;
            Copy = copy;
            Numbered = number + ". " + text;
        }
    }

    internal sealed class SetupMessage
    {
        //: What the badge and the message log put before a title (the panel shows the name as its
        //: heading instead).
        internal const string BadgePrefix = "VaM MCP: ";
        internal readonly string Title;
        internal readonly string Body;
        internal readonly List<SetupStep> Steps = new List<SetupStep>();
        //: "Check again" only helps while the link is down; a linked hub reports its count itself.
        internal readonly bool CanRetry;

        internal SetupMessage(string title, string body, bool canRetry)
        {
            Title = title;
            Body = body;
            CanRetry = canRetry;
        }

        internal SetupMessage Step(string text, string copy)
        {
            Steps.Add(new SetupStep(Steps.Count + 1, text, copy));
            return this;
        }

        /// <summary>The whole message as plain lines, for VaM's message log.</summary>
        internal string AsText()
        {
            var sb = new StringBuilder();
            sb.Append(BadgePrefix).Append(Title).Append("\n").Append(Body);
            for (int i = 0; i < Steps.Count; i++)
            {
                sb.Append("\n").Append(i + 1).Append(". ").Append(Steps[i].Text);
                if (Steps[i].Copy != null) sb.Append("\n   ").Append(Steps[i].Copy);
            }
            return sb.ToString();
        }
    }

    internal static class SetupText
    {
        //: Every command is the release zip's own Python and boot.py, typed in the VaM folder: this
        //: plugin ships only in that zip, which puts vam-mcp\ beside BepInEx\ (fresh-install test
        //: 2026-12-04, finding 2: `uvx vam-mcp` found nothing, as vam-mcp is not on PyPI). Relative
        //: paths work in both cmd and PowerShell, which a quoted absolute path with spaces would not.
        const string Zip = @"vam-mcp\python\python.exe vam-mcp\boot.py ";
        //: Prints the line that adds VaM MCP to the user's app. The zip's Python is durable, so the
        //: default `--via local` entry it prints stays valid, and it serves the VaM folder it is in.
        internal const string ConnectCommand = Zip + "connect claude-code";
        //: Read-only checks with a fix for each failure, including a token mismatch and a stale
        //: bridge_info.json (link diagnosis).
        internal const string DoctorCommand = Zip + "doctor";
        //: Names the hub's log, or the program holding the port when it is not the hub.
        internal const string HubStatusCommand = Zip + "hub status";

        // Redesign 2026-12-04 (owner): every word a person reads says "VaM MCP", never "vam-mcp" --
        // except inside a command, which is what they type. "Hub", "half" and "token" were our words,
        // not theirs: the other part is "the VaM MCP server", which their AI app starts.
        const string DesktopStep =
            "Claude Desktop: install the VaM MCP extension (the .mcpb file) under Settings > "
            + "Desktop app > Extensions, then restart Claude Desktop.";
        const string OtherAppsStep =
            "Other AI apps: open a terminal in your VaM folder (type cmd in File Explorer's address "
            + "bar there) and run this; it prints the line that adds VaM MCP. As written it is for "
            + "Claude Code; for another app, replace claude-code with cursor, vscode, codex or gemini.";

        /// <summary>The screen for a state, or null when the state needs none. The title doubles as
        /// the badge text, after "VaM MCP: ".</summary>
        internal static SetupMessage For(SetupState state, string hubProtocol, string ourProtocol, int port)
        {
            switch (state)
            {
                case SetupState.NoHub:
                    return new SetupMessage(
                        "Waiting for your AI app",
                        "This plugin is installed and working. The other part of VaM MCP is a small "
                        + "server that your AI app starts, and it is not running: your AI app is "
                        + "closed, or VaM MCP has not been added to it yet.",
                        true)
                        .Step(DesktopStep, null)
                        .Step(OtherAppsStep, ConnectCommand)
                        .Step("Start your AI app. This closes by itself once it connects.", null);
                case SetupState.Refused:
                    return new SetupMessage(
                        "The plugin and the server do not match",
                        "Something answered on port " + port + ", but the link was refused. Usually "
                        + "the plugin and the server come from different VaM MCP releases, or their link "
                        + "tokens differ. Another program using port " + port + " looks the same from "
                        + "here.",
                        true)
                        .Step("Install this plugin and the server from the same VaM MCP release.", null)
                        .Step("In a terminal in your VaM folder, this checks the setup and says "
                            + "what to fix:", DoctorCommand)
                        .Step("And this, from your VaM folder too, says what is using port " + port
                            + ":", HubStatusCommand)
                        .Step("Then restart your AI app and VaM.", null);
                case SetupState.Skew:
                    return new SetupMessage(
                        "The plugin and the server are different versions",
                        "The server speaks protocol " + (hubProtocol ?? "(unknown)")
                        + ", and this plugin speaks " + ourProtocol + ".",
                        true)
                        .Step(OlderPartStep(hubProtocol, ourProtocol), null);
                case SetupState.UpdateOnly:
                    return ForUpdateOnly(hubProtocol, ourProtocol, null, VamMcpBridge.PluginVersion, false, false, false);
                case SetupState.NoAiApp:
                    return new SetupMessage(
                        "No AI app is connected",
                        "The VaM MCP server is running and linked to VaM, but no AI app is using it. "
                        + "Start your AI app, or add VaM MCP to it:",
                        false)
                        .Step(DesktopStep, null)
                        .Step(OtherAppsStep, ConnectCommand);
                default:
                    return null;
            }
        }

        /// <summary>The screen the user ASKED for (the F1 row's button) in a state that needs no
        /// help: what is true now, and how to add VaM MCP to an app.</summary>
        internal static SetupMessage OnRequest(SetupState state)
        {
            if (state == SetupState.Linked)
                return new SetupMessage(
                    "Connected",
                    "VaM is linked to the VaM MCP server. Nothing needs setting up. To add VaM MCP "
                    + "to an AI app:",
                    false)
                    .Step(DesktopStep, null)
                    .Step(OtherAppsStep, ConnectCommand);
            return new SetupMessage(
                "Connecting",
                "This plugin has not reached the VaM MCP server yet. If that lasts, this screen says "
                + "what is missing.",
                true);
        }

        // D-094 / 1.2 spec C3, F3: the update-only link. The title doubles as the badge text.
        internal const string UpdateOnlyTitle = "Not connected, but VaM can still take updates";
        const string PressUpdate = "Press " + UpdateText.UpdateNowLabel + " below";
        const string PressCheck = "Press " + UpdateText.CheckNowLabel + " below";

        /// <summary>The update-only link's screen. `staged`: the hub reports the plugin update
        /// staged, so the one step is to restart VaM (spec F3: only then). `offered`: Update is
        /// drawn below (the hub offered the controls and the version order allows it); without it
        /// the step is the manual one Skew gives. No Check again: the link is up.</summary>
        internal static SetupMessage ForUpdateOnly(string hubProtocol, string ourProtocol, string hubVersion,
            string ourVersion, bool restart, bool offered, bool canCheck)
        {
            var m = new SetupMessage(
                UpdateOnlyTitle,
                "VaM's plugin speaks protocol " + ourProtocol + "; the VaM MCP server speaks protocol "
                + (hubProtocol ?? "(unknown)") + ". They come from different VaM MCP releases, so VaM is "
                + "not connected and your AI app cannot use it, but VaM can still take updates."
                + (hubVersion != null
                    ? " The server is VaM MCP " + hubVersion + "; this plugin is " + ourVersion + "."
                    : ""),
                false);
            if (restart)
                return m.Step("Restart VaM to finish: the new plugin is downloaded, and it is installed "
                    + "while VaM is closed.", null);
            // Round 1: no news, no Update. Check now (drawn while the hub offers the controls)
            // asks the server to look; the manual step is there either way.
            if (!offered && canCheck)
                m.Step(PressCheck + ": the server looks for a newer VaM MCP release, and "
                    + UpdateText.UpdateNowLabel + " appears here when there is one to take.", null);
            if (!offered) return m.Step(OlderPartStep(hubVersion, ourVersion), null);
            int order = CompareVersions(hubVersion, ourVersion);
            return m.Step(order > 0
                ? "This plugin is the older one. " + PressUpdate + ": the server downloads the newer "
                    + "plugin, and restarting VaM then finishes the update."
                : order < 0
                    ? "The server is the older one. " + PressUpdate + ": the server updates itself if it "
                        + "was installed from the VaM MCP release zip, and otherwise says how to update it."
                    : PressUpdate + " to bring both to the same VaM MCP release.",
                null);
        }

        static string OlderPartStep(string hub, string ours)
        {
            int cmp = CompareVersions(hub, ours);
            if (cmp > 0)
                return "This plugin is the older one. Replace VamMcpBridge.dll in BepInEx/plugins "
                    + "with the one from the server's VaM MCP release, then restart VaM.";
            if (cmp < 0)
                return "The server is the older one. Update VaM MCP in your AI app to the release "
                    + "this plugin came from.";
            return "Update whichever is older, so both come from the same VaM MCP release.";
        }

        /// <summary>Compare dotted numeric versions part by part; 0 when either is not one.</summary>
        internal static int CompareVersions(string a, string b)
        {
            int[] x = Parts(a), y = Parts(b);
            if (x == null || y == null) return 0;
            for (int i = 0; i < Math.Max(x.Length, y.Length); i++)
            {
                int l = i < x.Length ? x[i] : 0, r = i < y.Length ? y[i] : 0;
                if (l != r) return l > r ? 1 : -1;
            }
            return 0;
        }

        static int[] Parts(string v)
        {
            if (string.IsNullOrEmpty(v)) return null;
            string[] bits = v.Split('.');
            var parts = new int[bits.Length];
            for (int i = 0; i < bits.Length; i++)
            {
                int n;
                if (!int.TryParse(bits[i], out n) || n < 0) return null;
                parts[i] = n;
            }
            return parts;
        }
    }

    /// <summary>When the panel is open. A state counts once it has HELD for HoldMs. The panel opens
    /// on its own the first time a state that needs help is reached; once the user closes it, that
    /// state does not reopen it (a hub that comes and goes would otherwise put the same screen back
    /// every time) -- a DIFFERENT state does.</summary>
    internal sealed class SetupPanel
    {
        internal const int HoldMs = 3000;

        SetupState _state = SetupState.Unknown;
        SetupState _candidate = SetupState.Unknown;
        int _candidateSince;
        bool _open;
        readonly List<SetupState> _dismissed = new List<SetupState>();
        //: BepInEx setting "setup / openAutomatically", copied in each frame.
        internal bool AutoOpen = true;

        //: The state as last COMMITTED (held long enough).
        internal SetupState State { get { return _state; } }
        internal bool IsOpen { get { return _open; } }

        internal static bool NeedsHelp(SetupState s)
        {
            return s == SetupState.NoHub || s == SetupState.Refused
                || s == SetupState.Skew || s == SetupState.NoAiApp || s == SetupState.UpdateOnly;
        }

        /// <summary>Record this frame's state at `nowMs` (a millisecond tick). True when a state that
        /// needs help was just COMMITTED (the caller writes that to the message log).</summary>
        internal bool Observe(SetupState s, int nowMs)
        {
            if (s != _candidate)
            {
                _candidate = s;
                _candidateSince = nowMs;
            }
            if (s == _state) return false;
            // Subtraction, not comparison of the ticks themselves: Environment.TickCount wraps.
            if (unchecked(nowMs - _candidateSince) < HoldMs) return false;
            _state = s;
            bool help = NeedsHelp(s);
            _open = help && AutoOpen && !_dismissed.Contains(s);
            _requested = false;  // a new state decides afresh, as for an automatic open
            return help;
        }

        //: The user asked for the screen (the F1 row's button), so it shows in ANY state.
        bool _requested;
        internal bool Requested { get { return _requested; } }

        internal void RequestOpen()
        {
            _open = true;
            _requested = true;
        }

        //: The link became linked-and-fine: a request made before that is over.
        internal void EndRequest()
        {
            if (!_requested) return;
            _requested = false;
            _open = false;
        }

        internal void Close()
        {
            _open = false;
            _requested = false;
            if (!_dismissed.Contains(_state)) _dismissed.Add(_state);
        }

        internal void Reopen()
        {
            if (NeedsHelp(_state)) _open = true;
        }
    }

    public partial class VamMcpBridge
    {
        const int RefusalNone = 0, RefusalClosed = 1, RefusalSkew = 2, RefusalUnproven = 3;

        readonly SetupPanel _setup = new SetupPanel();
        //: Set on the connection thread, read on the main one: lone ints and bools, so `volatile`.
        volatile bool _linkAttempted;   // has any attempt had an outcome yet
        volatile bool _linkVerified;    // the current link's hub proved itself
        volatile int _aiSessions = -1;  // the hub's count; -1 = not said yet (before its first)
        volatile int _refusalKind;      // why the last attempt was refused (Refusal* above)
        volatile string _skewProtocol;  // the hub's protocol when it was Skew (checked digits+dots)
        //: D-094: the setup screen shows the update-only link (the hub proved itself on another
        //: protocol). Its protocol is in _skewProtocol and its version, checked, in _hubVersion,
        //: both written before the flag. The send guard does not read this flag: it follows the
        //: link's own trust (_link), which holds from the moment the ack is accepted.
        volatile bool _linkUpdateOnly;
        volatile string _hubVersion;
        volatile bool _checking;        // "Check again" was pressed; no outcome yet
        bool _setupAutoOpen = true;
        BepInEx.Configuration.ConfigEntry<bool> cSetupAutoOpen;
        //: Wakes the retry wait early ("Check again", shutdown). Auto-reset: one wake per press.
        readonly AutoResetEvent _retryNow = new AutoResetEvent(false);
        Action<string> _setClipboard = delegate(string text) { GUIUtility.systemCopyBuffer = text; };

        // OnGUI runs several times a frame; with the installed CPU patch holding GC off during
        // frames, per-call allocations pile up. Styles are rebuilt only when the font size changes,
        // and a message only when its state does.
        int _styleFs = -1;
        GUIStyle _textStyle, _titleStyle, _buttonStyle, _statusStyle, _statusButtonStyle;
        //: The Copy button's width, as the options array itself: built inline, `params` made a new
        //: one-element array on every OnGUI call.
        GUILayoutOption[] _copyOptions;
        //: What every other layout call passes for its `params GUILayoutOption[]`. Left out, the
        //: compiler builds the empty array: against VaM's mscorlib, which has no Array.Empty, that
        //: is `new GUILayoutOption[0]` on every call (net10.0's tests share one, so AllocProbe
        //: cannot see it). scripts/source_lint.py refuses a layout call without it.
        static readonly GUILayoutOption[] NoOptions = new GUILayoutOption[0];
        SetupMessage _shownMessage;
        SetupState _shownMessageState = SetupState.Unknown;
        //: The rest of what the message says: a skewed hub's protocol and our port.
        string _shownMessageSkew;
        int _shownMessagePort;
        //: The update-only screen's other inputs (D-094).
        string _shownMessageHubVersion;
        bool _shownMessageRestart, _shownMessageOffered, _shownMessageCanCheck;
        Vector2 _setupScroll;
        //: What OnGUI draws from, read on its Layout pass (see OnGUI).
        SetupState _guiLive = SetupState.Unknown;
        bool _guiLinked;
        //: Linked, and the live state needs no help (read on Layout; its rising edge ends a request).
        bool _guiLinkedFine;
        bool _guiChecking;

        int HubPort { get { return cPort != null ? cPort.Value : 8760; } }

        //: Where the status line starts, as a share of the screen height from the TOP: below the
        //: very edge and above the panel (12%). Checked live at 2560x1600 with VPB 0.32.688 loaded:
        //: this band was clear. The only thing seen above it was ClaudeBridge's one-line label, a
        //: sibling dev plugin that users do not have.
        const float StatusLineTop = 0.025f;

        /// <summary>F1's "Status badge" row (owner, 2026-12-04): Always, With Menu, Off.</summary>
        BepInEx.Configuration.ConfigEntry<string> cStatusBadge;
        internal const string BadgeAlways = "Always";
        internal const string BadgeWithMenu = "With Menu";
        internal const string BadgeOff = "Off";

        /// <summary>Whether the setting lets the badge draw this frame. Anything but With Menu or Off
        /// counts as Always, as BepInEx clamps an unknown value to the list's first entry. With Menu
        /// follows VaM's main HUD (Toggle UI hides it); before VaM is up there is no menu.</summary>
        bool BadgeAllowed()
        {
            string mode = cStatusBadge == null ? BadgeWithMenu : cStatusBadge.Value;
            if (mode == BadgeOff) return false;
            if (mode != BadgeWithMenu) return true;
            SuperController sc = SuperController.singleton;
            return sc != null && sc.MainHUDVisible;
        }

        void BindSetupConfig()
        {
            // The one setting the F1 window shows. Its row also carries the way into the setup
            // screen in any state (DrawSetupSetting).
            cSetupAutoOpen = BindRetrying(() => Config.Bind("setup", "openAutomatically", true,
                new BepInEx.Configuration.ConfigDescription(
                    "Open the VaM MCP setup screen by itself when part of VaM MCP is missing. Off: "
                    + "the small badge at the top left (see Status badge) and its Details button open it "
                    + "instead. \"Open setup screen\" shows it now, whatever the state.",
                    null,
                    new ConfigurationManagerAttributes
                    {
                        DispName = "Setup screen",
                        HideDefaultButton = true,
                        CustomDrawer = DrawSetupSetting,
                    })));
            cStatusBadge = BindRetrying(() => Config.Bind("setup", "statusBadge", BadgeWithMenu,
                new BepInEx.Configuration.ConfigDescription(
                    "When the small VaM MCP badge at the top left may show. It only ever shows while "
                    + "something is missing or VaM MCP is still connecting. Always: whenever that is. "
                    + "With Menu: only while VaM's menu is showing. Off: never. With this Off and the "
                    + "setup screen not opening by itself, only \"Open setup screen\" and VaM's message "
                    + "log say what is missing.",
                    new BepInEx.Configuration.AcceptableValueList<string>(BadgeAlways, BadgeWithMenu, BadgeOff),
                    new ConfigurationManagerAttributes { DispName = "Status badge" })));
        }

        /// <summary>The F1 row: the setting's own toggle, and the button that opens the screen.
        /// With the bridge turned off OnGUI draws nothing, so the button would do nothing.</summary>
        void DrawSetupSetting(BepInEx.Configuration.ConfigEntryBase entry)
        {
            GUILayout.BeginVertical(NoOptions);
            if (cSetupAutoOpen != null)
                cSetupAutoOpen.Value = GUILayout.Toggle(cSetupAutoOpen.Value, SetupAutoOpenLabel, NoOptions);
            if (_disabled)
                GUILayout.Label("VaM MCP is turned off (enabled = false in vam.mcp.bridge.cfg; "
                    + "restart VaM after changing it).", NoOptions);
            else if (GUILayout.Button(OpenSetupLabel, NoOptions))
                _setup.RequestOpen();
            GUILayout.EndVertical();
        }

        internal SetupState CurrentSetupState()
        {
            if (!_linkAttempted) return SetupState.Unknown;
            if (_linkVerified) return _aiSessions == 0 ? SetupState.NoAiApp : SetupState.Linked;
            // D-094: never NoAiApp or Linked, whatever the hub's count: VaM is not connected.
            if (_linkUpdateOnly) return SetupState.UpdateOnly;
            switch (_refusalKind)
            {
                case RefusalClosed:
                case RefusalUnproven:
                    return SetupState.Refused;
                case RefusalSkew:
                    return SetupState.Skew;
                default:
                    return SetupState.NoHub;
            }
        }

        /// <summary>Once per frame (Update): follow the link state and, on a committed change into a
        /// state that needs help, put the same words in VaM's message log (the VR path). Waits for
        /// SuperController: before it exists LogMessage falls back to Unity's own log, which no VaM
        /// user sees, and the one write for that state would be spent.</summary>
        void ObserveSetup()
        {
            if (SuperController.singleton == null) return;
            if (cSetupAutoOpen != null) _setupAutoOpen = cSetupAutoOpen.Value;
            _setup.AutoOpen = _setupAutoOpen;
            SetupState state = CurrentSetupState();
            if (!_setup.Observe(state, _clockMs())) return;
            SetupMessage m = MessageFor(state, _skewProtocol, HubPort, _updateStatus);
            if (m != null) SuperController.LogMessage(m.AsText());
        }

        /// <summary>The connect itself failed: nothing listens, whatever an earlier peer did.</summary>
        void NoteConnectFailed()
        {
            _refusalKind = RefusalNone;
            _skewProtocol = null;
            _linkAttempted = true;
            _checking = false;
        }

        void NoteRefusal(HubTrust trust, bool untrusted)
        {
            if (!untrusted) _refusalKind = RefusalClosed;
            else if (trust.SkewedProtocol != null)
            {
                _skewProtocol = trust.SkewedProtocol;
                _refusalKind = RefusalSkew;
            }
            else _refusalKind = RefusalUnproven;
            _linkAttempted = true;
            _checking = false;
        }

        void NoteLinkEnded()
        {
            _linkVerified = false;
            _aiSessions = -1;
            _updateStatus = null;  // 1.2 spec B2: the next hub has offered no controls yet
            _linkUpdateOnly = false;  // D-094: the next link has said nothing yet
            _link = null;             // and the send guard waits for the next link
        }

        /// <summary>One frame from the hub: judge it, and keep what the setup screen needs. A count
        /// is believed only from a hub that has proved itself (before that, any frame but a valid
        /// ack drops the link).</summary>
        internal FrameAction HandleHubFrame(HubTrust trust, Frame frame)
        {
            FrameAction action = trust.Judge(frame);
            if (action == FrameAction.DropLink) return action;
            if (trust.Verified && !_linkVerified)
            {
                _linkVerified = true;
                _refusalKind = RefusalNone;
                _skewProtocol = null;
                _linkAttempted = true;
                _checking = false;
            }
            if (trust.UpdateOnly && !_linkUpdateOnly) NoteUpdateOnlyLink(trust);
            if (frame.Type == FrameType.Heartbeat && trust.Proven)
            {
                NoteHubStatus(frame.Payload);
                NoteUpdateStatus(frame.Payload);  // update channel, spec 7.4.2
            }
            return action;
        }

        /// <summary>D-094: the hub proved itself on another protocol and linked us for updates
        /// only. Said once in the log (fixed words and checked versions only); the setup screen
        /// follows from the state.</summary>
        void NoteUpdateOnlyLink(HubTrust trust)
        {
            _skewProtocol = trust.HubProtocol;
            _hubVersion = trust.HubVersion;
            _refusalKind = RefusalNone;
            _linkUpdateOnly = true;
            _linkAttempted = true;
            _checking = false;
            Log("linked for updates only: the VaM MCP server speaks protocol "
                + (trust.HubProtocol ?? "(unknown)") + ", this plugin speaks " + ProtocolVersion
                + "; VaM is not connected, but can still take updates");
        }

        /// <summary>The screen for a state. The update-only one also says what the hub's version
        /// and its last heartbeat allow (restart VaM; Update offered; Check now drawn).</summary>
        SetupMessage MessageFor(SetupState state, string skew, int port, UpdateStatus status)
        {
            if (state != SetupState.UpdateOnly) return SetupText.For(state, skew, ProtocolVersion, port);
            return SetupText.ForUpdateOnly(skew, ProtocolVersion, _hubVersion, PluginVersion,
                UpdateOnlyRestartFinishes(status), UpdateOnlyOffersUpdate(status), status != null);
        }

        /// <summary>Spec F3: the hub reports the plugin update staged, or installed and waiting
        /// for VaM ("applied", Round 1), as news about another build, so restarting VaM finishes
        /// it. Nothing else says "restart".</summary>
        internal static bool UpdateOnlyRestartFinishes(UpdateStatus status)
        {
            return status != null && status.News && (ReferenceEquals(status.State, UpdateText.Staged)
                || ReferenceEquals(status.State, UpdateText.Applied));
        }

        /// <summary>Spec F3 on the update-only link: Update is offered when the news offers it
        /// (CanUpdate: news about another build, "available" or "restarting"), in either version
        /// order -- the hub brings the plugin forward, or updates itself, or says how. Version
        /// order alone offers nothing (Round 1): with no news the hub has no release to apply
        /// and answers up_to_date, so the screen points to Check now instead. The same rule as
        /// the attached link's button; never without the controls (D-092, Review Focus 4), and
        /// never beside staged or applied (restart VaM instead).</summary>
        internal static bool UpdateOnlyOffersUpdate(UpdateStatus status)
        {
            return status != null && status.CanUpdate;
        }

        void NoteHubStatus(SimpleJSON.JSONNode payload)
        {
            if (payload == null) return;
            string raw = payload["aiSessions"].Value;
            int n;
            if (string.IsNullOrEmpty(raw) || !int.TryParse(raw, out n) || n < 0) return;
            _aiSessions = n;
        }

        /// <summary>"Check again": retry now, from the shortest delay.</summary>
        internal void CheckAgain()
        {
            _checking = true;
            ResetReconnectDelay();
            _retryNow.Set();
        }

        /// <summary>The wait between attempts. Cut short by "Check again" (which already reset the
        /// delay, so it is not doubled after one) or by shutdown.</summary>
        //: The wait itself; true when "Check again" (or shutdown) woke it. A field so a test can
        //: land a "Check again" in the window after the wait.
        Func<int, bool> _retryWait;

        void WaitBeforeRetry()
        {
            if (_retryWait == null) _retryWait = delegate(int ms) { return _retryNow.WaitOne(ms); };
            int resets = _delayResets;
            int waited = _reconnectDelayMs;
            if (_retryWait(waited)) return;
            // Doubling, capped. The cap matters more than the curve: an unattended VaM left open
            // overnight should cost a handful of attempts an hour, not thousands. Skipped when the
            // delay was reset during the wait (final review 2026-11-18): the reset is the newer
            // word, and doubling over it lost a "Check again".
            lock (_delayLock)
            {
                if (resets == _delayResets)
                    _reconnectDelayMs = Math.Min(MaxReconnectMs, waited * 2);
            }
        }

        readonly object _delayLock = new object();
        //: Counts resets, so the doubling can tell one happened during its wait.
        int _delayResets;

        /// <summary>Back to the shortest delay ("Check again", or a link that proved itself).</summary>
        void ResetReconnectDelay()
        {
            lock (_delayLock)
            {
                _reconnectDelayMs = BaseReconnectMs;
                _delayResets++;
            }
        }

        /// <summary>The connect failed outright. Whatever a previous peer refused us for, "waiting
        /// for the hub" is the true state now: clearing the refusal stops it outliving its peer.</summary>
        void AfterConnectFailure(string message)
        {
            _linkRefusal = null;
            NoteConnectFailed();  // spec 9b
            LogConnectionFailure(message);
        }

        void CopyToClipboard(string text)
        {
            try { _setClipboard(text); }
            catch (Exception e) { Log("could not copy to the clipboard: " + e.Message); }
        }

        //: The status line's title per LIVE state, cached apart from the panel's message (which
        //: follows the held state), so neither rebuilds every OnGUI call.
        //: Keyed on everything the text says (final review 2026-11-18): keyed on the state alone, a
        //: second skewed hub kept the first one's protocol on screen.
        string _liveTitle;
        SetupState _liveTitleState = SetupState.Unknown;
        string _liveTitleSkew;
        int _liveTitlePort;

        string SetupTitleFor(SetupState state)
        {
            string skew = _skewProtocol;
            int port = HubPort;
            if (_liveTitle == null || _liveTitleState != state || _liveTitleSkew != skew
                || _liveTitlePort != port)
            {
                // The title does not depend on the update-only facts, only on the state.
                SetupMessage m = SetupText.For(state, skew, ProtocolVersion, port);
                _liveTitle = m != null ? SetupMessage.BadgePrefix + m.Title : null;
                _liveTitleState = state;
                _liveTitleSkew = skew;
                _liveTitlePort = port;
            }
            return _liveTitle;
        }

        SetupMessage SetupMessageFor(SetupState state)
        {
            string skew = _skewProtocol;
            int port = HubPort;
            // D-094: the update-only screen also follows the hub's version and what the last
            // heartbeat allows. From what OnGUI read on Layout (_guiUpdate), so both passes draw
            // the same message; compared, not rebuilt, every call.
            UpdateStatus status = _guiUpdate;
            string hubVersion = _hubVersion;
            bool restart = UpdateOnlyRestartFinishes(status);
            bool offered = UpdateOnlyOffersUpdate(status);
            bool canCheck = status != null;
            if (_shownMessage == null || _shownMessageState != state || _shownMessageSkew != skew
                || _shownMessagePort != port || (state == SetupState.UpdateOnly
                    && (_shownMessageHubVersion != hubVersion || _shownMessageRestart != restart
                        || _shownMessageOffered != offered || _shownMessageCanCheck != canCheck)))
            {
                _shownMessage = MessageFor(state, skew, port, status);
                _shownMessageState = state;
                _shownMessageSkew = skew;
                _shownMessagePort = port;
                _shownMessageHubVersion = hubVersion;
                _shownMessageRestart = restart;
                _shownMessageOffered = offered;
                _shownMessageCanCheck = canCheck;
            }
            return _shownMessage;
        }

        SetupMessage _requestedMessage;
        SetupState _requestedMessageState = SetupState.Unknown;

        //: The asked-for screen in a state that needs no help, built once per state.
        SetupMessage RequestedMessageFor(SetupState state)
        {
            if (_requestedMessage == null || _requestedMessageState != state)
            {
                _requestedMessage = SetupText.OnRequest(state);
                _requestedMessageState = state;
            }
            return _requestedMessage;
        }

        //: The status line, built only when what it says changes.
        string _lineText;
        int _lineKind = -1;
        string _lineSource;
        int _lineDelayS = -1;

        string StatusLineFor(SetupState live)
        {
            // Spec 9b: in a state that needs help, the line is that state's short title -- the long
            // refusal sentence ran off a 2560 px screen (live 2026-11-18). It follows the LIVE state:
            // only the panel waits out the hold. For a refusal the hub's actual reason is in VaM's log
            // (LogThrottled), and the line says so.
            string title = SetupPanel.NeedsHelp(live) ? SetupTitleFor(live) : null;
            // P4-14 state 3: a hub that REFUSED us is a different problem from a hub that is not
            // running, and "waiting for the hub" sends a user to look for the wrong thing. The
            // refusal text replaces the wait text rather than joining it -- one line, and the more
            // specific fact wins.
            string refusal = _linkRefusal;
            int delayS = _reconnectDelayMs / 1000;
            int kind;
            string source;
            if (title != null)
            {
                kind = live == SetupState.Refused || live == SetupState.Skew ? 1 : 0;
                source = title;
            }
            else if (refusal != null)
            {
                kind = 2;
                source = refusal;
            }
            else
            {
                kind = 3;
                source = null;
            }
            if (_lineText != null && kind == _lineKind && ReferenceEquals(source, _lineSource)
                && (kind != 3 || delayS == _lineDelayS))
                return _lineText;
            if (kind == 0) _lineText = title;
            else if (kind == 1) _lineText = title + " (details in VaM's log)";
            else if (kind == 2) _lineText = "VaM MCP: " + refusal + " (see VaM's log)";
            else _lineText = "VaM MCP: Connecting (checking every " + delayS + "s)";
            _lineKind = kind;
            _lineSource = source;
            _lineDelayS = delayS;
            return _lineText;
        }

        //: Redesign 2026-12-04 (owner, live: "the panel with the transparent background"): the default
        //: box is see-through, so text over a busy scene was hard to read. Both the panel and the badge
        //: now sit on an OPAQUE dark fill; light text, and no colour carries meaning.
        //: Fully opaque: at 0.97 VaM's own menus still showed through, live (2026-12-04).
        internal static readonly Color PanelFill = new Color(0.09f, 0.09f, 0.11f, 1f);
        internal static readonly Color CodeFill = new Color(0.17f, 0.17f, 0.20f, 1f);
        static readonly Color TextColour = new Color(0.93f, 0.93f, 0.93f, 1f);
        //: A fixed id: IMGUI keys a window's position and focus on it.
        const int SetupWindowId = 0x564D4350;  // "VMCP"
        internal const string DetailsLabel = "Details";
        internal const string PanelHeading = "VaM MCP";

        Texture2D _panelFill, _codeFill;
        GUIStyle _windowStyle, _headingStyle, _codeStyle, _badgeStyle;
        //: The text area's height (review of D-084, C1: IMGUI lays a scroll view with only a
        //: MaxHeight out at most 32 px tall, so the window opened as a one-line strip). Measured
        //: once per message, width and screen height.
        GUILayoutOption[] _scrollOptions;
        SetupMessage _measuredMessage;
        float _measuredWidth;
        int _measuredScreenHeight;
        //: Whether the previous OnGUI call drew the window: a window newly shown is brought to
        //: the front, over F1's (review of D-084, M9).
        bool _panelShown, _panelShownBefore;
        GUI.WindowFunction _drawPanelContent;
        SetupMessage _panelMessage;
        //: Where the panel is; the user can drag it (by its heading). Kept across opens.
        Rect _panelRect;
        //: The badge's width, measured once per text (it is cached by reference).
        string _badgeMeasured;
        float _badgeTextWidth;

        static Texture2D Fill(Color c)
        {
            var t = new Texture2D(1, 1, TextureFormat.RGBA32, false);
            t.SetPixel(0, 0, c);
            t.Apply();
            return t;
        }

        /// <summary>Font sizes follow the screen height, so the text reads at 1080p and at 4K.</summary>
        void EnsureSetupStyles()
        {
            int fs = Math.Max(14, Screen.height / 54);
            if (fs == _styleFs && _textStyle != null) return;
            _styleFs = fs;
            if (_panelFill == null) _panelFill = Fill(PanelFill);
            if (_codeFill == null) _codeFill = Fill(CodeFill);
            _textStyle = new GUIStyle(GUI.skin.label);
            _textStyle.fontSize = fs;
            _textStyle.wordWrap = true;
            _textStyle.normal.textColor = TextColour;
            _titleStyle = new GUIStyle(_textStyle);
            _titleStyle.fontSize = fs + fs / 3;
            _titleStyle.fontStyle = FontStyle.Bold;
            _headingStyle = new GUIStyle(_textStyle);
            _headingStyle.fontSize = Math.Max(12, fs * 3 / 4);
            _headingStyle.wordWrap = false;
            _codeStyle = new GUIStyle(_textStyle);
            _codeStyle.normal.background = _codeFill;
            _codeStyle.padding = new RectOffset(fs / 2, fs / 2, fs / 3, fs / 3);
            _buttonStyle = new GUIStyle(GUI.skin.button);
            _buttonStyle.fontSize = fs;
            _windowStyle = new GUIStyle();
            _windowStyle.normal.background = _panelFill;
            _windowStyle.padding = new RectOffset(fs, fs, fs * 2 / 3, fs);
            _statusStyle = new GUIStyle(GUI.skin.label);
            _statusStyle.fontSize = Math.Max(12, fs * 3 / 4);
            _statusStyle.wordWrap = false;
            _statusStyle.clipping = TextClipping.Clip;  // a clamped line stays inside its fill
            _statusStyle.normal.textColor = TextColour;
            _statusButtonStyle = new GUIStyle(GUI.skin.button);
            _statusButtonStyle.fontSize = _statusStyle.fontSize;
            _badgeStyle = new GUIStyle();
            _badgeStyle.normal.background = _panelFill;
            _copyOptions = new[] { GUILayout.Width(fs * 5f) };
            _measuredMessage = null;
            _badgeMeasured = null;
        }

        /// <summary>The panel: a window the user can drag by its heading, on an opaque fill, as tall
        /// as its text (up to a scroll limit). On the left at 12% of the height, clear of VaM's own
        /// menus in the middle. Reading order: heading, headline, what is wrong, numbered steps (each
        /// command on its own line with Copy), then the actions -- Check again on the left when it can
        /// help, Close on the right. A window also stacks properly against the F1 settings window.</summary>
        void DrawSetupPanel(SetupMessage m)
        {
            EnsureSetupStyles();
            float width = Math.Min(Screen.width - 32f, _styleFs * 36f);
            if (_panelRect.width != width)
                _panelRect = new Rect(_panelRect.width == 0f ? 16f : _panelRect.x,
                    _panelRect.width == 0f ? Screen.height * 0.12f : _panelRect.y, width, 0f);
            // Kept on screen after a resolution change or a drag past the edge.
            _panelRect.x = Mathf.Clamp(_panelRect.x, 0f, Math.Max(0f, Screen.width - width));
            float tall = Math.Max(4f * _styleFs, _panelRect.height);
            _panelRect.y = Mathf.Clamp(_panelRect.y, 0f, Math.Max(0f, Screen.height - tall));
            _panelMessage = m;
            if (_drawPanelContent == null) _drawPanelContent = DrawPanelContent;
            // Built once per width, like the styles: OnGUI runs several times a frame. (GUILayout.Window
            // itself still allocates two small objects per call, only while the window is open: accepted.)
            if (_panelOptions == null || _panelOptionsWidth != width)
            {
                _panelOptions = new[] { GUILayout.Width(width) };
                _panelOptionsWidth = width;
            }
            MeasurePanel(m, width);
            _panelRect = GUILayout.Window(SetupWindowId, _panelRect, _drawPanelContent, "", _windowStyle,
                _panelOptions);
            if (!_panelShownBefore) GUI.BringWindowToFront(SetupWindowId);
            KeepClickOffVam(_panelRect);
            _panelShown = true;
        }

        GUILayoutOption[] _panelOptions;
        float _panelOptionsWidth;

        /// <summary>The text area's height: the message's own height at this width (as the labels
        /// will wrap it), up to 60% of the screen, past which it scrolls. Only when the message, the
        /// width or the screen height changes.</summary>
        void MeasurePanel(SetupMessage m, float width)
        {
            if (ReferenceEquals(m, _measuredMessage) && width == _measuredWidth
                && Screen.height == _measuredScreenHeight && _scrollOptions != null)
                return;
            int fs = _styleFs;
            // Inside the window's padding, less room for a scrollbar: measuring a little narrow
            // errs taller, never into a scrollbar the text did not need.
            float inner = Math.Max(fs * 4f, width - _windowStyle.padding.horizontal - fs * 1.5f);
            float codeWidth = Math.Max(fs * 4f, inner - fs * 5f - fs);
            float h = Tall(_titleStyle, m.Title, inner) + fs * 0.5f + Tall(_textStyle, m.Body, inner);
            for (int i = 0; i < m.Steps.Count; i++)
            {
                SetupStep step = m.Steps[i];
                h += fs * 0.6f + Tall(_textStyle, step.Numbered, inner);
                if (step.Copy != null)
                    h += Math.Max(Tall(_codeStyle, step.Copy, codeWidth), Tall(_buttonStyle, "Copy", fs * 5f));
            }
            h += fs * 0.5f;
            _scrollOptions = new[] { GUILayout.Height(Math.Min(h, Screen.height * 0.6f)) };
            _measuredMessage = m;
            _measuredWidth = width;
            _measuredScreenHeight = Screen.height;
        }

        /// <summary>IMGUI does not stop VaM's own UI from seeing the same click, so a click on Close
        /// also clicked whatever VaM showed under it (live, 2026-12-04: a Scene Browser thumbnail, and
        /// VaM loaded that scene). While the mouse is over our window or badge, reset input for the frame,
        /// as Configuration Manager (F1) does from its OnGUI. `rect` is in GUI space (top-left origin);
        /// Input's mouse is bottom-left.</summary>
        static void KeepClickOffVam(Rect rect)
        {
            // Only while a button is down or let go, or the wheel turns: a reset on mere hover also
            // dropped VaM's held keys (WASD) and wheel zoom whenever the mouse rested here (review,
            // 2026-12-04), and with the badge on Always that is the top-left corner all evening.
            if (!MouseBusy()) return;
            Vector3 m = Input.mousePosition;
            if (rect.Contains(new Vector2(m.x, Screen.height - m.y))) Input.ResetInputAxes();
        }

        static bool MouseBusy()
        {
            for (int b = 0; b < 3; b++)
                if (Input.GetMouseButton(b) || Input.GetMouseButtonUp(b)) return true;
            return Input.mouseScrollDelta.y != 0f || Input.mouseScrollDelta.x != 0f;
        }

        static float Tall(GUIStyle style, string text, float width)
        {
            return style.CalcHeight(new GUIContent(text), width) + style.margin.vertical;
        }

        void DrawPanelContent(int id)
        {
            SetupMessage m = _panelMessage;
            if (m == null) return;
            int fs = _styleFs;
            GUILayout.Label(PanelHeading, _headingStyle, NoOptions);
            GUILayout.Space(fs * 0.25f);
            _setupScroll = GUILayout.BeginScrollView(_setupScroll, _scrollOptions);
            GUILayout.Label(m.Title, _titleStyle, NoOptions);
            GUILayout.Space(fs * 0.5f);
            GUILayout.Label(m.Body, _textStyle, NoOptions);
            for (int i = 0; i < m.Steps.Count; i++)
            {
                SetupStep step = m.Steps[i];
                GUILayout.Space(fs * 0.6f);
                GUILayout.Label(step.Numbered, _textStyle, NoOptions);
                if (step.Copy == null) continue;
                GUILayout.BeginHorizontal(NoOptions);
                GUILayout.Label(step.Copy, _codeStyle, NoOptions);
                if (GUILayout.Button("Copy", _buttonStyle, _copyOptions)) CopyToClipboard(step.Copy);
                GUILayout.EndHorizontal();
            }
            GUILayout.EndScrollView();
            // 1.2 spec B1: the Update section, from a linked hub that offers the controls (no
            // capability, nothing drawn: a 1.0-1.1 hub cannot answer a press).
            if (_guiUpdate != null)
            {
                GUILayout.Space(fs * 0.75f);
                DrawUpdateSection(false);
            }
            GUILayout.Space(fs * 0.75f);
            GUILayout.BeginHorizontal(NoOptions);
            if (m.CanRetry)
            {
                if (_guiChecking) GUILayout.Label("Checking...", _textStyle, NoOptions);
                else if (GUILayout.Button("Check again", _buttonStyle, NoOptions)) CheckAgain();
            }
            GUILayout.FlexibleSpace();
            if (GUILayout.Button("Close", _buttonStyle, NoOptions)) _setup.Close();
            GUILayout.EndHorizontal();
            // Dragged by its heading strip, so a click on the text or a button stays a click.
            GUI.DragWindow(new Rect(0f, 0f, 10000f, fs * 1.6f));
        }

        /// <summary>The badge: one line on the same opaque fill, top-left -- the state in a few words
        /// and, in a state that needs help (panel closed), a Details button that reopens the panel.
        /// Never drawn while the panel is (the panel says the same, and more).</summary>
        void DrawSetupStatusLine(string text, bool offerReopen)
        {
            EnsureSetupStyles();
            float h = _statusStyle.fontSize * 1.6f;
            float pad = _statusStyle.fontSize * 0.5f;
            // TOP-left. It used to be bottom-left, and the live screenshots (2026-11-18) showed why
            // that cannot work: VaM's own bar ("Use F1 Key", "Toggle UI") sits there, and once a
            // scene is loaded its full toolbar (VPB, Play/Edit Mode, the icon grid) takes ~15% of
            // the height -- both drew over the line. Nothing was drawn in this strip in the live check
            // (StatusLineTop says what was looked at).
            float top = Screen.height * StatusLineTop;
            if (!ReferenceEquals(_badgeMeasured, text))
            {
                _badgeTextWidth = _statusStyle.CalcSize(new GUIContent(text)).x;
                _badgeMeasured = text;
            }
            float buttonW = offerReopen ? _statusStyle.fontSize * 5f : 0f;
            float textW = Math.Min(_badgeTextWidth, Screen.width - 16f - 3f * pad - buttonW);
            float boxW = pad + textW + pad + (offerReopen ? buttonW + pad : 0f);
            var fill = new Rect(8f, top, boxW, h + pad);
            GUI.Box(fill, "", _badgeStyle);
            KeepClickOffVam(fill);
            GUI.Label(new Rect(8f + pad, top + pad * 0.5f, textW, h), text, _statusStyle);
            if (offerReopen
                && GUI.Button(new Rect(8f + 2f * pad + textW, top + pad * 0.5f, buttonW, h),
                    DetailsLabel, _statusButtonStyle))
                _setup.Reopen();
        }
    }
}
