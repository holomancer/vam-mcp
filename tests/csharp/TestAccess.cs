// Test-only accessors. VamMcpBridge is `partial`, so the unit tier can reach its internals by
// declaring another part HERE -- inside the test project -- rather than by widening visibility in
// the shipped source. Nothing in this file is compiled into the plugin: bepinex/*.cs never
// references it, and it is not in PluginCompileCheck.csproj or build_plugin.py's source list.
using System.Collections.Generic;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        internal string T_ResolveUnderSaves(string rel) { return ResolveUnderSaves(rel); }

        internal string T_ResolveUnderVamRoot(string rel) { return ResolveUnderVamRoot(rel); }
        internal bool T_InHubFolder(string full) { return InHubFolder(full); }
        internal string T_UrlScopeError(string want) { return UrlScopeError(want); }
        internal static bool T_LooksLikeWebAddress(string s) { return LooksLikeWebAddress(s); }
        internal string T_FileActionScopeError(string want) { return UrlScopeError(want, true); }


        internal static bool T_TryParseColor(string raw, out HSVColor hsv, out string why)
        {
            return TryParseColor(raw, out hsv, out why);
        }

        internal static void T_HsvToRgb(float h, float s, float v,
                                        out float r, out float g, out float b)
        {
            HsvToRgb(h, s, v, out r, out g, out b);
        }

        internal static bool T_Truthy(JSONNode n) { return _Truthy(n); }
        internal static bool T_EulerNear(UnityEngine.Vector3 a, UnityEngine.Vector3 b, float tol)
        {
            return EulerNear(a, b, tol);
        }
        internal void T_ClaimMountLane(string pkg) { _mountsInFlight[LaneKey(pkg)] = UnityEngine.Time.realtimeSinceStartup; }
        internal bool T_MountLaneBusy(string pkg) { return MountLaneBusy(pkg); }
        internal const float T_BodySettleTimeoutSec = BodySettleTimeoutSec;
        internal const int T_MaxCheckpointsKept = MaxCheckpointsKept;
        internal const int T_MaxNamedCheckpointsKept = MaxNamedCheckpointsKept;
        internal const float T_AtomAppearTimeoutSec = AtomAppearTimeoutSec;
        internal const float T_BodyStillSpeed = BodyStillSpeed;
        internal const int T_BodyStillFrames = BodyStillFrames;
        internal JSONNode T_ScrollPanel(UnityEngine.Transform customUI, string to) { return ScrollPanel(customUI, to); }
        internal static System.Collections.Generic.KeyValuePair<string, System.Reflection.FieldInfo> T_Slot(
            string key, System.Reflection.FieldInfo f) { return Slot(key, f); }
        internal static JSONClass T_PossessionSlots(SuperController sc,
            System.Collections.Generic.KeyValuePair<string, System.Reflection.FieldInfo>[] table)
        { return PossessionSlots(sc, table); }
        internal static bool T_IsPackageAddress(string p, bool dir) { return IsPackageAddress(p, dir); }
        internal static string T_UiFileCanonical(string p) { return UiFileCanonical(p); }
        internal static string T_VpbRegisterWith(System.Type loader, string uid, out string note)
        {
            return VpbRegisterWith(loader, uid, out note);
        }

        internal void T_LogConnectionFailure(string message) { LogConnectionFailure(message); }

        /// <summary>Drive the throttle's clock, so a 60s cooldown is testable without waiting.</summary>
        internal void T_SetClock(System.Func<int> clock) { _clockMs = clock; }

        internal int T_ReconnectDelayMs { get { return _reconnectDelayMs; } }

        /// <summary>Point the VPB tag binder at VPB-shaped types (null = VPB absent).</summary>
        internal static void T_SetVpbTagTypes(System.Type db, System.Type hook)
        {
            VpbTagDatabaseTypeSource = delegate { return db; };
            VpbHookTypeSource = delegate { return hook; };
        }

        internal static void T_ResetVpbTagSources()
        {
            VpbTagDatabaseTypeSource = FindVpbTagDatabaseType;
            VpbHookTypeSource = FindVpbHookType;
            VpbGalleryTypeSource = FindVpbGalleryType;
        }

        /// <summary>Point the gallery-refresh binder at a VPB-shaped Gallery (null =
        /// none).</summary>
        internal static void T_SetVpbGalleryType(System.Type gallery)
        {
            VpbGalleryTypeSource = delegate { return gallery; };
        }

        internal static VpbTagCategoryBinding T_BindVpbTagCategories() { return BindVpbTagCategories(); }

        internal static VpbTagBinding T_BindVpbTags() { return BindVpbTags(); }

        internal static bool T_TryParseVpbItem(string raw, out string pkg, out string path, out string why)
        {
            return TryParseVpbItem(raw, out pkg, out path, out why);
        }

        internal void T_OnGUI() { OnGUI(); }

        /// <summary>One frame's OBSERVATION of VaM (the scene-loaded subscription and the
        /// `isLoading` latch), which is the half of Update that has no transport state. A test that
        /// set those fields directly would prove nothing about whether a frame ever observes them.
        /// </summary>
        internal void T_ObserveFrame() { ObserveFrame(); }

        /// <summary>A REAL Unity frame: observation AND the op pump, exactly as Unity calls it.
        /// Needs the op-cap config that `Awake` binds, so this binds it first -- without that,
        /// `Pump()` dereferences a null ConfigEntry and no test can reach Update, so none could
        /// tell whether Update calls ObserveFrame.</summary>
        internal void T_UpdateForReal(int maxOpsPerFrame = 8)
        {
            cMaxOpsPerFrame = new BepInEx.Configuration.ConfigEntry<int>(maxOpsPerFrame);
            Update();
        }

        internal void T_SetReconnectDelayMs(int ms) { _reconnectDelayMs = ms; }

        /// <summary>A request as the connection thread queues it, for Update's pump.</summary>
        internal void T_EnqueueRequest(Frame f) { lock (_queueLock) { _requests.Enqueue(f); } }
        internal int T_QueuedRequests { get { lock (_queueLock) { return _requests.Count; } } }
        internal bool T_SetupAutoOpenSetting { get { return cSetupAutoOpen.Value; } }
        internal string T_StatusBadgeSetting { get { return cStatusBadge.Value; } }
        internal void T_DrawSetupSetting() { DrawSetupSetting(null); }
        internal UnityEngine.Color T_WindowFill { get { return _windowStyle.normal.background.Stub_SetPixelColour; } }
        internal UnityEngine.Color T_BadgeFill { get { return _badgeStyle.normal.background.Stub_SetPixelColour; } }
        internal UnityEngine.TextClipping T_BadgeClipping { get { return _statusStyle.clipping; } }
        /// <summary>As if the user picked this in F1 (or wrote it in the .cfg).</summary>
        internal void T_SetStatusBadge(string v) { cStatusBadge = new BepInEx.Configuration.ConfigEntry<string>(v); }
        /// <summary>After a T_Awake with `enabled` off (so no thread dials): draw as if it were on.</summary>
        internal void T_ClearDisabled() { _disabled = false; }

        /// <summary>What Awake does first: the update channel's loaded marker.</summary>
        internal void T_WriteLoadedMarker() { WriteLoadedMarker(); }

        /// <summary>The real Awake. Set `bridge.enabled` false in Config.Stub_Values first, or it
        /// starts a thread that dials the hub's port.</summary>
        internal void T_Awake() { Awake(); }
        internal bool T_Disabled { get { return _disabled; } }

        /// <summary>What Update does each frame for the update notice.</summary>
        internal void T_ObserveUpdateNotice() { ObserveUpdateNotice(); }

        // --- the update controls ---
        /// <summary>What the last verified heartbeat said about the controls (null: none offered).</summary>
        internal UpdateStatus T_UpdateStatus { get { return _updateStatus; } }
        /// <summary>The news the message log works from.</summary>
        internal UpdateNotice T_UpdateNotice { get { return _updateNotice; } }
        /// <summary>Update now pressed, as its button does.</summary>
        internal void T_PressUpdate() { PressUpdate(); }
        /// <summary>Runs between a press's read of the controls and its write.</summary>
        internal void T_SetMidPress(System.Action hook) { _midPress = hook; }
        /// <summary>What the last Layout pass decided: Update drawn disabled.</summary>
        internal bool T_GuiUpdateBusy { get { return _guiUpdateBusy; } }
        /// <summary>The send path a press takes, called directly: true when a frame went out.</summary>
        internal bool T_RequestUpdate(string mode, string setting, bool on)
        {
            return SendUpdateRequest(mode, setting, on);
        }

        /// <summary>What Awake does when `bridge / enabled` is off.</summary>
        internal void T_SetDisabled() { _disabled = true; }

        /// <summary>The retry wait times out after `waitMs`, and `afterWait` runs before the delay
        /// is doubled: the window a "Check again" from the main thread can land in.</summary>
        internal void T_SetRetryWaitForTest(int waitMs, System.Action afterWait)
        {
            _retryWait = delegate(int ms)
            {
                bool woken = _retryNow.WaitOne(waitMs);
                afterWait();
                return woken;
            };
        }

        /// <summary>Pretend a link is UP. `_stream` non-null IS the connected signal the indicator
        /// reads, so this drives the real condition rather than a parallel flag that could drift.
        /// Only the connection's stream, as RunConnection stores it on connect: it does not touch
        /// the link. Send writes only to the stream a link was begun with, so a test that wants its
        /// link on this stream sets the stream FIRST and then calls T_BeginLink, in production's
        /// order.</summary>
        internal void T_SetStream(System.IO.Stream stream) { _stream = stream; }
        internal void T_SetRunning(bool running) { _running = running; }

        internal void T_SetConnected(bool connected)
        {
            _stream = connected ? new System.IO.MemoryStream() : null;
        }

        /// <summary>A hub that answered with a different wire protocol.</summary>
        internal void T_SetSkew(string protocol)
        {
            _linkAttempted = true;
            _linkVerified = false;
            _refusalKind = RefusalSkew;
            _skewProtocol = protocol;
        }

        /// <summary>A hub that proved itself and reported `aiSessions` AI apps.</summary>
        internal void T_SetLinked(int aiSessions)
        {
            _linkAttempted = true;
            _linkVerified = true;
            _aiSessions = aiSessions;
        }

        internal void T_SetCaptureBusy(bool busy) { _captureBusy = busy; }

        /// <summary>Drives the real refusal path, so the MESSAGE CHOICE is proven where it lives
        /// rather than restated by a test-only copy of the same if/else.</summary>
        internal void T_ReportRefusal(HubTrust trust, bool untrusted)
        {
            _running = true; // ReportRefusal stays silent during shutdown, which is not what we test
            ReportRefusal(trust, untrusted);
        }

        internal string T_LinkRefusal { get { return _linkRefusal; } }

        internal void T_NoteConnectionEnded(bool verified) { NoteConnectionEnded(verified); }

        internal void T_SetLinkRefusal(string value) { _linkRefusal = value; }

        // --- the setup screen ---
        internal SetupState T_SetupState() { return CurrentSetupState(); }
        internal void T_ObserveSetup() { ObserveSetup(); }
        internal void T_ObserveSetupAt(int nowMs) { _clockMs = delegate { return nowMs; }; ObserveSetup(); }
        internal void T_WaitBeforeRetry() { WaitBeforeRetry(); }
        internal void T_AfterConnectFailure(string message) { AfterConnectFailure(message); }
        internal SetupPanel T_Setup { get { return _setup; } }
        internal void T_NoteConnectFailed() { NoteConnectFailed(); }
        internal void T_LinkEnded() { NoteLinkEnded(); }
        internal FrameAction T_HandleHubFrame(HubTrust trust, Frame frame) { return HandleHubFrame(trust, frame); }
        internal int T_AiSessions { get { return _aiSessions; } }
        // --- the update-only link ---
        /// <summary>The wire protocol this bridge speaks (tests never pin it).</summary>
        internal const string T_ProtocolVersion = ProtocolVersion;
        /// <summary>The one write path every frame takes (its update-only guard included).</summary>
        internal void T_Send(Frame frame) { Send(frame); }
        /// <summary>What the read loop does before the first frame: the link is this trust with the
        /// connection's current stream, and Send's update-only guard reads this trust.</summary>
        internal void T_BeginLink(HubTrust trust) { BeginLink(trust, _stream); }
        /// <summary>The handshake, written as the connection thread writes it.</summary>
        internal string T_SendHandshake(System.IO.Stream stream, string token) { return SendHandshake(stream, token); }
        /// <summary>The link's end exactly as RunConnection's `finally` runs it.</summary>
        internal void T_EndLink() { EndLink(); }
        /// <summary>Runs between Send's read of the link and its write.</summary>
        internal void T_SetMidSend(System.Action hook) { _midSend = hook; }
        /// <summary>Runs between EndLink's two writes (the teardown race).</summary>
        internal void T_SetBetweenEndLinkWrites(System.Action hook) { _betweenEndLinkWrites = hook; }
        /// <summary>What RunConnection does once a link's read loop has ended.</summary>
        internal bool T_AfterLink(HubTrust trust, bool untrusted)
        {
            _running = true;   // as in T_ReportRefusal: shutdown stays silent, which is not tested here
            return AfterLink(trust, untrusted);
        }
        internal void T_CheckAgain() { CheckAgain(); }
        internal bool T_RetryWoken() { return _retryNow.WaitOne(0); }
        internal void T_SetClipboardSink(System.Action<string> sink) { _setClipboard = sink; }
        internal void T_SetSetupAutoOpen(bool on) { _setupAutoOpen = on; }

        internal static bool T_TruthyOr(JSONNode n, bool fallback) { return _TruthyOr(n, fallback); }

        internal bool T_MonitorUiVisible() { return MonitorUiVisible(); }

        internal JSONNode T_ScreenshotAsync(JSONNode args, string requestId)
        {
            return ScreenshotAsync(args, requestId);
        }

        internal JSONNode T_TransformOp(JSONNode args, string requestId)
        {
            return TransformOp(args, requestId);
        }

        internal JSONNode T_AddAtomOp(JSONNode args, string requestId)
        {
            return AddAtomOp(args, requestId);
        }

        internal JSONNode T_AtomStateOp(JSONNode args) { return AtomStateOp(args); }

        internal JSONNode T_CameraOp(JSONNode args) { return CameraOp(args, "r"); }

        internal JSONClass T_AutoSearchYaw(float yaw, JSONClass seed,
                                           System.Func<float, JSONClass> placeAt)
        {
            return AutoSearchYaw(yaw, seed, placeAt);
        }

        internal JSONNode T_FreezeOp(JSONNode args) { return FreezeOp(args); }

        internal JSONNode T_AudioImportOp(JSONNode args, string requestId)
        {
            return AudioImportOp(args, requestId);
        }

        internal JSONNode T_MountPackageOp(JSONNode args, string requestId)
        {
            return MountPackageOp(args, requestId);
        }

        /// <summary>
        /// Clear the remembered .var paths. STATIC state on the plugin (fine in VaM: one instance
        /// per process) leaks between tests, and a leaked path would let one test's mount rescue
        /// another's -- a phantom pass.
        /// </summary>
        internal static void T_ClearKnownVarPaths() { _knownVarPaths.Clear(); }

        internal JSONNode T_WearItemOp(JSONNode args, string requestId)
        {
            return WearItemOp(args, requestId);
        }

        internal JSONNode T_ApplyPresetOp(JSONNode args)
        {
            return ApplyPresetOp(args);
        }

        internal JSONNode T_InvokeActionOp(JSONNode args)
        {
            return InvokeActionOp(args);
        }

        internal JSONNode T_BindingsOp(JSONNode args)
        {
            return BindingsOp(args);
        }

        internal JSONNode T_WornItemsOp(JSONNode args)
        {
            return WornItemsOp(args);
        }

        internal JSONNode T_RemoveAllWornOp(JSONNode args)
        {
            return RemoveAllWornOp(args);
        }

        internal JSONNode T_RefreshPackagesOp(JSONNode args)
        {
            return RefreshPackagesOp(args);
        }

        internal JSONNode T_PackageStatusOp(JSONNode args)
        {
            return PackageStatusOp(args);
        }

        internal JSONNode T_UnregisterPackageOp(JSONNode args)
        {
            return UnregisterPackageOp(args);
        }

        internal string T_LastUnregisterResult
        {
            get { return _lastUnregisterResult; }
        }

        internal JSONNode T_DiagnoseSceneOp(JSONNode args)
        {
            return DiagnoseSceneOp(args);
        }

        internal JSONNode T_RepairSceneOp(JSONNode args, string requestId)
        {
            return RepairSceneOp(args, requestId);
        }

        internal JSONNode T_ListPluginsOp(JSONNode args)
        {
            return ListPluginsOp(args);
        }

        internal JSONNode T_Manifests(JSONNode args)
        {
            return Manifests(args);
        }

        /// <summary>ReportStall itself, for a stall of `elapsed` ms on that host.</summary>
        internal void T_Stall(string key, string scope, string atom, string storable, int elapsed)
        {
            ReportStall(key, scope, atom, storable, elapsed);
        }

        internal JSONNode T_SecurityPrefOp(JSONNode args)
        {
            return SecurityPrefOp(args);
        }

        /// <summary>The WATCHDOG path of a stall (CheckForStall, which sets the per-host latch),
        /// not ReportStall alone: a plugin handler on that host has run `elapsedMs` so far.</summary>
        internal void T_WatchdogSeesStall(string key, string scope, string atom, string storable,
                                          int elapsedMs)
        {
            if (cStallMs == null) cStallMs = new BepInEx.Configuration.ConfigEntry<int>(10000);
            _inFlightScope = scope;
            _inFlightAtom = atom;
            _inFlightStorable = storable;
            _inFlightStartMs = System.Environment.TickCount - elapsedMs;
            _inFlightKey = key;
            CheckForStall();
            _inFlightKey = null;
        }

        internal JSONNode T_PluginUnquarantine(JSONNode args)
        {
            return PluginUnquarantineOp(args);
        }

        /// <summary>What ReportStall does to a host, without staging a real stall.</summary>
        internal void T_Quarantine(string hostKey)
        {
            lock (_quarantineLock) { _quarantined.Add(hostKey); }
        }

        /// <summary>Binds the stall threshold `Awake` would (production default 10 s), so a
        /// plugin-call dispatched through T_Dispatch (the wire fixtures) does not dereference a
        /// null ConfigEntry in its post-call stall check.</summary>
        internal void T_BindStallThreshold(int stallMs)
        {
            if (cStallMs == null) cStallMs = new BepInEx.Configuration.ConfigEntry<int>(stallMs);
        }

        internal JSONNode T_PluginCall(JSONNode args, int stallMs = 10000)
        {
            if (cStallMs == null) cStallMs = new BepInEx.Configuration.ConfigEntry<int>(stallMs);
            return PluginCall(args);
        }

        internal JSONNode T_RemovePluginOp(JSONNode args)
        {
            return RemovePluginOp(args);
        }

        internal JSONNode T_ReloadPluginOp(JSONNode args, string requestId)
        {
            return ReloadPluginOp(args, requestId);
        }

        internal JSONNode T_PressButtonOp(JSONNode args)
        {
            return PressButtonOp(args);
        }

        internal JSONNode T_LinkControllerOp(JSONNode args)
        {
            return LinkControllerOp(args);
        }

        internal JSONNode T_AddPluginOp(JSONNode args, string requestId)
        {
            return AddPluginOp(args, requestId);
        }

        internal JSONNode T_CheckpointOp(JSONNode args)
        {
            return CheckpointOp(args);
        }

        internal JSONNode T_RestoreOp(JSONNode args, string requestId)
        {
            return RestoreOp(args, requestId);
        }

        internal JSONNode T_LastLoadOp()
        {
            return LastLoadOp();
        }

        internal static float T_SceneLoadTimeout(JSONNode args)
        {
            return SceneLoadTimeout(args);
        }

        internal static float T_UidSettleBudget(float timeout) { return UidSettleBudget(timeout); }
        internal static string T_SkippedDeadlineDetail { get { return SkippedDeadlineDetail; } }
        internal static float T_RecoveryBudget(float timeout) { return RecoveryBudget(timeout); }

        internal System.Collections.IEnumerator T_GuardLoad(System.Collections.IEnumerator inner, string requestId)
        {
            JSONClass rec = BeginLastLoad("load_scene", "Saves/scene/G.json", null);
            return GuardLoad(inner, new AsyncReply(this, requestId), rec);
        }

        internal JSONNode T_SaveSceneOp(JSONNode args, bool allowOverwrite)
        {
            return SaveSceneOp(args, allowOverwrite);
        }

        internal JSONNode T_SaveLookOp(JSONNode args)
        {
            return SaveLookOp(args, "test-req");
        }

        /// <summary>One MountCoreCo pass into a caller-held reply, as a wear retry runs it.</summary>
        internal System.Collections.IEnumerator T_MountCore(
            string pkg, JSONClass content, List<string> failures, bool enable)
        {
            var outcome = new MountOutcome { EnableUserDisabled = enable };
            return MountCoreCo(pkg, null, 1f, null, false, content, failures, outcome);
        }

        internal JSONNode T_OverwriteLookOp(JSONNode args)
        {
            return SaveLookOp(args, "test-req", true);
        }

        internal JSONNode T_AudioInfoOp(JSONNode args)
        {
            return AudioInfoOp(args);
        }

        internal JSONNode T_ListBodyPartsOp(JSONNode args)
        {
            return ListBodyPartsOp(args);
        }

        internal JSONNode T_PixelProbeOp(JSONNode args) { return PixelProbeOp(args, "test-req"); }

        internal JSONNode T_MarkersOp(JSONNode args) { return MarkersOp(args); }

        internal void T_OnDestroy() { OnDestroy(); }

        /// <summary>One end-of-frame trace row, exactly what the coroutine runs after its
        /// yield.</summary>
        internal void T_TraceSample() { SampleTrace(); }

        internal object T_TraceBuffer() { return _traceBuf; }

        /// <summary>The next trace row fails (the try/catch-once path).</summary>
        internal void T_TraceBreak() { _traceTestThrow = true; }

        internal JSONNode T_MeshSnapOp(JSONNode args) { return MeshSnapOp(args, "test-req"); }

        internal JSONNode T_ZoomShotOp(JSONNode args, string requestId) { return ZoomShotOp(args, requestId); }

        internal void T_TickRuntimeClock() { TickRuntimeClock(); }

        internal void T_SetRuntimeClockNow(System.Func<double> now) { _rcNow = now; }

        internal JSONNode T_PoseSnapshotOp(JSONNode args) { return PoseSnapshotOp(args); }

        internal JSONNode T_PoseApplyOp(JSONNode args, string requestId) { return PoseApplyOp(args, requestId); }

        internal JSONNode T_HeartbeatPayload() { return RuntimeStatusPayload(); }

        internal Frame T_HeartbeatFrame() { return HeartbeatFrame(); }

        internal JSONNode T_SampleOp(JSONNode args, bool untilStable)
        {
            return SampleOp(args, "test-req", untilStable);
        }

        internal JSONNode T_FindMorphsOp(JSONNode args)
        {
            return FindMorphsOp(args);
        }

        internal static string T_HostKey(JSONNode args) { return HostKey(args); }

        /// <summary>Every op name in the registry, in its declared order.</summary>
        internal static string[] T_OpNames()
        {
            var names = new string[Ops.Length];
            for (int i = 0; i < Ops.Length; i++) names[i] = Ops[i].Name;
            return names;
        }

        internal static bool T_IsBatchable(string tool)
        {
            return IsBatchable(tool);
        }

        /// <summary>Index a registry that declares `name` twice; the exception's message.</summary>
        internal static string T_IndexTwice(string name)
        {
            System.Func<VamMcpBridge, JSONNode, string, JSONNode> run = (b, a, id) => null;
            try { IndexOps(new[] { new Op(name, false, run), new Op(name, true, run) }); }
            catch (System.InvalidOperationException e) { return e.Message; }
            return "no exception";
        }

        internal JSONNode T_Dispatch(JSONNode payload, string requestId)
        {
            return Dispatch(payload, requestId);
        }

        internal void T_DrainPendingCaptures(string why) { DrainPendingCaptures(why); }

        internal bool T_CaptureBusy { get { return _captureBusy; } }
        internal bool T_ViewSnapshotTaken { get { return _viewSnapshotTaken; } }

        internal int T_PendingReplyCount { get { return _pendingReplies.Count; } }

        /// <summary>The AsyncPending sentinel, so a test can assert Dispatch deferred the reply.</summary>
        internal static bool T_IsAsyncPending(JSONNode n) { return ReferenceEquals(n, AsyncPending); }

        internal void T_SetConfigToken(string value)
        {
            cToken = new BepInEx.Configuration.ConfigEntry<string>(value);
        }

        internal string T_HandshakeToken() { return HandshakeToken(); }

        internal static string T_AtomUidFingerprint(SuperController sc)
        {
            return AtomUidFingerprint(sc);
        }

        internal void T_NoteMenuClosed() { NoteMenuClosed(); }

        /// <summary>A deferred reply of some other op, still outstanding.</summary>
        internal void T_AddPendingReply(string requestId)
        {
            _pendingReplies.Add(new AsyncReply(this, requestId));
        }

        /// <summary>Pretend the capture lane was claimed this long ago (stuck-lane reclaim test).</summary>
        internal void T_BackdateCaptureBusy(int millisecondsAgo)
        {
            _captureBusyStartMs = _captureBusyStartMs - millisecondsAgo;
        }

        internal JSONNode T_UiOp(JSONNode args, string requestId)
        {
            return UiOp(args, requestId);
        }

        /// <summary>The file dialog's own op, run through the op REGISTRY so a test covers the
        /// registration as well as the method.</summary>
        internal System.Collections.IEnumerator T_MountCore(string pkg, float timeout, JSONClass content)
        {
            return MountCoreCo(pkg, null, timeout, null, false, content, new List<string>(),
                               new MountOutcome());
        }

        internal JSONNode T_UiFileOp(JSONNode args)
        {
            return FindOp("ui_file").Run(this, args, "req-1");
        }

        /// <summary>
        /// Shortcut for the label-matching `prefer` tests: stages a widget's owner directly rather
        /// than building a real customUI Transform ancestry. Deliberately narrow -- it stands in for
        /// owner RESOLUTION so those tests can focus on MATCHING, and does not exercise
        /// TryResolveWidgetOwner's real walk at all. That walk has its own dedicated test
        /// (UiTreeTests.AWidgetsOwnerIsResolvedByWalkingUpToARealCustomUIAncestor) that stages a real
        /// Transform hierarchy and calls no shortcut.
        /// </summary>
        internal void T_SetWidgetOwner(UnityEngine.Component widget, Atom atom, JSONStorable storable)
        {
            if (_widgetOwnerOverride == null)
                _widgetOwnerOverride = new Dictionary<UnityEngine.Component, KeyValuePair<Atom, JSONStorable>>();
            _widgetOwnerOverride[widget] = new KeyValuePair<Atom, JSONStorable>(atom, storable);
        }

        /// <summary>The exact ref `ui tree` would have minted for this widget, so a click test can
        /// stage a widget and address it without going through a real `tree` call first.</summary>
        internal string T_RefOf(UnityEngine.Component widget) { return "ui_" + widget.GetInstanceID(); }

        /// <summary>The bridge's audio-output-state pattern list, so UiAudioLabelPatternPinTests.cs
        /// can pin it against the Python hub's `_UI_AUDIO_STATE_LABEL_PATTERNS` without widening
        /// the field's real visibility.</summary>
        internal static string[] T_UiAudioStateLabelPatterns() { return UiAudioStateLabelPatterns; }
        internal static string[] T_UiAudioBodyWords() { return UiAudioBodyWords; }
        internal static string T_UiAudioStateMatch(string label) { return UiAudioStateMatch(label); }

        /// <summary>Clear the cached session-plugin host atom. STATIC state (same class as the
        /// package index / Resources graph / clock VamWorld already resets): production code clears
        /// it from the scene-load handler, but a test builds no scene load, so without this a session
        /// host staged by one test stays the answer `ResolveAtom`/`FindSessionHostAtom` gives the
        /// NEXT test to ask -- a cross-test leak that reads as a wrong-host bug in whichever test runs
        /// second.</summary>
        internal static void T_InvalidateSessionHostCache() { InvalidateSessionHostCache(); }
    }
}
