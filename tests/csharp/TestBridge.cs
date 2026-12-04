// Test harness for the in-VaM plugin: a recording bridge, a fresh VaM world per test, and a
// hand-cranked coroutine runner. No Unity, no VaM, no sockets.
using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using SimpleJSON;
using UnityEngine;

namespace VamMcp.Tests
{
    /// <summary>Captures every reply instead of writing it to a socket.</summary>
    internal sealed class TestBridge : VamMcpBridge
    {
        public readonly List<KeyValuePair<string, JSONNode>> Replies =
            new List<KeyValuePair<string, JSONNode>>();

        internal override void RespondTo(string requestId, JSONNode result)
        {
            Replies.Add(new KeyValuePair<string, JSONNode>(requestId, result));
        }

        public int ReplyCountFor(string requestId)
        {
            int n = 0;
            foreach (var r in Replies) if (r.Key == requestId) n++;
            return n;
        }

        public JSONNode LastReply
        {
            get { return Replies.Count == 0 ? null : Replies[Replies.Count - 1].Value; }
        }

        /// <summary>
        /// Stands in for VPB's on-demand registration (P3-03). Null -- the default -- means VPB is
        /// not installed, which is the ordinary case and must work.
        ///
        /// This is a SEAM, not a simulation of the real thing: VPB is a separate assembly, and a
        /// type that is not loaded cannot be made not-loaded from inside the same process. The
        /// reflection body in ContentOps.cs is therefore LIVE-ONLY and unproven by this tier; only
        /// a live run showing usedVpb=true exercises it.
        /// </summary>
        public Func<string, string> Stub_Vpb;

        public string Stub_VpbNote;

        /// <summary>P1-14 (b): the unit tier has no socket, so the hub is "connected" unless a test
        /// drops it -- the motion driver stops on link loss.</summary>
        public bool Stub_HubConnected = true;

        internal override bool HubConnected() { return Stub_HubConnected; }

        /// <summary>Frame-stats: the frame clock, staged. Null = follow the stub's realtime clock
        /// (frameCount / 60), so a test that advances frames advances it too.</summary>
        public double? Stub_FramesClock;

        internal override double FramesClock()
        {
            return Stub_FramesClock ?? (double)UnityEngine.Time.realtimeSinceStartup;
        }

        /// <summary>The production frame clock, past the override.</summary>
        public double T_RealFramesClock() { return base.FramesClock(); }

        /// <summary>G-035: the export's writer runs jobs at Enqueue (Inline) unless a test wants
        /// the real thread; Stub_DeflateWorks false sends textures to Unity's encoder.</summary>
        public bool Stub_ThreadedExport;
        public bool Stub_DeflateWorks = true;
        public ExportWorker LastExportWorker;

        /// <summary>A worker a test built (e.g. one already running a job), used once.</summary>
        public ExportWorker Stub_NextExportWorker;

        internal override ExportWorker NewExportWorker()
        {
            if (Stub_NextExportWorker != null) { LastExportWorker = Stub_NextExportWorker; Stub_NextExportWorker = null; }
            else LastExportWorker = Stub_ThreadedExport ? base.NewExportWorker() : new ExportWorker { Inline = true };
            return LastExportWorker;
        }

        internal override bool ExportDeflateWorks(out string why)
        {
            why = Stub_DeflateWorks ? null : "DllNotFoundException: MonoPosixHelper";
            return Stub_DeflateWorks;
        }

        internal override string VpbRegisterOnDemand(string packageUid, out string note)
        {
            note = Stub_VpbNote;
            return Stub_Vpb == null ? null : Stub_Vpb(packageUid);
        }
    }

    /// <summary>
    /// A disposable VaM-shaped world: a temp install root with Saves/, a SuperController with a
    /// monitor UI, and a bridge. Static Unity stub state is global, so every test builds a fresh one
    /// and tears it down -- otherwise one test's hidden UI or blank-pixel source leaks into the next.
    /// </summary>
    internal sealed class VamWorld : IDisposable
    {
        public readonly string Root;
        public readonly SuperController Controller;
        public readonly TestBridge Bridge;

