// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-021 "also seen" (2026-11-13): `ui_activate {scope: atom, storable}` returned ok but Embody's
// panel was NOT on screen, while Embody's own OpenUI command showed it. The two sequences differ:
//   * ours set `mainController.selected = true` -- which the built-in-panel survey (AtomPanelTests,
//     live 2026-11-12) had already shown leaves the atom's panel unbuilt -- and never chose a tab;
//   * Embody's (AcidBubbles.Embody.61, Embody.cs SelectAndOpenUI/WaitForUI, and the same three
//     steps in Wizard/WizardModule.cs ReopenIfClosed) calls VaM's SelectController, waits for the
//     atom's UITabSelector to exist, sets its "Plugins" tab, THEN activates the plugin's UITransform.
// So a plugin's panel is opened the way the built-in panel already is (SelectController, wait for
// the panel), on the Plugins tab, and verified by effect. The stub models the plugin's panel as a
// descendant of the Plugins tab, hidden until that tab is chosen.
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class AtomPluginPanelTests
    {
        const string Store = "plugin#0_AcidBubbles.Embody";

        static JSONNode Act(VamWorld w, JSONClass args) { return w.Bridge.T_UiOp(args, "req-1"); }

        /// <summary>A Person with a built-in panel (tabs as given) and an atom plugin whose
        /// customUI sits under the "Plugins" tab. That tab's content only becomes active when the
        /// selector is set to it (unless `pluginsTabTakes` is false), and the customUI starts
        /// inactive the way VaM leaves a plugin panel until it is opened.</summary>
        static Transform StagePlugin(VamWorld w, out UITabSelector top, bool panelActive = true,
            bool pluginsTabTakes = true, params string[] tabs)
        {
            if (tabs.Length == 0) tabs = new[] { "Control & Physics 1", "Clothing", "Plugins" };
            top = AtomPanelTests.StagePerson(w, panelActive, tabs);
            Atom atom = w.Controller.Stub_Atoms["Person"];

            GameObject pluginsTab = null;
            for (int i = 0; i < top.transform.childCount; i++)
                if (top.transform.GetChild(i).gameObject.name == "Plugins")
                    pluginsTab = top.transform.GetChild(i).gameObject;
            Transform customUI = AtomPanelTests.Under(
                pluginsTab != null ? pluginsTab.transform : top.transform, "ScriptUI(Clone)");
            customUI.gameObject.SetActive(false);
            if (pluginsTab != null)
            {
                pluginsTab.SetActive(false);
                GameObject tabGo = pluginsTab;
                top.Stub_OnSetActiveTab = requested =>
                {
                    if (pluginsTabTakes) tabGo.SetActive(requested == "Plugins");
                    return pluginsTabTakes ? requested : "Clothing";
                };
            }

            var st = new MVRScript();
            st.Stub_SetStoreId(Store);
            st.containingAtom = atom;
            atom.Stub_Storables[Store] = st;
            var pm = new MVRPluginManager();
            pm.Stub_Plugins.Add(new MVRPlugin
            {
                scriptControllers = new List<MVRScriptController>
                {
                    new MVRScriptController { script = st, customUI = customUI },
                },
            });
            Resources.Stub_Objects.Add(pm);
            return customUI;
        }

        /// <summary>For tests that stage their own atom + plugin(s): give `atom` a showing built-in
        /// panel (Edit mode) with a "Plugins" tab, and move each customUI under that tab.</summary>
        internal static UITabSelector GivePluginsPanel(VamWorld w, Atom atom, params Transform[] customUIs)
        {
            w.Controller.gameMode = SuperController.GameMode.Edit;
            atom.mainController.containingAtom = atom;
            var root = new Transform();
            Transform content = AtomPanelTests.Under(AtomPanelTests.Under(root, "UIModel"), "Content");
            var top = new UITabSelector();
            top.Stub_BindGameObject(content.gameObject);
            top.Stub_AddTabChild("Clothing");
            UITab plugins = top.Stub_AddTabChild(PluginsTabName);
            foreach (Transform ui in customUIs) plugins.gameObject.transform.Stub_AddChild(ui);
            root.Stub_Children.Add(top);
            atom.mainController.UITransforms = new[] { root };
            return top;
        }

        const string PluginsTabName = "Plugins";

        static JSONClass Open(params string[] extra)
        {
            var a = Args.Of("mode", "activate", "scope", "atom", "atom", "Person", "storable", Store);
            for (int i = 0; i + 1 < extra.Length; i += 2) a[extra[i]] = extra[i + 1];
            return a;
        }

        [Fact]
        public void APluginPanelOpensThroughSelectControllerOnThePluginsTab()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top;
                Transform customUI = StagePlugin(w, out top);

                JSONNode r = AtomPanelTests.ActAndWait(w, Open());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Same(w.Controller.Stub_Atoms["Person"].mainController,
                            w.Controller.GetSelectedController());
                Assert.False(w.Controller.Stub_LastSelectFocus);   // the user's camera stays put
                Assert.Equal("SelectedOptions", w.Controller.activeUI.ToString());
                Assert.Equal("Plugins", top.activeTabName);
                Assert.True(customUI.gameObject.activeInHierarchy);
                Assert.Equal("plugin", r["content"]["panel"].Value);
                Assert.Equal("Plugins", r["content"]["activeTab"].Value);
                Assert.Equal(Store, r["content"]["storable"].Value);
            }
        }

        [Fact]
        public void APluginPanelOnItsAtomsFirstShowSurvivesTheSelectorsStart()
        {
            // The live failure (2026-11-13): first show of a new Person's panel, reply ok with
            // activeTab "Plugins", screen on "Control & Physics 1" -- Start() reset the tab a
            // frame later and hid the plugin's panel with it.
            using (var w = new VamWorld())
            {
                UITabSelector top;
                Transform customUI = StagePlugin(w, out top);
                AtomPanelTests.ArmStartResetsTab(top, "Control & Physics 1");

                JSONNode r = AtomPanelTests.ActAndSettle(w, Open());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Plugins", top.activeTabName);
                Assert.True(customUI.gameObject.activeInHierarchy);
                Assert.Equal("0", r["content"]["tabReasserts"].Value);   // set once, after Start
            }
        }

        [Fact]
        public void AnAtomPanelWithNoPluginsTabThatAppearsLateIsRefused()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top;
                Transform customUI = StagePlugin(w, out top, false, true, "Clothing", "Hair");
                System.Action follow = Time.Stub_FrameAdvanced;
                Time.Stub_FrameAdvanced = () =>
                {
                    if (follow != null) follow();
                    if (Time.frameCount >= 3) top.gameObject.SetActive(true);
                };

                JSONNode r = AtomPanelTests.ActAndWait(w, Open());

                Assert.Equal("not_found", r["category"].Value);
                Assert.False(customUI.gameObject.activeSelf);
            }
        }

        [Fact]
        public void APluginPanelOnAnAtomPanelBuiltAFewFramesLaterIsWaitedFor()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top;
                Transform customUI = StagePlugin(w, out top, panelActive: false);
                System.Action follow = Time.Stub_FrameAdvanced;
                Time.Stub_FrameAdvanced = () =>
                {
                    if (follow != null) follow();
                    if (Time.frameCount >= 5) top.gameObject.SetActive(true);
                };

                JSONNode r = AtomPanelTests.ActAndWait(w, Open());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(customUI.gameObject.activeInHierarchy);
                Assert.True(r["content"]["waitedFrames"].AsInt >= 1);
            }
        }

        [Fact]
        public void PlayModeIsRefusedForAPluginPanelAndNothingIsSelected()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top;
                Transform customUI = StagePlugin(w, out top);
                w.Controller.gameMode = SuperController.GameMode.Play;

                JSONNode r = Act(w, Open());

                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("vam_core_set_mode", r["error"].Value);
                Assert.Null(w.Controller.GetSelectedController());
                Assert.False(customUI.gameObject.activeSelf);
            }
        }

        [Fact]
        public void AnAtomPanelWithNoPluginsTabIsRefusedAndItsTabsAreListed()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top;
                Transform customUI = StagePlugin(w, out top, true, true, "Clothing", "Hair");

                JSONNode r = Act(w, Open());

                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("Plugins", r["error"].Value);
                Assert.Contains("Hair", r["error"].Value);
                Assert.False(customUI.gameObject.activeSelf);
            }
        }

        [Fact]
        public void APluginsTabThatDoesNotTakeIsAReadbackMismatch()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top;
                Transform customUI = StagePlugin(w, out top, pluginsTabTakes: false);

                JSONNode r = AtomPanelTests.ActAndWait(w, Open());

                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Contains("Plugins", r["error"].Value);
                Assert.False(customUI.gameObject.activeSelf);
            }
        }

        [Fact]
        public void APluginPanelStillHiddenAfterEveryStepIsRefusedNotReportedOpen()
        {
            // The Plugins tab took, the panel was activated, and something above it is still off:
            // verify by effect and refuse, rather than report a panel nobody can see.
            using (var w = new VamWorld())
            {
                UITabSelector top;
                Transform customUI = StagePlugin(w, out top);
                customUI.gameObject.Stub_ActiveInHierarchy = false;

                JSONNode r = AtomPanelTests.ActAndWait(w, Open());

                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Contains("did not activate", r["error"].Value);
            }
        }

        [Fact]
        public void ATabOtherThanPluginsWithAStorableIsRefusedBeforeAnythingIsSelected()
        {
            using (var w = new VamWorld())
            {
                UITabSelector top;
                StagePlugin(w, out top);

                JSONNode r = Act(w, Open("tab", "Clothing"));

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Null(w.Controller.GetSelectedController());
            }
        }
    }
}
