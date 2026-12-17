// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp in-VaM BepInEx component: dials OUT to the hub (D-017), speaks the length-framed wire protocol
// (WireCodec.cs / mirrors src/vam_mcp/wire.py), marshals each hub REQUEST onto VaM's Unity main thread, and
// answers with a RESPONSE frame. Mono-2.0/.NET-3.5 safe. This is the CORE half of P1-06 (ping.ready +
// get/set round-trip); auth (P1-07), the full op set, and checkpoint/restore layer on later. Keep ASCII.
//
// Threading: ONE background connection thread owns the socket READ side + heartbeats (read-timeout driven).
// A hub REQUEST is enqueued (Queue + lock) and drained by Pump() on the Unity main thread from Update(); the
// main thread runs the dispatch (VaM reflection) and WRITES the response frame under _writeLock (full-duplex,
// writes serialized). No per-request blocking on the connection thread, so reads/heartbeats stay responsive.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net.Sockets;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using BepInEx;
using BepInEx.Configuration;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    // The version literal is read back by release_check and the update check; PluginVersion
    // (UpdateNotice.cs) repeats it for the loaded marker, and a test pins the two equal.
    [BepInPlugin("vam.mcp.bridge", "VaM MCP", "1.2.0")]
    public partial class VamMcpBridge : BaseUnityPlugin
    {
        const string ProtocolVersion = "1";

        ConfigEntry<bool> cEnabled;
        //: `bridge / enabled` is off: nothing dials, so the setup screen has nothing to say.
        bool _disabled;
        ConfigEntry<int> cPort;
        ConfigEntry<string> cToken;
        ConfigEntry<int> cHeartbeatMs;
        ConfigEntry<int> cMaxOpsPerFrame;
        ConfigEntry<int> cStallMs;
        ConfigEntry<bool> cAllowUnregisterPackage;

        /// <summary>
        /// P3-25: is the delayed-fire `unregister_package` TEST FIXTURE scheduled?
        /// </summary>
        /// <remarks>
        /// Default FALSE and never an MCP tool. It breaks VaM's package index on purpose, to stage
        /// the mid-hold catalog drop `wear_item`'s retry exists for.
        /// <para>
        /// A PLAIN FIELD MIRRORING THE CONFIG, not the ConfigEntry itself. The offline compile gate
        /// caught the first version: BepInEx's real <c>ConfigEntry&lt;T&gt;</c> has no public
        /// one-argument constructor -- only our stub does -- so a property that built one compiled
        /// in tests and would have failed to build for VaM. The consequence to know: the value is
        /// read ONCE at Awake, so editing the config file needs a VaM restart to take effect.
        /// </para>
        /// </remarks>
        internal bool AllowUnregisterPackage { get; set; }

        volatile bool _running;
        Thread _thread;
        // Declared as `Stream`, not `NetworkStream`: this handle is only ever null-checked and
        // Close()d (the read/write paths use the local from RunConnection), so the narrower type bought
        // nothing and made the link state untestable -- a NetworkStream cannot be constructed without a
        // socket, and the P4-14 indicator's whole contract is "drawn only while this is null".
        Stream _stream;
        //: D-094: the current link -- its stream AND its trust, as ONE reference -- the send
        //: guard's one source. Registered before the link's first frame is read, so the guard
        //: holds from the moment the trust accepts an update-only ack (Round 1). One reference,
        //: read once, so Send writes only to the stream of the trust it judged by: never a proven
        //: old link's verdict on a new connection's socket (security wave B round 2). Null
        //: between links.
        volatile HubLink _link;
        readonly object _writeLock = new object();
        readonly object _queueLock = new object();
        readonly Queue<Frame> _requests = new Queue<Frame>();

        // Readiness gate: VaM scene load is ~60s + freezes; isLoading flips false ~7s before the tail
        // settles, so require N settle frames after the LAST onSceneLoaded event before declaring ready.
        // P1-07: where the hub provisions the link token. MUST match the hub's
        // `paths.hub_store_dir` + `auth.BRIDGE_INFO_NAME` -- two clocks, so a test reads the Python
        // side and compares rather than trusting these to stay in step.
        const string BridgeInfoDir = "claude_mcp";
        const string BridgeInfoFile = "bridge_info.json";

        const int SettleFrames = 20;

        // P4-14 state 1. Reconnect pacing. 2s is kept as the FIRST delay because a hub that is
        // starting up alongside VaM should be picked up promptly; the cap is what stops an unattended
        // instance retrying thousands of times an hour.
        const int BaseReconnectMs = 2000;
        const int MaxReconnectMs = 30000;
        //: How long an IDENTICAL connection error stays quiet. 60s against a 2-30s retry means a
        //: handful of lines an hour instead of ~1800, while a CHANGED message still prints at once.
        const int ConnectErrorCooldownMs = 60000;

        // volatile: "Check again" (spec 9b) resets it from the main thread.
        volatile int _reconnectDelayMs = BaseReconnectMs;
        string _lastConnectError;
        int _lastConnectErrorLogMs = -ConnectErrorCooldownMs;
        int _suppressedConnectErrors;
        //: The clock the throttle reads. Injectable for the same reason the hub's token store takes its
        //: `now` as a parameter: a cooldown whose expiry cannot be moved is a cooldown no test can
        //: exercise without sleeping a minute. Production always uses Environment.TickCount.
        Func<int> _clockMs = delegate { return Environment.TickCount; };

        // P4-14 state 3. What the in-game indicator says while the link is down. "Waiting" is right
        // for a hub that is not there; it is WRONG for a hub that answered and refused us, which is
        // what skew and a token mismatch both look like from here. Set on the connection thread and
        // read by OnGUI on the main one -- a lone string reference, so `volatile` (no tearing) is the
        // whole synchronisation this needs.
        volatile string _linkRefusal;

        // P3-31. `ready` is NOT the same as "the atom set is final". MEASURED on a cold instance
        // (docs/evidence/p3-30-uid-timing-2026-07-28.json): VaM renames the scene's Person atom
        // about a second AFTER the settle gate passes -- `Person` -> `Girl` on
        // MeshedVR/default.json -- with the atom COUNT unchanged throughout, so it is a rename and
        // not content arriving. An agent that resolves a uid the moment `load_scene` returns
        // therefore holds a handle that dies almost immediately.
        //
        // Waited out as a STABILITY condition rather than a longer fixed delay, because a fixed
        // frame count is a magic number a slower machine defeats, while "the uid set stopped
        // changing" adapts to whatever the machine actually does.
        const int UidStableSamples = 2;   // consecutive identical readings that count as settled
        const int UidSampleFrames = 30;   // ~0.5s apart at 60fps
        bool _subscribed;
        int _lastLoadFrame = -100000;

        // Readiness DIAGNOSTICS (2026-08-07). `Ready()` refuses while a scene is uncommitted, for a
        // live-confirmed reason (see its note). What it could not tell apart is a scene load whose
        // name has yet to commit from a VaM that has simply never loaded anything -- the ordinary
        // no-scene launch -- and it treated both as "not ready", permanently, for the second.
        // Whether `isLoading` is a usable distinguisher is a question about VaM's startup that no
        // amount of reading settles, so these two record it and `ping` reports them.
        bool _sawLoading;
        int _loadsCompleted;

        //: A load is UNDERWAY and has not committed. Set when a frame observes `isLoading`, and also
        //: when WE start a load (a request whose flag no frame happened to catch is still a load).
        //: CLEARED when one completes -- deliberately not a permanent latch: VaM's own "New Scene"
        //: empties `LoadedSceneName` again, and a latch would leave `ready` stuck false for the rest
        //: of the session, which is the very bug being fixed, one step later.
        bool _loadPending;
        //: A merge-load this bridge started has not finished (see OnSceneLoaded).
        bool _mergePending;

        void Awake()
        {
            // Owner's settings audit (2026-12-04): every setting but the setup screen's is HIDDEN from
            // the F1 window (BridgeSettings.cs says why for each). They stay in the .cfg file, where
            // `vam-mcp configure` writes token and port and support can read them. There is no host
            // setting: the hub listens on this machine only (HubHost).
            cEnabled = BindRetrying(() => Config.Bind("bridge", "enabled", true, HiddenSetting(
                "Off: this plugin loads but never connects to VaM MCP. Read when VaM starts.")));
            cPort = BindRetrying(() => Config.Bind("bridge", "port", 8760, HiddenSetting(
                "The port the VaM MCP server listens on. `vam-mcp configure --port` sets it here and "
                + "in the server together; changing it only here breaks the link.")));
            cToken = BindRetrying(() => Config.Bind("bridge", "token", "", HiddenSetting(
                "Proves to the VaM MCP server that this is your VaM. Written by VaM MCP setup; keep "
                + "it private. Blank until setup runs.")));
            cHeartbeatMs = BindRetrying(() => Config.Bind("bridge", "heartbeatMs", 5000, HiddenSetting(
                "How often (ms) the link checks that the server is still there. Leave as is.")));
            cMaxOpsPerFrame = BindRetrying(() => Config.Bind("bridge", "maxOpsPerFrame", 8, HiddenSetting(
                "How many requests are handled per frame (at least 1). Leave as is.")));
            // Its own section, because "testing" is what it is: a fixture that deliberately breaks
            // VaM's package index so `wear_item`'s drop-retry can be exercised (P3-25). Off unless
            // an operator turns it on, and never reachable as an MCP tool.
            cAllowUnregisterPackage = BindRetrying(() => Config.Bind("testing", "allowUnregisterPackage", false,
                HiddenSetting("Developer test switch. Leave it off: it removes a package from VaM's "
                + "index on purpose and can break the open scene.")));
            AllowUnregisterPackage = cAllowUnregisterPackage.Value;
            // P2-10: a stall cannot be interrupted, only reported.
            cStallMs = BindRetrying(() => Config.Bind("bridge", "stallMs", 10000, HiddenSetting(
                "A plugin tool that holds VaM up for longer than this (ms) is reported as a stall, and "
                + "that plugin's tools are blocked. Leave as is.")));
            BindSetupConfig();  // spec 9b
            // Update channel (spec 7.2): this build loaded. Before the `enabled` check: a
            // disabled bridge still loaded, and the hub must not read that as "did not load".
            WriteLoadedMarker();

            if (!cEnabled.Value)
            {
                _disabled = true;
                Logger.LogInfo("[vam-mcp] disabled");
                return;
            }
            _running = true;
            _thread = new Thread(ConnectionLoop) { IsBackground = true, Name = "vam-mcp-conn" };
            _thread.Start();
            Logger.LogInfo("[vam-mcp] dialing " + HubHost + ":" + cPort.Value);
        }

        //: How many times a config Bind is tried before Awake gives up (see BindRetrying).
        internal const int ConfigBindAttempts = 5;

        //: The pause between config Bind tries: long enough for a scan's lock to clear, and bounded
        //: (ConfigBindAttempts - 1 pauses per Bind) because Awake runs on Unity's main thread.
        internal const int ConfigBindPauseMs = 100;

        /// <summary>Live 2026-11-18: BepInEx's ConfigFile.Bind SAVES the config file, and a transient
        /// lock on it (a scan, an indexer -- nothing of ours held it) threw "Sharing violation" out of
        /// Awake, which killed the whole bridge for that VaM session with nothing in-game to say so.
        /// BepInEx 5's Bind registers the entry BEFORE it saves (checked against v5-lts
        /// ConfigFile.cs), so asking again returns that entry without another save; a sharing
        /// violation fails at open, before the file is truncated.
        /// <para>Only an IOException is retried: an UnauthorizedAccessException (which a pending delete
        /// can also raise) is a permissions problem a retry will not fix, so it fails at once. A lock
        /// that never clears still fails, loudly. NOT covered: ConfigFile's own constructor reads the
        /// file (Reload) before Awake runs, so a lock at that moment still stops the plugin.</para>
        /// </summary>
        internal static T BindRetrying<T>(Func<T> bind, Action<int> pause = null)
        {
            if (pause == null) pause = Thread.Sleep;
            for (int attempt = 1; ; attempt++)
            {
                try { return bind(); }
                catch (IOException)
                {
                    if (attempt >= ConfigBindAttempts) throw;
                    pause(ConfigBindPauseMs);
                }
            }
        }

        void OnDestroy()
        {
            _running = false;
            // Spec frame-stats: "whatever ended the run" gives the segment hooks back -- a teardown too.
            try { FramesStop("bridge-shutdown"); } catch (Exception) { }
            // Unity does not reliably Dispose an abandoned coroutine's iterator, so a capture parked on
            // a yield at teardown may never run its finally -- leaving the hub to time out with no
            // diagnosis, the exact failure the deferred-reply path exists to prevent. Answer them here
            // instead of relying on that. Best-effort: the socket may already be gone, but clearing the
            // lane and logging still beats a silent hang.
            try { DrainPendingCaptures("plugin shutting down"); }
            catch (Exception) { }
            // P6-07: the loop that expires markers dies with the plugin, so nothing else would.
            try { ClearMarkers(); }
            catch (Exception) { }
            try { if (_stream != null) _stream.Close(); }
            catch (Exception) { }
            _retryNow.Set();  // spec 9b: a retry sleep would otherwise hold the thread up to 30s
        }

        /// <summary>What each frame OBSERVES about VaM, separate from what it DOES with the op
        /// queue. Split out so a test can drive the observation without `Pump()`, whose transport
        /// state does not exist in the unit tier -- and so the two concerns stay independently
        /// readable.</summary>
        void ObserveFrame()
        {
            if (!_subscribed && SuperController.singleton != null)
            {
                SuperController.singleton.onSceneLoadedHandlers += OnSceneLoaded;
                SuperController.singleton.onAtomRemovedHandlers += OnAtomRemoved;
                _subscribed = true;
                // VaM BECOMING AVAILABLE is the zero point for settling when nothing will ever
                // load. Without it the never-loaded branch of Ready() would pass on the very first
                // frame SuperController exists -- reporting ready during startup, which is the
                // failure the settle window exists to prevent. `framesSinceLastLoad` still reports
                // -1 while no load has COMPLETED, so this cannot masquerade as one in the
                // diagnostics.
                _lastLoadFrame = Time.frameCount;
            }
            // Latched here rather than read on demand: `isLoading` is TRUE only during the load, so a
            // ping that arrives afterwards can never see that one happened.
            if (SuperController.singleton != null && SuperController.singleton.isLoading)
            {
                _sawLoading = true;    // diagnostics: has a load EVER started this session
                if (!_loadPending) BumpSceneGeneration();   // G-034: a load STARTED
                _loadPending = true;   // the gate: one is underway RIGHT NOW
            }
        }

        void Update()
        {
            ObserveFrame();
            ObserveSetup();  // spec 9b
            ObserveUpdateNotice();  // update channel, spec 7.4.2
            TickRuntimeClock();
            TickFrames();    // spec 2026-11-20 frame-stats: one sample per rendered frame
            Pump();
        }

        // P4-14 state 1: the in-game half of "nothing surfaces when the hub is absent".
        //
        // SHOWN ONLY WHILE DISCONNECTED, and that is a correctness requirement rather than restraint.
        // A third-party OnGUI overlay is NOT hidden by our own `includeUi=false` capture path (only
        // VaM's own HUD is), so an always-on indicator would be burned into every screenshot this
        // project takes -- the golden baseline, P3-20's frame diffs, every image an agent is asked to
        // judge. Restricting it to the disconnected state makes that impossible by construction: a
        // screenshot is taken THROUGH the bridge, so if the label is up, nothing can be asking for one.
        // `_captureBusy` is checked too, as belt-and-braces for the window where a capture is in
        // flight as the link drops.
        //
        // Spec 9b keeps that rule with ONE exception: linked to a hub that says no AI app is attached.
        // Nothing can be asking for a screenshot then either -- the request would come from an AI app
        // -- and `_captureBusy` still covers a capture in flight.
        void OnGUI()
        {
            _panelShownBefore = _panelShown;
            _panelShown = false;
            _updateShownBefore = _updateShown;
            _updateShown = false;
            if (_captureBusy || _disabled) return;
            // READ ONCE, ON LAYOUT (final review 2026-11-18). IMGUI calls this for Layout and then
            // for each event, and GUILayout needs the same controls in both. The link state and
            // `_checking` are written by the connection thread, so reading them live let one flip
            // between the passes. Unity sends a Layout before every other event, so a change shows
            // on the next pass.
            Event e = Event.current;
            if (e == null || e.type == EventType.Layout)
            {
                _guiLive = CurrentSetupState();
                _guiLinked = _stream != null;
                _guiChecking = _checking;
                ReadUpdateForGui();  // 1.2 spec B: the update controls, read on Layout too
                // An AI app attaching ends a request made before it did (final review 2026-12-04):
                // the held state still says "needs help" for HoldMs, and the request kept that
                // panel up into the app's first screenshots. A request made while already linked
                // and fine is past this edge, so it stays.
                bool wasFine = _guiLinkedFine;
                _guiLinkedFine = _guiLinked && !SetupPanel.NeedsHelp(_guiLive);
                if (_guiLinkedFine && !wasFine) _setup.EndRequest();
            }
            // The LIVE state decides whether anything is drawn; the committed one (held for
            // SetupPanel.HoldMs) decides what the panel says. So an AI app attaching clears the
            // screen at once -- its first screenshot is clean -- while a momentary state still
            // cannot pop the panel.
            // The one more exception: the user ASKED for the screen (the F1 row's button). A capture
            // still hides it (`_captureBusy` above).
            SetupState live = _guiLive;
            bool linkedFine = _guiLinkedFine;
            if (linkedFine && !_setup.Requested) return;
            SetupState state = _setup.State;
            bool help = SetupPanel.NeedsHelp(state);
            SetupMessage panel = null;
            if (_setup.IsOpen && help)
                panel = SetupMessageFor(state);
            else if (_setup.IsOpen && _setup.Requested)
                // Asked for before the hold committed a state: say what is true NOW.
                panel = SetupPanel.NeedsHelp(live) ? SetupMessageFor(live) : RequestedMessageFor(live);
            if (panel != null)
            {
                // The panel says everything the badge would (redesign 2026-12-04): one at a time.
                DrawSetupPanel(panel);
                return;
            }
            // 1.2 spec B4: the compact update panel, only while linked with no AI app attached.
            // The LIVE state, like the panel above: an app attaching hides it at once. Never during
            // a capture (`_captureBusy`, above). Today an attached app already returned above
            // (linked and fine), and every unlinked state has no update status, so no sweep can
            // kill this `live` check (setup-screen.json leaves it out); it is kept so a future
            // path past that return cannot put the panel into an AI app's screenshots.
            if (_guiUpdatePanel && live == SetupState.NoAiApp) DrawUpdatePanel();
            // Linked and fine, panel asked for: no badge (it would say "waiting"). Unreachable today
            // (a request always opens the panel, drawn and returned above), so no sweep can kill it;
            // kept so a future path that leaves the panel closed cannot put a badge on a working link.
            if (linkedFine) return;
            // F1's Status badge setting: Always, With Menu, Off.
            if (!BadgeAllowed()) return;
            // Spec 9b: the way back to a panel the user closed.
            DrawSetupStatusLine(StatusLineFor(live), help && !_setup.IsOpen);
        }

        void OnSceneLoaded()
        {
            _lastLoadFrame = Time.frameCount;
            _loadsCompleted++;
            _loadPending = false;
            BumpSceneGeneration();   // G-034: an undo recorded before this load is stale
            InvalidateSessionHostCache();
            _meshSnapshots.Clear();   // every atom they belonged to is gone (or pooled)
            // They marked points in the scene that just went away -- unless it was OUR merge, which
            // keeps the open scene (review 2026-11-18); an atom removed meanwhile already took its
            // markers with it (OnAtomRemoved).
            if (!_mergePending) ClearMarkers();
            _mergePending = false;
        }

        // VaM POOLS removed atoms (a Person, live 2026-11-16): the next add of that type can return
        // the SAME object under the same uid, so a snapshot's owner cannot tell a new atom from the
        // removed one. Removal is the event that ends a snapshot's life.
        void OnAtomRemoved(Atom atom)
        {
            CountRemoval(atom);
            DropMeshSnapshotsOf(atom);
            DropMarkersOf(atom);
        }

        // P1-06b (LIVE-CONFIRMED 2026-07-21): settle-frames alone flip ready TRUE mid-load -- before
        // the scene is committed -- and a mutation applied in that window is SILENTLY REVERTED when
        // the load completes (a set_param read back correctly, then the finishing load restored the
        // scene's own value). So a committed scene (non-empty LoadedSceneName) is REQUIRED too. A
        // scene launched via the command line has no name until it commits, which is exactly the
        // window we must exclude.
        bool Ready()
        {
            var sc = SuperController.singleton;
            if (sc == null || sc.isLoading) return false;
            if (string.IsNullOrEmpty(sc.LoadedSceneName))
            {
                // TWO STATES LOOK IDENTICAL HERE and they need opposite answers:
                //   * a load whose name has yet to COMMIT -- the P1-06b window above, where a
                //     mutation is silently reverted when the load finishes. Must NOT be ready.
                //   * a VaM that has simply never loaded anything -- an ordinary no-scene launch,
                //     idle and perfectly drivable. Must BE ready, and until 2026-08-07 never was:
                //     `ready` stayed false forever and the hub refused to do anything at all.
                //
                // `_sawLoading` separates them, and that is MEASURED, not assumed: a no-scene VaM
                // polled every 2s for 180s never once set `isLoading` (docs/evidence/
                // p4-23-readiness-2026-08-07.json), while a real load sets it and then commits a
                // name. So a load UNDERWAY, with no name yet, IS the uncommitted window.
                if (_loadPending) return false;
            }
            return Time.frameCount - _lastLoadFrame > SettleFrames;
        }

        // --- connection thread (socket read + heartbeats) ---------------------------------------

        // P4-14 state 1. MEASURED before it was changed: with no hub running, this loop retried every
        // 2s forever and logged EVERY failure -- 20 identical
        // "connection error: No connection could be made because the target machine actively refused
        // it." lines in one live log, about 30 a minute, indefinitely. VaM was otherwise unharmed, but
        // the log filled with one repeated sentence and NOTHING surfaced in-game, so a user who had
        // installed the plugin and not started the hub had no signal at all.
        //
        // Three changes, and the first two are separate on purpose: how OFTEN we retry and how often
        // we SAY SO are different questions. Backing off alone would still log every attempt; throttling
        // alone would still hammer the socket.
        void ConnectionLoop()
        {
            while (_running)
            {
                try
                {
                    // Reset the delay only for a link that was actually TRUSTED. A hub that worked
                    // once is worth retrying promptly, and holding a 30s delay after a hub restart
                    // would make a working setup feel broken -- but a peer that refused our handshake,
                    // or never proved itself, will refuse the next attempt for the same reason, and
                    // treating that as a success (P4-14 state 3) restarted the 2s hammering the
                    // backoff exists to stop.
                    NoteConnectionEnded(RunConnection());
                }
                catch (Exception e)
                {
                    // The connect itself failed, so nothing is listening (AfterConnectFailure).
                    AfterConnectFailure(e.Message);
                }
                if (!_running) break;
                WaitBeforeRetry();  // spec 9b: "Check again" can cut it short
            }
        }

        /// <summary>Pacing after one connection attempt ENDED. Split out so "only a link that was
        /// TRUSTED earns a reset" is provable without a socket -- that rule is the whole of the P4-14
        /// state-3 pacing change, and a rule checked only by reading the source is the state-1 mistake
        /// repeated.</summary>
        void NoteConnectionEnded(bool verified)
        {
            if (verified) ResetReconnectDelay();
        }

        // First failure LOUD, then quiet -- and quiet is not silent. A repeat within the cooldown is
        // counted, and the next line that does print says how many it stands for, so the log stays
        // both readable and honest about what it left out.
        //
        // A CHANGED message always prints, whatever the cooldown: "refused" turning into
        // "host unreachable" is new information, and suppressing it to keep a promise about volume
        // would be the wrong trade.
        void LogConnectionFailure(string message)
        {
            LogThrottled("connection error: " + message);
        }

        /// <summary>The throttle itself, shared with the link-refusal lines (P4-14 state 3) so a hub
        /// that refuses us every 2s does not fill the log any more than a hub that is not there.</summary>
        void LogThrottled(string message)
        {
            int now = _clockMs();
            bool changed = message != _lastConnectError;
            bool cooled = now - _lastConnectErrorLogMs >= ConnectErrorCooldownMs;
            if (!changed && !cooled)
            {
                _suppressedConnectErrors++;
                return;
            }
            string suffix = _suppressedConnectErrors > 0
                ? " (+" + _suppressedConnectErrors + " identical since the last line)"
                : "";
            Log(message + suffix
                + (changed ? "" : " -- retrying every " + (_reconnectDelayMs / 1000) + "s"));
            _lastConnectError = message;
            _lastConnectErrorLogMs = now;
            _suppressedConnectErrors = 0;
        }

        internal enum ReadTimeoutAction { Heartbeat, Wait, DropLink }

        //: Final review 2026-11-18: how long a peer may sit on our handshake. Our hub answers at
        //: once; two read timeouts cover a long heartbeat setting.
        const int MinAckDeadlineMs = 10000;

        internal static int AckDeadlineMs(int heartbeatMs)
        {
            return Math.Max(MinAckDeadlineMs, 2 * heartbeatMs);
        }

        /// <summary>A read timed out. A proven hub gets a heartbeat. An UNPROVEN peer gets nothing
        /// (a heartbeat carries runtime status, and nothing is told to a peer that has not proved
        /// itself), and is dropped once it has sat on the handshake past the deadline -- otherwise a
        /// silent peer held the link, and the setup screen's "Checking...", forever.</summary>
        internal static ReadTimeoutAction OnReadTimeout(bool verified, int elapsedMs, int heartbeatMs)
        {
            if (verified) return ReadTimeoutAction.Heartbeat;
            return elapsedMs > AckDeadlineMs(heartbeatMs)
                ? ReadTimeoutAction.DropLink
                : ReadTimeoutAction.Wait;
        }

        /// <summary>Reads one link until it closes, the bridge stops, or the peer is untrusted
        /// (returned). Split from RunConnection so it runs against a fake stream (final review
        /// 2026-11-18): the ack deadline was unit-tested only as a pure function.</summary>
        internal bool ReadLink(Stream stream, HubTrust trust, int heartbeatMs)
        {
            BeginLink(trust, stream);  // before any frame: the guard holds once an ack is accepted
            var reader = new FrameReader();
            var buf = new byte[65536];
            bool untrusted = false;
            int connectedAt = _clockMs();
            while (_running && !untrusted)
            {
                int n;
                try { n = stream.Read(buf, 0, buf.Length); }
                catch (IOException)
                {
                    // This tick is ALSO the stall watchdog: it runs on this thread, so it still
                    // fires while the main thread is wedged in a plugin.
                    CheckForStall();
                    ReadTimeoutAction next = OnReadTimeout(
                        trust.Proven, _clockMs() - connectedAt, heartbeatMs);
                    if (next == ReadTimeoutAction.Heartbeat) SendHeartbeat();
                    else if (next == ReadTimeoutAction.DropLink) untrusted = true;
                    continue;
                }
                if (n <= 0) break; // peer closed
                foreach (var frame in reader.Feed(buf, n))
                {
                    bool updateOnlyBefore = trust.UpdateOnly;
                    // Judge, plus what the setup screen keeps (spec 9b: verified, the count).
                    FrameAction action = HandleHubFrame(trust, frame);
                    if (action == FrameAction.DropLink)
                    {
                        untrusted = true;
                        break;
                    }
                    if (action == FrameAction.Dispatch)
                        lock (_queueLock) { _requests.Enqueue(frame); }
                    // D-094: a heartbeat AT ONCE on the update-only ack, not at the first read
                    // timeout. The hub lets a peer's update-only record go only once the peer has
                    // said something (`VamClient.peer_spoke`), because a 1.0-1.1 bridge hangs up on
                    // that ack without a word; a 1.2 bridge that waited would look like one. The
                    // attached link keeps the 1.1 timing.
                    if (!updateOnlyBefore && trust.UpdateOnly) SendHeartbeat();
                    // response/event/heartbeat from the hub: no VaM-side dispatch.
                }
                // A peer that keeps sending bytes never times a read out, so the deadline is checked
                // here too: dripping part of a frame must not hold an unproven link open.
                if (!untrusted && OnReadTimeout(trust.Proven, _clockMs() - connectedAt, heartbeatMs)
                        == ReadTimeoutAction.DropLink)
                    untrusted = true;
            }
            return untrusted;
        }

        /// <summary>Runs one connection to completion. Returns whether the hub ever PROVED itself,
        /// which is what the reconnect pacing treats as a success.</summary>
        bool RunConnection()
        {
            using (var client = new TcpClient())
            try
            {
                client.Connect(HubHost, cPort.Value);
                var stream = client.GetStream();
                stream.ReadTimeout = Math.Max(1000, cHeartbeatMs.Value);
                // A BLOCKING write with no timeout is a main-thread freeze waiting to happen:
                // Send() takes _writeLock from BOTH threads, so if the hub is slow to drain and the
                // connection thread wedges inside Write(), Pump()'s own Send() blocks on that lock
                // and the whole GAME stops -- via a path the stall watchdog cannot even see, since
                // no plugin call is in flight. Responses can now reach 2 MiB (sweep budget), so this
                // is reachable, not theoretical. A finite timeout turns a hang into a throw that the
                // existing try/catch around Send() already handles (VaM-engineer re-review MAJOR-2).
                stream.WriteTimeout = Math.Max(2000, cHeartbeatMs.Value);
                _stream = stream;
                // P1-33: the nonce we just challenged the hub with. Until it answers with a proof
                // over THIS nonce, nothing it sends is dispatched.
                // The token is read ONCE and handed to both halves: the hub mints a fresh one per
                // start, so two reads could straddle a rewrite of bridge_info.json and leave us
                // expecting an ack over a token we did not prove with -- dropping a good link.
                string token = HandshakeToken();
                var trust = new HubTrust(token, SendHandshake(stream, token));
                Log("connected");
                _linkRefusal = null;

                bool untrusted = ReadLink(stream, trust, cHeartbeatMs.Value);
                return AfterLink(trust, untrusted);
            }
            finally
            {
                // ALWAYS clear the handle, including when the read loop THREW -- a heartbeat write
                // failing on a hub that died mid-link is the ordinary way out of here, not an
                // exotic one. Found in review: with the clear on the normal path only, an
                // exception left `_stream` pointing at a disposed stream, which reads as CONNECTED
                // everywhere it is checked -- so the P4-14 indicator silently stopped appearing for
                // the rest of the session after the first mid-link failure, and `Send` would try to
                // write to a dead socket instead of returning early.
                EndLink();
            }
        }

        /// <summary>A link's read loop ended. A hub that never proved itself is reported as a
        /// refusal; one that did, on either link (D-094: the update-only link is no refusal), is
        /// what the reconnect pacing treats as a success.</summary>
        bool AfterLink(HubTrust trust, bool untrusted)
        {
            if (!trust.Proven) ReportRefusal(trust, untrusted);
            return trust.Proven;
        }

        // P4-14 state 3: WHAT THE PLUGIN SAYS WHEN THE HUB WILL NOT LINK, and why one of these three
        // messages is specific while the other two are not.
        //
        // MEASURED, NOT ASSUMED (see docs/evidence/p4-14-state3-*.json): real protocol skew never
        // reaches the ack at all. The hub verifies OUR handshake first (`auth.verify_handshake` ->
        // "protocol mismatch"), and `net._accept_handshake` then raises `HandshakeRejected` and CLOSES
        // -- without sending a frame. So the honest VaM-side symptom of skew is "the hub accepted the
        // TCP connection, took our handshake and hung up", which is ALSO what a token mismatch looks
        // like from here: the plugin cannot tell those two apart, and a message that named only one
        // would be a guess dressed as a diagnosis. Hence one line naming BOTH, plus a pointer to the
        // hub's own log, which does know which it was.
        //
        // THE SKEW-SPECIFIC LINE IS FOR AN ACK THAT PARSES AND DIFFERS, and it is the one place a
        // version can be named honestly. It is reachable by any peer -- and is therefore NOT dead code
        // in the "a check that cannot fail" sense (the live driver fires it over a real socket) --
        // but with today's hub it is a FUTURE/lenient-hub path, not the one an ordinary skewed install
        // will hit. Recorded as such rather than sold as the fix.
        //
        // WHY NAMING THE VERSION HANDS AN IMPOSTOR NOTHING. The vague line exists so a local impostor
        // cannot learn whether it failed on role, protocol or proof. The skew line is a pure function
        // of (a) a field the PEER CHOSE and (b) `ProtocolVersion`, a public constant readable from the
        // shipped DLL and the repo -- so a peer that triggers it learns only what it already sent and
        // what it could already read. Crucially the vague line still covers the entire
        // role-ok-and-protocol-ok space, which is where proof discrimination would live, and the
        // ACTION is identical in all three cases: the link drops. Nothing here weakens the gate.
        void ReportRefusal(HubTrust trust, bool untrusted)
        {
            NoteRefusal(trust, untrusted);  // spec 9b: the setup screen's state
            string refusal;
            if (!untrusted)
            {
                // The peer closed (or we shut down) before any frame proved anything.
                if (!_running) return;
                refusal = "the VaM MCP server took our handshake and closed the link -- it refused "
                    + "us. Usual causes: the server and this plugin come from different VaM MCP "
                    + "releases, or their link tokens differ. Install both from the same VaM MCP "
                    + "release. The server's own log names which it was.";
            }
            else if (trust.SkewedProtocol != null)
            {
                refusal = "the VaM MCP server speaks protocol " + trust.SkewedProtocol + ", this "
                    + "plugin speaks " + ProtocolVersion + " -- update VaM MCP so both come from the "
                    + "same release.";
            }
            else
            {
                // Deliberately says nothing about WHY. A local impostor reading VaM's log should not
                // learn whether it failed on role, protocol or proof.
                refusal = "the server did not prove itself; dropping link";
            }
            _linkRefusal = refusal;
            LogThrottled(refusal);
        }

        /// <summary>
        /// P1-07's zero-copy-paste half, plugin side. The hub mints a token per start and writes it
        /// to `<vam_root>/claude_mcp/bridge_info.json`; reading it here is what removes the manual
        /// paste into this plugin's BepInEx config.
        ///
        /// PREFERRED, NOT REQUIRED. The BepInEx `token` remains the fallback, so an install that
        /// never ran `vam-mcp configure` -- or a hub started without knowing the VaM root -- keeps
        /// working exactly as before. Any failure to read is silent BY DESIGN: the file is an
        /// optimisation, and a missing one is the ordinary case, not an error worth a log line on
        /// every connect attempt.
        /// </summary>
        string BridgeInfoToken()
        {
            try
            {
                string path = Path.Combine(
                    Path.Combine(VamRoot(), BridgeInfoDir), BridgeInfoFile);
                if (!File.Exists(path)) return null;
                JSONNode doc = JSON.Parse(File.ReadAllText(path));
                if (doc == null) return null;
                string value = doc["token"].Value;
                return string.IsNullOrEmpty(value) ? null : value;
            }
            catch (Exception) { return null; }
        }

        /// <summary>Provisioned token first, config token second. Extracted so the CHOICE is
        /// testable rather than only assertable by reading the source.</summary>
        string HandshakeToken()
        {
            string provisioned = BridgeInfoToken();
            return provisioned != null ? provisioned : (cToken != null ? cToken.Value : "");
        }

        /// <summary>Source of nonce entropy. Held STATIC because a per-connection instance buys
        /// nothing and construction is not free; it is thread-safe for GetBytes.</summary>
        static readonly RandomNumberGenerator Rng = RandomNumberGenerator.Create();

        static readonly DateTime UnixEpoch = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc);

        static string ToHex(byte[] bytes)
        {
            var sb = new StringBuilder(bytes.Length * 2);
            for (int i = 0; i < bytes.Length; i++)
                sb.Append(bytes[i].ToString("x2", CultureInfo.InvariantCulture));
            return sb.ToString();
        }

        /// <summary>
        /// A fresh per-connection nonce. The hub enforces SINGLE USE and rejects a repeat, so this
        /// must never be seeded from the clock or a counter -- a duplicate is a refused connection,
        /// not merely weak crypto.
        /// </summary>
        internal static string FreshNonce()
        {
            var bytes = new byte[16];
            Rng.GetBytes(bytes);
            return ToHex(bytes);
        }

        /// <summary>
        /// Unix seconds exactly as the hub parses them (`float(ts)`, compared against its own clock
        /// inside a skew window). InvariantCulture is LOAD-BEARING: on a locale that formats a
        /// comma decimal separator, `float()` raises and EVERY connection is rejected -- a failure
        /// that would appear only on other people's machines.
        /// </summary>
        internal static string UnixTimestamp()
        {
            return (DateTime.UtcNow - UnixEpoch).TotalSeconds.ToString(
                "F3", CultureInfo.InvariantCulture);
        }

        /// <summary>
        /// `HMAC-SHA256(token, challenge)` as LOWERCASE hex -- byte-for-byte what Python's
        /// `hmac.new(...).hexdigest()` emits, because the hub compares with `compare_digest`, which
        /// is case-sensitive. Pinned by a cross-language vector in the C# and Python test suites.
        /// </summary>
        internal static string ProveToken(string token, string challenge)
        {
            using (var mac = new HMACSHA256(Encoding.UTF8.GetBytes(token == null ? "" : token)))
            {
                return ToHex(mac.ComputeHash(Encoding.UTF8.GetBytes(challenge == null ? "" : challenge)));
            }
        }

        /// <summary>
        /// The handshake payload: PROOF OVER CHALLENGE, so THE TOKEN NEVER CROSSES THE WIRE.
        ///
        /// The hub's `HandshakeVerifier` accepts nothing else: a payload with no proof is refused
        /// with "no valid credential (proof required)", and a `token` in it is never read. (P1-07(d),
        /// 2026-07-28: the plugin once sent the token itself, and the hub refused every dial-in.)
        ///
        /// Split out from <see cref="SendHandshake"/> so the payload can be asserted directly --
        /// in particular the ABSENCE of `token`, which is the security property and is therefore
        /// checked against the SERIALISED frame, not a key lookup that would return a default node.
        /// </summary>
        internal static JSONClass BuildHandshake(string token, string nonce, string ts)
        {
            return BuildHandshake(token, nonce, ts, ProtocolVersion);
        }

        /// <summary>The same, on `protocol`: the frozen update-only fixtures' bridge speaks another
        /// one (tests/fixtures/update_only/subset.json, D-094).</summary>
        internal static JSONClass BuildHandshake(string token, string nonce, string ts, string protocol)
        {
            var p = new JSONClass();
            p["protocol"] = protocol;
            p["role"] = "vam";
            p["nonce"] = nonce;
            p["ts"] = ts;
            p["proof"] = ProveToken(token, nonce + "." + ts);
            return p;
        }

        /// <summary>What the connection thread should do with a frame that just arrived.</summary>
        internal enum FrameAction
        {
            Dispatch,
            Ignore,
            DropLink,
        }

        /// <summary>
        /// P1-33: the OTHER half of mutual auth. The hub proves it knows the token by returning
        /// `HMAC-SHA256(token, ourNonce)` over the nonce WE just minted, which is what makes the
        /// proof unreplayable -- we pick the challenge, so a recording of an earlier session is
        /// worthless.
        ///
        /// WHY THIS IS A GATE AND NOT A CHECK. The plugin DIALS OUT to 127.0.0.1:8760, so whoever
        /// holds that port receives the connection. An impostor cannot learn the token (our proof is
        /// one-way) and so can never produce a valid ack -- but it does not need one if it can simply
        /// SKIP the ack and start sending requests. So this refuses to dispatch ANYTHING until the
        /// ack verifies, and treats a hub that talks before proving itself as hostile. Verifying an
        /// ack we happen to receive, while still obeying a hub that sends none, would be the partial
        /// control that is worse than no control at all.
        ///
        /// FAIL-CLOSED against any peer that sends no ack: this drops the link. Silently trusting
        /// an unproven peer is the trade this task exists to refuse.
        /// </summary>
        internal sealed class HubTrust
        {
            readonly string _token;
            readonly string _nonce;
            //: The protocol this bridge speaks. Always ProtocolVersion in the plugin; the frozen
            //: update-only fixtures (tests/fixtures/update_only/) play a bridge on another one.
            readonly string _ourProtocol;
            //: Both written on the read thread and read by the main thread's send guard (Proven,
            //: through the link Send read), so both volatile: the guard must never act on a stale
            //: verdict (final review M7).
            volatile bool _verified;
            volatile bool _updateOnly;
            string _skewedProtocol;
            string _hubProtocol;
            string _hubVersion;

            internal HubTrust(string token, string nonce) : this(token, nonce, ProtocolVersion) { }

            internal HubTrust(string token, string nonce, string ourProtocol)
            {
                _token = token;
                _nonce = nonce;
                _ourProtocol = ourProtocol;
            }

            /// <summary>The hub proved itself on OUR protocol: the attached link, whose requests
            /// are dispatched.</summary>
            internal bool Verified { get { return _verified; } }

            /// <summary>D-094: the hub proved itself on ANOTHER protocol and said `updateOnly`. The
            /// link stays up for the update controls alone: nothing it sends is ever dispatched,
            /// and this bridge sends it only heartbeats and `update_requested`.</summary>
            internal bool UpdateOnly { get { return _updateOnly; } }

            /// <summary>The hub proved the token, on either link: it is told our heartbeat.</summary>
            internal bool Proven { get { return _verified || _updateOnly; } }

            /// <summary>The update-only hub's protocol, only when it looks like a version (it is
            /// shown in VaM); null otherwise.</summary>
            internal string HubProtocol { get { return _hubProtocol; } }

            /// <summary>The update-only hub's `hubVersion` (spec F3), only when it looks like a
            /// release version; null otherwise. Never echoed unless it passed that gate.</summary>
            internal string HubVersion { get { return _hubVersion; } }

            //: The longest `hubVersion` believed: the same bound as `latestRelease`.
            const int MaxHubVersionChars = MaxReleaseChars;

            /// <summary>P4-14 state 3. The protocol version an ack CLAIMED, but only when it looked
            /// like a version AND differed from ours. Null in every other case -- an absent, empty or
            /// garbage field leaves this null, so a probing peer gets the vague message.</summary>
            internal string SkewedProtocol { get { return _skewedProtocol; } }

            /// <summary>An upper bound on the version text so an attacker-controlled field cannot
            /// grow a log line. Generous next to "1".</summary>
            const int MaxProtocolChars = 8;

            /// <summary>
            /// Does this look like one of OUR wire-protocol versions? Digits and interior dots only.
            /// This is the sanitisation half of the skew message as much as the recognition half: it
            /// is the reason a peer cannot get arbitrary text -- newlines, escape sequences, anything
            /// instruction-shaped -- into VaM's log through the one field we echo.
            /// </summary>
            internal static bool LooksLikeProtocolVersion(string value)
            {
                // The same gate the update notice uses for a release version (UpdateNotice.cs).
                return LooksLikeVersion(value, MaxProtocolChars);
            }

            /// <summary>Records skew from an ack we are about to REJECT anyway. Called only on the
            /// reject path, so it can never turn a bad ack into a trusted one.</summary>
            void NoteSkew(JSONNode payload)
            {
                if (payload == null) return;
                // A peer that does not even claim to be the hub is not a skewed hub; stay vague.
                if (payload["role"].Value != "hub") return;
                string claimed = payload["protocol"].Value;
                if (!LooksLikeProtocolVersion(claimed)) return;
                if (claimed == _ourProtocol) return; // matched: the failure was elsewhere
                _skewedProtocol = claimed;
            }

            /// <summary>Constant-time equality. A byte-by-byte early exit would leak the expected
            /// proof to a local impostor one character at a time, which is exactly enough to forge
            /// the ack this method exists to demand.</summary>
            internal static bool FixedTimeEquals(string a, string b)
            {
                if (a == null || b == null) return false;
                if (a.Length != b.Length) return false;
                int diff = 0;
                for (int i = 0; i < a.Length; i++) diff |= a[i] ^ b[i];
                return diff == 0;
            }

            internal enum AckKind { Invalid, Linked, UpdateOnly }

            /// <summary>What an ack proves. D-094: role, proof, THEN protocol, so `updateOnly` is
            /// read only from an ack that has already proved token knowledge over OUR nonce. An
            /// unproven ack is Invalid whatever it says, exactly as in 1.1.</summary>
            internal AckKind ReadAck(JSONNode payload)
            {
                if (payload == null) return AckKind.Invalid;
                if (payload["role"].Value != "hub") return AckKind.Invalid;
                string proof = payload["proof"].Value;
                // SimpleJSON hands back a default node for a MISSING key, so an absent proof arrives
                // here as "" rather than null -- rejected explicitly, not left to the compare.
                if (string.IsNullOrEmpty(proof)) return AckKind.Invalid;
                if (!FixedTimeEquals(ProveToken(_token, _nonce), proof)) return AckKind.Invalid;
                // Our protocol: the 1.1 link, whatever else the ack says (a 1.1 bridge ignores the
                // extra keys too, and a hub sends updateOnly only on another protocol).
                if (payload["protocol"].Value == _ourProtocol) return AckKind.Linked;
                // Another protocol: `updateOnly` as the text "true", or it is today's Skew. VaM's
                // SimpleJSON keeps a JSON true as that text and has no bool node, so it cannot tell
                // it from the JSON string "true": both count. The proof above, over our nonce, is
                // what makes that safe (security wave B, M6).
                return payload["updateOnly"].Value == "true" ? AckKind.UpdateOnly : AckKind.Invalid;
            }

            /// <summary>True only for an ack that proves token knowledge over OUR nonce, on OUR
            /// protocol: the attached link.</summary>
            internal bool AckIsValid(JSONNode payload)
            {
                return ReadAck(payload) == AckKind.Linked;
            }

            internal FrameAction Judge(Frame frame)
            {
                if (frame == null) return FrameAction.DropLink;
                if (_updateOnly)
                {
                    // D-094: nothing is dispatched on this link, ever -- a request included, and a
                    // later ack never upgrades it to the attached link.
                    return FrameAction.Ignore;
                }
                if (!_verified)
                {
                    // Anything other than a valid ack, FIRST, from a peer that has not proved itself.
                    if (frame.Type != FrameType.Handshake) return FrameAction.DropLink;
                    AckKind kind = ReadAck(frame.Payload);
                    if (kind == AckKind.UpdateOnly)
                    {
                        string protocol = frame.Payload["protocol"].Value;
                        _hubProtocol = LooksLikeProtocolVersion(protocol) ? protocol : null;
                        string version = frame.Payload["hubVersion"].Value;
                        _hubVersion = LooksLikeVersion(version, MaxHubVersionChars) ? version : null;
                        _updateOnly = true;
                        return FrameAction.Ignore;
                    }
                    if (kind != AckKind.Linked)
                    {
                        NoteSkew(frame.Payload);
                        return FrameAction.DropLink;
                    }
                    _verified = true;
                    return FrameAction.Ignore;
                }
                if (frame.Type == FrameType.Request) return FrameAction.Dispatch;
                return FrameAction.Ignore; // response/event/heartbeat: no VaM-side dispatch.
            }
        }

        /// <summary>Sends the handshake and returns the nonce it challenged the hub with, which the
        /// caller needs to verify the ack. Returned rather than stored in a field so the pairing is
        /// per-connection by construction and cannot go stale across a reconnect.
        ///
        /// Written by the connection thread straight to THIS connection's stream, not through
        /// Send: it is the one frame that goes out before the hub proves anything, and only the
        /// thread that opened the connection knows which stream it belongs to (wave B round 2).
        /// </summary>
        string SendHandshake(Stream stream, string token)
        {
            string nonce = FreshNonce();
            WriteFrame(stream, new Frame(
                FrameType.Handshake,
                null,
                BuildHandshake(token, nonce, UnixTimestamp())));
            return nonce;
        }

        /// <summary>D-094: what the update-only link may carry from this side (the frozen subset,
        /// tests/fixtures/update_only/subset.json): a heartbeat, or an `update_requested` event.</summary>
        internal static bool UpdateOnlyMaySend(Frame frame)
        {
            if (frame == null) return false;
            if (frame.Type == FrameType.Heartbeat) return true;
            return frame.Type == FrameType.Event && frame.Payload["event"].Value == UpdateRequestedEvent;
        }

        /// <summary>This link -- its stream with its trust -- is what Send follows (D-094). The
        /// read loop registers it before it reads the link's first frame, so it is in place
        /// before an ack is accepted.</summary>
        void BeginLink(HubTrust trust, Stream stream)
        {
            _link = new HubLink(stream, trust);
        }

        /// <summary>A link's stream and the trust that judges what may be written to it, fixed
        /// together for the link's life. Immutable: a Send that read it holds a consistent
        /// pair however the link ends meanwhile.</summary>
        internal sealed class HubLink
        {
            internal readonly Stream Stream;
            internal readonly HubTrust Trust;

            internal HubLink(Stream stream, HubTrust trust)
            {
                Stream = stream;
                Trust = trust;
            }
        }

        void SendHeartbeat()
        {
            Send(HeartbeatFrame());
        }

        // P7-05: the heartbeat carries how fast VaM is running (RuntimeClockOps.cs).
        Frame HeartbeatFrame()
        {
            return Wire.Heartbeat(RuntimeStatusPayload());
        }

        /// <summary>The link's end, as RunConnection's `finally` runs it: the connected signal
        /// (`_stream`), then the link, then the queue (M2).
        ///
        /// The ORDER OF THE FIRST TWO DOES NOT MATTER, and no test can tell it (security wave B).
        /// Send never reads `_stream`: it writes to the stream its one link reference carries, or
        /// to nothing when there is no proven link. A send racing the teardown therefore writes
        /// either to the ending link's own socket, under that link's own guard, or nowhere. The
        /// sweep mutant that flips the order was dropped as equivalent (evidence rule 5).
        /// `A_send_mid_teardown_lets_no_stale_response_through` still pins the property itself.
        /// </summary>
        void EndLink()
        {
            _stream = null;
            if (_betweenEndLinkWrites != null) _betweenEndLinkWrites();
            NoteLinkEnded();  // spec 9b: the next hub has not proved itself nor said its count
            // Security wave B, M2: the hub failed every pending call of this link with
            // VamUnavailable, so a request still queued from it must never run: the agent was
            // told it failed and may retry it (applied twice), or the next link is update-only
            // and never sees the result. An op already taken off the queue finishes; its answer
            // reaches only a proven link, which drops an unknown id.
            // Dequeue rather than Clear: Count and Dequeue are already among the plugin's recorded
            // references (bepinex/refs), Clear is not.
            lock (_queueLock) { while (_requests.Count > 0) _requests.Dequeue(); }
        }

        //: Tests only: run between Send's read of the link and its write, and between EndLink's
        //: two writes, so a test can interleave a link's end and a send at exactly those points
        //: (Round 2; wave B round 2). Null in the plugin: a null check each, no allocation.
        Action _midSend;
        Action _betweenEndLinkWrites;

        void Send(Frame frame)
        {
            // One guard on the one write path, so no caller can forget it. ONE read of the link:
            // the stream it writes to is the one whose trust it judged by, so however a link ends
            // and the next connects meanwhile, a verdict never crosses to another socket (wave B
            // round 2; before, the trust and the stream were two reads, and a proven old link's
            // trust could open the next connection's socket before that peer proved anything).
            HubLink link = _link;
            if (_midSend != null) _midSend();
            SendOn(link, frame);
        }

        /// <summary>Send, to the link given: the guard is that link's trust, and the write goes
        /// to that link's stream alone. A press names the link its controls came on (M5).</summary>
        void SendOn(HubLink link, Frame frame)
        {
            // Security wave B, M1: until the hub proves itself (no link registered yet, or its
            // trust has accepted nothing), nothing goes out -- our handshake goes by its own path
            // (SendHandshake). Whatever answered the TCP connect -- a squatter on the port in a
            // hub's restart gap -- gets no response left from the last link, no late async reply,
            // no stall report. No hub reads anything but our first frame before its ack, so
            // nothing on the wire changes.
            if (link == null || !link.Trust.Proven) return;
            // D-094: the update-only link carries our heartbeat and `update_requested`, nothing
            // else -- no response (a manifest is one), no stall or other event, no progress.
            if (link.Trust.UpdateOnly && !UpdateOnlyMaySend(frame)) return;
            WriteFrame(link.Stream, frame);
        }

        void WriteFrame(Stream stream, Frame frame)
        {
            byte[] bytes = Wire.Encode(frame);
            lock (_writeLock) { stream.Write(bytes, 0, bytes.Length); }
        }

        // --- main thread (dispatch + response write) --------------------------------------------

        void Pump()
        {
            // At least one: a cap of 0 (or less) in the .cfg used to drain nothing, leaving the link
            // up and every call hanging.
            int cap = Math.Max(1, cMaxOpsPerFrame.Value);
            for (int i = 0; i < cap; i++)
            {
                Frame req;
                lock (_queueLock) { if (_requests.Count == 0) break; req = _requests.Dequeue(); }
                JSONNode result;
                try { result = Dispatch(req.Payload, req.Id); }
                catch (Exception e) { result = Err("internal", e.Message); }
                // A multi-frame op (capture) owns its own reply and answers later over the same request
                // id, so there is nothing to send now. Reference comparison, never a value check: the
                // sentinel must be impossible to forge from wire content.
                if (ReferenceEquals(result, AsyncPending)) continue;
                RespondTo(req.Id, result);
            }
        }

        // Send is INSIDE a guard of its own: Wire.Encode THROWS when a response exceeds the 8 MiB frame
        // cap, and that throw happens here, not in Dispatch. Uncaught, it escaped Update() -- so the hub
        // got no response frame at all and simply waited out its timeout, with no diagnosis (security
        // review MAJOR). Degrade to a small error response the hub can actually read; if even that
        // fails, drop this op rather than take down the pump for every other op behind it.
        // Shared by Pump and by the deferred (coroutine) reply path, so both degrade identically.
        // `virtual` is the ONE seam the C# unit tier needs: the exactly-one-reply contract of the
        // deferred path is only observable by intercepting the reply, and _stream is null off-VaM so
        // Send would silently drop it. Overridden by the test bridge; never overridden in production.
        internal virtual void RespondTo(string requestId, JSONNode result)
        {
            try { Send(Wire.Response(requestId, result)); }
            catch (Exception e)
            {
                try { Send(Wire.Response(requestId, Err("internal", "response too large: " + e.Message))); }
                catch (Exception) { Logger.LogError("[vam-mcp] dropped response for " + requestId); }
            }
        }

        JSONNode Dispatch(JSONNode payload, string requestId)
        {
            string tool = payload["tool"].Value;
            JSONNode args = payload["arguments"];
            Op op = FindOp(tool);
            if (op != null) return op.Run(this, args, requestId);
            // G-012: the VPB tag adapter's wire ops carry their full tool names.
            JSONNode vpbTags = VpbTagDispatch(tool, args);
            if (vpbTags != null) return vpbTags;
            return Err("indeterminate", "unknown tool '" + tool + "'");
        }

        /// <summary>Matches the hub's per-client admission cap AND maxOpsPerFrame (see BatchOp).</summary>
        public const int MaxBatchOps = 8;

        static bool IsBatchable(string tool)
        {
            Op op = FindOp(tool);
            return op != null && op.Batchable;
        }

        /// <summary>
        /// P2-09: run N ops as ONE wire frame, still strictly one-at-a-time on VaM's main thread.
        ///
        /// WHY: the hub's queue awaits each op to completion, so exactly one request is ever in
        /// flight and `maxOpsPerFrame` never has more than one op to drain. `add_light_rig` pays for
        /// that with 30 sequential round trips inside a SINGLE agent call (3 lights x 1 add_atom +
        /// 8 set_param + 1 set_transform), which is latency the agent waits on directly rather than
        /// latency hidden behind model turn time.
        ///
        /// ASYNC OPS ARE REFUSED BEFORE DISPATCH, and that ordering is the whole safety argument: an
        /// async op registers a pending reply that would later answer over the BATCH's request id and
        /// corrupt this frame's reply. Refusing after the fact would be too late -- the coroutine has
        /// already started. The check below the dispatch is a BACKSTOP for an allow-list that has
        /// rotted: it can report the mistake but cannot un-start a coroutine.
        ///
        /// This does NOT relax authorization. The hub authorizes every op individually before the
        /// frame is sent (add_light_rig's per-step policy check is deliberate); a batch coalesces
        /// TRANSPORT only and must never carry one authorization covering N writes.
        /// </summary>
        JSONNode BatchOp(JSONNode args, string requestId)
        {
            // Read as a plain JSONNode the way the scene parser does: a MISSING key yields a lazy
            // node of Count 0, which lands in the same refusal as an explicitly empty array.
            JSONNode ops = args != null ? args["ops"] : null;
            if (ops == null || ops.Count == 0)
                return Err("bad_request", "a batch requires a non-empty 'ops' array");
            // Capped at one client's fair share: N ops occupy the lane for N ops' work but take a
            // single queue slot, so an uncapped batch would defeat the queue's round-robin.
            if (ops.Count > MaxBatchOps)
                return Err("bad_request", "batch of " + ops.Count + " ops exceeds the cap of "
                    + MaxBatchOps + "; split it across frames so the queue stays fair");

            var results = new JSONArray();
            int okCount = 0;
            for (int i = 0; i < ops.Count; i++)
            {
                JSONNode op = ops[i];
                string tool = op != null ? op["tool"].Value : "";
                JSONNode result;
                if (tool == "batch")
                {
                    // Nesting would make the cap meaningless and the recursion unbounded.
                    result = Err("not_batchable", "a batch cannot contain another batch");
                }
                else if (!IsBatchable(tool))
                {
                    result = Err("not_batchable", "'" + tool + "' is not batchable (it answers "
                        + "asynchronously or is not on the allow-list); send it as its own call");
                }
                else
                {
                    try { result = Dispatch(op, requestId); }
                    catch (Exception e) { result = Err("internal", e.Message); }
                    if (ReferenceEquals(result, AsyncPending))
                    {
                        // The allow-list is wrong. Say so loudly: the sub-op's coroutine is already
                        // running and will try to answer over this frame's request id.
                        result = Err("internal", "'" + tool + "' answered asynchronously inside a "
                            + "batch; the allow-list is stale and this reply may be corrupted");
                    }
                }
                // A failing op does NOT abort the rest: per-op results are the point, and the
                // caller needs to know which of the N failed, not just that something did.
                var entry = new JSONClass();
                entry["index"].AsInt = i;
                entry["tool"] = tool;
                entry["result"] = result;
                results.Add(entry);
                if (result["ok"].AsBool) okCount++;
            }

            var content = new JSONClass();
            content["count"].AsInt = ops.Count;
            content["okCount"].AsInt = okCount;
            content["ops"] = results;
            return Ok(content);
        }

        JSONNode Ping()
        {
            var content = new JSONClass();
            content["ready"].AsBool = Ready();
            content["protocol"] = ProtocolVersion;
            var sc = SuperController.singleton;
            content["scene"] = sc != null ? (sc.LoadedSceneName ?? "") : "";
            // WHY `ready` IS WHAT IT IS. A hub that says only "false" for minutes on end is
            // indistinguishable from a hung game -- measured 2026-08-07, when a perfectly healthy VaM
            // (78 fps, benchmark complete, link authenticated and answering) reported ready:false
            // forever because it was launched WITHOUT A SCENE, which is an ordinary way to start it.
            // These are the inputs to Ready(), so a caller can see WHICH clause is holding it.
            // P0-10 (audit 05 I8): the culture this thread formats and parses numbers with. VaM's
            // SimpleJSON uses the CURRENT culture for AsFloat, so a decimal-comma culture here means
            // wire floats are at risk. Reported so it can be checked on any machine.
            var culture = new JSONClass();
            CultureInfo ci = System.Threading.Thread.CurrentThread.CurrentCulture;
            culture["name"] = ci.Name ?? "";
            culture["invariant"].AsBool = string.IsNullOrEmpty(ci.Name);
            culture["decimalSeparator"] = ci.NumberFormat.NumberDecimalSeparator;
            content["culture"] = culture;
            content["isLoading"].AsBool = sc != null && sc.isLoading;
            content["sawLoadingSinceStart"].AsBool = _sawLoading;
            content["loadsCompleted"].AsInt = _loadsCompleted;
            content["framesSinceLastLoad"].AsInt =
                _loadsCompleted > 0 ? Time.frameCount - _lastLoadFrame : -1;
            // WHEN VaM LAST REBUILT ITS PACKAGE INDEX. Read straight from VaM's own public property,
            // which `FileManager.Refresh()` sets as its final act (IL-confirmed).
            //
            // This is the instrument for the one open question in P3-03/P3-06: on-demand content
            // sometimes loads and then DISAPPEARS within seconds, and the suspected cause is a
            // package refresh, which unregisters everything outside AddonPackages. A caller can now
            // read this before and after an operation and see whether a refresh landed IN THAT
            // WINDOW -- measuring the mechanism itself rather than correlating against a log banner.
            try
            {
                content["lastPackageRefreshUtc"] =
                    MVR.FileManagement.FileManager.lastPackageRefreshTime.ToUniversalTime()
                        .ToString("o", CultureInfo.InvariantCulture);
            }
            catch (Exception e)
            {
                content["lastPackageRefreshError"] = e.Message;
            }
            // P3-07: is VPB loaded, and which version? The hub registers the VPB ADAPTER provider
            // only when this says yes, which is what makes "tools appear when present, degrade
            // cleanly when absent" a fact rather than an intention.
            //
            // DETECTED BY CAPABILITY, NEVER BY CONFIG. The sibling settled this: read what is
            // actually loaded in THIS process, never VPB's own config files or install markers --
            // a config can say a thing is installed while the assembly is not there, and the
            // reverse.
            //
            // It reuses FindVpbLoaderType, whose literal "VPB.VamOnDemandLoader" lookup is ALREADY
            // in source_lint's REFLECTION_ALLOWLIST, and reads the version off the assembly name
            // (no GetMethod/GetProperty/GetField), so detection adds NO new reflective invoke and
            // the security gate is untouched. That was a design constraint, not a happy accident:
            // every new entry in that allowlist is an edit to a security gate.
            var vpb = new JSONClass();
            Type vpbLoader = null;
            try { vpbLoader = FindVpbLoaderType(); }
            catch (Exception e) { vpb["error"] = e.Message; }
            vpb["present"].AsBool = vpbLoader != null;
            if (vpbLoader != null)
            {
                try { vpb["version"] = vpbLoader.Assembly.GetName().Version.ToString(); }
                catch (Exception e) { vpb["versionError"] = e.Message; }
            }
            // G-012: the tag adapter's own capability, separate from the loader above.
            vpb["tags"] = VpbTagsReport();
            content["vpb"] = vpb;
            return Ok(content);
        }

        // P3-01 spike 3: report the GRAPHICS capabilities that decide the capture strategy.
        // AsyncGPUReadback is what makes a non-stalling capture possible, and a stalling readback in
        // VR is the difference between a usable tool and motion sickness -- so this is a
        // build-blocking gate, not a nice-to-have. VaM is Unity 2018.1.9f2, where the API exists
        // only under UnityEngine.Experimental.Rendering; the TYPE existing is necessary but NOT
        // sufficient, because support is per graphics-device. SystemInfo answers the real question.
        JSONNode GpuInfo()
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            var content = new JSONClass();
            content["graphicsDeviceType"] = SystemInfo.graphicsDeviceType.ToString();
            content["graphicsDeviceName"] = SystemInfo.graphicsDeviceName ?? "";
            content["supportsAsyncGPUReadback"].AsBool = SystemInfo.supportsAsyncGPUReadback;
            content["supportsComputeShaders"].AsBool = SystemInfo.supportsComputeShaders;
            // VR state is OBSERVABLE, so the hub never has to assume it. This decides whether a
            // view-moving op is a comfort hazard (P1-22): moving the navigationRig under a headset
            // is the case the VR gate exists for.
            content["vrActive"].AsBool = !sc.IsMonitorOnly || sc.isOVR || sc.isOpenVR;
            content["isMonitorOnly"].AsBool = sc.IsMonitorOnly;
            content["screenWidth"].AsInt = Screen.width;
            content["screenHeight"].AsInt = Screen.height;
            return Ok(content);
        }

        // P1-31: enumerate the scene's atoms. `describe_atom` can only drill into an atom you can
        // already NAME, and nothing else in the published surface lists them -- so an agent had no
        // way to discover what is in the scene at all. (The gap was found the hard way: probes
        // hardcoded "Person" while the atom was actually named "Girl", because VaM renames on load.)
        // Bounded + paginated for the same token-budget reason as describe_atom.
        JSONNode ListAtoms(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string typeFilter = (args["type"].Value ?? "").ToLowerInvariant();
            string keyword = (args["keyword"].Value ?? "").ToLowerInvariant();
            int offset = args["offset"].AsInt;
            int limit = args["limit"].AsInt;
            if (offset < 0) offset = 0;
            if (limit <= 0) limit = 100;

            var matched = new List<Atom>();
            var atoms = sc.GetAtoms();
            if (atoms != null)
            {
                foreach (var a in atoms)
                {
                    if (a == null) continue;
                    string uid = a.uid ?? "";
                    string type = a.type ?? "";
                    if (typeFilter.Length > 0 && type.ToLowerInvariant() != typeFilter) continue;
                    if (keyword.Length > 0 && !uid.ToLowerInvariant().Contains(keyword)) continue;
                    matched.Add(a);
                }
            }
            matched.Sort(delegate (Atom x, Atom y)
            {
                return string.CompareOrdinal(x.uid ?? "", y.uid ?? "");   // stable paging
            });

            var page = new JSONArray();
            for (int i = offset; i < matched.Count && i < offset + limit; i++)
            {
                var n = new JSONClass();
                var atom = matched[i];
                n["id"] = atom.uid ?? "";
                n["type"] = atom.type ?? "";
                // P3-04: WHERE the atom is. `get_param` reaches only float/bool/string, so a
                // controller's Vector3 position was unreachable -- an agent could enumerate atoms
                // and still not know where any of them were, which makes every framing/camera tool
                // a guess. (It is why a camera driver silently framed the world origin.)
                // THE POSITION AN AGENT CAN ACT ON, which is NOT the Atom GameObject's transform.
                // That transform is a CONTAINER origin; the movable body hangs off `mainController`.
                // Measured 2026-07-28: for a scene-loaded Person the two coincide (gap 2.7e-07), but
                // for a FRESHLY-ADDED Cube placed via `add_atom` they sat **3.30 metres apart** --
                // the root stays at its spawn point while the controller moves. An agent that added
                // an atom and then located it here framed empty space and captured a black frame.
                // Preferring the controller makes this agree with `add_atom` and the `transform` op
                // and changes nothing for scene-loaded atoms, where they are the same point.
                if (atom.mainController != null && atom.mainController.transform != null)
                    n["position"] = VecNode(atom.mainController.transform.position);
                else if (atom.transform != null)
                    n["position"] = VecNode(atom.transform.position);
                // For a Person the atom root sits at the FEET, so a head-height focus point has to
                // come from the head controller -- otherwise "frame this character" aims at ankles.
                var headCtrl = atom.GetStorableByID("headControl");
                if (headCtrl != null && headCtrl.transform != null)
                    n["headPosition"] = VecNode(headCtrl.transform.position);
                // WHETHER IT DRAWS. The hub's photobomber guard clears an atom only on `on` being
                // explicitly false -- and this, the only production source of an atom list, never
                // emitted the field, so that clearing path could not be reached by any real caller.
                // A guard whose PASS branch has no producer is a guard that always fails, which is
                // how false alarms start. Both fields, because they mean different things: `on` is
                // existence-and-therefore-drawing, `hidden` is only VaM's atom-LIST filter.
                n["on"].AsBool = atom.on;
                n["hidden"].AsBool = atom.hidden;
                page.Add(n);
            }
            var content = new JSONClass();
            content["items"] = page;
            content["total"].AsInt = matched.Count;
            return Ok(content);
        }

        // Bounded, paginated atom introspection (pairs with the hub's core_tools.describe_atom). With
        // no 'storable' it lists the atom's storable IDs (drill-down level 1); with 'storable' it lists
        // that storable's param/action names, narrowed by 'category' (float/bool/string/action, else
        // all) + a 'keyword' substring, sorted for stable paging, sliced by offset/limit. The hub caps
        // the page again, so a name explosion can't blow the token budget.
        JSONNode DescribeAtom(JSONNode args)
        {
            string aerr;
            var atom = ResolveAtom(args, out aerr); // honours scope=session|scene (P1-26)
            if (atom == null) return Err("item_missing", aerr);

            string storableId = args["storable"].Value;
            string category = (args["category"].Value ?? "").ToLowerInvariant();
            string keyword = (args["keyword"].Value ?? "").ToLowerInvariant();
            int offset = args["offset"].AsInt;
            int limit = args["limit"].AsInt;
            if (offset < 0) offset = 0;
            if (limit <= 0) limit = 50;

            List<string> names;
            if (!string.IsNullOrEmpty(storableId))
            {
                var st = atom.GetStorableByID(storableId);
                if (st == null)
                    return Err("item_missing", "no storable '" + storableId + "' on '" + atom.uid + "'");
                names = ParamNamesForCategory(st, category);
            }
            else
            {
                names = atom.GetStorableIDs(); // level 1: the atom's storables
            }
            if (names == null) names = new List<string>();

            var filtered = new List<string>();
            // P7-10: at the atom level, a category narrows the PARAM search only, so storable ids
            // are listed when no category was asked for (the pre-existing level-1 behaviour).
            bool atomLevel = string.IsNullOrEmpty(storableId);
            if (!atomLevel || category.Length == 0)
            {
                foreach (var n in names)
                {
                    if (n == null) continue;
                    if (keyword.Length == 0 || n.ToLowerInvariant().Contains(keyword)) filtered.Add(n);
                }
            }
            filtered.Sort(StringComparer.Ordinal); // stable order for deterministic pagination

            // P7-10: a keyword or a category at the atom level ALSO searches every storable's PARAM
            // names and returns {storable, param} pairs (finding AtomControl.freezePhysics took five
            // guesses when only storable ids were searched; a category alone used to list nothing
            // useful). An empty keyword matches every name of the category -- paging bounds it. Pairs
            // follow the storable ids, sorted, so the whole list pages deterministically.
            var pairs = new List<KeyValuePair<string, string>>();
            bool partialSearch = false, morphsPartial = false;
            bool paramSearch = atomLevel && (keyword.Length > 0 || category.Length > 0);
            // Morphs are FLOAT params on 'geometry' that resolve on demand, so only a search that can
            // include floats is partial there; a plugin may register any param lazily.
            bool floatsSearched = category.Length == 0 || category == "float";
            // It runs on VaM's MAIN thread across every storable: its cost is measured and reported
            // (searchMs), never assumed small (review of P7-10).
            long searchStart = System.Diagnostics.Stopwatch.GetTimestamp();
            if (paramSearch)
            {
                foreach (var sid in names)
                {
                    if (sid == null) continue;
                    var st = atom.GetStorableByID(sid);
                    if (st == null) continue;
                    if (sid == "geometry" && floatsSearched) { partialSearch = true; morphsPartial = true; }
                    if (sid.StartsWith("plugin#", StringComparison.Ordinal)) partialSearch = true;
                    foreach (var pn in SearchableParamNames(st, category))
                        if (pn != null && (keyword.Length == 0
                            || pn.IndexOf(keyword, StringComparison.OrdinalIgnoreCase) >= 0))
                            pairs.Add(new KeyValuePair<string, string>(sid, pn));
                }
                pairs.Sort((x, y) =>
                {
                    int c = string.CompareOrdinal(x.Key, y.Key);
                    return c != 0 ? c : string.CompareOrdinal(x.Value, y.Value);
                });
            }

            int total = filtered.Count + pairs.Count;
            var page = new JSONArray();
            for (int i = offset; i < total && i < offset + limit; i++)
            {
                if (i < filtered.Count) { page.Add(new JSONData(filtered[i])); continue; }
                var pair = pairs[i - filtered.Count];
                var item = new JSONClass();
                item["storable"] = pair.Key;
                item["param"] = pair.Value;
                page.Add(item);
            }

            var content = new JSONClass();
            content["items"] = page;
            content["total"].AsInt = total;
            if (paramSearch)
            {
                content["searchMs"] = FloatNode((float)((System.Diagnostics.Stopwatch.GetTimestamp()
                    - searchStart) * 1000.0 / System.Diagnostics.Stopwatch.Frequency));
                content["storableMatches"].AsInt = filtered.Count;
                content["paramMatches"].AsInt = pairs.Count;
            }
            // P1-27 HONESTY: this list is NOT exhaustive for two storables, and saying so beats implying
            // completeness. (a) `geometry`: a morph resolves via GetFloatJSONParam ON DEMAND and never
            // appears in GetFloatParamNames -- so a morph can be actively animated while absent here, and
            // a param-name lookup is NOT a binding check. (b) `plugin#...`: some plugins (Deeper,
            // BodyLanguage) register their params LAZILY when their UI panel builds, so a headless read
            // right after add shows almost nothing.
            bool partial = !string.IsNullOrEmpty(storableId)
                && (storableId == "geometry" || storableId.StartsWith("plugin#", StringComparison.Ordinal));
            content["complete"].AsBool = !(partial || partialSearch);
            if (partial)
                content["note"] = storableId == "geometry"
                    ? "morphs resolve on demand and are NOT listed here; absence is not proof a morph is unbound"
                    : "this plugin may register params lazily when its UI builds; absence is not proof";
            else if (partialSearch)
                content["note"] = "not exhaustive: "
                    + (morphsPartial ? "morphs on 'geometry' resolve on demand (search them with find_morphs); " : "")
                    + "some plugins register params only when their UI builds";
            return Ok(content);
        }

        /// <summary>P7-10: every name a param search can find on a storable. VaM's
        /// GetAllParamAndActionNames omits url/colour/chooser params (P3-12), so they are added;
        /// a category narrows to that kind alone.</summary>
        static IEnumerable<string> SearchableParamNames(JSONStorable st, string category)
        {
            if (category.Length > 0)
            {
                var only = ParamNamesForCategory(st, category);
                if (only != null) foreach (var n in only) yield return n;
                yield break;
            }
            var seen = new HashSet<string>();
            // P1-13 (b): Vector3 too -- RegisterVector3 never adds to allParamAndActionNames (IL).
            foreach (var list in new[] { st.GetAllParamAndActionNames(), st.GetUrlParamNames(),
                                         st.GetColorParamNames(), st.GetStringChooserParamNames(),
                                         st.GetVector3ParamNames() })
            {
                if (list == null) continue;
                foreach (var n in list)
                    if (n != null && seen.Add(n)) yield return n;
            }
        }

        static List<string> ParamNamesForCategory(JSONStorable st, string category)
        {
            switch (category)
            {
                case "float":
                    return st.GetFloatParamNames();
                case "bool":
                    return st.GetBoolParamNames();
                case "string":
                    return st.GetStringParamNames();
                case "action":
                    return st.GetActionNames();
                // P3-12 made url/colour/chooser SETTABLE but left them UNDISCOVERABLE: VaM's
                // GetAllParamAndActionNames does not include them, so an agent could set a texture
                // url only if it already knew the name. Being able to change a thing you cannot
                // find is not a capability. Same composition failure as list_atoms' string
                // positions, one layer down.
                case "url":
                    return st.GetUrlParamNames();
                case "color":
                    return st.GetColorParamNames();
                case "chooser":
                    return st.GetStringChooserParamNames();
                case "vector3":
                    return st.GetVector3ParamNames();
                default:
                    return st.GetAllParamAndActionNames(); // incl. morphs = float params on 'geometry'
            }
        }

        // Irreversible ops -- the wire tools the hub's commit_irreversible path dispatches AFTER the
        // two-call commit token has been redeemed hub-side. VaM's Load is multi-frame
        // (initiated here, completes over frames); the live step verifies the effect.
        //: The scene-load ops' own ceiling (load_scene, restore; 2026-11-20, G-029): a heavy scene
        //: took ~13 min, and stopping at 300s reported "done" (ready:false) while VaM was still
        //: loading. The hub stops LISTENING at its own short budget and detaches; this bounds only a
        //: load that never commits. The hub mirrors it as errors.SCENE_LOAD_CEILING_S (a test pins
        //: the two together).
        const float SceneLoadCeilingSec = 3600f;

        //: The last scene load's record (2026-11-20, G-029), read by `last_load`: the hub may have
        //: stopped listening (a detached load) or lost the link, and this is where the outcome is
        //: still known. Null until the first load; replaced by each new one.
        JSONClass _lastLoad;

        /// <summary>The settle wait of a scene-load op: the caller's `timeout`, clamped to the
        /// ceiling, or the ceiling.</summary>
        static float SceneLoadTimeout(JSONNode args)
        {
            if (args == null || args["timeout"] == null || args["timeout"].Value == "")
                return SceneLoadCeilingSec;
            return Mathf.Max(0.1f, Mathf.Min(SceneLoadCeilingSec, args["timeout"].AsFloat));
        }

        /// <summary>B follow-up (perf validation 2026-11-20): the 3600 s ceiling is for VaM to
        /// COMMIT the scene. The uid-settle check and the content recovery that follow each get
        /// their own small budget: BoobieBeachBounce finished loading in 148 s, then an
        /// unresolvable dependency held the recovery -- and every write behind the load -- on the
        /// ceiling. Running out reports uidStable:false / the unrecovered items, as before.</summary>
        internal const float UidSettleBudgetSec = 60f;
        internal const float RecoveryBudgetSec = 120f;
        /// <summary>The most one recovery item may take of what remains (load, restore and repair).</summary>
        internal const float RecoveryItemBudgetSec = 20f;

        /// <summary>The tail of a skipped item's detail (after "the recovery's Ns budget was spent
        /// before ").</summary>
        internal const string SkippedDeadlineDetail = "reaching this item. It was NOT attempted, so "
            + "this says nothing about whether it could be recovered -- run vam_core_repair_scene to "
            + "finish it (a scene load's recovery has a fixed budget).";

        static float UidSettleBudget(float timeout) { return Mathf.Min(timeout, UidSettleBudgetSec); }
        static float RecoveryBudget(float timeout) { return Mathf.Min(timeout, RecoveryBudgetSec); }

        /// <summary>Which part of the load is running, on its record (`last_load`, the hub's
        /// status): commit, uidSettle, verify or recovery. Gone once the load is finished.</summary>
        static void LoadPhase(JSONClass rec, string phase)
        {
            if (rec != null) rec["phase"] = phase;
        }

        static string UtcStamp()
        {
            return DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ",
                System.Globalization.CultureInfo.InvariantCulture);
        }

        /// <summary>Start the record of a load about to run (`op` load_scene | restore). The hub's
        /// `loadId` ties it to the hub's tracker; without one the bridge names it.</summary>
        JSONClass BeginLastLoad(string op, string scene, JSONNode args)
        {
            var rec = new JSONClass();
            string id = args != null && args["loadId"] != null ? args["loadId"].Value : "";
            rec["loadId"] = string.IsNullOrEmpty(id) ? "bridge-" + Time.frameCount : id;
            rec["op"] = op;
            rec["scene"] = scene ?? "";
            rec["startedUtc"] = UtcStamp();
            rec["state"] = "loading";
            _lastLoad = rec;
            return rec;
        }

        /// <summary>Send a scene load's reply AND record its outcome on the load's own record.</summary>
        void FinishLoad(AsyncReply reply, JSONNode r, JSONClass rec)
        {
            if (rec != null)
            {
                rec.Remove("phase");
                rec["finishedUtc"] = UtcStamp();
                if (r != null && r["ok"].AsBool)
                {
                    rec["state"] = "done";
                    JSONNode c = r["content"];
                    if (c != null && c["waitedSec"] != null) rec["waitedSec"] = c["waitedSec"].Value;
                    if (c != null && c["recoverySec"] != null) rec["recoverySec"] = c["recoverySec"].Value;
                    rec["result"] = c;
                }
                else
                {
                    rec["state"] = "failed";
                    rec["error"] = r != null ? r["error"].Value : "no reply";
                    if (r != null && r["category"] != null) rec["category"] = r["category"].Value;
                }
            }
            reply.Send(r);
        }

        /// <summary>Drive a scene-load coroutine so an exception anywhere in it (verification,
        /// recovery) still ANSWERS and RECORDS the load as failed (final review I3, 2026-11-20).
        /// Unity would only log it, leaving the hub's load in flight with every write waiting.
        /// A yield cannot sit in a try with a catch, hence the step-then-yield shape.</summary>
        System.Collections.IEnumerator GuardLoad(System.Collections.IEnumerator inner,
                                                 AsyncReply reply, JSONClass rec)
        {
            while (true)
            {
                bool more = false;
                object current = null;
                string failure = null;
                try
                {
                    more = inner.MoveNext();
                    if (more) current = inner.Current;
                }
                catch (Exception e) { failure = e.Message; }
                if (failure != null)
                {
                    Logger.LogError("[vam-mcp] the scene load coroutine failed: " + failure);
                    if (!reply.Sent) FinishLoad(reply, Err("internal", "the scene load failed: " + failure), rec);
                    yield break;
                }
                if (!more) yield break;
                yield return current;
            }
        }

        /// <summary>A load whose coroutine never started (final review M11): the record says so.</summary>
        void FailUnstarted(JSONClass rec, string why)
        {
            if (rec == null) return;
            rec["state"] = "failed";
            rec["finishedUtc"] = UtcStamp();
            rec["category"] = "internal";
            rec["error"] = why;
        }

        /// <summary>`last_load` (READ): the last scene load's record, and VaM's loading flags.</summary>
        JSONNode LastLoadOp()
        {
            var content = new JSONClass();
            if (_lastLoad != null) content["lastLoad"] = _lastLoad;
            var sc = SuperController.singleton;
            content["isLoading"].AsBool = sc != null && sc.isLoading;
            content["loadsCompleted"].AsInt = _loadsCompleted;
            return Ok(content);
        }

        // ---- P2-07: ONE batched package refresh, after an install ------------------------------
        //
        // A freshly-downloaded .var sits in AddonPackages as a file VaM has never scanned. This is
        // the "single batched refresh" the acceptance names: the hub writes N packages and then
        // calls this ONCE, rather than paying a full rescan per download (the post-step VPB's own
        // hook adopts).
        //
        // REFRESH() IS NOT CATEGORICALLY SAFE HERE, AND THE OP SAYS SO. From the IL (recorded in
        // ContentOps.cs): FileManager.Refresh() rescans ONLY AddonPackages and UNREGISTERS every
        // package whose path is outside it -- which is exactly where VPB parks on-demand mounts. So
        // a refresh is correct for a file that landed INSIDE AddonPackages, and it may drop
        // on-demand mounts that were live. That is a real consequence of the operation, not a bug,
        // and the reply names it instead of leaving the caller to discover it.
        //
        // VERIFIED BY EFFECT: package counts before and after, plus VaM's own
        // `lastPackageRefreshTime`. "Refresh() did not throw" is not evidence a rescan happened.
        JSONNode RefreshPackagesOp(JSONNode args)
        {
            var content = new JSONClass();
            int before = 0;
            try
            {
                var pkgs = MVR.FileManagement.FileManager.GetPackages();
                before = pkgs == null ? 0 : pkgs.Count;
            }
            catch (Exception) { }
            content["packagesBefore"].AsInt = before;

            try { MVR.FileManagement.FileManager.Refresh(); }
            catch (Exception e)
            {
                return Err("provider_error", "VaM threw: " + e.Message, content);
            }

            int after = 0;
            try
            {
                var pkgs = MVR.FileManagement.FileManager.GetPackages();
                after = pkgs == null ? 0 : pkgs.Count;
            }
            catch (Exception) { }
            content["packagesAfter"].AsInt = after;
            content["added"].AsInt = after - before;
            content["refreshedAtUtc"] =
                MVR.FileManagement.FileManager.lastPackageRefreshTime.ToUniversalTime()
                    .ToString("yyyy-MM-ddTHH:mm:ssZ");
            content["refreshMeans"] =
                "VaM rescanned AddonPackages once. 'added' is the change in REGISTERED package "
                + "count, so a newly downloaded .var shows up as +1. NOTE: a refresh unregisters "
                + "any package mounted from OUTSIDE AddonPackages (VPB's on-demand store), which "
                + "may need re-mounting.";
            return Ok(content);
        }

        // ---- P3-08: consumer OUTCOME tools -- diagnose / repair ---------------------------------
        //
        // THESE COMPOSE WHAT ALREADY WORKS; they add no new mechanism. `load_scene` has carried the
        // intended-vs-rendered check (`VerifySceneContent`) and the gap recovery
        // (`RecoverMissingContent`) since P1-24, but ONLY as a side effect of loading -- so a scene
        // that broke AFTER its load, or one the user loaded through VaM's own UI, had no way to be
        // checked or fixed. Re-implementing either would mean maintaining two copies of logic that
        // must not drift, so both ops call the SAME functions.
        //
        // DIAGNOSE IS A QUERY AND MUST NOT WRITE. It reads three independent things a consumer
        // actually cares about -- content that did not render, plugins that are listed but not
        // RUNNING, and whether animation is frozen -- because "my scene is broken" is usually one
        // of those three and an agent should not have to know which to ask about.
        JSONNode DiagnoseSceneOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string scene = args["path"].Value;
            if (string.IsNullOrEmpty(scene)) scene = sc.LoadedSceneName ?? "";
            var content = new JSONClass();
            content["scene"] = scene;

            string raw = null;
            if (!string.IsNullOrEmpty(scene))
            {
                try { raw = MVR.FileManagement.FileManager.ReadAllText(scene); }
                catch (Exception) { }
            }
            // `raw == null` is handled INSIDE VerifySceneContent, which reports checked=false rather
            // than an empty missing list -- the distinction between "nothing wrong" and "could not
            // look" is the whole point.
            ParsedScene parsed = ParseScene(raw);
            VerifySceneContent(sc, scene, parsed, content);

            content["plugins"] = StalledPlugins(sc);
            JSONArray notLoaded;
            content["pluginCheck"] = PluginsNotLoaded(sc, parsed, out notLoaded);
            content["pluginsNotLoaded"] = notLoaded;
            content["frozen"].AsBool = sc.freezeAnimation;

            // BELT-AND-BRACES, and said so rather than left to look load-bearing: a mutation
            // dropping the `checked` half SURVIVED, because VerifySceneContent never sets
            // `complete` when it could not read the file, so `complete` alone is already false
            // there. The clause stays because it states the intent -- unknown is not healthy --
            // and would matter if that function ever reported completeness it had not established.
            content["healthy"].AsBool = SceneHealthy(content["contentCheck"], content["plugins"],
                                                     content["pluginCheck"], notLoaded);
            content["diagnosisMeans"] =
                "healthy=true means: every clothing/hair item the SCENE FILE declares is actually "
                + "rendering, every plugin it declares has an entry (pluginsNotLoaded: declared but "
                + "gone now -- removed after load, or refused by VaM), and no plugin is "
                + "listed-but-not-running ('plugins': each row's reason says whether its file "
                + "does not exist -- usually a package that is not installed -- or it did not "
                + "compile). It says nothing about whether the scene looks how you want it -- take "
                + "a screenshot for that.";
            return Ok(content);
        }

        /// <summary>Plugins that exist as ENTRIES but whose script never compiled, across every
        /// scope. `scriptControllers == 0` is VaM's own signal, the same one add_plugin waits on --
        /// and a plugin that silently failed to compile is a common "my scene is broken".</summary>
        /// <summary>THE scene verdict, shared by diagnose (healthy) and repair (fixed) so the two can
        /// never drift: the content check ran and found everything rendering, and no loaded plugin
        /// is listed-but-not-running. Frozen animation is a state, not a fault.</summary>
        static bool SceneHealthy(JSONNode contentCheck, JSONNode stalledPlugins,
                                 JSONNode pluginCheck, JSONNode pluginsNotLoaded)
        {
            // `checked` is belt-and-braces, and said so: an unread check never sets `complete`, so
            // `complete` alone is already false there (a mutation dropping `checked` survives). It
            // states the intent -- unknown is not healthy -- for if that ever changed.
            return contentCheck["checked"].AsBool
                && contentCheck["complete"].AsBool
                && stalledPlugins.Count == 0
                && pluginCheck["complete"].AsBool
                && pluginsNotLoaded.Count == 0;
        }

        /// <summary>Plugins the scene FILE declares that have NO entry now. A plugin whose package
        /// is missing DOES get an entry (LateRestoreFromJSON creates every declared slot, then
        /// SyncPluginUrlInternal only logs "does not exist", IL), so that case is a 'plugins' row
        /// with a reason; this list is for a declared plugin that is GONE -- removed after load, or
        /// refused by VaM (its package-to-outside-package guard). VaM restores each declared slot
        /// under the file's own key (CreatePluginWithId), so slots are compared; a merge load
        /// renames slots (GivePluginsNewUIDs), so the same url under another slot of that atom
        /// counts, once per instance. Persons are paired BY ORDER when a uid is not found (VaM can
        /// rename a Person on load), as the content check does. An atom still not found makes the
        /// check incomplete (unknown is not healthy). Returns {checked, complete, declared,
        /// atomsNotFound[]}; `notLoaded` gets the rows {atom, slot, url}.</summary>
        static JSONClass PluginsNotLoaded(SuperController sc, ParsedScene parsed,
                                          out JSONArray notLoaded)
        {
            var result = new JSONClass();
            notLoaded = new JSONArray();
            var atomsNotFound = new JSONArray();
            result["atomsNotFound"] = atomsNotFound;
            int declared = 0;
            JSONArray atoms = parsed.Root == null ? null : parsed.Root["atoms"] as JSONArray;
            bool canRead = atoms != null && PluginsField != null;
            result["checked"].AsBool = canRead;
            if (!canRead)
            {
                result["complete"].AsBool = false;
                result["note"] = parsed.Raw == null ? "could not read the scene file"
                    : atoms == null ? "the scene file has no atoms list"
                    : "VaM's plugin list could not be read";
                result["declared"].AsInt = 0;
                return result;
            }
            var livePersons = new List<Atom>();
            foreach (Atom a in sc.GetAtoms())
                if (a != null && a.type == "Person") livePersons.Add(a);
            int personIndex = -1;
            for (int i = 0; i < atoms.Count; i++)
            {
                JSONNode fileAtom = atoms[i];
                bool isPerson = (fileAtom["type"].Value ?? "") == "Person";
                if (isPerson) personIndex++;
                JSONClass plugins = DeclaredPlugins(fileAtom);
                if (plugins == null || plugins.Count == 0) continue;
                string id = fileAtom["id"].Value ?? "";
                declared += plugins.Count;
                Atom atom = id.Length > 0 ? sc.GetAtomByUid(id) : null;
                if (atom == null && isPerson && personIndex < livePersons.Count)
                    atom = livePersons[personIndex];
                if (atom == null) { atomsNotFound.Add(new JSONData(id)); continue; }
                var slots = new HashSet<string>();
                var urls = new Dictionary<string, int>();
                var pm = atom.GetStorableByID("PluginManager") as MVRPluginManager;
                if (pm != null)
                    foreach (var mp in PluginsOf(pm))
                    {
                        slots.Add(mp.uid ?? "");
                        string u = mp.pluginURLJSON == null ? "" : (mp.pluginURLJSON.val ?? "");
                        int n;
                        urls.TryGetValue(u, out n);
                        urls[u] = n + 1;
                    }
                var unmatched = new List<string>();
                foreach (string slot in plugins.Keys)
                {
                    if (slots.Contains(slot))
                    {
                        string u = plugins[slot].Value ?? "";
                        int n;
                        if (urls.TryGetValue(u, out n) && n > 0) urls[u] = n - 1;
                        continue;
                    }
                    unmatched.Add(slot);
                }
                foreach (string slot in unmatched)
                {
                    string url = plugins[slot].Value ?? "";
                    int n;
                    if (url.Length > 0 && urls.TryGetValue(url, out n) && n > 0)
                    {
                        urls[url] = n - 1;
                        continue;
                    }
                    var row = new JSONClass();
                    row["atom"] = atom.uid ?? id;
                    row["slot"] = slot;
                    row["url"] = url;
                    notLoaded.Add(row);
                }
            }
            result["declared"].AsInt = declared;
            result["complete"].AsBool = atomsNotFound.Count == 0;
            return result;
        }

        /// <summary>The `plugins` object of an atom's PluginManager storable in a scene file.</summary>
        static JSONClass DeclaredPlugins(JSONNode fileAtom)
        {
            JSONArray storables = fileAtom == null ? null : fileAtom["storables"] as JSONArray;
            if (storables == null) return null;
            for (int i = 0; i < storables.Count; i++)
                if (storables[i]["id"].Value == "PluginManager")
                    return storables[i]["plugins"] as JSONClass;
            return null;
        }

        /// <summary>Why a plugin entry runs no script, by VaM's own guard: SyncPluginUrlInternal
        /// stops at FileManager.FileExists (IL) and only logs "does not exist" -- the entry stays,
        /// so a missing package shows here, not as a missing entry.</summary>
        static string StalledReason(string url)
        {
            if (url.Length == 0) return "no plugin file is set";
            bool exists;
            try { exists = MVR.FileManagement.FileManager.FileExists(url, false, false); }
            catch (Exception) { return "could not check whether its file exists"; }
            return exists
                ? "its file exists but no script is running: it did not compile (vam_core_vam_log) "
                  + "or is still compiling"
                : "its file does not exist -- usually its package is not installed "
                  + "(vam_find_content, vam_core_install_package)";
        }

        static JSONArray StalledPlugins(SuperController sc)
        {
            var stalled = new JSONArray();
            foreach (var pm in Resources.FindObjectsOfTypeAll<MVRPluginManager>())
            {
                if (pm == null) continue;
                var host = pm.containingAtom;
                if (host == null) continue;
                // Prefab templates enumerate here too; only report managers on atoms VaM has.
                bool live = host.type == "SessionPluginManager"
                            || sc.GetAtomByUid(host.uid) != null;
                if (!live) continue;
                foreach (var mp in PluginsOf(pm))
                {
                    if (mp.scriptControllers != null && mp.scriptControllers.Count > 0) continue;
                    var row = new JSONClass();
                    row["atom"] = host.uid ?? "";
                    row["scope"] = host.type == "SessionPluginManager" ? "session"
                                 : (host.type == "CoreControl" ? "scene" : "atom");
                    row["uid"] = mp.uid ?? "";
                    string url = mp.pluginURLJSON == null ? "" : (mp.pluginURLJSON.val ?? "");
                    row["url"] = url;
                    row["reason"] = StalledReason(url);
                    stalled.Add(row);
                }
            }
            return stalled;
        }

        // REPAIR IS DIAGNOSE + THE EXISTING RECOVERY + DIAGNOSE AGAIN. Re-checking afterwards is
        // the point: the acceptance clause is about the consumer's problem being FIXED, so the op
        // reports the before and after counts and what is STILL missing, rather than claiming
        // success because the recovery ran.
        //: repair_scene's default AND cap (found live 2026-11-20): the hub abandons any one op at
        //: MAX_OP_SECONDS (180) less its 20 s margin, so the 300 s load ceiling this used before
        //: let a repair outlive its caller. The hub mirrors it as errors.REPAIR_BUDGET_MAX_S (a test
        //: pins the two). An item still timed out after it: run the repair again.
        internal const float RepairSceneTimeoutSec = 160f;
        //: Kept back from the recovery for what runs OUTSIDE it: the check after it, the plugin
        //: checks, and the last admitted item's own overrun (its register/enable/settle work
        //: before its budget clock starts). Review of the budget fix: without it a slow first check
        //: plus a full recovery ran to exactly the hub's 180 s. At most a quarter of a small budget.
        internal const float RepairPostCheckReserveSec = 10f;

        /// <summary>What the recovery may still spend: the repair's budget counted from its START,
        /// less the reserve for the work after the recovery.</summary>
        internal static float RepairRecoveryBudget(float timeout, float elapsed)
        {
            float reserve = Mathf.Min(RepairPostCheckReserveSec, timeout / 4f);
            return Mathf.Max(0f, timeout - reserve - elapsed);
        }

        JSONNode RepairSceneOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string scene = args["path"].Value;
            if (string.IsNullOrEmpty(scene)) scene = sc.LoadedSceneName ?? "";
            if (string.IsNullOrEmpty(scene))
                return Err("bad_request",
                    "no scene is loaded and none was named, so there is nothing to "
                    + "compare the live state against.");

            float timeout = RepairSceneTimeoutSec;
            if (args["timeout"] != null && args["timeout"].Value != "")
                timeout = Mathf.Max(1f, Mathf.Min(RepairSceneTimeoutSec, args["timeout"].AsFloat));

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try { started = StartCoroutine(RepairSceneCo(reply, sc, scene, timeout)); }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] repair_scene coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        System.Collections.IEnumerator RepairSceneCo(AsyncReply reply, SuperController sc,
                                                     string scene, float timeout)
        {
            float opStart = Time.realtimeSinceStartup;   // the budget counts from HERE, not the recovery
            var content = new JSONClass();
            content["scene"] = scene;

            string raw = null;
            try { raw = MVR.FileManagement.FileManager.ReadAllText(scene); }
            catch (Exception) { }
            ParsedScene parsed = ParseScene(raw);   // once, for every check below (review I4)

            VerifySceneContent(sc, scene, parsed, content);
            if (!content["contentCheck"]["checked"].AsBool)
            {
                // CANNOT-CHECK IS NOT NOTHING-TO-FIX. Repairing blind would mean re-mounting
                // everything on a guess.
                reply.Send(Err("precondition_failed",
                    "could not read '" + scene + "' to learn what the scene INTENDS, "
                    + "so there is nothing to compare against. Nothing was changed.", content));
                yield break;
            }

            int missingBefore = content["contentCheck"]["missing"].Count;
            content["missingBefore"].AsInt = missingBefore;

            if (missingBefore > 0)
                yield return StartCoroutine(RecoverMissingContent(sc, content,   // the caller's own bound: not a scene load
                    RepairRecoveryBudget(timeout, Time.realtimeSinceStartup - opStart)));

            // RE-VERIFY. The recovery reports what it ATTEMPTED; only a fresh check reports what is
            // actually rendering now, which is the difference between a repair and a report.
            var after = new JSONClass();
            VerifySceneContent(sc, scene, parsed, after);
            content["contentCheckAfter"] = after["contentCheck"];
            int missingAfter = after["contentCheck"]["missing"].Count;
            content["missingAfter"].AsInt = missingAfter;
            content["repaired"].AsInt = missingBefore - missingAfter;
            JSONArray stalled = StalledPlugins(sc);
            content["plugins"] = stalled;
            JSONArray notLoadedAfter;
            JSONClass pluginCheck = PluginsNotLoaded(sc, parsed, out notLoadedAfter);
            content["pluginsNotLoaded"] = notLoadedAfter;
            content["pluginCheck"] = pluginCheck;
            // fixed means what diagnose's healthy means, NOW: the content was checked and is complete,
            // and no plugin is listed-but-not-running. It was content-only, so a stalled plugin came
            // back as fixed=true beside the very plugin in this reply (live 2026-11-16).
            // contentFixed: what repair itself can fix is done. fixed: the scene is HEALTHY now, the
            // same verdict diagnose gives -- a stalled plugin keeps it false, so an agent retrying
            // repair until fixed can see from contentFixed that retrying will not help.
            content["contentFixed"].AsBool = missingAfter == 0;
            content["fixed"].AsBool = SceneHealthy(after["contentCheck"], stalled, pluginCheck,
                                                   notLoadedAfter);
            content["repairMeans"] =
                "fixed=true means the scene is healthy NOW (the same verdict as diagnose_scene), "
                + "re-checked after the recovery rather than inferred from it: every item the scene "
                + "file declares is rendering, every plugin it declares has an entry, and no plugin "
                + "is listed-but-not-running. contentFixed "
                + "is the part repair can fix. Items under 'contentCheckAfter.missing' could not be "
                + "recovered -- usually the package is not installed. A plugin under 'plugins' is "
                + "not something repair can start: see its 'scope' (a session plugin is not part of "
                + "this scene), and re-check with diagnose_scene after a moment -- a plugin that is "
                + "still compiling also shows there; its 'reason' says whether its file is missing "
                + "(usually a package that is not installed). A plugin under 'pluginsNotLoaded' is "
                + "one the scene file declares that has no entry now -- removed after load, or "
                + "refused by VaM.";
            reply.Send(Ok(content));
        }

        // ---- P3-09: plugin management at all three scopes ---------------------------------------
        //
        // WRAPS VaM'S OWN MVRPluginManager (storable id "PluginManager"): `CreatePlugin()` then set
        // the returned plugin's `pluginURLJSON.val`, which is the exact path VaM's own UI drives.
        // Removal is `RemovePluginWithUID`. Nothing here re-implements plugin loading.
        //
        // THE THREE SCOPES DIFFER ONLY IN WHICH ATOM HOSTS THE MANAGER, so scope resolution is one
        // function rather than three code paths: `atom` = any atom the caller names, `scene` =
        // CoreControl, `session` = the atom of type SessionPluginManager (resolved by the existing
        // fail-closed scan -- an unknown host is REFUSED, never guessed, because guessing would
        // silently drive plugins on the wrong atom).
        //
        // ADDING IS ASYNCHRONOUS: VaM compiles the script after the URL is set, so a synchronous
        // return would report success before the plugin exists. The op is a coroutine that polls
        // for the plugin's OWN evidence of loading -- `scriptControllers` becoming non-empty --
        // which is the by-effect signal the acceptance clause asks for rather than a `loaded=true`
        // flag we invented.
        const float PluginLoadTimeoutSec = 30f;

        // The plugin ops' DEFAULT wait (P8-04 review #1 for reload; P8-08 for add). VaM compiles
        // inside the call that sets the url (IL: SyncPluginUrlInternal -> CreateScriptController),
        // for CreatePlugin+url and ReloadPluginWithUID alike, so a good script is seen on the first
        // poll and only a failure uses the wait. It must end well inside the hub's SLOW tier (30 s)
        // minus OP_DEADLINE_MARGIN (20 s), or the hub times out first and the caller never sees the
        // op's own failure reply. A caller can still ask for up to PluginLoadTimeoutSec -- e.g. for
        // a package VaM must ask the user to confirm, which compiles only after they answer.
        const float PluginDefaultTimeoutSec = 5f;

        // The plugin ops' shared timeout parse. NaN must fall back to the default: Mathf.Min/Max
        // pass it straight through, and every "waited vs timeout" comparison is then false -- the
        // reload loop never ended and add_plugin gave up before its first look (P8-04 review #2).
        static float PluginTimeout(JSONNode args, float dflt)
        {
            if (args["timeout"] == null || args["timeout"].Value == "") return dflt;
            float raw = args["timeout"].AsFloat;
            if (float.IsNaN(raw)) return dflt;
            return Mathf.Max(0.5f, Mathf.Min(PluginLoadTimeoutSec, raw));
        }

        MVRPluginManager ResolvePluginManager(JSONNode args, out string err, out string hostUid)
        {
            err = null;
            hostUid = null;
            var sc = SuperController.singleton;
            if (sc == null) { err = "SuperController not ready"; return null; }

            string scope = args["scope"].Value;
            if (string.IsNullOrEmpty(scope)) scope = "atom";
            scope = scope.ToLowerInvariant();

            Atom host = null;
            if (scope == "atom")
            {
                string uid = args["atom"].Value;
                if (string.IsNullOrEmpty(uid))
                {
                    err = "scope 'atom' requires an 'atom' uid";
                    return null;
                }
                host = sc.GetAtomByUid(uid);
                if (host == null) { err = "atom not found: " + uid; return null; }
            }
            else if (scope == "scene")
            {
                host = sc.GetAtomByUid("CoreControl");
                if (host == null) { err = "no CoreControl atom (scene scope unavailable)"; return null; }
            }
            else if (scope == "session")
            {
                // USE THE MANAGER THE SCAN ALREADY FOUND, rather than re-finding it by storable id.
                // The first version resolved the host ATOM and then asked it for a storable called
                // "PluginManager" -- which is how atom and scene scope work, and it FAILED LIVE:
                // the session host answered `atom '' has no PluginManager storable`. Its manager is
                // registered under a different id (and the atom's uid is empty, so it cannot even
                // be addressed by name). The scan enumerates MVRPluginManager objects directly, so
                // the manager is already in hand and no id lookup is needed.
                var sessionPm = FindSessionPluginManager();
                if (sessionPm == null)
                {
                    err = "no SessionPluginManager atom in this session";
                    return null;
                }
                hostUid = sessionPm.containingAtom == null ? "" : sessionPm.containingAtom.uid;
                return sessionPm;
            }
            else
            {
                err = "unknown scope '" + scope + "' (use atom, scene or session)";
                return null;
            }

            hostUid = host.uid;
            var pm = host.GetStorableByID("PluginManager") as MVRPluginManager;
            if (pm == null)
                err = "atom '" + host.uid + "' has no PluginManager storable";
            return pm;
        }

        static JSONArray PluginRows(MVRPluginManager pm)
        {
            var arr = new JSONArray();
            foreach (var mp in PluginsOf(pm))
            {
                var row = new JSONClass();
                row["uid"] = mp.uid ?? "";
                row["url"] = mp.pluginURLJSON == null ? "" : (mp.pluginURLJSON.val ?? "");
                // The count VaM itself fills in once the script compiles -- 0 means "not loaded",
                // which is the difference between "the entry exists" and "the plugin is running".
                row["scriptControllers"].AsInt =
                    mp.scriptControllers == null ? 0 : mp.scriptControllers.Count;
                // P4-29. The uid ("plugin#0") names the ENTRY; every op that reaches a plugin's own
                // params -- invoke_action, get_param, set_param -- wants the STORABLE id
                // ("plugin#0_BrowserAssist"). For an atom-scoped plugin a caller can find that with
                // describe_atom; for a SESSION-scoped one they cannot, because the session host
                // atom's uid is the empty string and describe_atom resolves by uid. Emitting it
                // here is what lets `ui tree`'s "call this action" advice actually be followed.
                //
                // Only ids VaM has really MINTED are listed. Synthesising `uid + "_" + className`
                // for a script that never compiled would name a target that does not exist.
                var storables = new JSONArray();
                if (mp.scriptControllers != null)
                {
                    foreach (var sc in mp.scriptControllers)
                    {
                        // A controller exists before its script finishes compiling, so both of
                        // these are ordinary states, not corruption -- skip, never throw.
                        if (sc == null || sc.script == null) continue;
                        string sid = sc.script.storeId;
                        if (!string.IsNullOrEmpty(sid)) storables.Add(new JSONData(sid));
                    }
                }
                row["storables"] = storables;
                arr.Add(row);
            }
            return arr;
        }

        JSONNode ListPluginsOp(JSONNode args)
        {
            string err, hostUid;
            var pm = ResolvePluginManager(args, out err, out hostUid);
            if (pm == null) return Err("not_found", err);

            var content = new JSONClass();
            content["atom"] = hostUid;
            content["plugins"] = PluginRows(pm);
            return Ok(content);
        }

        JSONNode RemovePluginOp(JSONNode args)
        {
            string err, hostUid;
            var pm = ResolvePluginManager(args, out err, out hostUid);
            if (pm == null) return Err("not_found", err);

            string uid = args["uid"].Value;
            if (string.IsNullOrEmpty(uid))
                return Err("bad_request", "'uid' is required (see list_plugins)");

            var content = new JSONClass();
            content["atom"] = hostUid;
            content["uid"] = uid;

            // REFUSE an unknown uid rather than calling into VaM and reporting success for a
            // removal that removed nothing.
            bool present = false;
            foreach (var mp in PluginsOf(pm))
                if (mp.uid == uid) { present = true; break; }
            if (!present)
            {
                content["plugins"] = PluginRows(pm);
                return Err("not_found",
                    "no plugin '" + uid + "' on '" + hostUid + "'. Nothing removed.",
                    content);
            }

            try { pm.RemovePluginWithUID(uid); }
            catch (Exception e)
            {
                return Err("provider_error", "VaM threw: " + e.Message, content);
            }

            // VERIFY BY EFFECT: re-read the list rather than trusting the void call.
            bool stillThere = false;
            foreach (var mp in PluginsOf(pm))
                if (mp.uid == uid) { stillThere = true; break; }
            content["removed"].AsBool = !stillThere;
            content["plugins"] = PluginRows(pm);
            if (stillThere)
                return Err("provider_error",
                    "VaM accepted the call but '" + uid + "' is still listed.",
                    content);
            return Ok(content);
        }

        // P8-04. Reload a plugin from disk: VaM's own MVRPluginManager.ReloadPluginWithUID, the green
        // Reload button (IL: finds the plugin by uid and calls MVRPlugin.Reload, which re-fires its
        // url). IL shows the recompile runs inside that call, except when VaM must ask the user to
        // confirm a package, so this polls for VaM's own evidence, like add_plugin: script
        // controllers that are NEW instances. "Non-empty" alone would call a reload that
        // changed nothing a success, because the OLD controllers are still there.
        JSONNode ReloadPluginOp(JSONNode args, string requestId)
        {
            string err, hostUid;
            var pm = ResolvePluginManager(args, out err, out hostUid);
            if (pm == null) return Err("not_found", err);

            string uid = args["uid"].Value;
            if (string.IsNullOrEmpty(uid))
                return Err("bad_request", "'uid' is required (see list_plugins)");

            MVRPlugin target = null;
            foreach (var mp in PluginsOf(pm))
                if (mp.uid == uid) { target = mp; break; }
            if (target == null)
            {
                // REFUSE rather than call into VaM and report a reload that reloaded nothing.
                var missing = new JSONClass();
                missing["atom"] = hostUid;
                missing["uid"] = uid;
                missing["plugins"] = PluginRows(pm);
                return Err("not_found",
                    "no plugin '" + uid + "' on '" + hostUid + "'. Nothing reloaded.",
                    missing);
            }

            float timeout = PluginTimeout(args, PluginDefaultTimeoutSec);

            string url = target.pluginURLJSON != null ? target.pluginURLJSON.val : "";
            var before = target.scriptControllers != null
                ? new List<MVRScriptController>(target.scriptControllers)
                : new List<MVRScriptController>();
            try { pm.ReloadPluginWithUID(uid); }
            catch (Exception e)
            {
                return Err("provider_error", "VaM threw: " + e.Message);
            }

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try
            {
                started = StartCoroutine(
                    ReloadPluginCo(reply, pm, hostUid, uid, url, before, timeout));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] reload_plugin coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        System.Collections.IEnumerator ReloadPluginCo(AsyncReply reply, MVRPluginManager pm,
                                                      string hostUid, string uid, string url,
                                                      List<MVRScriptController> before,
                                                      float timeout)
        {
            var content = new JSONClass();
            content["atom"] = hostUid;
            content["uid"] = uid;
            content["url"] = url;

            float waited = 0f;
            bool reloaded = false;
            int controllers = 0;
            while (true)
            {
                // Re-find by uid each poll: VaM may refill the same plugin's list or rebuild it.
                MVRPlugin now = null;
                foreach (var mp in PluginsOf(pm))
                    if (mp.uid == uid) { now = mp; break; }
                controllers = now != null && now.scriptControllers != null
                    ? now.scriptControllers.Count : 0;
                if (controllers > 0)
                {
                    bool fresh = true;
                    foreach (var c in now.scriptControllers)
                        if (before.Contains(c)) { fresh = false; break; }
                    if (fresh) { reloaded = true; break; }
                }
                if (waited >= timeout) break;
                yield return new WaitForSeconds(0.25f);
                waited += 0.25f;
            }

            content["waitedSec"].AsFloat = waited;
            content["scriptControllers"].AsInt = controllers;
            content["reloaded"].AsBool = reloaded;
            content["plugins"] = PluginRows(pm);
            if (!reloaded)
            {
                reply.Send(Err("provider_error",
                    "no NEW script controller appeared within " + timeout + "s. "
                    + "The script may not compile (VaM logs the error), or VaM did not reload it.",
                    content));
                yield break;
            }
            reply.Send(Ok(content));
        }

        JSONNode AddPluginOp(JSONNode args, string requestId)
        {
            string err, hostUid;
            var pm = ResolvePluginManager(args, out err, out hostUid);
            if (pm == null) return Err("not_found", err);

            string url = args["url"].Value;
            if (string.IsNullOrEmpty(url))
                return Err("bad_request",
                    "'url' is required, e.g. "
                    + "'Creator.Pack.1:/Custom/Scripts/Creator/Thing/Thing.cslist'");

            float timeout = PluginTimeout(args, PluginDefaultTimeoutSec);

            // G-037 item 3 (P-01): PIN a floating '.latest'/'.minN' url before VaM sees it. VaM's
            // .cslist branch never resolves '.latest' for the .cs files INSIDE it (CS2001 on vanilla
            // VaM; VPB rescues it per file), so a live add loads the version a scene load would:
            // ConcretePackageRef = FileManager.NormalizeID, the group's newest ENABLED package.
            string asked = url;
            string pinWarning = null;
            url = ConcretePackageRef(url);
            // Review M8: judged by the RESULT -- a url still floating was not pinned, whatever
            // NormalizeID did to its text.
            bool pinned = IsFloatingRef(asked) && !IsFloatingRef(url);
            if (IsFloatingRef(url))
                pinWarning = "could not pin '" + asked.Substring(0, asked.IndexOf(":/"))
                    + "': VaM knows no enabled version of that package, so it loads as asked. A "
                    + "multi-file .cslist under a floating version may fail to compile (VaM does "
                    + "not resolve '.latest' inside a .cslist); mount the package or name a "
                    + "concrete version.";

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try { started = StartCoroutine(AddPluginCo(reply, pm, hostUid, url, timeout,
                                                       pinned ? asked : null, pinWarning)); }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] add_plugin coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        System.Collections.IEnumerator AddPluginCo(AsyncReply reply, MVRPluginManager pm,
                                                   string hostUid, string url, float timeout,
                                                   string pinnedFrom = null,
                                                   string pinWarning = null)
        {
            var content = new JSONClass();
            content["atom"] = hostUid;
            content["url"] = url;   // what VaM was given: the PINNED url when one was resolved
            if (pinnedFrom != null) content["pinnedFrom"] = pinnedFrom;
            if (pinWarning != null) content["pinWarning"] = pinWarning;

            MVRPlugin created = null;
            string createErr = null;
            try
            {
                created = pm.CreatePlugin();
                if (created != null && created.pluginURLJSON != null) created.pluginURLJSON.val = url;
            }
            catch (Exception e) { createErr = e.Message; }

            if (created == null)
            {
                reply.Send(Err("provider_error",
                    "CreatePlugin failed"
                    + (createErr == null ? "" : ": " + createErr), content));
                yield break;
            }
            content["uid"] = created.uid ?? "";

            // POLL FOR THE PLUGIN'S OWN EVIDENCE. VaM compiles the script asynchronously, so the
            // only honest completion signal is the one VaM fills in: scriptControllers becoming
            // non-empty. A fixed sleep would either report success early or waste the difference.
            float waited = 0f;
            bool loaded = false;
            while (waited < timeout)
            {
                if (created.scriptControllers != null && created.scriptControllers.Count > 0)
                {
                    loaded = true;
                    break;
                }
                yield return new WaitForSeconds(0.25f);
                waited += 0.25f;
            }

            content["waitedSec"].AsFloat = waited;
            content["scriptControllers"].AsInt =
                created.scriptControllers == null ? 0 : created.scriptControllers.Count;
            content["loaded"].AsBool = loaded;
            content["plugins"] = PluginRows(pm);
            // P-03: the storable ids VaM actually MINTED for this plugin -- a config aimed at a
            // guessed 'plugin#0_<Class>' silently does not apply.
            var minted = new JSONArray();
            if (created.scriptControllers != null)
                foreach (var ctl in created.scriptControllers)
                    if (ctl != null && ctl.script != null && !string.IsNullOrEmpty(ctl.script.storeId))
                        minted.Add(new JSONData(ctl.script.storeId));
            content["storables"] = minted;

            if (!loaded)
            {
                // NOT an internal error: a bad url, a missing package or a script that fails to
                // compile all land here, and the caller needs to know the entry EXISTS but is not
                // running -- so the diagnostic travels with the content, and the entry is left in
                // place for inspection rather than silently rolled back.
                reply.Send(Err("provider_error",
                    "the plugin entry was created but no script controller appeared "
                    + "within " + timeout + "s. Check the url resolves and the package is "
                    + "installed; VaM logs the compile error. VaM may also be waiting for the user "
                    + "to confirm a package's plugin (its security prompt): answer it in VaM.",
                    content));
                yield break;
            }

            content["loadedMeans"] =
                "VaM created the plugin entry AND at least one script controller appeared, which "
                + "is VaM's own evidence the script compiled and is running. It does NOT mean the "
                + "plugin's own configuration is correct.";
            reply.Send(Ok(content));
        }

        // ---- P3-36: checkpoint / restore --------------------------------------------------------
        //
        // TWO MECHANISMS EXIST AND ONLY ONE OF THEM IS A SCENE CHECKPOINT. P3-15 surfaced VaM's
        // built-in per-storable store slots (`SaveToStore1` / `RestoreAllFromStore1`, 15 actions on
        // EVERY storable, round-trip live-proven). They are cheap, in-memory and need no new op --
        // and they are NOT a substitute here, because they are PER-STORABLE with three slots and
        // capture nothing about atoms ADDED OR REMOVED since. A scene checkpoint has to survive
        // "the agent deleted a Person"; the store slots cannot express that. So they stay reachable
        // through `invoke_action` as the cheap per-storable undo, and this op does the scene-level
        // one. Difference stated rather than assumed, per the plan's own instruction.
        //
        // WRAPS VaM'S OWN SERIALIZER, and the details below are ported from the sibling because it
        // paid for every one of them:
        //  * `GetSaveJSON(null, true, true)` is exactly what VaM's own save builds.
        //  * Serialize with `ToString(prefix, StringBuilder)` -- the overload `SaveJSONInternal`
        //    uses. The NO-ARG `JSONNode.ToString()` is a SEPARATE virtual overload VaM never calls,
        //    and it NREs on some nodes (CoreControl among them). That is why scenes save fine in
        //    VaM while a no-arg call throws.
        //  * Write with System.IO, never `SuperController.SaveJSON`, which silently no-ops when the
        //    secure-write registry is not ready -- a checkpoint that silently does not exist is
        //    worse than an error. And NEVER `DoSaveScreenshot`: that is the thumbnail MODAL, which
        //    never completes over a synchronous bridge call.
        //
        // WHERE THEY LIVE, AND THE TRADE-OFF THAT COMES WITH IT. Under `Saves/`, because VaM's
        // loader resolves scene paths there -- the sibling's proven location. That is INSIDE the
        // agent-writable scope, so an agent could in principle delete its own undo. Recorded rather
        // than hidden: a checkpoint is a rollback convenience, not a tamper-proof artifact. The
        // audit log stays outside the scope in `claude_mcp/`, which is the thing that must not be
        // forgeable.
        const string CheckpointDir = "Saves/vam_mcp/checkpoints";
        const int MaxCheckpointsKept = 20;
        // Refusal audit phase 6b (S1): a checkpoint the user NAMED is kept apart from the 20
        // unnamed/automatic ones, up to its own, larger ceiling (disk is still bounded).
        const int MaxNamedCheckpointsKept = 100;

        static string SanitizeLabel(string label)
        {
            if (string.IsNullOrEmpty(label)) return "ckpt";
            var sb = new System.Text.StringBuilder();
            foreach (char ch in label)
                if (char.IsLetterOrDigit(ch) || ch == '-' || ch == '_') sb.Append(ch);
            string cleaned = sb.ToString();
            if (cleaned.Length == 0) return "ckpt";
            return cleaned.Length > 40 ? cleaned.Substring(0, 40) : cleaned;
        }

        /// <summary>
        /// Serialize the live scene to JSON text, dropping only what VaM itself cannot serialize.
        /// </summary>
        /// <remarks>
        /// SHARED by `checkpoint` and `save_scene` (P3-41) rather than copied. Both need the same
        /// three hard-won details, and two copies is how one quietly stops matching the other:
        ///  * `GetSaveJSON(null, true, true)` -- VaM's own call, not a hand-rolled walk;
        ///  * the `ToString("", StringBuilder)` OVERLOAD. The no-arg `ToString()` is a separate,
        ///    buggy overload that NREs;
        ///  * a LAST-RESORT prune when one storable serializes to a tree containing a null node
        ///    (SimpleJSON NREs on it; VaM's own save hits and SWALLOWS the same). Dropped storables
        ///    are REPORTED, never silently lost -- a file with a non-empty drop set is INCOMPLETE
        ///    and the caller has to see that rather than discover it when they load it.
        /// </remarks>
        static bool TrySerializeScene(SuperController sc, out string text, out JSONArray dropped,
                                      out int atomCount, out string error)
        {
            text = null;
            dropped = new JSONArray();
            atomCount = 0;
            error = null;

            JSONClass jc;
            try { jc = sc.GetSaveJSON(null, true, true); }
            catch (Exception e)
            {
                error = "VaM could not serialize the scene: " + e.Message;
                return false;
            }
            if (jc == null)
            {
                error = "GetSaveJSON returned null (scene not serializable right now)";
                return false;
            }

            var sb = new System.Text.StringBuilder();
            try { jc.ToString("", sb); }
            catch (Exception)
            {
                sb = new System.Text.StringBuilder();
                foreach (JSONNode atom in jc["atoms"].AsArray)
                {
                    var stArr = atom["storables"].AsArray;
                    var keep = new JSONArray();
                    for (int i = 0; i < stArr.Count; i++)
                    {
                        try
                        {
                            var probe = new System.Text.StringBuilder();
                            stArr[i].ToString("", probe);
                            keep.Add(stArr[i]);
                        }
                        catch (Exception)
                        {
                            dropped.Add(new JSONData(atom["id"].Value + "/" + stArr[i]["id"].Value));
                        }
                    }
                    atom["storables"] = keep;
                }
                try { jc.ToString("", sb); }
                catch (Exception e2)
                {
                    error = "the scene could not be serialized even after dropping "
                          + dropped.Count + " unserializable storable(s): " + e2.Message;
                    return false;
                }
            }

            atomCount = jc["atoms"].AsArray.Count;
            text = sb.ToString();
            return true;
        }

        JSONNode CheckpointOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string label = SanitizeLabel(args["label"].Value);
            // Invariant: under th-TH the year is Buddhist (2569) and under ar-SA Hijri, while the
            // prune parses the stamp invariantly; the two must agree whatever the user's culture.
            string rel = CheckpointDir + "/" + label + "_"
                       + DateTime.Now.ToString("yyyyMMdd_HHmmss_fff",
                             System.Globalization.CultureInfo.InvariantCulture) + ".json";
            string full = ResolveUnderSaves(rel);
            if (full == null)
                return Err("internal", "refusing a path outside the writable scope");

            string text; JSONArray dropped; int atomCount; string error;
            if (!TrySerializeScene(sc, out text, out dropped, out atomCount, out error))
                return Err("provider_error", error);

            try
            {
                string dir = Path.GetDirectoryName(full);
                if (!Directory.Exists(dir)) Directory.CreateDirectory(dir);
                File.WriteAllText(full, text);
            }
            catch (Exception e)
            {
                return Err("provider_error", "could not write " + rel + ": " + e.Message);
            }

            var content = new JSONClass();
            content["checkpoint"] = rel;
            content["bytes"].AsInt = text.Length;
            content["atoms"].AsInt = atomCount;
            if (dropped.Count > 0)
            {
                content["droppedStorables"] = dropped;
                content["warning"] =
                    "INCOMPLETE CHECKPOINT: " + dropped.Count + " storable(s) could not be "
                    + "serialized and were dropped. Restoring this checkpoint will NOT bring them "
                    + "back. Treat it as a partial undo, not a faithful snapshot.";
            }
            // Never prune the file just written (a clock stepped back makes its stamp the oldest), nor
            // the checkpoint a restore is about to use (`protect`: the hub sets it when it
            // checkpoints before a restore, so restoring the oldest one does not delete it).
            string protect = ResolveUnderSaves(args["protect"].Value);
            JSONArray pruned = PruneCheckpoints(full, protect);
            if (pruned.Count > 0)
            {
                // Refusal audit phase 6b (S1): every deletion is said.
                content["pruned"] = pruned;
                content["prunedNote"] =
                    "the oldest checkpoints were deleted to keep the newest "
                    + MaxCheckpointsKept + " unnamed/automatic ones and "
                    + MaxNamedCheckpointsKept + " named ones. Give a label to keep one "
                    + "apart from the automatic ones.";
            }
            return Ok(content);
        }

        // ---- P3-41: persist live tuning to a scene the CALLER names --------------------------
        //
        // The authoring round-trip's missing half. An agent could compose and adjust a scene and
        // then had nowhere to put it, so every live adjustment was disposable. The serialisation
        // is `checkpoint`'s, unchanged -- only the destination differs.
        //
        // TWO WIRE OPS, NOT ONE OP WITH A FLAG. `save_scene` NEVER overwrites; `overwrite_scene`
        // does, and is published only through the hub's two-call irreversible flow. Writing over
        // an existing scene destroys work that is not ours and cannot be given back -- there is no
        // undo, and "it was only a test scene" is not a judgement this op can make. Splitting the
        // ops means the commit token is bound to the DESTRUCTIVE one (`_op_identity` keys on the
        // wire tool), so a token minted for a plain save can never redeem an overwrite. A boolean
        // argument would have put both behaviours behind one identity.
        JSONNode SaveSceneOp(JSONNode args, bool allowOverwrite)
        {
            string opName = allowOverwrite ? "overwrite_scene" : "save_scene";
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string rel = args == null ? null : args["path"].Value;
            if (string.IsNullOrEmpty(rel))
                return Err("bad_request",
                    "name a 'path' under Saves/, e.g. 'Saves/scene/MyScene.json'");
            if (!rel.EndsWith(".json", StringComparison.OrdinalIgnoreCase))
                return Err("bad_request", "'path' must end in .json");

            string full = ResolveUnderSaves(rel);
            if (full == null)
                return Err("bad_request",
                    "refusing a path outside the writable scope (" + rel + ")");

            bool existed = File.Exists(full);
            if (existed && !allowOverwrite)
                return Err("precondition_failed",
                    rel + " already exists and this op does NOT overwrite. "
                    + "Choose another name, or use the overwrite tool, which requires an explicit "
                    + "two-call confirmation -- overwriting destroys a scene that cannot be "
                    + "recovered.");

            // G-027: VaM's own save (SaveInternalFinish, IL 2026-11-14) runs the before-save hooks,
            // GetSaveJSON, SaveJSONInternal, then the saved hooks. Plugins tidy live state there --
            // Possession Manager re-enables a paused Embody for the save and pauses it after -- so a
            // save without them writes a file a player's save would not. Same hooks here, around the
            // same serialization. Deliberate differences from VaM, each so that every plugin that
            // changed state for the save gets to change it back (review of 91642e8):
            //  * each HANDLER runs on its own, in its own try/catch: VaM's multicast call stops at
            //    the first throw, so one broken plugin would skip every later plugin's restore;
            //  * every before-hook runs; if any threw, nothing is written, and then
            //  * the saved hooks run whatever happened -- so no plugin's after-hook runs without
            //    its own before-hook having been attempted;
            //  * errors are reported per chain, on failure as well as success.
            // Counted BEFORE invoking: a one-shot handler may unsubscribe itself.
            int beforeCount = HookCount(sc.onBeforeSceneSaveHandlers);
            int afterCount = HookCount(sc.onSceneSavedHandlers);
            var beforeErrors = new List<string>();
            List<string> afterErrors;
            JSONNode result;
            try
            {
                result = SaveSceneHooked(sc, opName, rel, full, existed, beforeErrors);
            }
            finally
            {
                afterErrors = InvokeEachSceneHook(sc.onSceneSavedHandlers);
            }
            var hooks = new JSONClass();
            hooks["before"].AsInt = beforeCount;
            hooks["after"].AsInt = afterCount;
            if (beforeErrors.Count > 0) hooks["beforeErrors"] = StringArray(beforeErrors);
            if (afterErrors.Count > 0) hooks["afterErrors"] = StringArray(afterErrors);
            result["content"]["saveHooks"] = hooks;
            if (!result["ok"].AsBool && afterErrors.Count > 0)
                result["error"] = result["error"].Value + " (" + afterErrors.Count
                    + " after-save hook(s) also threw: see content.saveHooks)";
            return result;
        }

        /// <summary>G-027: invoke one of VaM's scene-save hook chains HANDLER BY HANDLER, so one
        /// plugin that throws cannot stop another's. Returns one entry per handler that threw.</summary>
        static List<string> InvokeEachSceneHook(SuperController.OnSceneLoaded hooks)
        {
            var errors = new List<string>();
            if (hooks == null) return errors;
            Delegate[] handlers = hooks.GetInvocationList();
            for (int i = 0; i < handlers.Length; i++)
            {
                try { ((SuperController.OnSceneLoaded)handlers[i])(); }
                catch (Exception e)
                {
                    errors.Add("handler " + (i + 1) + " of " + handlers.Length + ": "
                               + e.GetType().Name + ": " + e.Message);
                }
            }
            return errors;
        }

        static JSONArray StringArray(List<string> items)
        {
            var arr = new JSONArray();
            foreach (string s in items) arr.Add(new JSONData(s));
            return arr;
        }

        static int HookCount(SuperController.OnSceneLoaded hooks)
        {
            return hooks == null ? 0 : hooks.GetInvocationList().Length;
        }

        /// <summary>The save itself, between the hooks: before-save hooks, serialize, write.</summary>
        static JSONNode SaveSceneHooked(SuperController sc, string opName, string rel, string full,
                                        bool existed, List<string> beforeErrors)
        {
            beforeErrors.AddRange(InvokeEachSceneHook(sc.onBeforeSceneSaveHandlers));
            if (beforeErrors.Count > 0)
                return Err("provider_error",
                    beforeErrors.Count + " plugin before-save hook(s) threw ("
                    + beforeErrors[0] + "), so nothing was written -- the scene it would have saved "
                    + "is not the one a player's save gives");

            string text; JSONArray dropped; int atomCount; string error;
            if (!TrySerializeScene(sc, out text, out dropped, out atomCount, out error))
                return Err("provider_error", error);

            try
            {
                string dir = Path.GetDirectoryName(full);
                if (!Directory.Exists(dir)) Directory.CreateDirectory(dir);
                File.WriteAllText(full, text);
            }
            catch (Exception e)
            {
                return Err("provider_error", "could not write " + rel + ": " + e.Message);
            }

            var content = new JSONClass();
            content["scene"] = rel;
            content["bytes"].AsInt = text.Length;
            content["atoms"].AsInt = atomCount;
            // REPORTED so the caller learns it replaced something from the reply rather than from
            // the absence of the file they expected to still be there.
            content["replaced"].AsBool = existed;
            if (dropped.Count > 0)
            {
                content["droppedStorables"] = dropped;
                content["warning"] =
                    "INCOMPLETE SAVE: " + dropped.Count + " storable(s) could not be serialized "
                    + "and are NOT in this file. Loading it will not bring them back.";
            }
            return Ok(content);
        }

        // Oldest first, by TIME. A checkpoint is named "<label>_yyyyMMdd_HHmmss_fff.json", so a NAME
        // sort orders by label first: with 20 kept, a new "before-move" or "auto-before-restore"
        // sorted before every "ckpt_..." and was pruned the moment it was written (eval T09,
        // 2026-11-15). The stamp in the name is the key; the file time is the fallback for a name
        // without one; the full name breaks ties so the order is stable.
        static void SortOldestFirst(List<string> files)
        {
            files.Sort(delegate (string a, string b)
            {
                int byTime = CheckpointTime(a).CompareTo(CheckpointTime(b));
                return byTime != 0 ? byTime : string.CompareOrdinal(a, b);
            });
        }

        static bool SamePath(string a, string b)
        {
            if (string.IsNullOrEmpty(a) || string.IsNullOrEmpty(b)) return false;
            try
            {
                return string.Equals(Path.GetFullPath(a), Path.GetFullPath(b),
                    StringComparison.OrdinalIgnoreCase);
            }
            catch (Exception) { return false; }
        }

        static DateTime CheckpointTime(string path)
        {
            string stem = Path.GetFileNameWithoutExtension(path);
            const int StampLength = 19;   // yyyyMMdd_HHmmss_fff
            if (stem.Length > StampLength)
            {
                DateTime stamp;
                if (DateTime.TryParseExact(stem.Substring(stem.Length - StampLength),
                        "yyyyMMdd_HHmmss_fff", System.Globalization.CultureInfo.InvariantCulture,
                        System.Globalization.DateTimeStyles.None, out stamp))
                    return stamp;
            }
            try { return File.GetLastWriteTime(path); } catch (Exception) { return DateTime.MinValue; }
        }

        // A checkpoint the caller named: not the default "ckpt" and not the hub's automatic
        // "auto-..." ones (refusal audit phase 6b, S1).
        static bool IsNamedCheckpoint(string path)
        {
            string stem = Path.GetFileNameWithoutExtension(path);
            const int StampLength = 20;   // _yyyyMMdd_HHmmss_fff
            DateTime stamp;
            // A file without this op's stamp was not made by it: it counts with the unnamed ones.
            if (stem.Length <= StampLength
                || !DateTime.TryParseExact(stem.Substring(stem.Length - StampLength + 1),
                        "yyyyMMdd_HHmmss_fff", System.Globalization.CultureInfo.InvariantCulture,
                        System.Globalization.DateTimeStyles.None, out stamp))
                return false;
            string label = stem.Substring(0, stem.Length - StampLength);
            return label != "ckpt" && !label.StartsWith("auto-", StringComparison.Ordinal);
        }

        JSONArray PruneCheckpoints(string keep, string protect)
        {
            var pruned = new JSONArray();
            try
            {
                string dir = ResolveUnderSaves(CheckpointDir + "/x");
                if (dir == null) return pruned;
                dir = Path.GetDirectoryName(dir);
                if (!Directory.Exists(dir)) return pruned;
                var named = new List<string>();
                var unnamed = new List<string>();
                foreach (string f in Directory.GetFiles(dir, "*.json"))
                    (IsNamedCheckpoint(f) ? named : unnamed).Add(f);
                PruneOldest(unnamed, MaxCheckpointsKept, keep, protect, pruned);
                PruneOldest(named, MaxNamedCheckpointsKept, keep, protect, pruned);
            }
            catch (Exception) { }
            return pruned;
        }

        static void PruneOldest(List<string> files, int kept, string keep, string protect,
                                JSONArray pruned)
        {
            if (files.Count <= kept) return;
            SortOldestFirst(files);
            int excess = files.Count - kept;
            for (int i = 0; i < files.Count && excess > 0; i++)
            {
                if (SamePath(files[i], keep) || SamePath(files[i], protect)) continue;
                try
                {
                    File.Delete(files[i]);
                    pruned.Add(new JSONData(CheckpointDir + "/" + Path.GetFileName(files[i])));
                }
                catch (Exception) { }
                excess--;
            }
        }

        JSONArray ListCheckpoints()
        {
            var arr = new JSONArray();
            try
            {
                string dir = ResolveUnderSaves(CheckpointDir + "/x");
                if (dir == null) return arr;
                dir = Path.GetDirectoryName(dir);
                if (!Directory.Exists(dir)) return arr;
                var files = new List<string>(Directory.GetFiles(dir, "*.json"));
                SortOldestFirst(files);
                files.Reverse();   // newest first: the one a caller almost always wants
                for (int i = 0; i < files.Count; i++)
                    arr.Add(new JSONData(CheckpointDir + "/" + Path.GetFileName(files[i])));
            }
            catch (Exception) { }
            return arr;
        }

        JSONNode RestoreOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            // DISCOVERY: omitting `checkpoint` LISTS them rather than restoring something arbitrary.
            string path = args["checkpoint"].Value;
            if (string.IsNullOrEmpty(path))
            {
                var listing = new JSONClass();
                listing["checkpoints"] = ListCheckpoints();
                listing["discoveryMeans"] =
                    "Newest first. Pass one as 'checkpoint' to restore it. A restore REPLACES the "
                    + "live scene.";
                return Ok(listing);
            }

            // ONLY OUR OWN CHECKPOINTS. Restoring an arbitrary path would make this a second
            // scene-load that skips load_scene's gating -- the same reason invoke_action refuses
            // file-path actions. A caller who wants to load a scene has load_scene.
            //
            // CHECK THE RESOLVED PATH, NOT THE STRING. The first version compared the raw argument
            // against the directory prefix, and a mutation test caught the consequence:
            // "Saves/vam_mcp/checkpoints/../sneaky.json" STARTS WITH the prefix and then resolves
            // outside it. A lexical prefix test on an un-normalised path is the classic traversal
            // bug, so resolution comes first and the comparison happens on the real location.
            string normalized = path.Replace('\\', '/');
            string full = ResolveUnderSaves(normalized);
            if (full == null)
                return Err("bad_request", "path escapes the writable scope: " + path);

            string ckptRoot = ResolveUnderSaves(CheckpointDir + "/x");
            ckptRoot = ckptRoot == null ? null : Path.GetDirectoryName(ckptRoot);
            if (ckptRoot == null
                || !full.StartsWith(ckptRoot + Path.DirectorySeparatorChar,
                                    StringComparison.OrdinalIgnoreCase))
                return Err("bad_request",
                    "'" + path + "' is not a checkpoint this tool wrote. Only paths under "
                    + CheckpointDir + " can be restored; use load_scene for an arbitrary scene.");
            // REFUSE rather than silently no-op -- the acceptance clause names this case directly.
            if (!File.Exists(full))
            {
                var e = new JSONClass();
                e["checkpoint"] = path;
                e["checkpoints"] = ListCheckpoints();
                return Err("not_found",
                    "no such checkpoint '" + path + "'. Nothing was changed.", e);
            }

            // Same blind spot as load_scene: VaM ignores a load while one runs.
            if (sc.isLoading)
                return Err("indeterminate",
                    "VaM is already loading a scene and ignores another load until it "
                    + "finishes. Nothing was started; check vam_core_get_state and retry when loading is false.");

            // REUSES load_scene's coroutine, deliberately: a restore IS a scene load, and that path
            // already carries the settle gate and the content-drop recovery that a raw
            // SuperController.Load does not. Re-implementing it here would mean maintaining two
            // scene-load paths that must not drift.
            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            JSONClass rec = BeginLastLoad("restore", normalized, args);
            try { started = StartCoroutine(GuardLoad(LoadSceneCo(reply, sc, normalized, SceneLoadCeilingSec, true, false, false, false, rec), reply, rec)); }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] restore coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                FailUnstarted(rec, "could not be started (plugin host inactive)");
                return Err("internal", "could not be started (plugin host inactive)");
            }
            // The SENTINEL, not null: Dispatch checks reference equality against AsyncPending to
            // know the coroutine will reply. Returning null would have made Pump send its own reply
            // AND the coroutine send another -- two replies for one request.
            return AsyncPending;
        }

        /// <summary>Does VaM resolve this path? Read-only; the hub asks it before a load_scene
        /// preview mints a token and before the commit's checkpoint (final review 2026-11-18), so a
        /// scene VaM cannot find costs nothing. Same call SuperController.Load gates on.</summary>
        JSONNode FileExistsOp(JSONNode args)
        {
            string path = args["path"].Value;
            if (string.IsNullOrEmpty(path)) return Err("bad_request", "requires a 'path'");
            var c = new JSONClass();
            c["path"] = path;
            c["exists"] = BoolNode(SceneFileExists(path));
            return Ok(c);
        }

        static bool SceneFileExists(string scene)
        {
            try { return MVR.FileManagement.FileManager.FileExists(scene, false, false); }
            catch (Exception) { return false; }
        }

        JSONNode LoadScene(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string scene = args["path"].Value;
            // P1-7 (c): `new` = VaM's own NewScene() -- a MODE of load_scene, so it inherits the
            // two-call gate and the auto-checkpoint. Exactly one of a path or `new`.
            bool isNew = _TruthyOr(args["new"], false);
            if (isNew && !string.IsNullOrEmpty(scene))
                return Err("bad_request", "give a 'path' OR new:true, not both");
            if (isNew && _TruthyOr(args["merge"], false))
                return Err("bad_request", "new:true replaces the scene; it cannot merge");
            if (!isNew && string.IsNullOrEmpty(scene))
                return Err("item_missing", "requires a 'path' (or new:true)");
            // VaM ignores a load while one runs (LoadInternal IL: "Can't load another until
            // complete"), so this op would wait out the OTHER load and report it as its own.
            if (sc.isLoading)
                return Err("indeterminate",
                    "VaM is already loading a scene and ignores another load until it "
                    + "finishes. Nothing was started; check vam_core_get_state and retry when loading is false.");
            // REFUSE A PATH VaM CANNOT FIND (task eval 2026-11-18, T12). SuperController.Load fails
            // SILENTLY on one: the previous scene stays up with its committed name, so the settle
            // gate below passed at once and the op reported a reload that never happened. VaM's own
            // resolver decides, so a package scene (Creator.Package.1:/Saves/scene/X.json) counts.
            if (!isNew && !SceneFileExists(scene))
                return Err("not_found",
                    "no scene file '" + scene + "'. Give the path VaM loads, such as "
                    + "Saves/scene/MyScene.json or Creator.Package.1:/Saves/scene/MyScene.json "
                    + "(vam_find_content lists installed scenes). Nothing was changed.");

            // Caller-settable bound, same shape as mount_package: an agent may want to give up
            // sooner than the generous default rather than block its own budget.
            float timeout = SceneLoadTimeout(args);

            // Recovery defaults ON: a scene that silently lost 34 of 38 items is not what the
            // caller asked for, and leaving it broken by default would make the verification a
            // report nobody can act on. `recover:false` opts out for a caller who wants the raw
            // observation.
            bool recover = true;
            // P3-40: `_TruthyOr`, not a raw string compare. `!= "false"` honoured the literal and
            // read "0"/"no" as TRUE, so a caller trying to DISABLE recovery got it enabled.
            recover = _TruthyOr(args["recover"], recover);

            // WARN BY DEFAULT, REFUSE ON REQUEST. The guard cannot know a crash is certain -- the
            // sibling's case was a LARGE on-demand package -- and refusing every scene with a
            // disabled-package CUA would block loads that work fine. So the default reports the
            // risk and the fix; `strict:true` is for a caller who would rather not gamble.
            // P3-40: `== "true"` ignored "1"/"yes" entirely -- it failed SAFE (strict off) but did
            // not do what the caller asked.
            bool strict = _TruthyOr(args["strict"], false);

            // P1-5 (a): VaM's LoadMerge -- ADD the file's atoms to the open scene instead of replacing
            // it. IL: the same LoadInternal as Load, so the same readiness gate below applies.
            bool merge = _TruthyOr(args["merge"], false);

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            JSONClass rec = BeginLastLoad("load_scene", isNew ? "(VaM's new scene)" : scene, args);
            try { started = StartCoroutine(GuardLoad(LoadSceneCo(reply, sc, scene, timeout, recover, strict, merge, isNew, rec), reply, rec)); }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] load_scene coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                FailUnstarted(rec, "could not be started (plugin host inactive)");
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        // WHY THIS WAITS (P1-24). `SuperController.Load` STARTS a load; it does not finish one. The
        // op used to return {loaded: scene} the instant Load was called, so an agent that then asked
        // for the atom list got the PREVIOUS scene, or a half-built one, and nothing in the reply
        // hinted at it. A VaM load runs tens of seconds with multi-second freezes.
        //
        // The gate is the same one `ping` already uses -- not loading, a COMMITTED scene name, and
        // settle frames past the last onSceneLoaded -- because a scene launched by path has no name
        // until it commits, which is exactly the window to exclude.
        //
        // A TIMEOUT REPORTS ready=false RATHER THAN FAILING. The load may still be running: calling
        // that an error would tell the agent something untrue. It says what it observed and lets the
        // caller decide, which is the same stance mount_package takes.
        System.Collections.IEnumerator LoadSceneCo(AsyncReply reply, SuperController sc,
                                                   string scene, float timeout,
                                                   bool recover, bool strict, bool merge,
                                                   bool isNew = false, JSONClass rec = null)
        {
            var content = new JSONClass();
            content["loaded"] = isNew ? "(VaM's new scene)" : scene;
            if (isNew)
            {
                // P1-7 (c). No file: NewScene (IL) may load an EMBEDDED scene, so there is nothing to
                // read for the crash pre-flight or to verify content against afterwards.
                content["new"].AsBool = true;
                content["verificationSkipped"] = "new scene: there is no file to verify content "
                    + "against (VaM may load its embedded default), so content check and recovery "
                    + "did not run";
                recover = false;
            }
            if (merge)
            {
                content["merged"].AsBool = true;
                // Recovery maps the FILE's Persons to LIVE Persons by ORDER; a merged scene has extra
                // Persons, so recovering could dress the wrong one. Skipped, and said.
                if (recover)
                    content["recoverySkipped"] = "merge-load: content recovery maps the file's people "
                        + "to live people by order, and a merged scene has extra people, so it was not run";
                recover = false;
            }

            // READ ONCE, use twice: the crash guard needs the file BEFORE the load and the content
            // verification needs it after. Reading twice would also mean the two could disagree if
            // the file changed underneath.
            string sceneJson = null;
            if (!isNew)
            {
                try { sceneJson = MVR.FileManagement.FileManager.ReadAllText(scene); }
                catch (Exception) { }
            }

            // P1-29 PRE-FLIGHT. This has to happen BEFORE Load, because the failure it guards is a
            // NATIVE crash DURING scene init -- there is no "after" to report from. The sibling saw
            // a CUA referencing a large on-demand package make VPB mount the whole thing mid-init
            // and take the process down with no managed stacktrace.
            JSONClass risk = PreflightCuaPackages(sceneJson, scene);
            if (risk != null)
            {
                content["cuaRisk"] = risk;
                if (strict)
                {
                    // REFUSED, and nothing was loaded -- the caller asked not to gamble.
                    FinishLoad(reply, Err("precondition_failed",
                        "refused: " + risk["summary"].Value
                            + ". Enable the package(s) first, or pass strict:false to load anyway.",
                        content), rec);
                    yield break;
                }
            }

            string failure = null;
            // A LOAD IS NOW IN FLIGHT, and we know it because we started it. Observing `isLoading`
            // is not enough on its own: a load can be requested and its name not commit without any
            // frame catching the flag up, which is precisely the window where a mutation is
            // silently reverted. Cleared by OnSceneLoaded.
            if (!_loadPending) BumpSceneGeneration();   // G-034: a load STARTED
            _loadPending = true;
            try
            {
                if (isNew) sc.NewScene();
                else if (merge)
                {
                    _mergePending = true;   // its scene-loaded event keeps the open scene's markers
                    sc.LoadMerge(scene);
                }
                else sc.Load(scene);
            }
            catch (Exception e) { failure = e.Message; }
            if (failure != null)
            {
                // Nothing started, so no scene-loaded event will clear these.
                _loadPending = false;
                _mergePending = false;
                FinishLoad(reply, Err("internal", "load failed: " + failure), rec);
                yield break;
            }

            float t0 = Time.realtimeSinceStartup;
            bool ready = false;
            LoadPhase(rec, "commit");
            while (Time.realtimeSinceStartup - t0 < timeout)
            {
                if (Ready())
                {
                    ready = true;
                    break;
                }
                yield return new WaitForEndOfFrame();
            }

            content["ready"].AsBool = ready;
            content["waitedSec"].AsFloat = Time.realtimeSinceStartup - t0;
            content["sceneName"] = sc.LoadedSceneName ?? "";

            // P3-31: hold until the atom-uid SET stops changing. Reported on its OWN clock --
            // `waitedSec` is the commit wait, `uidSettleSec` is this one, and collapsing them would
            // hide which half was slow.
            if (ready)
            {
                string previous = null;
                int stable = 0;
                int samples = 0;
                float uidT0 = Time.realtimeSinceStartup;
                float uidBudget = UidSettleBudget(timeout);
                LoadPhase(rec, "uidSettle");
                while (Time.realtimeSinceStartup - uidT0 < uidBudget)
                {
                    string fingerprint = AtomUidFingerprint(sc);
                    stable = (previous != null && fingerprint == previous) ? stable + 1 : 0;
                    previous = fingerprint;
                    samples++;
                    if (stable >= UidStableSamples) break;
                    for (int i = 0; i < UidSampleFrames; i++) yield return new WaitForEndOfFrame();
                }
                content["uidSettleSec"].AsFloat = Time.realtimeSinceStartup - uidT0;
                content["uidSamples"].AsInt = samples;
                // An OBSERVATION, not a verdict: running out of budget here means the set was still
                // moving, which the caller needs told rather than hidden behind ready=true.
                content["uidStable"].AsBool = stable >= UidStableSamples;
            }
            // Only verify a scene that actually committed: checking catalogs mid-load would report
            // "missing" for content still on its way in, which is the false alarm that trains a
            // caller to ignore the field.
            LoadPhase(rec, "verify");
            if (ready && !isNew) VerifySceneContent(sc, scene, sceneJson, content);
            // RECOVER ONLY THE GAPS the check found. Re-mounting everything would be slower and
            // would touch content that arrived fine; the whole point of verifying first is to know
            // which items actually need help.
            // Timed on its OWN clock (2026-11-20): recovery is noise in a load-time comparison, so
            // the hub reports it apart from the settle wait. 0 when it did not run.
            content["recoverySec"].AsFloat = 0f;
            // Review M6: only after a check that RAN (an unreadable file has no `complete`, which
            // used to read as "incomplete" and run a recovery over nothing, reported complete).
            if (ready && recover && content["contentCheck"] != null
                && content["contentCheck"]["checked"].AsBool
                && !content["contentCheck"]["complete"].AsBool)
            {
                float recT0 = Time.realtimeSinceStartup;
                LoadPhase(rec, "recovery");
                yield return StartCoroutine(RecoverMissingContent(sc, content, RecoveryBudget(timeout)));
                content["recoverySec"].AsFloat = Time.realtimeSinceStartup - recT0;
            }
            else
            {
                // Validation of #266: recoverySec 0 alone reads like "complete"; say why it did not run.
                // Review I2: a new scene and a merge force recovery off themselves; say which.
                content["recoveryNotRun"] = !ready ? "the scene did not commit"
                    : isNew ? "a new scene"
                    : merge ? "a merge-load"
                    : !recover ? "recover:false"
                    : content["contentCheck"] == null || !content["contentCheck"]["checked"].AsBool
                        ? "the content check could not run"
                    : "nothing was missing";
            }
            if (!ready)
                content["note"] =
                    "the scene did not commit within " + timeout + "s. It may still be "
                    + "loading -- this is what was OBSERVED, not a failure verdict. Re-check with "
                    + "ping before acting on the scene.";
            FinishLoad(reply, Ok(content), rec);
        }


        /// <summary>
        /// An order-independent signature of the scene's atom uids (P3-31). Sorted, so a set that
        /// merely enumerates differently does not read as a change.
        /// </summary>
        static string AtomUidFingerprint(SuperController sc)
        {
            var uids = new List<string>();
            foreach (Atom a in sc.GetAtoms())
                uids.Add(a != null ? (a.uid ?? "") : "");
            uids.Sort(StringComparer.Ordinal);
            return string.Join("|", uids.ToArray());
        }


        // P1-24 clause 2: did the scene's content actually ARRIVE?
        //
        // The sibling measured 34 of 38 clothing/hair items silently dropping on a bridge load --
        // and HAIR LOGS NOTHING AT ALL, so the VaM log cannot be the observable. The scene file
        // states what was INTENDED; the live Person's catalog states what exists. Comparing them is
        // the only honest way to know, and it is exactly the "verify by effect" rule.
        //
        // PERSONS ARE MATCHED BY ORDER, not by uid, because VaM RENAMES atoms on load when a uid
        // collides (Person -> Person#2). Matching by name would silently compare the wrong pair and
        // report every item of both as missing.
        //
        // READ-ONLY. This reports; it does not recover. Recovery is the remaining clause, and
        // conflating them would mean a verification step that mutates the scene it is judging.
        /// <summary>A scene file read once and parsed once: diagnose and repair hand the SAME parse to
        /// the content check and the plugin check (a scene with Timeline or morph data runs to many
        /// MB, and a parse is a main-thread hitch and a large allocation).</summary>
        internal sealed class ParsedScene
        {
            public string Raw;
            public JSONNode Root;
            public string Error;
        }

        static ParsedScene ParseScene(string raw)
        {
            var p = new ParsedScene { Raw = raw };
            if (raw == null) return p;
            try { p.Root = JSON.Parse(raw); }
            catch (Exception e) { p.Error = e.Message; }
            if (p.Root == null && p.Error == null) p.Error = "not JSON";
            return p;
        }

        void VerifySceneContent(SuperController sc, string scenePath, string raw,
                                JSONClass content)
        {
            VerifySceneContent(sc, scenePath, ParseScene(raw), content);
        }

        void VerifySceneContent(SuperController sc, string scenePath, ParsedScene parsed,
                                JSONClass content)
        {
            var report = new JSONClass();
            if (parsed.Raw == null)
            {
                // Not a load failure: the scene IS loaded. Only the check could not run, and saying
                // so beats reporting zero missing items as though everything were fine.
                report["checked"].AsBool = false;
                report["note"] = "could not read the scene file to verify content";
                content["contentCheck"] = report;
                return;
            }

            var intended = new List<KeyValuePair<string, bool>>();  // item id -> isHair
            var perPerson = new List<List<KeyValuePair<string, bool>>>();
            try
            {
                if (parsed.Error != null) throw new Exception(parsed.Error);
                JSONNode root = parsed.Root;
                JSONNode atoms = root["atoms"];
                for (int i = 0; i < atoms.Count; i++)
                {
                    if (atoms[i]["id"] == null) continue;
                    if ((atoms[i]["type"].Value ?? "") != "Person") continue;
                    var wanted = new List<KeyValuePair<string, bool>>();
                    JSONNode storables = atoms[i]["storables"];
                    for (int j = 0; j < storables.Count; j++)
                    {
                        if ((storables[j]["id"].Value ?? "") != "geometry") continue;
                        CollectItems(storables[j]["clothing"], false, wanted);
                        CollectItems(storables[j]["hair"], true, wanted);
                    }
                    perPerson.Add(wanted);
                    intended.AddRange(wanted);
                }
            }
            catch (Exception e)
            {
                report["checked"].AsBool = false;
                report["note"] = "scene JSON could not be parsed for verification: " + e.Message;
                content["contentCheck"] = report;
                return;
            }

            var live = new List<DAZCharacterSelector>();
            foreach (Atom a in sc.GetAtoms())
            {
                if (a == null || a.type != "Person") continue;
                DAZCharacterSelector dcs = null;
                try { dcs = a.GetStorableByID("geometry") as DAZCharacterSelector; }
                catch (Exception) { }
                if (dcs != null) live.Add(dcs);
            }

            var missing = new JSONArray();
            int present = 0;
            int notWorn = 0;
            for (int i = 0; i < perPerson.Count; i++)
            {
                // BY ORDER. A file-Person with no live counterpart means the scene has fewer
                // Persons than it declared -- itself worth reporting rather than skipping.
                DAZCharacterSelector dcs = i < live.Count ? live[i] : null;
                for (int j = 0; j < perPerson[i].Count; j++)
                {
                    string item = perPerson[i][j].Key;
                    bool hair = perPerson[i][j].Value;
                    DAZDynamicItem di = dcs != null ? FindDynamicItem(dcs, hair, item) : null;

                    // CATALOGUED IS NOT WORN, and conflating them let a scene report HEALTHY while
                    // a declared item was not on the Person (P3-08 defect 1, measured live: after a
                    // fetch+refresh the package was resolved/enabled/usable with 31 entries,
                    // `missing` was EMPTY, repair had nothing to do -- and `content-status` said the
                    // item was INACTIVE). The check asked `FindDynamicItem(...) != null`, which is
                    // catalog MEMBERSHIP, so once the refresh repopulated the catalog the gap became
                    // invisible to both diagnose and repair.
                    //
                    // WHY THIS IS SAFE HERE AND WAS NOT SAFE EVERYWHERE. An item is routinely
                    // catalogued a MOMENT BEFORE it activates, so during a load this would fire on
                    // content that is simply still arriving -- false alarms that train a caller to
                    // ignore the field. `load_scene` only verifies AFTER its settle gate, which is
                    // the thing that exists to prevent exactly that; `diagnose_scene` is an explicit
                    // query a caller chose to make. Preventing the mid-load false alarm is the
                    // SETTLE GATE's job, not a reason for the check to under-report.
                    //
                    // REPORTED IN `missing` RATHER THAN A SEPARATE LIST, deliberately: the recovery
                    // walks `missing`, and for a catalogued-but-unworn item its `TryActivate` step
                    // is precisely the fix. A separate list would have made diagnose honest and left
                    // repair unable to act on it.
                    bool worn = ItemObjectActive(di);
                    if (di != null && worn) { present++; continue; }

                    var row = new JSONClass();
                    row["item"] = item;
                    row["kind"] = hair ? "hair" : "clothing";
                    row["personIndex"].AsInt = i;
                    if (dcs == null)
                        row["reason"] = "the scene declared more Persons than loaded";
                    else if (di == null)
                        row["reason"] = "declared by the scene but not in the Person's catalog";
                    else
                    {
                        row["reason"] = "in the Person's catalog but NOT WORN -- the package is "
                            + "installed and indexed, and the item is simply not on the Person";
                        row["catalogued"].AsBool = true;
                        notWorn++;
                    }
                    missing.Add(row);
                }
            }

            report["checked"].AsBool = true;
            report["intended"].AsInt = intended.Count;
            report["present"].AsInt = present;
            // Split out so a caller can tell the two gaps apart without parsing prose: an item that
            // is not installed needs a FETCH, one that is catalogued-but-unworn needs an ACTIVATE.
            report["cataloguedNotWorn"].AsInt = notWorn;
            report["missing"] = missing;
            // ONE field that answers "is this scene what the file asked for", so a caller never has
            // to infer it from two counts.
            report["complete"].AsBool = missing.Count == 0;
            report["personsInFile"].AsInt = perPerson.Count;
            report["personsLive"].AsInt = live.Count;
            content["contentCheck"] = report;
        }

        static void CollectItems(JSONNode list, bool hair, List<KeyValuePair<string, bool>> into)
        {
            if (list == null) return;
            for (int i = 0; i < list.Count; i++)
            {
                string id = list[i]["id"].Value;
                if (string.IsNullOrEmpty(id)) continue;
                // `enabled:"false"` means the scene deliberately turned the item off, so its absence
                // is intended, not a drop. SimpleJSON gives every scalar as a STRING.
                string enabled = list[i]["enabled"].Value;
                if (enabled == "false") continue;
                into.Add(new KeyValuePair<string, bool>(id, hair));
            }
        }


        // P1-24 clause 3: put back ONLY what the check found missing.
        //
        // Reuses `MountCoreCo` (the shared mount, with its VPB register + entry-rebuild recovery)
        // and `TryActivate` (the shared bool-param-then-native toggle), so recovery cannot drift
        // from what wear_item does. Writing a second mount or a second toggle here is exactly how
        // two paths end up disagreeing about what "worn" means.
        //
        // A PACKAGE THAT IS NOT INSTALLED IS REPORTED AS SUCH, NOT AS A FAILURE. Nothing the hub
        // can do will conjure content the machine does not have, and calling that a failure sends a
        // caller to debug the wrong thing -- it is a shopping list, not a bug.
        System.Collections.IEnumerator RecoverMissingContent(SuperController sc, JSONClass content,
                                                             float timeout)
        {
            JSONNode missing = content["contentCheck"]["missing"];
            var results = new JSONArray();
            int recovered = 0, notInstalled = 0, skipped = 0, timedOut = 0;

            // ONE WALL-CLOCK DEADLINE FOR THE WHOLE RECOVERY, not `timeout` per item (measured twice,
            // 2026-07-31: N absent items cost N x timeout). Work past it is SKIPPED AND REPORTED.
            //
            // TWO PASSES (validation of #266 + its review): one item that never appears used nearly
            // all of the 120 s load budget and nine were never tried. So pass 1 gives each item at
            // most RecoveryItemBudgetSec; an item that ran out of time there is queued, and pass 2
            // gives the queued items whatever budget remains -- no item is starved while time is
            // left (a legitimately slow mount still gets it), and none blocks the rest.
            float deadline = Time.realtimeSinceStartup + Mathf.Max(0f, timeout);

            var persons = new List<Atom>();
            foreach (Atom a in sc.GetAtoms())
                if (a != null && a.type == "Person") persons.Add(a);

            var retry = new List<int>();
            var rows = new JSONClass[missing.Count];
            for (int i = 0; i < missing.Count; i++)
            {
                var row = new JSONClass();
                row["item"] = missing[i]["item"].Value;
                row["kind"] = missing[i]["kind"].Value;
                rows[i] = row;
                results.Add(row);
                bool again = false;
                yield return StartCoroutine(RecoverItemCo(missing[i], persons, row, deadline, timeout,
                    RecoveryItemBudgetSec, done => again = done));
                if (again) retry.Add(i);
            }
            foreach (int i in retry)
            {
                bool unused = false;
                yield return StartCoroutine(RecoverItemCo(missing[i], persons, rows[i], deadline, timeout,
                    float.MaxValue, done => unused = done));
            }
            foreach (JSONClass row in rows)
            {
                string o = row["outcome"].Value;
                if (o == "recovered") recovered++;
                else if (o == "package_not_installed") notInstalled++;
                else if (o == "skipped_deadline") skipped++;
                else if (o == "timed_out") timedOut++;
            }

            var report = new JSONClass();
            report["attempted"].AsInt = missing.Count;
            report["recovered"].AsInt = recovered;
            report["packageNotInstalled"].AsInt = notInstalled;
            report["skippedAfterDeadline"].AsInt = skipped;
            report["timedOut"].AsInt = timedOut;
            report["items"] = results;
            // `complete` means every gap was CLOSED; a missing package, a skip or a timeout leaves it
            // false on purpose (`skippedAfterDeadline`/`timedOut` say a retry is worth attempting).
            report["complete"].AsBool = recovered == missing.Count;
            content["recovery"] = report;
        }

        /// <summary>One recovery attempt for one missing item, at most `itemCap` of what remains.
        /// Writes the item's row; calls `queued(true)` when the attempt ran out of time at the cap
        /// with budget still left after it (pass 2 tries it again with the remainder).</summary>
        System.Collections.IEnumerator RecoverItemCo(JSONNode m, List<Atom> persons, JSONClass row,
            float deadline, float timeout, float itemCap, Action<bool> queued)
        {
            string item = m["item"].Value;
            bool wantHair = m["kind"].Value == "hair";
            int personIndex = m["personIndex"].AsInt;
            if (personIndex >= persons.Count)
            {
                row["outcome"] = "no_person";
                row["detail"] = "the scene declared more Persons than loaded, so there is "
                    + "nothing to put this item on";
                yield break;
            }
            Atom atom = persons[personIndex];
            DAZCharacterSelector dcs = null;
            try { dcs = atom.GetStorableByID("geometry") as DAZCharacterSelector; }
            catch (Exception) { }
            if (dcs == null)
            {
                row["outcome"] = "no_geometry";
                yield break;
            }
            string pkg = MountPackageFor(item);

            float remaining = deadline - Time.realtimeSinceStartup;
            if (remaining <= 0f)
            {
                if (row["outcome"].Value == "timed_out") yield break;   // pass 2, nothing left
                row["outcome"] = "skipped_deadline";
                row["package"] = pkg;
                row["detail"] = "the recovery's " + timeout + "s budget was spent before "
                    + SkippedDeadlineDetail;
                yield break;
            }

            var outcome = new MountOutcome { FailFastIfUnknown = true };
            var stepFailures = new List<string>();
            var stepContent = new JSONClass();
            float budget = Mathf.Min(remaining, itemCap);
            yield return StartCoroutine(MountCoreCo(pkg, atom.uid, budget, item, wantHair,
                                                    stepContent, stepFailures, outcome));
            row["package"] = pkg;
            float waited = row["waitedSec"].AsFloat + stepContent["waitedSec"].AsFloat;
            EngagementWindow.PutFinite(row, "waitedSec", waited);

            if (outcome.Item == null)
            {
                bool lacks = stepContent["notInPackage"].AsBool;
                if (outcome.TimedOut)
                {
                    row["outcome"] = "timed_out";
                    row["detail"] = "the package is known but the item did not appear within "
                        + waited.ToString("0.#", CultureInfo.InvariantCulture) + " s -- NOT a verdict "
                        + "that it cannot be recovered; run vam_core_repair_scene to give it longer";
                    if (budget < remaining) queued(true);   // capped with time left: pass 2
                    yield break;
                }
                bool absent = outcome.NotFound || stepContent["entryCount"].AsInt == 0;
                row["outcome"] = absent ? "package_not_installed"
                    : (lacks ? "not_in_package" : "not_recovered");
                string lacksDetail = "";
                foreach (string f in stepFailures)
                    if (f.Contains("does not contain")) { lacksDetail = f; break; }
                row["detail"] = absent
                    ? "package '" + pkg + "' is not known to VaM or VPB on this machine (no file "
                      + "entries) -- it is not installed, so no amount of retrying will produce the item"
                    : (lacks ? lacksDetail
                       : "the package mounted but the item did not appear in the catalog");
                yield break;
            }

            string via, err;
            bool toggled = TryActivate(dcs, outcome.Item, wantHair, true, out via, out err);
            row["outcome"] = toggled ? "recovered" : "activation_failed";
            row["activatedVia"] = via;
            if (!toggled) row["detail"] = err ?? "unknown reason";
            else row.Remove("detail");
        }


        // P1-29: does this scene reference a CUA whose package is not ENABLED?
        //
        // The sibling watched a CustomUnityAsset pointing at a large on-demand package make VPB
        // mount the entire package during scene init, and VaM died natively -- no managed
        // stacktrace, just a log that stops. Their validated fix is to enable the package
        // PERSISTENTLY first, then reference the CUA, which is exactly what this reports.
        //
        // IT RUNS BEFORE THE LOAD because there is no "after" for a process that died. Returns null
        // when nothing is risky, so the caller adds no field to a clean report -- a warning that
        // appears on every load is one nobody reads.
        //
        // IT WARNS, IT DOES NOT ASSERT A CRASH. The evidence is one large package; a small disabled
        // package may load fine. Saying "this will crash" would be a claim the evidence does not
        // support, and refusing by default would block scenes that work.
        //
        // UI gaps (d), 2026-11-20: `SELF:/...` is the scene's OWN package (MacGruber's Benchmark
        // references its CUA so). It is substituted with the scene ref's package uid and checked
        // like any other -- flagged only when that package really is installed but disabled. A
        // loose scene's SELF is loose content (no package risk), and a uid the lookup cannot place
        // (a `.latest` ref) is not flagged: the scene is being loaded from it.
        JSONClass PreflightCuaPackages(string sceneJson, string scene)
        {
            if (string.IsNullOrEmpty(sceneJson)) return null;
            int sceneSep = string.IsNullOrEmpty(scene) ? -1 : scene.IndexOf(":/");
            string scenePackage = sceneSep > 0 ? scene.Substring(0, sceneSep) : null;
            var risky = new JSONArray();
            var seen = new List<string>();
            try
            {
                JSONNode root = JSON.Parse(sceneJson);
                JSONNode atoms = root["atoms"];
                for (int i = 0; i < atoms.Count; i++)
                {
                    if ((atoms[i]["type"].Value ?? "") != "CustomUnityAsset") continue;
                    JSONNode storables = atoms[i]["storables"];
                    for (int j = 0; j < storables.Count; j++)
                    {
                        string url = storables[j]["assetUrl"].Value;
                        if (string.IsNullOrEmpty(url)) continue;
                        int sep = url.IndexOf(":/");
                        if (sep <= 0) continue;   // a loose file, not a packaged asset
                        string pkg = url.Substring(0, sep);
                        bool self = pkg == "SELF";
                        if (self)
                        {
                            if (scenePackage == null) continue;   // a loose scene: loose content
                            pkg = scenePackage;
                        }
                        if (seen.Contains(pkg)) continue;
                        seen.Add(pkg);

                        MVR.FileManagement.VarPackage vp = GetPackageSafe(pkg);
                        if (self && vp == null) continue;   // unplaceable: the scene loads from it
                        bool enabled = false;
                        try { enabled = vp != null && vp.Enabled; }
                        catch (Exception) { }
                        if (enabled) continue;

                        var row = new JSONClass();
                        row["package"] = pkg;
                        row["atom"] = atoms[i]["id"].Value ?? "";
                        // "installed but disabled" and "absent" need different fixes, so they are
                        // not collapsed into one word.
                        row["state"] = vp == null ? "not_installed" : "installed_but_disabled";
                        risky.Add(row);
                    }
                }
            }
            catch (Exception)
            {
                return null;   // an unparseable scene is the content check's problem, not this one
            }

            if (risky.Count == 0) return null;
            var report = new JSONClass();
            report["packages"] = risky;
            report["summary"] = "this scene references " + risky.Count
                + " CustomUnityAsset package(s) that are not enabled; a large on-demand package "
                + "mounted during scene init has crashed VaM natively (no managed stacktrace). "
                + "Enable them persistently first, then load";
            // G-037 item 5: one batch mount takes them all, in one call and one deadline.
            var names = new List<string>();
            for (int i = 0; i < risky.Count && i < MaxMountBatch; i++)
                names.Add("\"" + risky[i]["package"].Value + "\"");
            report["advice"] = "vam_core_mount_package {packages: [" + string.Join(", ", names.ToArray())
                + "]} (enable: true for one the user disabled)"
                + (risky.Count > MaxMountBatch
                    ? ", then the other " + (risky.Count - MaxMountBatch) + " in a second call"
                    : "")
                + ", then retry the load";
            return report;
        }

        // Screenshot now lives in CaptureOps.cs on the multi-frame (coroutine) op path.
        //
        // It used to be `ScreenCapture.CaptureScreenshot(path)` -- fire-and-forget, answering with
        // {pending:true} and leaving the hub to poll the filesystem for a file that might never appear.
        // That could not hide the monitor UI, could not settle cloth/hair, could not scale or grade the
        // frame, could not detect a blank capture, and wrote wherever it was pointed. The coroutine path
        // replaces all of that with a single response that describes the image that actually exists.
        JSONNode RemoveAtom(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string atomUid = args["atom"].Value;
            var atom = sc.GetAtomByUid(atomUid);
            if (atom == null) return Err("item_missing", "no atom '" + atomUid + "'");
            try { sc.RemoveAtom(atom); }
            catch (Exception e) { return Err("internal", "remove failed: " + e.Message); }
            // VERIFY BY EFFECT (P05-4 e). VaM's RemoveAtom returns silently, removing nothing, for an
            // atom already marked `destroyed` (IL); a reply of "removed" would then be a lie.
            if (sc.GetAtomByUid(atomUid) != null)
                return Err("readback_mismatch",
                    "'" + atomUid + "' is still in the scene after RemoveAtom (VaM "
                    + "leaves an atom it is already destroying); re-read with list_atoms");
            var content = new JSONClass();
            content["removed"] = atomUid;
            return Ok(content);
        }

        // --- P2-04/P2-05: the third-party 4-storable ABI ----------------------------------------
        // A plugin publishes tools by exposing FOUR storable members on its own config storable:
        //   vamMcpManifest (string, READ)  - the manifest JSON, marked `vam_mcp_manifest`
        //   vamMcpArgs     (string, WRITE) - the hub writes the call arguments here
        //   vamMcpInvoke   (action)        - the hub fires this to execute
        //   vamMcpResult   (string, READ)  - the hub polls this for {status, ...}
        // Only an EXPLICIT marker is enumerated -- a tool set is never inferred from arbitrary
        // plugin params (SPEC sec 5). Discovery is READ-ONLY; nothing here trusts the content, which
        // the hub parses fail-closed and floors to `destructive` before it is ever invocable.
        const string ManifestParam = "vamMcpManifest";
        const string ArgsParam = "vamMcpArgs";
        const string InvokeAction = "vamMcpInvoke";
        const string ResultParam = "vamMcpResult";

        // P2-13: a manifest is UNTRUSTED and arrives over a shared framed socket, so cap it HERE as
        // well as hub-side -- an oversized one is dropped with a reason, never relayed.
        const int MaxManifestChars = 65536;
        // ...but a PER-ROW cap alone does not bound the RESPONSE. ~130 hosts each just under the
        // row cap still blows the 8 MiB frame, and that failure is aggregate: it takes discovery
        // down for every innocent plugin too, which is precisely the "never fatal to the whole
        // sweep" rule inverted (security review MAJOR). So bound the running total and the row
        // count as well, and report the truncation instead of silently returning a short list.
        const int MaxSweepChars = 2 * 1024 * 1024;
        const int MaxSweepRows = 256;

        // P2-16 (root-caused live 2026-07-25). The first cut of this swept `atom.GetStorableIDs()`
        // for ids starting "plugin#" and found ZERO while the plugin's storable was demonstrably
        // present and resolvable by id. IL says why: GetStorableIDs SKIPS any storable whose
        // `exclude` is set, and any `onlyStoreIfActive` storable whose gameObject is not
        // activeInHierarchy -- and a plugin's script object is inactive until its UI panel is built.
        // So the id-sweep is a UI-STATE-dependent view, not the plugin list. It also cannot see a
        // SESSION plugin at all (its host atom is not in GetAtoms()).
        //
        // Enumerate the way the sibling ClaudeBridge does: every MVRPluginManager -> its private
        // `plugins` List<MVRPlugin> -> each MVRPlugin's scriptControllers -> the MVRScript itself
        // (which IS the JSONStorable carrying the ABI members). That is the authoritative list and
        // is independent of UI state. The old id-sweep is kept as a SECOND pass so a non-plugin host
        // could still publish, and so this op can never find LESS than it used to.
        JSONNode Manifests(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            // The hub re-sweeps every few seconds, so a load started from VaM's own menu is certain
            // to be swept MID-LOAD: the old scene torn down, the new one half built. Reporting that
            // would withdraw every provider and re-add it -- and a withdrawal purges an unidentified
            // provider's grant. "Not now" keeps the hub's previous state (review, 2026-11-13).
            if (!Ready()) return Err("indeterminate", "scene loading; sweep again when it settles");
            long sweepStart = System.Diagnostics.Stopwatch.GetTimestamp();

            var found = new JSONArray();
            var seen = new HashSet<string>();
            var skipped = new JSONArray();
            int managers = 0, plugins = 0, scripts = 0;
            _sweepChars = 0;

            // If VaM ever renames the private field, PluginsOf silently yields nothing and the
            // manager pass degrades to the (weaker) storable sweep. Say so OUT LOUD rather than
            // leaving an operator to infer it from "managers>0, plugins=0" -- the whole point of
            // this op's diagnostics is that a zero is never ambiguous (review MINOR-3).
            if (PluginsField == null)
            {
                var s = new JSONClass();
                s["reason"] = "MVRPluginManager.plugins not found by reflection; "
                    + "manager enumeration is DEGRADED (session-hosted plugins will be missed)";
                skipped.Add(s);
            }

            // NOT Resources.FindObjectsOfTypeAll per sweep: that one call was 28-32 ms of a 30-35 ms
            // sweep, measured live (2026-11-13). See LiveManagers.
            foreach (var pm in LiveManagers(sc))
            {
                if (pm == null) continue;
                managers++;
                foreach (var mp in PluginsOf(pm))
                {
                    plugins++;
                    if (mp.scriptControllers == null) continue;
                    foreach (MVRScriptController ctl in mp.scriptControllers)
                    {
                        if (ctl == null || ctl.script == null) continue;
                        scripts++;
                        // Phase 5 E-2: VaM's OWN record of what this plugin is (its package url),
                        // never anything the plugin wrote into its manifest.
                        string url = mp.pluginURLJSON == null ? null : mp.pluginURLJSON.val;
                        Consider(ctl.script, "plugin-manager", found, seen, skipped, url);
                    }
                }
            }

            long afterManagers = System.Diagnostics.Stopwatch.GetTimestamp();
            int storables = 0;
            var atoms = sc.GetAtoms();
            if (atoms != null)
            {
                foreach (var atom in atoms)
                {
                    if (atom == null) continue;
                    var ids = atom.GetStorableIDs();
                    if (ids == null) continue;
                    foreach (var sid in ids)
                    {
                        if (sid == null) continue;
                        storables++;
                        var st = atom.GetStorableByID(sid);
                        // No MVRPlugin here, so no url: the hub falls back to the host identity.
                        if (st != null) Consider(st, "storable-sweep", found, seen, skipped, null);
                    }
                }
            }

            long afterStorables = System.Diagnostics.Stopwatch.GetTimestamp();
            AppPass(found, seen, skipped);

            var content = new JSONClass();
            content["providers"] = found;
            content["count"].AsInt = found.Count;
            content["skipped"] = skipped;
            // Diagnostics: a ZERO count must be explainable without a rebuild. "0 providers from 0
            // managers" (nothing loaded) and "0 from 12 scripts" (loaded, none publishing) are very
            // different failures, and last time the op reported only the former shape.
            var scanned = new JSONClass();
            scanned["managers"].AsInt = managers;
            scanned["plugins"].AsInt = plugins;
            scanned["scripts"].AsInt = scripts;
            // What THIS sweep cost VaM's main thread. The hub re-sweeps every few seconds and its own
            // round trip includes frame-queue latency, so only this number measures the cost.
            long end = System.Diagnostics.Stopwatch.GetTimestamp();
            scanned["elapsedMs"] = FloatNode(TicksToMs(end - sweepStart));
            // Where it goes, so a slow sweep is attributed rather than guessed at.
            scanned["managersMs"] = FloatNode(TicksToMs(afterManagers - sweepStart));
            scanned["storablesMs"] = FloatNode(TicksToMs(afterStorables - afterManagers));
            scanned["appMs"] = FloatNode(TicksToMs(end - afterStorables));   // BepInEx plugins
            scanned["storables"].AsInt = storables;
            content["scanned"] = scanned;
            return Ok(content);
        }

        static float TicksToMs(long ticks)
        {
            return (float)(ticks * 1000.0 / System.Diagnostics.Stopwatch.Frequency);
        }

        // Reflect MVRPluginManager's private `plugins` List<MVRPlugin> (IL-confirmed: a List, not a
        // dict). BepInEx code is NOT under the MVRScript sandbox, so reflection is available here.
        // The lookup name stays on the SAME LINE as GetField: source_lint's exemption is
        // line-based and keyed to the literal, so a wrapped argument reads as an unreviewed
        // dynamic lookup and fails the gate. That direction is deliberate -- splitting a line
        // fails CLOSED rather than sneaking past (P3-18).
        static readonly FieldInfo PluginsField = typeof(MVRPluginManager)
            .GetField("plugins", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);

        // The url of the MVRPlugin whose script IS `st`, from VaM's own record; null if no plugin
        // manager claims it (a storable reached only by the bare sweep).
        static string PluginUrlOf(JSONStorable st)
        {
            // Runs on EVERY third-party call: the script's own host names its manager, so no engine
            // scan (it was one, ~30 ms each). Not found there = not claimed = null, refused upstream.
            var pm = st == null ? null : ManagerOf(st.containingAtom);
            if (pm == null) return null;
            foreach (var mp in PluginsOf(pm))
            {
                if (mp.scriptControllers == null) continue;
                foreach (MVRScriptController ctl in mp.scriptControllers)
                    if (ctl != null && ReferenceEquals(ctl.script, st))
                        return mp.pluginURLJSON == null ? null : mp.pluginURLJSON.val;
            }
            return null;
        }

        static IEnumerable<MVRPlugin> PluginsOf(MVRPluginManager pm)
        {
            var list = PluginsField == null ? null : PluginsField.GetValue(pm) as IEnumerable<MVRPlugin>;
            if (list == null) yield break;
            foreach (var mp in list)
                if (mp != null) yield return mp;
        }

        // The one place this rule is decided: `session` = the atom of type SessionPluginManager
        // (its uid is always empty, which is exactly why scope has to carry this instead of a
        // uid route -- see Consider()'s comment below), `scene` = the CoreControl atom, else
        // `atom`. `Consider()` (the manifest sweep) and `UiOps.cs` (a widget's owner) both derive
        // a scope for a plugin's host atom this same way; a second copy of this branch would be
        // exactly the kind of drift a reviewer flags on the next change to either.
        static string ScopeOfAtom(Atom atom)
        {
            if (atom.type == "SessionPluginManager") return "session";
            if (atom.uid == "CoreControl") return "scene";
            return "atom";
        }

        //: Running manifest-character total for the CURRENT sweep (reset at the top of Manifests).
        int _sweepChars;

        static void AddSkip(JSONArray skipped, string atomUid, string scope, string storeId, string reason)
        {
            var s = new JSONClass();
            s["atom"] = atomUid; s["scope"] = scope; s["storable"] = storeId; s["reason"] = reason;
            skipped.Add(s);
        }

        // Test one storable for the ABI and add a row. Only an EXPLICIT vamMcpManifest is enumerated.
        void Consider(JSONStorable st, string via, JSONArray found, HashSet<string> seen, JSONArray skipped,
            string url)
        {
            JSONStorableString m;
            try { m = st.GetStringJSONParam(ManifestParam); }
            catch (Exception) { return; }
            if (m == null || string.IsNullOrEmpty(m.val)) return;

            var atom = st.containingAtom;
            // A NULL containingAtom is a PREFAB/template copy (FindObjectsOfTypeAll returns those),
            // or a script whose host has not been wired up yet -- it is NOT the session host, which
            // is a REAL atom of type SessionPluginManager that merely has an EMPTY uid. Folding
            // null into "session" (the first cut here) would publish a phantom provider whose
            // session route resolves to the REAL host and then looks up its storeId there -- and
            // VaM's ids are plain sequential "plugin#N_Class" strings, so that can silently invoke
            // a DIFFERENT plugin than the one discovered. Reject instead. (VaM-engineer review
            // MAJOR-1; matches the sibling's FindSessionPluginManager, which skips null atoms.)
            if (atom == null) return;

            // A SESSION plugin's host atom has an EMPTY uid, so an atom-uid route can never reach it
            // (P1-26). Carry the SCOPE instead; the hub echoes it back on plugin-call and ResolveAtom
            // finds the host by TYPE. Without this a session-hosted provider is discovered and then
            // silently unroutable -- worse than not discovering it.
            AddProviderRow(st, m.val, ScopeOfAtom(atom), atom.uid ?? "", via, url, null, found, seen,
                skipped);
        }

        /// <summary>The checks and the row every provider sweep shares (atom, scene, session and
        /// app hosts): the host key, quarantine, size caps, then the row. `atomKey` is the host's
        /// atom uid, or for scope "app" the BepInEx plugin's GUID; `extra`'s fields are added to
        /// the row (app rows carry `plugin`). False when the host was not listed.</summary>
        bool AddProviderRow(JSONStorable st, string manifest, string scope, string atomKey, string via,
            string url, JSONClass extra, JSONArray found, HashSet<string> seen, JSONArray skipped)
        {
            string atomUid = atomKey ?? "";
            string storeId = st.storeId ?? "";

            // Length-prefixed, not a bare "|" join: a delimiter that can appear inside a field makes
            // two DIFFERENT host triples collapse to the same key. Not currently exploitable (VaM's
            // storeIds are fixed "plugin#N_Class" strings), but it is the same bug class as the
            // provider-id collision fixed hub-side, and it costs nothing to close (review MINOR).
            string key = scope.Length + ":" + scope + "|" + atomUid.Length + ":" + atomUid
                + "|" + storeId;
            if (!seen.Add(key)) return false;           // same host reached by both passes

            // A STALLED host stays quarantined here until VaM restarts (PluginCall refuses it), and
            // the hub withdrew it. Offering it again would have the hub re-publish it and ask the
            // human to opt in to a plugin this bridge will not call (review, 2026-11-13).
            bool quarantined;
            lock (_quarantineLock) { quarantined = _quarantined.Contains(key); }
            if (quarantined)
            {
                AddSkip(skipped, atomUid, scope, storeId,
                    "quarantined: it blocked VaM's main thread; vam_trust_plugin mode "
                    + "clear_quarantine (or a VaM restart) lets it be offered again");
                return false;
            }

            if (manifest.Length > MaxManifestChars)
            {
                AddSkip(skipped, atomUid, scope, storeId,
                    "manifest exceeds " + MaxManifestChars + " chars");
                return false;
            }
            if (found.Count >= MaxSweepRows)
            {
                AddSkip(skipped, atomUid, scope, storeId,
                    "sweep row limit " + MaxSweepRows + " reached; host omitted");
                return false;
            }
            if (_sweepChars + manifest.Length > MaxSweepChars)
            {
                AddSkip(skipped, atomUid, scope, storeId,
                    "sweep size budget " + MaxSweepChars + " chars exhausted; host omitted");
                return false;
            }
            _sweepChars += manifest.Length;

            var row = new JSONClass();
            row["atom"] = atomUid;
            row["scope"] = scope;
            row["storable"] = storeId;
            row["via"] = via;
            row["manifest"] = manifest;   // RAW; the hub parses it fail-closed
            if (!string.IsNullOrEmpty(url)) row["url"] = url;   // Phase 5 E-2: package identity
            row["callable"].AsBool =
                st.GetStringJSONParam(ArgsParam) != null
                && st.GetStringJSONParam(ResultParam) != null
                && st.IsAction(InvokeAction);
            if (extra != null)
                foreach (KeyValuePair<string, JSONNode> kv in extra) row[kv.Key] = kv.Value;
            found.Add(row);
            return true;
        }

        // --- P2-10 stall watchdog ----------------------------------------------------------------
        // HONEST SCOPE, up front: a third-party handler runs SYNCHRONOUSLY on Unity's MAIN thread,
        // and managed code cannot preempt it. There is no cooperative cancellation a plugin must
        // honour, and Thread.Abort on Unity's main thread is not a recovery, it is a crash. So the
        // original acceptance bar -- "a hanging plugin is CUT OFF without freezing VaM" -- is not
        // achievable, and claiming it would be the same false-protection claim already corrected
        // once in trust.py and the README. What IS achievable, and is what this implements:
        //   (a) DETECT the freeze while it is happening. The CONNECTION thread is a separate OS
        //       thread and keeps running while the main thread is wedged, so it can still write to
        //       the socket -- the hub learns WHICH plugin froze the game instead of seeing a bare
        //       unexplained timeout.
        //   (b) QUARANTINE on recovery, so the same plugin cannot freeze the game a second time.
        // Prevention + attribution + one-shot containment. Not interruption.
        volatile string _inFlightKey;      // non-null only while a plugin handler is executing
        volatile int _inFlightStartMs;
        volatile string _inFlightAtom;
        volatile string _inFlightScope;
        volatile string _inFlightStorable;
        // The KEY already reported, not a bare bool. A shared flag is only reset when the connection
        // thread happens to observe _inFlightKey==null between two calls -- but it samples once per
        // heartbeat (seconds) while Pump() drains up to maxOpsPerFrame calls back-to-back in a
        // single frame. So provider A stalling, returning, then provider B stalling would leave the
        // flag stuck true from A and B's stall would NEVER be reported or quarantined: an
        // indefinite freeze with no attribution, the exact failure P2-10 exists to prevent
        // (security re-review BLOCKING-2). Comparing the key makes the check per-host.
        volatile string _stallReportedKey;
        readonly object _quarantineLock = new object();
        readonly HashSet<string> _quarantined = new HashSet<string>();
        // How long each quarantined host blocked the main thread (refusal audit phase 6c, #8).
        readonly Dictionary<string, int> _stallMs = new Dictionary<string, int>();

        static string HostKey(JSONNode args)
        {
            string scope = (args["scope"].Value ?? "atom");
            string atom = (args["atom"].Value ?? "");
            string storable = (args["storable"].Value ?? "");
            return scope.Length + ":" + scope + "|" + atom.Length + ":" + atom + "|" + storable;
        }

        // Called from the CONNECTION thread on every heartbeat tick, so it keeps working while the
        // main thread is frozen -- that is the entire point.
        void CheckForStall()
        {
            string key = _inFlightKey;
            if (key == null) return;
            if (key == _stallReportedKey) return;   // per-HOST, not a shared latch
            int elapsed = Environment.TickCount - _inFlightStartMs;
            if (elapsed < cStallMs.Value) return;
            _stallReportedKey = key;
            ReportStall(key, _inFlightScope, _inFlightAtom, _inFlightStorable, elapsed);
        }

        // Emit the stall event + quarantine. Shared by the watchdog tick AND PluginCall's late
        // fallback: the watchdog only samples once per heartbeat (default 5s), so a call that
        // crosses the deadline and returns BEFORE the next tick used to be quarantined SILENTLY --
        // the hub then met an opaque "QUARANTINED" refusal on its next call with no attribution and
        // no elapsed time. Every occurrence must be reported (VaM-engineer re-review MAJOR-3).
        /// <summary>The plugin_stall EVENT payload. Its own function so the cross-tier wire fixtures
        /// (tests/csharp/WireFixtureTests.cs) pin exactly what the hub's translate_event parses.</summary>
        internal static JSONClass StallEventPayload(
            string key, string scope, string atom, string storable, int elapsed)
        {
            var p = new JSONClass();
            p["event"] = "plugin_stall";
            p["host"] = key;
            // Send the host fields SEPARATELY, not only pre-joined into `host`. The hub derives the
            // provider id from (scope, atom, storable); making it re-parse the length-prefixed join
            // would be a SECOND place to get field boundaries wrong -- the very bug the length
            // prefixing exists to prevent (security re-review). Let it reuse derive_provider_id.
            p["scope"] = scope ?? "";
            p["atom"] = atom ?? "";
            p["storable"] = storable ?? "";
            p["elapsedMs"].AsInt = elapsed;
            p["note"] = "plugin is blocking VaM's main thread; it cannot be interrupted and has "
                + "been quarantined so it cannot be called again";
            return p;
        }

        void ReportStall(string key, string scope, string atom, string storable, int elapsed)
        {
            lock (_quarantineLock) { _quarantined.Add(key); _stallMs[key] = elapsed; }
            JSONClass p = StallEventPayload(key, scope, atom, storable, elapsed);
            try { Send(Wire.Event(p)); } catch (Exception) { }
            Logger.LogError("[vam-mcp] plugin stall: " + key + " (" + elapsed + "ms) - quarantined");
        }

        // Refusal audit phase 6c (#8): clear EVERY quarantine -- what a VaM restart did, minus the
        // restart. Published only through the hub's client-gated vam_trust_plugin, so the user is
        // asked first. Says which hosts were cleared and how long each had blocked.
        JSONNode PluginUnquarantineOp(JSONNode args)
        {
            var cleared = new JSONArray();
            lock (_quarantineLock)
            {
                foreach (string key in _quarantined)
                {
                    var row = new JSONClass();
                    row["host"] = key;
                    int ms;
                    if (_stallMs.TryGetValue(key, out ms)) row["stallMs"].AsInt = ms;
                    cleared.Add(row);
                }
                _quarantined.Clear();
                _stallMs.Clear();
                // The watchdog's per-host latch too (review of phase 6c, C1): left set, a cleared
                // plugin that froze VaM again was never reported or quarantined.
                _stallReportedKey = null;
            }
            var content = new JSONClass();
            content["cleared"] = cleared;
            content["count"].AsInt = cleared.Count;
            return Ok(content);
        }

        // Invoke a third-party tool over the ABI: write args -> fire the action -> read the result.
        // The result is read back IMMEDIATELY; a plugin that needs frames sets status="pending" and
        // the HUB polls again. NOTE the hub's timeout bounds only how long the HUB waits -- it
        // cannot stop code already running here (see the watchdog note above).
        JSONNode PluginCall(JSONNode args)
        {
            string hostKey = HostKey(args);
            lock (_quarantineLock)
            {
                if (_quarantined.Contains(hostKey))
                {
                    int ms;
                    string how = _stallMs.TryGetValue(hostKey, out ms)
                        ? "for " + ms + " ms" : "past the stall deadline";
                    return Err("provider_error",
                        "provider is QUARANTINED: it blocked VaM's main thread " + how + " (the "
                        + "stall deadline is " + cStallMs.Value + " ms), so a call could freeze the "
                        + "game again. A slow but correct tool may be fine: ask the user to clear it "
                        + "(vam_trust_plugin mode clear_quarantine), or restart VaM.");
                }
            }

            string err;
            // An app host (a BepInEx plugin's storable) has its own resolver: the shared
            // ResolveStorable never reaches one, so core get/set/invoke cannot either (spec 6.3).
            JSONStorable st = args["scope"].Value == "app"
                ? ResolveAppStorable(args["atom"].Value, args["storable"].Value, out err)
                : ResolveStorable(args, out err);
            if (st == null) return Err("item_missing", err);
            var argsParam = st.GetStringJSONParam(ArgsParam);
            var resultParam = st.GetStringJSONParam(ResultParam);
            if (argsParam == null || resultParam == null || !st.IsAction(InvokeAction))
                return Err("provider_error", "storable does not implement the VaM MCP 4-storable ABI");

            // App scope (spec 6.3): an app row has no plugin url to re-check, so WHAT runs is pinned
            // here instead. Anything in VaM can reach the storable and swap its invoke callback; a
            // call runs only when EVERY entry of the callback is code from the plugin's own DLL.
            if (args["scope"].Value == "app")
            {
                string why = AppCallbackProblem(st);
                if (why != null) return Err("provider_error", why);
            }

            // Review of E-1/E-2 (I4). The hub authorizes a PACKAGE SCRIPT but routes by SLOT (scope,
            // atom, storeId). A scene loaded, or plugins re-ordered, in VaM's own UI runs no sweep,
            // so the slot can now hold a DIFFERENT plugin -- which would run under the grant of the
            // one the human approved. When the hub sends the url it discovered, the host must still
            // be running exactly that plugin, checked BEFORE any argument reaches third-party code.
            // No url sent (discovery found the provider without one) = nothing to compare.
            string expectedUrl = args["url"].Value;
            if (!string.IsNullOrEmpty(expectedUrl))
            {
                string actualUrl = PluginUrlOf(st);
                if (actualUrl != expectedUrl)
                    return Err("provider_error", "the host slot now runs a different plugin (expected "
                        + expectedUrl + ", found " + (actualUrl ?? "none")
                        + "); the hub must re-discover it before it can be called");
            }

            // P2-14 CALL CORRELATION. One provider hosts many tools behind ONE args/result pair, so
            // without a call id a second call's result can be read as the first's -- and a provider
            // that leaves a STALE result in the slot looks like a successful answer to a question
            // nobody asked. The hub mints `callId`; we splice it into the args envelope and require
            // it back in the result before treating the result as an answer (D-073: ABI v1 requires
            // the echo, so a result without it is refused like a mismatched one).
            string callId = args["callId"].Value ?? "";
            if (callId.Length == 0)
                return Err("bad_request", "a plugin call needs the hub's 'callId'; nothing was sent "
                    + "to the plugin");
            bool poll = _TruthyOr(args["poll"], false);   // P3-40: AsBool reads "0"/"no" as TRUE
            if (!poll)
            {
                argsParam.val = args["arguments"].Value ?? "{}";
                // Mark IN FLIGHT before handing control to third-party code -- if it never returns,
                // this is the only record of who took the main thread down with them.
                _inFlightStartMs = Environment.TickCount;
                _inFlightScope = args["scope"].Value ?? "atom";
                _inFlightAtom = args["atom"].Value ?? "";
                _inFlightStorable = args["storable"].Value ?? "";
                _inFlightKey = hostKey;   // published LAST: the connection thread gates on this
                try { st.CallAction(InvokeAction); }
                catch (Exception e) { return Err("provider_error", "the plugin threw: " + e.Message); }
                finally
                {
                    int took = Environment.TickCount - _inFlightStartMs;
                    bool alreadyReported = hostKey == _stallReportedKey;
                    string scope = _inFlightScope, atom = _inFlightAtom, storable = _inFlightStorable;
                    _inFlightKey = null;
                    // Returned, but too late: it already stalled the game. Quarantine it even if the
                    // connection thread had not yet noticed -- slow-but-returning is still a freeze.
                    // REPORT it too when the watchdog missed it (it samples once per heartbeat), so
                    // no stall is ever contained silently.
                    if (took >= cStallMs.Value && !alreadyReported)
                    {
                        _stallReportedKey = hostKey;
                        ReportStall(hostKey, scope, atom, storable, took);
                    }
                }
            }
            string raw = resultParam.val ?? "";
            string echoed = null;
            try
            {
                var parsed = JSON.Parse(raw);
                if (parsed != null) echoed = parsed["callId"].Value;
            }
            catch (Exception) { echoed = null; }   // unparsable result: it echoes nothing
            // Refused with NOTHING of the slot's content: it is some other call's answer, or none.
            if (string.IsNullOrEmpty(echoed))
                return Err("provider_error",
                    "the plugin's result does not echo this call's callId, so it may be a stale "
                    + "result from an earlier call; refused (the plugin-call ABI requires the echo)");
            if (echoed != callId)
                return Err("provider_error",
                    "result callId mismatch: the plugin's result echoes another call's id, so it "
                    + "is a stale or cross-delivered result; refused");
            var content = new JSONClass();
            content["result"] = raw;
            return Ok(content);
        }

        JSONNode GetParam(JSONNode args)
        {
            string err;
            JSONStorable st = ResolveStorable(args, out err);
            if (st == null) return Err("item_missing", err);
            string param = args["param"].Value;

            // Colours come back in BOTH representations (VaM stores HSV, callers think in RGB hex);
            // a Vector3 (hair 'wind', cloth 'force', plugin vectors) as {x,y,z} (P1-13 b); a url
            // (P3-12: a Person's `textures` carries 24, including the 4 decal slots). One reader,
            // shared with the undo before-capture and its "changed since" check (G-034).
            JSONNode now = ParamNow(st, param);
            if (now != null) return Ok(now);
            // The storable WAS found; the param name is simply wrong. not_found, not the retriable
            // item_missing a retry could never satisfy (audit 2026-11-12, 02 C2).
            return Err("not_found",
                "no float/bool/string/chooser/url/color/vector3 param '" + param + "'");
        }

        // --- P3-12 colour helpers -----------------------------------------------------------------

        static JSONNode ColorNode(HSVColor hsv)
        {
            float r, g, b;
            HsvToRgb(hsv.H, hsv.S, hsv.V, out r, out g, out b);
            var o = new JSONClass();
            o["h"].AsFloat = hsv.H;
            o["s"].AsFloat = hsv.S;
            o["v"].AsFloat = hsv.V;
            o["rgb"] = string.Format("#{0:X2}{1:X2}{2:X2}",
                (int)(Clamp01(r) * 255f + 0.5f), (int)(Clamp01(g) * 255f + 0.5f),
                (int)(Clamp01(b) * 255f + 0.5f));
            return o;
        }

        static float Clamp01(float v) { return v < 0f ? 0f : (v > 1f ? 1f : v); }

        /// Parse "#RRGGBB", "RRGGBB", or "r,g,b" (0-1 floats OR 0-255 ints) into HSV.
        /// Returns false with a reason rather than guessing at a malformed value.
        static bool TryParseColor(string raw, out HSVColor hsv, out string why)
        {
            hsv = new HSVColor();
            why = null;
            if (string.IsNullOrEmpty(raw)) { why = "empty colour"; return false; }
            string t = raw.Trim();
            float r, g, b;
            if (t.StartsWith("#")) t = t.Substring(1);
            if (t.IndexOf(',') < 0)
            {
                if (t.Length != 6) { why = "hex colour must be 6 digits, e.g. #RRGGBB"; return false; }
                try
                {
                    r = Convert.ToInt32(t.Substring(0, 2), 16) / 255f;
                    g = Convert.ToInt32(t.Substring(2, 2), 16) / 255f;
                    b = Convert.ToInt32(t.Substring(4, 2), 16) / 255f;
                }
                catch (Exception) { why = "not valid hex: '" + raw + "'"; return false; }
            }
            else
            {
                string[] parts = t.Split(',');
                if (parts.Length != 3) { why = "expected 'r,g,b'"; return false; }
                if (!float.TryParse(parts[0].Trim(), System.Globalization.NumberStyles.Float,
                                    CultureInfo.InvariantCulture, out r)
                    || !float.TryParse(parts[1].Trim(), System.Globalization.NumberStyles.Float,
                                       CultureInfo.InvariantCulture, out g)
                    || !float.TryParse(parts[2].Trim(), System.Globalization.NumberStyles.Float,
                                       CultureInfo.InvariantCulture, out b))
                { why = "r,g,b must be numbers"; return false; }
                // 0-255 and 0-1 are BOTH idiomatic and indistinguishable at a glance, so the range is
                // inferred: any component above 1 means the caller meant bytes. "1,1,1" is therefore
                // white-as-floats, not near-black-as-bytes -- documented in the tool description
                // rather than left as a trap.
                if (r > 1f || g > 1f || b > 1f) { r /= 255f; g /= 255f; b /= 255f; }
            }
            float h, s, v;
            RgbToHsv(Clamp01(r), Clamp01(g), Clamp01(b), out h, out s, out v);
            hsv.H = h; hsv.S = s; hsv.V = v;
            return true;
        }

        // Hand-rolled rather than using UnityEngine.Color.RGBToHSV so the conversion is exercised by
        // the C# unit tier with no Unity runtime -- colour maths that is only ever run live is
        // colour maths nobody has checked.
        static void RgbToHsv(float r, float g, float b, out float h, out float s, out float v)
        {
            float max = r > g ? (r > b ? r : b) : (g > b ? g : b);
            float min = r < g ? (r < b ? r : b) : (g < b ? g : b);
            v = max;
            float d = max - min;
            s = max <= 0f ? 0f : d / max;
            if (d <= 0f) { h = 0f; return; }
            if (max == r) h = ((g - b) / d) / 6f;
            else if (max == g) h = (2f + (b - r) / d) / 6f;
            else h = (4f + (r - g) / d) / 6f;
            if (h < 0f) h += 1f;
        }

        static void HsvToRgb(float h, float s, float v, out float r, out float g, out float b)
        {
            if (s <= 0f) { r = g = b = v; return; }
            float hh = (h - (float)Math.Floor(h)) * 6f;
            int i = (int)hh;
            float ff = hh - i;
            float p = v * (1f - s), q = v * (1f - s * ff), t = v * (1f - s * (1f - ff));
            switch (i)
            {
                case 0: r = v; g = t; b = p; break;
                case 1: r = q; g = v; b = p; break;
                case 2: r = p; g = v; b = t; break;
                case 3: r = p; g = q; b = v; break;
                case 4: r = t; g = p; b = v; break;
                default: r = v; g = p; b = q; break;
            }
        }

        // P2-23. WHAT "VERIFIED BY READ-BACK" HAS TO MEAN, and what it used to mean.
        //
        // `vam_core_set_param` advertises itself as "verified by read-back" and D-011 reserves
        // `readback_mismatch` for the failure -- but nothing on either side emitted it, so the
        // question was whether the check happened and reported as something else, or a disagreeing
        // read-back reported SUCCESS. Established by reading the op (2026-07-30): BOTH, in three
        // different ways. Float, bool and string read the value back and RETURNED it without ever
        // comparing it, so the read-back was a REPORT, not a verification, and a param that ignored
        // the write reported ok. Url compared and returned ok with a note. Chooser compared and
        // failed the call -- under `item_missing`, which says the PARAM is missing when the param
        // exists and the VALUE was refused, and which is RETRIABLE, so an agent was told to re-send
        // a value that can never be accepted.
        //
        // THE FIX MEASURES THE TRANSITION, NOT JUST THE "AFTER" -- the same rule that caught a false
        // pass in the sibling project. Reading `before` is what separates the two outcomes that a
        // post-state read cannot:
        //   after == want                  -> VERIFIED.
        //   after != want, after != before -> ADJUSTED: the write landed and VaM constrained or
        //                                    normalised it. Reported as SUCCESS with the stored
        //                                    value, because that IS the read-back doing its job --
        //                                    clamping a slider to its range is not a failure.
        //   after != want, after == before -> NO EFFECT: `readback_mismatch`, the genuine failure.
        // Order is load-bearing: `after == want` is tested FIRST, so setting a param to the value it
        // already holds is a success rather than an indistinguishable "nothing happened".
        enum ReadBack { Verified, Adjusted, NoEffect }

        static ReadBack JudgeReadBack(bool afterIsWant, bool afterIsBefore)
        {
            if (afterIsWant) return ReadBack.Verified;
            return afterIsBefore ? ReadBack.NoEffect : ReadBack.Adjusted;
        }

        /// <summary>The `readback_mismatch` failure, with the values that prove it. The stored value
        /// rides along in content so an agent can see what it will actually read, rather than being
        /// told only that its write did not take.</summary>
        static JSONNode NoEffectErr(string param, string want, string stored)
        {
            var content = new JSONClass();
            content["param"] = param;
            content["requested"] = want ?? "";
            content["stored"] = stored ?? "";
            return Err("readback_mismatch",
                "set '" + param + "' to '" + (want ?? "") + "' had NO EFFECT: it still reads '"
                + (stored ?? "") + "'. The param exists and accepted the call, so this is VaM "
                + "refusing the value rather than a bad request.",
                content);
        }

        /// <summary>
        /// Float comparison for a read-back, with a RELATIVE tolerance. An exact `!=` would fire on
        /// almost every float set -- asking for 0.7 stores 0.69999999 -- which would have turned this
        /// check into noise and then into something switched off.
        ///
        /// THE RESIDUAL, STATED: the tolerance has an absolute floor of 1e-4, so a set whose whole
        /// magnitude is below that (want 0.00001 on a param reading 0) reads as VERIFIED even if
        /// nothing happened. That is a deliberate trade -- VaM's sliders and morphs carry meaningful
        /// resolution around 0.01, so the floor sits two orders below anything a caller cares about --
        /// but it means this check catches an ignored write, not every ignored write.
        /// </summary>
        static bool NearlyEqual(float a, float b)
        {
            float scale = Math.Max(1f, Math.Max(Math.Abs(a), Math.Abs(b)));
            return Math.Abs(a - b) <= 1e-4f * scale;
        }

        /// <summary>Colour comparison for a read-back. HUE IS SKIPPED WHEN THERE IS NO SATURATION,
        /// because at s=0 every hue is the same grey: a set-to-white that VaM stores with its old hue
        /// landed exactly right, and comparing H would call it a mismatch.</summary>
        static bool HsvNearlyEqual(HSVColor a, HSVColor b)
        {
            if (!NearlyEqual(a.S, b.S) || !NearlyEqual(a.V, b.V)) return false;
            if (a.S <= 1e-4f && b.S <= 1e-4f) return true;
            return NearlyEqual(a.H, b.H);
        }

        static string HsvText(HSVColor c)
        {
            return "hsv(" + c.H.ToString("F3", CultureInfo.InvariantCulture) + ","
                + c.S.ToString("F3", CultureInfo.InvariantCulture) + ","
                + c.V.ToString("F3", CultureInfo.InvariantCulture) + ")";
        }

        /// <summary>Does free text name a place on the NETWORK (or a script/data URI)? Kept to the
        /// unambiguous shapes -- "scheme://", "www.", and the colon schemes a browser acts on -- so
        /// ordinary text with a colon ("Note: 10:30") and package addresses still pass. Network is
        /// a hard rule, not a grant: no tool may type a web address into VaM by any route.</summary>
        static bool LooksLikeWebAddress(string s)
        {
            string t = WebNorm(s);
            if (t.Length == 0) return false;
            if (t.IndexOf("://", StringComparison.Ordinal) >= 0) return true;
            if (t.StartsWith("//", StringComparison.Ordinal)) return true;     // protocol-relative
            if (t.StartsWith("www.", StringComparison.Ordinal)) return true;
            // A network scheme with any slashes after it ("http:/host" too: browsers repair it).
            foreach (string scheme in new[] { "http:", "https:", "ftp:", "ws:", "wss:" })
                if (t.StartsWith(scheme, StringComparison.Ordinal)) return true;
            // A colon scheme a browser acts on -- unless a space follows, which is ordinary text
            // ("About: me", "Data: 5", "File: x"), never a URI.
            foreach (string scheme in new[]
                         { "javascript:", "vbscript:", "data:", "about:", "file:", "mailto:" })
                if (t.StartsWith(scheme, StringComparison.Ordinal) && t.Length > scheme.Length
                    && t[scheme.Length] != ' ')
                    return true;
            return false;
        }

        /// <summary>The text as a browser reads it: control and zero-width characters dropped
        /// (Chromium strips tabs and newlines from a URL), '\' as '/' (it treats them alike for
        /// http), trimmed, lower case.</summary>
        static string WebNorm(string s)
        {
            var sb = new System.Text.StringBuilder();
            foreach (char c in s ?? "")
            {
                if (c < ' ' || c == '\u007F' || c == '\u200B' || c == '\u200C' || c == '\u200D'
                    || c == '\u2060' || c == '\uFEFF')
                    continue;
                sb.Append(c == '\\' ? '/' : c);
            }
            return sb.ToString().Trim().ToLowerInvariant();
        }

        /// <summary>Is the FIRST path segment a host name ("hub.virtamate.com", "x.png")? VaM's
        /// browser whitelist reads the host from a scheme-less url (ExtractTopDomain cuts at the
        /// first '/'), so a bare host on a url param navigates. Used where a value can reach a
        /// browser -- a url param, or a url param's own text box -- not on other text, where a
        /// file name like "pose.json" is ordinary.</summary>
        static bool LooksLikeHost(string s)
        {
            string t = WebNorm(s);
            if (t.Length == 0) return false;
            // (No separate whitespace check: a label admits only [a-z0-9-], which already refuses
            // "Version 1.2" and any other text with a space in its first segment.)
            int slash = t.IndexOf('/');
            string first = slash < 0 ? t : t.Substring(0, slash);
            if (first.IndexOf(':') >= 0) return false;   // a drive or a package address
            string[] labels = first.Split('.');
            if (labels.Length < 2) return false;
            foreach (string label in labels)
            {
                if (label.Length == 0) return false;
                foreach (char c in label)
                    if (!(c >= 'a' && c <= 'z') && !(c >= '0' && c <= '9') && c != '-') return false;
            }
            string tld = labels[labels.Length - 1];
            if (tld.Length < 2) return false;
            foreach (char c in tld) if (c < 'a' || c > 'z') return false;
            return true;
        }

        /// <summary>Why a url param may not take `want`, or null when it may: a FILE -- a path
        /// inside the install, a package address ("Creator.Pkg.Ver:/..." or "SELF:/...", resolved
        /// by VaM's own FileManager), or (url params only, refusal audit phase 2) an absolute path
        /// on a local drive outside the install, which VaM reads as it would any texture (live
        /// probe 2026-11-18). `installOnly` keeps a file-path ACTION in the install: an action may
        /// write. Never a network share, a web address or any other scheme. Live
        /// 2026-11-15: Mono's Path.GetFullPath keeps a mid-path colon, so "https://x" passed the
        /// install-root check as "&lt;root&gt;\https:\x" and VaM stored the raw value -- a
        /// WebBrowser or ImagePanel url could reach the network, which no tool may do. A
        /// colon is therefore allowed only as an absolute drive ("C:/...", no other colon) or in a
        /// package address.</summary>
        string UrlScopeError(string want)
        {
            return UrlScopeError(want, false);
        }

        string UrlScopeError(string want, bool installOnly)
        {
            if (want.Length == 0) return null;
            string norm = want.Replace('\\', '/');
            // A network share (\\server\share, //server/share, \\?\ and \\.\ device paths)
            // makes Windows offer the user's credentials to that server: never a file the user
            // meant. Checked first so its message is the true one: the web check below also
            // matches a leading "//".
            if (WebNorm(want).StartsWith("//", StringComparison.Ordinal))
                return "url '" + want + "' is a network share or device path, not a file on this "
                    + "machine; copy the file into the VaM install or onto a local drive";
            if (LooksLikeWebAddress(want) || LooksLikeHost(want))
                return "url '" + want + "' is a web address or host, not a file: a url param "
                    + "takes a path inside the VaM install (e.g. Custom/...), a package address or "
                    + "an absolute path on a local drive; no tool may point VaM at the network";
            bool drive = false;
            int colon = norm.IndexOf(':');
            if (colon >= 0)
            {
                if (IsPackageAddress(norm, false)) return null;
                if (norm.StartsWith("SELF:/", StringComparison.Ordinal)
                    && IsPackageInner(norm.Substring(6), false)) return null;
                drive = colon == 1 && char.IsLetter(norm[0]) && norm.Length > 2
                    && norm[2] == '/' && norm.IndexOf(':', 2) < 0;
                if (!drive)
                    return "url '" + want + "' is not a file: a url param takes a path inside "
                        + "the VaM install, a package address (Creator.Package.Version:/... or "
                        + "SELF:/...) or an absolute path on a local drive, never a web address "
                        + "or another scheme";
            }
            if (ResolveUnderVamRoot(want) == null && (installOnly || !drive))
                return "url '" + want + "' is outside the VaM install directory"
                    + (installOnly ? "; a file-path action takes a file in the install "
                        + "(e.g. Saves/...) or a package address"
                        : "; give a path inside the install or an absolute path on a local drive "
                        + "(C:/...)");
            // A DOS device name ("Custom/CON.png") stays textually in scope but opens a DEVICE --
            // the same rule the capture path keeps (review of refusal-audit phase 1).
            foreach (string seg in norm.Split('/'))
            {
                string stem = seg.Split('.')[0].Trim().TrimEnd('.').ToLowerInvariant();
                foreach (string dev in ReservedDosNames)
                    if (stem == dev)
                        return "url '" + want + "' names a Windows device ('" + seg + "'), not a file";
            }
            return null;
        }

        JSONNode SetParamCore(JSONNode args)
        {
            string err;
            JSONStorable st = ResolveStorable(args, out err);
            if (st == null) return Err("item_missing", err);
            string param = args["param"].Value;
            JSONNode value = args["value"];

            var f = st.GetFloatJSONParam(param);
            if (f != null) return SetFloatParam(st, param, f, value.AsFloat);
            var b = st.GetBoolJSONParam(param);
            if (b != null)
            {
                // P3-40's LAST family member, and the lint could not see it: the ban is keyed to
                // `args[...]`, and this read goes through a local alias of `args["value"]`. `value`
                // has no declared type in the published schema, so an agent sending 0 for a bool --
                // an entirely natural thing to write -- was TURNING THE PARAM ON, because AsBool
                // reads any non-empty unparseable string as true.
                bool wantB = _Truthy(value);
                bool beforeB = b.val;
                b.val = wantB;
                bool afterB = b.val;
                if (JudgeReadBack(afterB == wantB, afterB == beforeB) == ReadBack.NoEffect)
                    return NoEffectErr(param, wantB ? "true" : "false", afterB ? "true" : "false");
                return Ok(BoolNode(afterB));
            }
            var s = st.GetStringJSONParam(param);
            if (s != null)
            {
                // A string is text, web address or not (refusal audit phase 2, D-053): a browser
                // reads only its url PARAM (BrowserGUI.url, live probe 2026-11-18), which the url
                // branch below guards.
                string wantS = value.Value;
                string beforeS = s.val;
                s.val = wantS;
                string afterS = s.val;
                if (JudgeReadBack(afterS == wantS, afterS == beforeS) == ReadBack.NoEffect)
                    return NoEffectErr(param, wantS, afterS);
                return Ok(StrNode(afterS));
            }
            // JSONStorableStringChooser -- an ENUM param, and a whole class of setting that was
            // unreachable until now. Found by P3-10: a light's `type`, `renderType` and
            // `shadowResolution` are all choosers, so the rig could be built but NOT configured, and
            // `renderType=ForcePixel` is the setting that stops a key light silently degrading to
            // vertex lighting on a machine with a different pixel-light budget.
            var ch = st.GetStringChooserJSONParam(param);
            if (ch != null)
            {
                string want = value.Value;
                st.SetStringChooserParamValue(param, want);
                string got = st.GetStringChooserParamValue(param);
                if (got != want)
                {
                    // A chooser SILENTLY IGNORES a value outside its choice list, so a read-back is
                    // the only way to know. Report the valid choices rather than just "no" -- an
                    // agent cannot guess an enum's members, and a bare refusal leaves it retrying.
                    //
                    // P2-23 SPLITS THE TWO CAUSES, which the single `item_missing` conflated -- and
                    // `item_missing` was wrong for both: it is RETRIABLE, and it says the PARAM is
                    // missing when the param plainly exists.
                    var choices = new JSONArray();
                    bool listed = false;
                    try
                    {
                        var list = st.GetStringChooserJSONParamChoices(param);
                        if (list != null)
                            for (int i = 0; i < list.Count; i++)
                            {
                                choices.Add(new JSONData(list[i]));
                                if (list[i] == want) listed = true;
                            }
                    }
                    catch (Exception) { }
                    // In the list but it did not take = VaM refused a LEGAL value: the same failure
                    // the scalar kinds report. Not in the list = the caller sent something invalid,
                    // which a retry cannot fix and which the choices DO fix.
                    var e = listed
                        ? Err("readback_mismatch",
                            "chooser '" + param + "' lists '" + want + "' but still reads '"
                            + (got ?? "") + "' after the set")
                        : Err("bad_request",
                            "chooser '" + param + "' does not accept '" + want
                            + "' -- it is not one of its choices");
                    ((JSONClass)e)["choices"] = choices;
                    ((JSONClass)e)["current"] = got ?? "";
                    return e;
                }
                return Ok(StrNode(got));
            }
            // P3-12 URL. A url param points VaM at a FILE, so it is a read-surface: an unscoped one
            // lets a caller aim the game at anything on disk and learn from the result whether it
            // exists or loads. Scoped to the VaM INSTALL ROOT -- deliberately wider than the P1-09
            // write scope (Saves/), because legitimate textures live in AddonPackages and Custom/,
            // and narrower than the filesystem, which is the part that matters.
            var u = st.GetUrlJSONParam(param);
            if (u != null)
            {
                string want = value.Value ?? "";
                string scopeErr = UrlScopeError(want);
                if (scopeErr != null)
                    return Err("permission_denied", scopeErr + BrowserRouteHint(st, param));
                string beforeU = st.GetUrlParamValue(param) ?? "";
                st.SetUrlParamValue(param, want);
                string got = st.GetUrlParamValue(param) ?? "";   // read-back, not an echo
                // P2-23: this path already compared, but reported "rejected" as SUCCESS with a note.
                // "Normalised" and "rejected" are different outcomes and only the before-value tells
                // them apart, so they are now reported differently.
                ReadBack verdict = JudgeReadBack(got == want, got == beforeU);
                if (verdict == ReadBack.NoEffect) return NoEffectErr(param, want, got);
                var o = new JSONClass();
                o["value"] = got;
                if (verdict == ReadBack.Adjusted)
                    o["note"] = "VaM stored a different value than requested -- it normalised the "
                        + "path.";
                return Ok(o);
            }
            // P3-12 COLOUR. VaM stores HSV; callers think in RGB. Accepting only HSV would make the
            // common case (a hex colour) an exercise in conversion, which is where mistakes live.
            var col = st.GetColorJSONParam(param);
            if (col != null)
            {
                HSVColor hsv;
                string why;
                if (!TryParseColorNode(value, out hsv, out why))
                    return Err("internal",
                        "colour '" + (value.Value ?? "") + "' not understood: " + why
                        + ". Use '#RRGGBB', 'r,g,b' (0-1 floats, or 0-255 if any value exceeds 1) or "
                        + "the {h,s,v} object get_param returns.");
                HSVColor beforeC = st.GetColorParamValue(param);
                st.SetColorParamValue(param, hsv);
                HSVColor got = st.GetColorParamValue(param);          // read-back
                // P2-23. HUE IS COMPARED ONLY WHEN THE COLOUR HAS SATURATION: at s=0 every hue is the
                // same grey, so VaM keeping its old hue on a set-to-white is not a disagreement, and
                // comparing it would report a mismatch on a colour that landed exactly right.
                if (JudgeReadBack(HsvNearlyEqual(got, hsv), HsvNearlyEqual(got, beforeC))
                    == ReadBack.NoEffect)
                    return NoEffectErr(param, HsvText(hsv), HsvText(got));
                return Ok(ColorNode(got));
            }
            // P1-13 (b) VECTOR3, through VaM's own SetVector3ParamValue. A constrained one clamps
            // (IL: all three components to [min.x, max.x]), so the reply is the READ-BACK.
            var v3 = st.GetVector3JSONParam(param);
            if (v3 != null)
            {
                Vector3 want;
                string why;
                if (!TryParamVec3(value, out want, out why))
                    return Err("bad_request", "vector3 '" + param + "': " + why
                        + ". Send {\"x\": n, \"y\": n, \"z\": n} -- all three; nothing was written.");
                Vector3 beforeV = st.GetVector3ParamValue(param);
                st.SetVector3ParamValue(param, want);
                Vector3 got = st.GetVector3ParamValue(param);       // read-back
                ReadBack verdict = JudgeReadBack(Vec3NearlyEqual(got, want), Vec3NearlyEqual(got, beforeV));
                if (verdict == ReadBack.NoEffect)
                    return NoEffectErr(param, Vec3Text(want), Vec3Text(got));
                if (verdict == ReadBack.Adjusted)
                {
                    var o = new JSONClass();
                    o["value"] = Vec3Node(got);
                    o["note"] = "VaM stored a different value than requested (" + Vec3Text(want)
                        + " -> " + Vec3Text(got) + ") -- the param is constrained";
                    return Ok(o);
                }
                return Ok(Vec3Node(got));
            }
            // As get_param: the storable was found, the name is wrong (audit 2026-11-12, 02 C2).
            return Err("not_found",
                "no settable float/bool/string/chooser/url/color/vector3 param '" + param + "'");
        }

        /// <summary>P1-13 (b): a {x,y,z} object with ALL THREE components numeric. Stricter than
        /// TransformOps' TryVec3 on purpose: that one reads a missing y/z as 0, which for a param
        /// would silently re-pin the components the caller never mentioned.</summary>
        static bool TryParamVec3(JSONNode n, out Vector3 v, out string why)
        {
            v = new Vector3();
            why = null;
            var obj = n as JSONClass;
            if (obj == null) { why = "expected an {x,y,z} object"; return false; }
            float[] parts = new float[3];
            string[] keys = { "x", "y", "z" };
            for (int i = 0; i < 3; i++)
            {
                JSONNode c = obj[keys[i]];
                string raw = c == null ? null : c.Value;
                if (string.IsNullOrEmpty(raw)) { why = "'" + keys[i] + "' is missing"; return false; }
                if (!float.TryParse(raw, NumberStyles.Float, CultureInfo.InvariantCulture, out parts[i]))
                { why = "'" + keys[i] + "' is not a number ('" + raw + "')"; return false; }
            }
            v = new Vector3(parts[0], parts[1], parts[2]);
            return true;
        }

        static bool Vec3NearlyEqual(Vector3 a, Vector3 b)
        {
            return NearlyEqual(a.x, b.x) && NearlyEqual(a.y, b.y) && NearlyEqual(a.z, b.z);
        }

        static string Vec3Text(Vector3 v)
        {
            return "(" + v.x.ToString("R", CultureInfo.InvariantCulture) + ", "
                + v.y.ToString("R", CultureInfo.InvariantCulture) + ", "
                + v.z.ToString("R", CultureInfo.InvariantCulture) + ")";
        }

        // Resolve the host atom. `scope` (P1-26) exists because a SESSION plugin's manager atom has an
        // EMPTY uid, so GetAtomByUid can NEVER reach it -- it is found by atom TYPE instead. Without
        // this, session-scope plugin storables are structurally unaddressable through the generic surface.
        //
        // SHARED BY get_param/set_param/describe_atom (P1-26) AND invoke_action (follow-up to P4-27):
        // `InvokeActionOp` used to do its own uid-only `sc.GetAtomByUid(uid)` lookup, which meant a
        // session- or scene-scope plugin's action could never be fired at all -- `ui tree` could name
        // the route (`prefer.action`) and the caller still had no way to take it. Fixed by pointing it
        // at this ALREADY-PROVEN resolver rather than writing a second one.
        //
        // AMBIGUITY IS REFUSED, not silently resolved one way. `scope='session'`/`'scene'` SELECTS the
        // host atom; naming an `atom` uid at the same time does not narrow anything, it contradicts the
        // scope -- and picking one silently (this used to just drop `atom` on the floor) would be right
        // only by accident, with the caller never told which one won. Same instinct as `fixed_args`
        // (`vam_scene_play`/`vam_scene_stop` fix their own argument rather than trust a caller-supplied
        // one that could disagree).
        Atom ResolveAtom(JSONNode args, out string err)
        {
            string ignoredCategory;
            return ResolveAtom(args, out err, out ignoredCategory);
        }

        /// <summary>
        /// As <see cref="ResolveAtom(JSONNode, out string)"/>, but also says WHICH KIND of failure
        /// it was: "bad_request" when the ARGUMENTS are wrong (ambiguous, missing, an unknown
        /// scope) and "not_found" when they are well-formed but name nothing that exists.
        ///
        /// P4-29, found live. The old single-out overload left every caller wrapping its failure as
        /// `not_found`, so passing `atom` AND `scope` together came back with the right message
        /// under the wrong category -- and the category is the machine-readable half. A caller
        /// retrying a `not_found` goes looking for a different atom; the actual fix is to drop an
        /// argument. The existing overload is kept so this is a widening, not a churn: ops adopt it
        /// when they have a reason to.
        /// </summary>
        Atom ResolveAtom(JSONNode args, out string err, out string category)
        {
            err = null;
            category = "bad_request";
            var sc = SuperController.singleton;
            if (sc == null)
            {
                // Its OWN category, not not_found: the caller should WAIT, not hunt for a different
                // atom. Labelling this not_found contradicted the contract two lines up (review
                // seat) -- "well-formed arguments naming nothing that exists" is not what an
                // unready SuperController is.
                err = "SuperController not ready";
                category = "vam_not_ready";
                return null;
            }
            string scope = (args["scope"].Value ?? "").ToLowerInvariant();
            string atomUid = args["atom"].Value;
            bool hasAtomArg = !string.IsNullOrEmpty(atomUid);

            if (scope == "session" || scope == "scene")
            {
                if (hasAtomArg)
                {
                    err = "'atom' ('" + atomUid + "') and scope='" + scope + "' were both given; "
                        + "scope='" + scope + "' selects the host atom itself, so an atom uid "
                        + "alongside it is ambiguous. Omit 'atom' when using scope='" + scope + "'.";
                    return null;
                }
                if (scope == "session")
                {
                    // NOT via GetAtoms(): the session host is NOT in the scene atom set (proven live
                    // 2026-07-25 -- discovery found a session plugin and then every call to it failed
                    // with "no SessionPluginManager atom"). It is reachable only off a live
                    // MVRPluginManager, the same route the manifest sweep uses.
                    var host = FindSessionHostAtom();
                    if (host != null) return host;
                    err = "no SessionPluginManager atom (session scope unavailable)";
                    category = "not_found";
                    return null;
                }
                var core = sc.GetAtomByUid("CoreControl");
                if (core == null)
                {
                    err = "no CoreControl atom (scene scope unavailable)";
                    category = "not_found";
                }
                return core;
            }
            if (!string.IsNullOrEmpty(scope) && scope != "atom")
            {
                err = "unknown scope '" + scope + "' (use atom, scene or session)";
                return null;
            }
            // scope is empty (the default) or explicitly 'atom': an atom uid is meaningless to omit
            // here, and resolving to nothing in particular would be a guess -- refuse clearly instead.
            if (!hasAtomArg)
            {
                err = scope == "atom"
                    ? "scope 'atom' requires an 'atom' uid"
                    : "'atom' is required (or pass scope='session'/'scene' to target a plugin's own "
                      + "host instead)";
                return null;
            }
            var atom = sc.GetAtomByUid(atomUid);
            if (atom == null)
            {
                err = "no atom '" + atomUid + "'";
                category = "not_found";
            }
            return atom;
        }

        //: Cached session host. FindObjectsOfTypeAll walks EVERY loaded object (assets, prefabs,
        //: inactive) and is genuinely slow, while ResolveAtom runs it per REQUEST -- so a caller
        //: polling a session plugin's storable (the DeviceLinker-style loop this exists for) paid a
        //: full engine sweep on every get/set, up to maxOpsPerFrame times per frame. That is the
        //: least discoverable kind of regression: fine in a one-shot test, stutter under the exact
        //: workload it is built for (VaM-engineer review MAJOR-2). Unity's fake-null equality makes
        //: a DESTROYED atom compare == null, so the cache self-invalidates without a hook; the
        //: scene-load handler clears it too, belt and braces.
        static Atom _sessionHostCache;

        // Called from the scene-load handler. Unity's fake-null already self-invalidates a DESTROYED
        // atom, but the comment used to claim a scene-load reset that nothing performed -- a safety
        // net described in prose and absent in code is worse than none, because it gets relied on
        // (security re-review MINOR-1). Now it is actually wired.
        static void InvalidateSessionHostCache()
        {
            _sessionHostCache = null;
            _sessionPmCache = null;
            _sessionPmScanned = false;
        }

        // Every LIVE plugin manager, without an engine scan per call: each scene atom's
        // "PluginManager" storable (atom scope, and CoreControl's = scene scope), plus the session
        // manager, which is off-scene and found once (cached). A per-call
        // Resources.FindObjectsOfTypeAll<MVRPluginManager>() cost ~30 ms of VaM's main thread on a
        // one-Person scene, measured live 2026-11-13, and the hub sweeps every few seconds.
        static List<MVRPluginManager> LiveManagers(SuperController sc)
        {
            var managers = new List<MVRPluginManager>();
            var atoms = sc.GetAtoms();
            if (atoms != null)
            {
                foreach (var atom in atoms)
                {
                    if (atom == null) continue;
                    var pm = atom.GetStorableByID("PluginManager") as MVRPluginManager;
                    if (pm != null) managers.Add(pm);
                }
            }
            var session = FindSessionPluginManager();
            if (session != null && !managers.Contains(session)) managers.Add(session);
            return managers;
        }

        // The manager that hosts a script: its own atom's, or the session manager for a session
        // host (which has no "PluginManager" storable, P3-09).
        static MVRPluginManager ManagerOf(Atom atom)
        {
            if (atom == null) return null;
            // The session host natively has NO "PluginManager" storable, so one found there would be
            // something else registered under that id: go straight to the real session manager.
            if (atom.type == "SessionPluginManager") return FindSessionPluginManager();
            return atom.GetStorableByID("PluginManager") as MVRPluginManager;
        }

        // The session-plugin host atom. Resources.FindObjectsOfTypeAll also returns PREFAB templates
        // whose containingAtom is null -- those are not the host. The fallback (a manager whose atom
        // is outside the live scene set) covers a VaM build that types the host differently.
        static Atom FindSessionHostAtom()
        {
            if (_sessionHostCache != null) return _sessionHostCache;
            var found = ScanForSessionHostAtom();
            _sessionHostCache = found;
            return found;
        }

        // EXACT match only -- no "any off-scene manager" fallback. The sibling has one, but it is a
        // GUESS: it accepts whatever atom happens to be enumerated with a live MVRPluginManager and
        // no membership in the scene set, with nothing confirming it is session infrastructure. If
        // that guess is ever wrong, a scope=session call resolves a storable id off the WRONG atom
        // and silently drives a different plugin. This project's rule is fail-closed -- an unknown
        // host is refused, not guessed (security review MAJOR) -- and the caller already has a
        // correct error path ("no SessionPluginManager atom"). Dropping the fallback also removes
        // the last-write-wins non-determinism the VaM review flagged (MINOR-4).
        static Atom ScanForSessionHostAtom()
        {
            var pm = FindSessionPluginManager();
            return pm == null ? null : pm.containingAtom;
        }

        // P3-09. The session MANAGER itself, not its atom. Session plugins are hosted by a manager
        // whose atom has an EMPTY uid and no storable called "PluginManager" (both confirmed live),
        // so the atom is a dead end for addressing -- but the manager object is exactly what the
        // scan already enumerates. Same fail-closed rule as before: an exact type match or nothing.
        // CACHED, like the host atom above, and for the same measured reason: the scan is ~30 ms of
        // VaM's main thread (2026-11-13), and the session manager outlives every scene. Unity's
        // fake-null drops a destroyed one; the scene-load handler clears it too.
        static MVRPluginManager _sessionPmCache;
        // "Scanned and there is none" is remembered too, else every sweep pays the scan for an
        // absent manager. Distinct from a cached one that was DESTROYED: Unity's fake-null makes that
        // compare == null while the reference is still set, and it is rescanned (that branch cannot
        // be tested offline: the stub's UnityEngine.Object has no fake-null). The negative cache
        // also serves session-scope ResolveAtom; a "none" seen during VaM startup lasts only until
        // the startup scene load clears it (fail-closed meanwhile).
        static bool _sessionPmScanned;

        static MVRPluginManager FindSessionPluginManager()
        {
            if (_sessionPmCache != null) return _sessionPmCache;
            if (_sessionPmScanned && ReferenceEquals(_sessionPmCache, null)) return null;
            _sessionPmCache = ScanForSessionPluginManager();
            _sessionPmScanned = true;
            return _sessionPmCache;
        }

        static MVRPluginManager ScanForSessionPluginManager()
        {
            foreach (var pm in Resources.FindObjectsOfTypeAll<MVRPluginManager>())
            {
                if (pm == null) continue;
                var host = pm.containingAtom;
                if (host != null && host.type == "SessionPluginManager") return pm;
            }
            return null;
        }

        JSONStorable ResolveStorable(JSONNode args, out string err)
        {
            var atom = ResolveAtom(args, out err);
            if (atom == null) return null;
            string storableId = args["storable"].Value;
            var st = atom.GetStorableByID(storableId);
            if (st == null) { err = "no storable '" + storableId + "' on atom '" + atom.uid + "'"; }
            return st;
        }

        // P1-24: READ-ONLY batch check of whether the intended clothing/hair actually RENDERED. A bridge
        // scene Load does not force the coalesced package refresh a launch does, so ENABLED content can
        // register late and SILENTLY DROP (hair logs nothing at all). Activation state lives on the
        // Person `geometry` storable as bool params keyed "clothing:<id>" / "hair:<id>", so we match
        // fuzzily against those -- the same UI path VaM itself drives.
        JSONNode ContentStatus(JSONNode args)
        {
            // Review of the same-path fix (issue 7): resolved through FindDynamicItem, the one
            // resolver the content check, wear and recovery use, so this op can never take a
            // stand-in (a substring of the wanted path, an empty id, another relative path) that
            // they would refuse. `active` is the item's own state, as the content check reads it.
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            JSONNode items = args["items"];
            var results = new JSONArray();
            int missing = 0;
            for (int i = 0; i < items.Count; i++)
            {
                JSONNode it = items[i];
                string atomUid = it["atom"].Value;
                string kind = (it["kind"].Value ?? "clothing").ToLowerInvariant();
                var row = new JSONClass();
                row["atom"] = atomUid;
                row["item"] = it["item"].Value;
                row["kind"] = kind;

                var atom = sc.GetAtomByUid(atomUid);
                DAZCharacterSelector dcs = null;
                try { dcs = atom != null ? atom.GetStorableByID("geometry") as DAZCharacterSelector : null; }
                catch (Exception) { }
                if (dcs == null)
                {
                    row["found"].AsBool = false;
                    row["active"].AsBool = false;
                    row["reason"] = atom == null ? "no atom" : "no geometry storable";
                    missing++;
                    results.Add(row);
                    continue;
                }
                DAZDynamicItem di = FindDynamicItem(dcs, kind == "hair", it["item"].Value ?? "");
                if (di == null)
                {
                    row["found"].AsBool = false;
                    row["active"].AsBool = false;
                    row["reason"] = "not in the Person's catalog (package may not be installed)";
                    missing++;
                }
                else
                {
                    bool on = ItemObjectActive(di);
                    row["found"].AsBool = true;
                    row["active"].AsBool = on;
                    row["param"] = (kind == "hair" ? "hair:" : "clothing:") + di.uid;
                    if (!on) missing++;
                }
                results.Add(row);
            }
            var content = new JSONClass();
            content["results"] = results;
            content["missing"].AsInt = missing;
            content["checked"].AsInt = items.Count;
            return Ok(content);
        }

        // --- result helpers (mirror map_op_result: {ok, content} | {ok:false, error, category}) --

        static JSONNode Ok(JSONNode content)
        {
            var o = new JSONClass();
            o["ok"].AsBool = true;
            o["content"] = content != null ? content : new JSONClass();
            return o;
        }

        static JSONNode Err(string category, string message)
        {
            return Err(category, message, null);
        }

        /// <summary>
        /// A typed failure that KEEPS its diagnostic. Until P3-17 the hub discarded content on any
        /// error, so an op with something useful to say had to choose between reporting the failure
        /// honestly and reporting it usefully -- which is why mount_package returned ok=true for a
        /// mount that did not happen. The hub now carries this through to the agent-visible text,
        /// so the choice is gone.
        /// </summary>
        static JSONNode Err(string category, string message, JSONNode content)
        {
            var o = new JSONClass();
            o["ok"].AsBool = false;
            o["category"] = category;
            o["error"] = message;
            if (content != null) o["content"] = content;
            return o;
        }

        // Scalar value nodes. SimpleJSON serializes floats/bools/ints as QUOTED strings (matching the
        // hub's SimpleJSON-string-bool handling in errors.py/policy.py), so keep them as string data.
        static JSONNode FloatNode(float v)
        {
            return new JSONData(v.ToString("R", CultureInfo.InvariantCulture));
        }

        static JSONNode BoolNode(bool v)
        {
            return new JSONData(v ? "true" : "false");
        }

        static JSONNode StrNode(string v)
        {
            return new JSONData(v ?? "");
        }

        void Log(string m)
        {
            Logger.LogInfo("[vam-mcp] " + m);
        }
    }
}