        public VamWorld()
        {
            Root = Path.Combine(Path.GetTempPath(), "vammcp_" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(Path.Combine(Root, "Saves"));
            // The plugin derives the install root as dataPath/.. -- mirror that layout.
            Application.dataPath = Path.Combine(Root, "VaM_Data");
            Directory.CreateDirectory(Application.dataPath);
            // Frame-stats statics: reset per world, so no test sees another's frame rate or PerfMon.
            Application.targetFrameRate = 0;
            MeshVR.PerfMon.totalTime = MeshVR.PerfMon.physicsTime = MeshVR.PerfMon.scriptsTime = 0f;
            MeshVR.PerfMon.preRenderTime = MeshVR.PerfMon.renderTime = MeshVR.PerfMon.waitTime = 0f;

            Controller = new SuperController();
            Controller.MonitorUI = new Transform();   // starts ACTIVE, like a normal desktop session
            Controller.MonitorRig = new Transform();
            // A normal running VaM simulates. Without this every world would start with
            // `!autoSimulation` holding `freezeAnimation` true, which is not the ordinary case.
            Controller.autoSimulation = true;
            SuperController.singleton = Controller;
            UserPreferences.singleton = null;   // P0-7: no test inherits another's security toggles

            Texture2D.Stub_PixelSource = null;             // varying pixels => not a blank frame
            // P6-07: markers created by one test must not be inspected by the next, and a test
            // that hides a shader must not take it away from everyone after it.
            GameObject.Stub_Created.Clear();
            Event.current = new Event { type = EventType.Layout };
            Input.Stub_Reset();   // no test inherits another's mouse
            // A file one test staged must not exist for the next: load_scene refuses a missing
            // path, and a leaked one made LoadSceneTests pass or fail by run order.
            MVR.FileManagement.FileManager.Stub_Reset();
            MVR.FileManagement.FileManager.Stub_FileText.Clear();
            MVR.FileManagement.FileManager.Stub_OnReadAllText = null;
            Camera.onPreCull = null;
            Time.Stub_SimRate = 1f;
            UnityEngine.Profiling.Profiler.Stub_Reset();
            UnityEngine.XR.XRSettings.Stub_Reset();
            Time.Stub_ResetIntraFrame();
            Application.isFocused = true;
            Shader.Stub_Available = new System.Collections.Generic.List<string>
                { "Hidden/Internal-Colored", "Unlit/Color" };
            SystemInfo.Stub_GraphicsDeviceType = null;   // static: a world that staged one must not leak it
            Screen.width = 1280;
            Screen.height = 720;
            // THE CLOCK IS STATIC STATE TOO, and it only ever counts UP. Without this reset the
            // stub's `realtimeSinceStartup` (frameCount * 1/60) carries every earlier test's frames
            // into the next one, so a test's notion of "now" depends on how many tests ran before
            // it -- and on WHICH, since a test may advance the clock by 30 frames per step rather
            // than 1.
            //
            // MEASURED 2026-08-20, and it was not theoretical: SamplingTests'
            // STABILITYIsPEAKTOPEAKNotStandardDeviation stages `Sin(t * 6.2832)` and asserts the
            // swing is NOT called settled. Run alone it passed; run after tests that had pushed
            // frameCount far higher, `t` grew large enough that float precision flattened the sine
            // into near-identical consecutive samples, the sampler correctly called that settled,
            // and the test failed. The signal decayed, not the code under test. A suite whose
            // outcome depends on test ORDER is reporting something other than correctness.
            Time.Stub_FrameAdvanced = null;   // set the clock back WITHOUT firing per-frame behaviour
            Time.frameCount = 0;
            // P05-4 (c): VaM's per-frame behaviour, live from here on in every test world.
            FreeControllerV3.Stub_All.Clear();
            Time.Stub_FrameAdvanced = FreeControllerV3.Stub_FollowBodies;
            // The package index is STATIC state. Without this reset one test's mounted package is
            // still registered in the next, which would let a mount "succeed" having done nothing.
            MVR.FileManagement.FileManager.Stub_Reset();
            // Cast results are static, exactly as UnityEngine.Physics is. Without this reset one
            // test's staged blocker is still in the way in the next, and a camera test would report
            // an occluder nobody put there.
            Physics.Stub_Reset();
            // G-012: the VPB tag binder's type sources are static; a test that pointed them at
            // fakes must not leave VPB "installed" for the next one.
            VamMcpBridge.T_ResetVpbTagSources();
            // The object graph Resources.FindObjectsOfTypeAll scans is static too (P3-08). Without
            // this reset one test's staged plugin manager is still discoverable in the next, and a
            // stalled-plugin sweep would report an entry nobody put there.
            Resources.Stub_Objects.Clear();
            // The FindObjectsOfTypeAll call counter (fix round 1, Task 3 review) is static too --
            // without this reset, one test's sweep count would carry into the next test's assertion.
            Resources.Stub_FindCallCounts.Clear();
            // GetInstanceID's counter is static too (P?-TASK2: `ui tree` refs). Without this reset a
            // ref minted in one test would carry a number that grew with every earlier test's staged
            // widgets -- still unique, but a needless source of test-order-dependent numbers to stare
            // at while debugging, exactly the class of leak the resets above already guard against.
            UnityEngine.Object.Stub_ResetInstanceIds();
            // P3-43: VaM's clip registry is a SINGLETON, so it is static state like the three
            // above. Without this reset one test's staged clip library is still the answer in the
            // next, and audio_info would report clips nobody put there -- or, worse, a test that
            // deliberately clears it (the "registry not up" case) would leave every later test
            // seeing no library at all.
            URLAudioClipManager.singleton = null;
            EmbeddedAudioClipManager.singleton = null;   // P1-13 (a): same static-state reason
            VamMcpBridge.T_ClearKnownVarPaths();
            // The session-plugin host is cached (static, like everything above) and only invalidated
            // by a scene-load event in production -- a test builds no scene load, so without this
            // reset one test's staged session host would still be the answer in the next.
            VamMcpBridge.T_InvalidateSessionHostCache();

            Bridge = new TestBridge();
        }

        /// <summary>
        /// A Person with a geometry storable -- the shape the content-mount path re-syncs. Without
        /// the storable, GetStorableByID("geometry") returns null and the whole re-sync loop is
        /// skipped, so a test that forgot it would prove nothing about the catalog rebuild.
        /// </summary>
        public DAZCharacterSelector AddPersonWithGeometry(string uid)
        {
            var atom = new Atom { uid = uid, type = "Person" };
            var geo = new DAZCharacterSelector();
            atom.Stub_Storables["geometry"] = geo;
            Controller.Stub_Atoms[uid] = atom;
            return geo;
        }

        public bool MonitorUiVisible { get { return Controller.MonitorUI.gameObject.activeSelf; } }

        /// <summary>
        /// Stand up the desktop view camera and the rig it rides. Both are NULL by default, which is
        /// what makes a camera op answer "unavailable" -- so a camera test has to ask for them
        /// explicitly and no other test's world changes shape.
        /// </summary>
        public Camera StageCameraRig()
        {
            var cam = new Camera();
            Controller.MonitorCenterCamera = cam;
            Controller.navigationRig = new Transform();
            return cam;
        }

        /// <summary>
        /// VaM's UI-open view offset: a local-X shift on MonitorRig. Setting it here reproduces the
        /// state a desktop session is normally in while the main HUD is open.
        /// </summary>
        public float RigOffsetX
        {
            get { return Controller.MonitorRig.localPosition.x; }
            set
            {
                Vector3 lp = Controller.MonitorRig.localPosition;
                lp.x = value;
                Controller.MonitorRig.localPosition = lp;
            }
        }

        public void HideMonitorUi() { Controller.HideMonitorUI(); }

        /// <summary>Make every sampled pixel identical, which is what the blank-frame guard detects.</summary>
        public void MakeFrameBlank()
        {
            Texture2D.Stub_PixelSource = delegate (int x, int y) { return new Color(); };
        }

        /// <summary>
        /// Stand up a Person-shaped atom with named controllers, mirroring VaM's "<name>Control"
        /// convention so the resolver is tested against the real naming, not a convenient one.
        /// </summary>
        public Atom AddPerson(string uid, params string[] controllerNames)
        {
            var atom = new Atom { uid = uid };
            var list = new List<FreeControllerV3>();
            foreach (string n in controllerNames)
            {
                var fc = new FreeControllerV3 { name = n, containingAtom = atom };   // as in VaM
                fc.currentPositionState = "On";   // free to move unless a test says otherwise
                fc.currentRotationState = "On";
                // As VaM's Init does for a controller whose state can change (P8-09): the choosers
                // VaM's UI, get_param/set_param and scene save read.
                fc.Stub_ChooserParams["positionState"] = new JSONStorableStringChooser { val = "On" };
                fc.Stub_ChooserParams["rotationState"] = new JSONStorableStringChooser { val = "On" };
                list.Add(fc);
            }
            atom.freeControllers = list.ToArray();
            if (list.Count > 0) atom.mainController = list[0];
            Controller.Stub_Atoms[uid] = atom;
            return atom;
        }

        public static FreeControllerV3 Ctrl(Atom atom, string name)
        {
            foreach (var fc in atom.freeControllers) if (fc.name == name) return fc;
            throw new InvalidOperationException("no controller " + name);
        }

        public static void SetPos(FreeControllerV3 fc, float x, float y, float z)
        {
            var v = new Vector3 { x = x, y = y, z = z };
            fc.transform.position = v;
        }

        public string SavesPath(params string[] parts)
        {
            string p = Path.Combine(Root, "Saves");
            foreach (string part in parts) p = Path.Combine(p, part);
            return p;
        }

        public void Dispose()
        {
            SuperController.singleton = null;
            Texture2D.Stub_PixelSource = null;
            Application.dataPath = null;
            MVR.FileManagement.FileManager.Stub_Reset();
            try { Directory.Delete(Root, true); } catch (Exception) { }
        }
    }

