// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// `get_state`: ONE read for VaM's session state -- the "get" half of the ops that set the mode, freeze
// the scene, open and close panels, and select. Every value is read from VaM's own members; nothing is
// inferred.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class GetStateTests
    {
        static JSONNode State(VamWorld w)
        {
            var p = new JSONClass();
            p["tool"] = "get_state";
            p["arguments"] = new JSONClass();
            JSONNode r = w.Bridge.T_Dispatch(p, "req-1");
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        [Fact]
        public void ItReadsModeFreezeLoadingAndScene()
        {
            using (var w = new VamWorld())
            {
                w.Controller.LoadedSceneName = "Saves/scene/MyScene.json";
                w.Controller.gameMode = SuperController.GameMode.Edit;

                JSONNode s = State(w);

                Assert.Equal("edit", s["gameMode"].Value);
                Assert.Equal("Saves/scene/MyScene.json", s["scene"].Value);
                Assert.False(s["loading"].AsBool);
                Assert.Equal(w.Controller.freezeAnimation, s["frozen"].AsBool);
            }
        }

        [Fact]
        public void ItReadsTheSelection()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Person", "headControl");
                w.Controller.Stub_SelectedAtom = atom;
                w.Controller.Stub_SelectedController = VamWorld.Ctrl(atom, "headControl");

                JSONNode s = State(w);

                Assert.Equal("Person", s["selection"]["atom"].Value);
                Assert.Equal("headControl", s["selection"]["controller"].Value);
            }
        }

        [Fact]
        public void NoSelectionIsReportedAsEmptyNotOmitted()
        {
            using (var w = new VamWorld())
            {
                JSONNode s = State(w);
                Assert.Equal("", s["selection"]["atom"].Value);
                Assert.Contains("\"selection\"", s.ToString(""));
            }
        }

        [Fact]
        public void ItListsOnlyThePluginPanelsThatAreActuallyOnScreen()
        {
            // Two plugins: a session plugin whose customUI is open, and a scene plugin whose customUI
            // is closed.
            using (var w = new VamWorld())
            {
                StagePanel(w, "", "SessionPluginManager", "plugin#0_Open", true);
                StagePanel(w, "CoreControl", "CoreControl", "plugin#1_Closed", false);

                JSONNode panels = State(w)["openPanels"];

                Assert.Equal(1, panels.Count);
                Assert.Equal("plugin#0_Open", panels[0]["storable"].Value);
                Assert.Equal("session", panels[0]["scope"].Value);
            }
        }

        static void StagePanel(VamWorld w, string atomUid, string atomType, string storeId, bool open)
        {
            var atom = new Atom { uid = atomUid, type = atomType };
            atom.mainController = new FreeControllerV3 { name = "control" };
            w.Controller.Stub_Atoms[atomUid] = atom;
            var st = new MVRScript();
            st.Stub_SetStoreId(storeId);
            st.containingAtom = atom;
            atom.Stub_Storables[storeId] = st;
            var customUI = new Transform();
            customUI.gameObject.SetActive(open);
            var ctl = new MVRScriptController { script = st, customUI = customUI };
            var pm = new MVRPluginManager();
            pm.Stub_Plugins.Add(new MVRPlugin
            {
                scriptControllers = new System.Collections.Generic.List<MVRScriptController> { ctl }
            });
            Resources.Stub_Objects.Add(pm);
        }

        [Fact]
        public void ItReportsTheMainMenuTabOnlyWhileTheMainMenuIsUp()
        {
            using (var w = new VamWorld())
            {
                w.Controller.mainMenuTabSelector = new UITabSelector();
                w.Controller.SetActiveUI("MainMenu");
                w.Controller.SetMainMenuTab("TabSessionPlugins");
                JSONNode s = State(w);
                Assert.Equal("MainMenu", s["activeUI"].Value);
                Assert.Equal("TabSessionPlugins", s["mainMenuTab"].Value);

                w.Controller.SetActiveUI("SelectedOptions");
                Assert.Equal("", State(w)["mainMenuTab"].Value);
            }
        }
    }
}
