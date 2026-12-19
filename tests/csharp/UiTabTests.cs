// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// After `ui activate {scope:session}` sets the Session Plugins tab, VaM's own main-menu init can
// switch it back to File more than half a second later, and the plugin list the caller was about to
// click vanishes. So the re-assert reads the selector's activeTabName and re-sets the tab whenever
// VaM has moved it, until it has HELD for a full second (5 s at most). No tab is visible while the
// HUD or the monitor UI is hidden, so those are shown first.
using System.Collections;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class UiTabTests
    {
        static JSONNode Activate(VamWorld w)
        {
            return w.Bridge.T_UiOp(Args.Of("mode", "activate", "scope", "session"), "req-1");
        }

        static UITabSelector StageSelector(string startTab)
        {
            var sel = new UITabSelector { activeTabName = startTab };
            SuperController.singleton.mainMenuTabSelector = sel;
            return sel;
        }

        /// <summary>One frame per MoveNext, advancing the stub clock the way Coro does, calling
        /// `onFrame(frame)` before each step so a test can act "as VaM" mid-run.</summary>
        static int Drive(IEnumerator routine, System.Action<int> onFrame, int maxFrames = 2000)
        {
            int frame = 0;
            while (true)
            {
                if (onFrame != null) onFrame(frame);
                if (!routine.MoveNext()) return frame;
                frame++;
                Time.frameCount++;
                Assert.True(frame < maxFrames, "the re-assert loop never ended");
            }
        }

        [Fact]
        public void AVaMRevertAfterHalfASecondIsPutBack()
        {
            using (var w = new VamWorld())
            {
                var sel = StageSelector("TabFile");
                Activate(w);
                IEnumerator reassert = Assert.Single(w.Bridge.Stub_StartedCoroutines);

                // ~0.67 s in, VaM's own init switches the menu back to File.
                bool reverted = false;
                Drive(reassert, f => { if (f == 40) { sel.activeTabName = "TabFile"; reverted = true; } });

                // A loop that had already stopped never sees the revert, and the tab would still read
                // right at the end.
                Assert.True(reverted, "the re-assert loop had ended before VaM switched the tab back");
                Assert.Equal("TabSessionPlugins", sel.activeTabName);
            }
        }

        [Fact]
        public void TheLoopStopsOnceTheTabHasHeldForASecond()
        {
            using (var w = new VamWorld())
            {
                StageSelector("TabFile");
                Activate(w);
                IEnumerator reassert = Assert.Single(w.Bridge.Stub_StartedCoroutines);

                int frames = Drive(reassert, null);

                // A full second of holding at 60 fps, and not the whole cap.
                Assert.InRange(frames, 55, 120);
            }
        }

        [Fact]
        public void ATabThatNeverHoldsIsGivenUpOnWithinTheCap()
        {
            using (var w = new VamWorld())
            {
                var sel = StageSelector("TabFile");
                sel.Stub_OnSetActiveTab = requested => "TabFile";   // VaM refuses every switch
                Activate(w);
                IEnumerator reassert = Assert.Single(w.Bridge.Stub_StartedCoroutines);

                int frames = Drive(reassert, null);

                Assert.InRange(frames, 250, 330);   // ~5 s cap at 60 fps
            }
        }

        [Fact]
        public void TheReplySaysWhetherTheTabIsShowingWhenItAnswers()
        {
            using (var w = new VamWorld())
            {
                StageSelector("TabFile");

                JSONNode r = Activate(w);

                Assert.True(r["content"]["tabShowing"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void AHiddenMonitorUiIsShownFirstAndTheReplySaysSo()
        {
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.MonitorUI = new Transform();
                sc.MonitorUI.gameObject.SetActive(false);

                JSONNode r = Activate(w);

                Assert.True(sc.MonitorUI.gameObject.activeSelf, "the hidden HUD was left hidden");
                Assert.True(r["content"]["monitorUiShown"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void AHiddenMainHudIsShownFirstThroughVaMsOwnCall()
        {
            // With the UI toggled off MainHUDVisible is false, and no panel can come up until
            // ShowMainHUDMonitor() runs.
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.Stub_SetMainHUDVisible(false);

                JSONNode r = Activate(w);

                Assert.True(sc.MainHUDVisible, "the hidden main HUD was left hidden");
                Assert.Equal(1, sc.Stub_ShowMainHUDMonitorCalls);
                Assert.True(r["content"]["hudShown"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void AtomScopeAlsoShowsAHiddenMainHud()
        {
            // Atom plugin panels live in the same HUD (SelectedOptions), so the same switch hides them.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                atom.mainController = new FreeControllerV3 { name = "control" };
                w.Controller.Stub_Atoms["Person"] = atom;
                var st = new MVRScript();
                st.Stub_SetStoreId("plugin#0_Thing");
                st.containingAtom = atom;
                atom.Stub_Storables["plugin#0_Thing"] = st;
                var customUI = new Transform();
                var pm = new MVRPluginManager();
                pm.Stub_Plugins.Add(new MVRPlugin
                {
                    scriptControllers = new System.Collections.Generic.List<MVRScriptController>
                    {
                        new MVRScriptController { script = st, customUI = customUI },
                    },
                });
                Resources.Stub_Objects.Add(pm);
                AtomPluginPanelTests.GivePluginsPanel(w, atom, customUI);
                SuperController.singleton.Stub_SetMainHUDVisible(false);

                JSONNode r = AtomPanelTests.ActAndWait(w, Args.Of("mode", "activate", "scope", "atom",
                                                     "atom", "Person", "storable", "plugin#0_Thing"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(SuperController.singleton.MainHUDVisible);
                Assert.True(r["content"]["hudShown"].AsBool);
            }
        }

        [Fact]
        public void AVisibleMainHudIsLeftAlone()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Activate(w);

                Assert.Equal(0, SuperController.singleton.Stub_ShowMainHUDMonitorCalls);
                Assert.False(r["content"]["hudShown"].AsBool);
            }
        }

        [Fact]
        public void AVisibleMonitorUiIsLeftAloneAndNotReportedAsShown()
        {
            using (var w = new VamWorld())
            {
                var sc = SuperController.singleton;
                sc.MonitorUI = new Transform();   // active by default

                JSONNode r = Activate(w);

                Assert.False(r["content"]["monitorUiShown"].AsBool);
            }
        }
    }
}