    internal static class Coro
    {
        /// <summary>
        /// Drive a coroutine to completion, one MoveNext per simulated frame. Bounded, because a
        /// coroutine that never finishes must fail the test rather than hang the suite.
        /// Returns the number of frames it took.
        /// </summary>
        public static int RunToCompletion(IEnumerator routine, int maxFrames = 3000)
        {
            int frames = 0;
            bool atEndOfFrame = false;
            while (routine.MoveNext())
            {
                frames++;
                // Unity's frame semantics, which a burst's reported frame numbers depend on: a
                // WaitForEndOfFrame yielded from an ordinary resume completes at the end of the SAME
                // frame; any other yield -- or a second end-of-frame wait -- lands in the next one.
                bool endWait = routine.Current is WaitForEndOfFrame;
                if (!endWait || atEndOfFrame) Time.frameCount++;   // advance stub time WITH the coroutine
                atEndOfFrame = endWait;
                // Real Unity WAITS when a coroutine yields another coroutine. The plugin relies on
                // that to run VaM's own AddAtomByType routine, so the runner must honour it or the
                // wrapped work silently never happens.
                var nested = routine.Current as Coroutine;
                if (nested != null && nested.Routine != null)
                    frames += RunToCompletion(nested.Routine, maxFrames - frames);
                if (frames > maxFrames)
                    throw new InvalidOperationException(
                        "coroutine did not finish within " + maxFrames + " frames");
            }
            return frames;
        }

        /// <summary>Step exactly n frames; returns false once the coroutine has finished.</summary>
        public static bool Step(IEnumerator routine, int n)
        {
            for (int i = 0; i < n; i++)
            {
                if (!routine.MoveNext()) return false;
                Time.frameCount++;
            }
            return true;
        }
    }

    internal static class Args
    {
        /// <summary>
        /// Build an arguments node the way the WIRE does. VaM's SimpleJSON carries scalars as QUOTED
        /// STRINGS, so a test that used typed nodes would exercise a shape the plugin never sees --
        /// exactly the mistake that once let a whole code path be dead while its tests passed.
        /// </summary>
        public static JSONClass Of(params object[] kv)
        {
            var c = new JSONClass();
            for (int i = 0; i + 1 < kv.Length; i += 2)
            {
                object v = kv[i + 1];
                string s = v is bool ? ((bool)v ? "true" : "false")
                                     : Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture);
                c[(string)kv[i]] = s;
            }
            return c;
        }
    }
}
