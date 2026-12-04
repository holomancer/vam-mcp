// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-6 (d) (audit 03 rank 3): open an atom's BUILT-IN panels (Control & Physics, Clothing, Hair,
// Plugins, ...) -- `ui_activate scope:atom` without a plugin storable.
//
// SHAPED BY A LIVE SURVEY (2026-11-12, an exploration build dumping every UITabSelector under the
// atom's FreeControllerV3.UITransforms):
//   * a Person has ONE UITransforms root ("UIPlaceHolderModel"); its panel only becomes active
//     through VaM's own SelectController (ShowGUI). Setting `selected = true` -- what the plugin
//     path does -- left everything inactive;
//   * the TOP selector is "UIModel/Canvas/Panel/Content", whose tabs carry the names a user sees:
//     "Control & Physics 1", "Clothing", "Hair", "Plugins", "Head Audio", ... (40 for a Person);
//   * NESTED selectors sit deeper (each material panel's TabGroup: TabParams/TabShader/TabTextures;
//     trigger panels: Tab1..3) -- so the panel's selector is the SHALLOWEST active one.
// Tab names = the selector's children that carry a UITab, by GameObject name (UITabSelector.HasTab
// IL). The camera stays where the user put it: SelectController's `focus` is false.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class AtomPanelTests
    {
        static JSONNode Act(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiOp(args, "req-1");
        }

        /// <summary>A Person whose single UITransforms root holds the top selector three levels
        /// down (with the given tabs) and one NESTED selector deeper still.</summary>
        internal static UITabSelector StagePerson(VamWorld w, bool panelActive = true,
            params string[] tabs)
        {
            // VaM shows an atom's edit panels in EDIT mode only (live 2026-11-12); the stub's default is
            // Play, which used to open them anyway -- a stub kinder than VaM.
            w.Controller.gameMode = SuperController.GameMode.Edit;
            var atom = new Atom { uid = "Person", type = "Person" };
            var fc = new FreeControllerV3 { name = "control", containingAtom = atom };
            atom.mainController = fc;
            w.Controller.Stub_Atoms["Person"] = atom;

            var root = new Transform();
            Transform canvas = Under(root, "UIModel");
            Transform panel = Under(Under(canvas, "Canvas"), "Panel");
            var top = new UITabSelector();
            Transform content = Under(panel, "Content");
            top.Stub_BindGameObject(content.gameObject);
            content.gameObject.SetActive(panelActive);
            foreach (string t in tabs) top.Stub_AddTabChild(t);
            root.Stub_Children.Add(top);

            // A material panel's own TabGroup, deeper -- must NOT be taken for the panel's.
            var nested = new UITabSelector();
            Transform irisTabs = Under(Under(content, "Iris Materials"), "TabGroup");
            nested.Stub_BindGameObject(irisTabs.gameObject);
            nested.Stub_AddTabChild("TabParams");
            nested.Stub_AddTabChild("TabShader");
            top.Stub_Children.Add(nested);

            fc.UITransforms = new[] { root };
            return top;
        }

        internal static Transform Under(Transform parent, string name)
        {
            var go = new GameObject();
            go.name = name;
            parent.Stub_AddChild(go.transform);
            return go.transform;
        }

        [Fact]
        public void PlayModeIsRefusedAtOnceAndNamesTheFix()
        {
            // FOUND LIVE 2026-11-12: in Play mode VaM hides an atom's edit panels, so the op waited its
            // full 120 frames / 3 s and reported the panel "did not appear" without saying why; the same
            // atom opened at once in Edit mode. Refuse up front, change nothing, and name the remedy --
            // switching the user's mode as a side effect is not this op's call.
            using (var w = new VamWorld())
            {
                StagePerson(w, true, "Clothing");
                w.Controller.gameMode = SuperController.GameMode.Play;
                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "atom", "atom", "Person"));
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("Play", r["error"].Value);
                Assert.Contains("vam_core_set_mode", r["error"].Value);
                Assert.Null(w.Controller.GetSelectedController());   // nothing was selected
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void TheAtomsBuiltInPanelOpensThroughSelectControllerAndListsItsTabs()
        {
            using (var w = new VamWorld())
            {
                StagePerson(w, true, "Control & Physics 1", "Clothing", "Hair");

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "atom", "atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Same(w.Controller.Stub_Atoms["Person"].mainController,
                            w.Controller.GetSelectedController());
                Assert.False(w.Controller.Stub_LastSelectFocus);   // the user's camera stays put
                Assert.Equal("SelectedOptions", w.Controller.activeUI.ToString());
                JSONNode tabs = r["content"]["tabs"];
                Assert.Equal(3, tabs.Count);                       // the TOP selector, not the nested
                Assert.Equal("Clothing", tabs[1].Value);
            }
        }

        [Fact]
        public void ATabIsSetThroughVaMsSelectorAndReadBack()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top = StagePerson(w, true, "Control & Physics 1", "Clothing", "Hair");

                JSONNode r = ActAndWait(w, Args.Of("mode", "activate", "scope", "atom", "atom", "Person",
                                            "tab", "Clothing"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Clothing", top.activeTabName);
                Assert.Equal("Clothing", r["content"]["activeTab"].Value);
            }
        }

        [Fact]
        public void AnUnknownTabIsRefusedAndTheRealOnesAreListed()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top = StagePerson(w, true, "Control & Physics 1", "Clothing");

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "atom", "atom", "Person",
                                            "tab", "Wardrobe"));

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("Clothing", r["error"].Value);
                Assert.Equal(0, top.Stub_SetActiveTabCalls);
            }
        }

        [Fact]
        public void ATabThatDoesNotTakeIsAReadbackMismatch()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top = StagePerson(w, true, "Clothing", "Hair");
                top.Stub_OnSetActiveTab = requested => "Hair";

                JSONNode r = ActAndWait(w, Args.Of("mode", "activate", "scope", "atom", "atom", "Person",
                                            "tab", "Clothing"));

                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        /// <summary>Run the op; if it went async (panel not showing yet), drive its coroutine.</summary>
        /// <summary>LIVE 2026-11-13, IL-confirmed: VaM's UITabSelector.Start() calls
        /// SetActiveTab(startingTabName). Unity runs Start on the frame AFTER the object is first
        /// active, so on a panel's FIRST show a tab set in the same frame is overwritten one frame
        /// later (the reply said "Plugins", the screen showed "Control &amp; Physics 1"). Models that:
        /// once, on the first frame advance while the selector is active.</summary>
        internal static void ArmStartResetsTab(UITabSelector sel, string startingTab)
        {
            bool pending = true;
            System.Action follow = Time.Stub_FrameAdvanced;
            Time.Stub_FrameAdvanced = () =>
            {
                if (follow != null) follow();
                if (pending && sel.gameObject.activeInHierarchy)
                {
                    pending = false;
                    sel.SetActiveTab(startingTab);
                }
            };
        }

        /// <summary>Run the op to its reply, then let Unity keep running a few more frames, so a
        /// reset that lands after the reply is caught.</summary>
        internal static JSONNode ActAndSettle(VamWorld w, JSONClass args)
        {
            JSONNode r = ActAndWait(w, args);
            for (int i = 0; i < 5; i++) Time.frameCount++;
            return r;
        }

        [Fact]
        public void ATabSetOnAPanelsFirstShowSurvivesItsSelectorsStart()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top = StagePerson(w, true, "Control & Physics 1", "Clothing", "Hair");
                ArmStartResetsTab(top, "Control & Physics 1");

                JSONNode r = ActAndSettle(w, Args.Of("mode", "activate", "scope", "atom",
                                                     "atom", "Person", "tab", "Hair"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Hair", r["content"]["activeTab"].Value);
                Assert.Equal("Hair", top.activeTabName);   // still Hair after Start has run
            }
        }

        [Fact]
        public void ATabSetOnAnAlreadyShownPanelIsNotReSet()
        {
            // Nothing interferes: one set, held, and the reply says no re-set was needed.
            using (var w = new VamWorld())
            {
                UITabSelector top = StagePerson(w, true, "Control & Physics 1", "Clothing", "Hair");

                JSONNode r = ActAndSettle(w, Args.Of("mode", "activate", "scope", "atom",
                                                     "atom", "Person", "tab", "Hair"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("0", r["content"]["tabReasserts"].Value);
                Assert.Equal(1, top.Stub_SetActiveTabCalls);
            }
        }

        [Fact]
        public void ATabResetAfterItWasSetIsReSetAndTheReplySaysSo()
        {
            // Anything that changes the tab AFTER our set (a Start that runs late, a plugin's own
            // default tab) is caught by the hold and undone, and the reply counts it.
            using (var w = new VamWorld())
            {
                UITabSelector top = StagePerson(w, true, "Control & Physics 1", "Clothing", "Hair");
                int seen = 0;
                System.Action follow = Time.Stub_FrameAdvanced;
                Time.Stub_FrameAdvanced = () =>
                {
                    if (follow != null) follow();
                    if (++seen == 2) top.SetActiveTab("Control & Physics 1");
                };

                JSONNode r = ActAndSettle(w, Args.Of("mode", "activate", "scope", "atom",
                                                     "atom", "Person", "tab", "Hair"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Hair", top.activeTabName);
                Assert.Equal("1", r["content"]["tabReasserts"].Value);
            }
        }

        [Fact]
        public void AnUnknownTabOnAPanelThatAppearsLateIsStillRefused()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top = StagePerson(w, false, "Clothing", "Hair");
                System.Action follow = Time.Stub_FrameAdvanced;
                Time.Stub_FrameAdvanced = () =>
                {
                    if (follow != null) follow();
                    if (Time.frameCount >= 3) top.gameObject.SetActive(true);
                };

                JSONNode r = ActAndWait(w, Args.Of("mode", "activate", "scope", "atom",
                                                   "atom", "Person", "tab", "Wardrobe"));

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("Hair", r["error"].Value);
                Assert.Equal(0, top.Stub_SetActiveTabCalls);
            }
        }

        internal static JSONNode ActAndWait(VamWorld w, JSONClass args)
        {
            int before = w.Bridge.Stub_StartedCoroutines.Count;
            JSONNode r = Act(w, args);
            if (w.Bridge.Stub_StartedCoroutines.Count == before) return r;
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            return w.Bridge.LastReply;
        }

        [Fact]
        public void APanelBuiltAFewFramesLaterIsWaitedForNotRefused()
        {
            // LIVE, 2026-11-12: the FIRST time a new Person's UI is shown, VaM builds the panel over
            // frames (its root is a "UIPlaceHolderModel"), so the selector was not active yet and
            // the first call was refused; an identical second call succeeded. The op now waits.
            using (var w = new VamWorld())
            {
                UITabSelector top = StagePerson(w, false, "Clothing", "Hair");
                System.Action follow = Time.Stub_FrameAdvanced;
                Time.Stub_FrameAdvanced = () =>
                {
                    if (follow != null) follow();
                    if (Time.frameCount >= 5) top.gameObject.SetActive(true);
                };

                JSONNode r = ActAndWait(w, Args.Of("mode", "activate", "scope", "atom", "atom", "Person",
                                                   "tab", "Hair"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Hair", r["content"]["activeTab"].Value);
                Assert.True(r["content"]["waitedFrames"].AsInt >= 1);
            }
        }

        [Fact]
        public void APanelThatNeverAppearsIsRefusedAfterABoundedWait()
        {
            using (var w = new VamWorld())
            {
                StagePerson(w, false, "Clothing");

                JSONNode r = ActAndWait(w, Args.Of("mode", "activate", "scope", "atom", "atom", "Person"));

                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Contains("frames", r["error"].Value);
            }
        }

        [Fact]
        public void AnAtomWithNoBuiltInPanelSaysSo()
        {
            using (var w = new VamWorld())
            {
                w.Controller.gameMode = SuperController.GameMode.Edit;   // panels show in Edit only
                var atom = new Atom { uid = "Empty", type = "Empty" };
                atom.mainController = new FreeControllerV3 { name = "control", containingAtom = atom };
                w.Controller.Stub_Atoms["Empty"] = atom;

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "atom", "atom", "Empty"));

                Assert.Equal("not_found", r["category"].Value);
            }
        }
    }
}
