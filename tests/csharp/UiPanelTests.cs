// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-013 follow-up (user, 2026-11-11): "MCP should be able to close panels and navigate within them as
// well as open them." VaM's own model, read from IL: MVRPluginManager.CreateScriptController wires
// the plugin list's "Open Custom UI" button to MVRScriptController.OpenUI() and the panel's Close
// button to CloseUI(); each is a bare SetActive on that ONE panel, and neither closes any other. A
// human only ever has one open because the open panel covers the list -- so `activate` must close
// the others itself, or the panel it opened can sit UNDER an older one (seen live: activeInHierarchy
// true, invisible).
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class UiPanelTests
    {
        static JSONNode Act(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiOp(args, "req-1");
        }

        /// <summary>A plugin hosted on `atomUid` (empty + SessionPluginManager for session scope,
        /// CoreControl for scene), panel OPEN or CLOSED as asked, reachable the way the owner walk
        /// finds it. Returns the controller so a test can see which VaM call ran.</summary>
        static MVRScriptController Stage(VamWorld w, string atomUid, string atomType, string storeId,
                                         bool open)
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
            pm.Stub_Plugins.Add(new MVRPlugin { scriptControllers = new List<MVRScriptController> { ctl } });
            Resources.Stub_Objects.Add(pm);
            return ctl;
        }

        static MVRScriptController Session(VamWorld w, string storeId, bool open)
        {
            return Stage(w, "", "SessionPluginManager", storeId, open);
        }

        // --- activate: VaM's own OpenUI, after closing the others ---------------------------------

        [Fact]
        public void ActivateOpensThePanelThroughVaMsOwnOpenUI()
        {
            using (var w = new VamWorld())
            {
                var ctl = Session(w, "plugin#4_Cam", false);

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session", "storable", "plugin#4_Cam"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, ctl.Stub_OpenUICalls);
                Assert.True(ctl.customUI.gameObject.activeSelf);
            }
        }

        [Fact]
        public void ActivateCLOSESAnOtherOpenPanelInTheSameScopeSoTheTargetIsNotHiddenUnderIt()
        {
            // The live defect: Possession Manager's panel, left open, was drawn over the requested one.
            using (var w = new VamWorld())
            {
                var older = Session(w, "plugin#14_PM", true);
                var target = Session(w, "plugin#4_Cam", false);

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session", "storable", "plugin#4_Cam"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(older.customUI.gameObject.activeSelf, "the older panel is still open over it");
                Assert.Equal(1, older.Stub_CloseUICalls);
                Assert.True(target.customUI.gameObject.activeSelf);
                Assert.Equal("plugin#14_PM", r["content"]["closedOthers"][0].Value);
            }
        }

        [Fact]
        public void ActivateLeavesPanelsOfOTHERScopesAlone()
        {
            // A Person's plugin panel lives in Select > Plugins, not the session tab; closing it would
            // be an unasked-for side effect.
            using (var w = new VamWorld())
            {
                var onPerson = Stage(w, "Person", "Person", "plugin#0_Thing", true);
                Session(w, "plugin#4_Cam", false);

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session", "storable", "plugin#4_Cam"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(onPerson.customUI.gameObject.activeSelf);
                Assert.Equal(0, onPerson.Stub_CloseUICalls);
                Assert.Equal(0, r["content"]["closedOthers"].Count);
            }
        }

        [Fact]
        public void ActivatingThePanelThatIsAlreadyOpenDoesNotCloseIt()
        {
            using (var w = new VamWorld())
            {
                var ctl = Session(w, "plugin#4_Cam", true);

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session", "storable", "plugin#4_Cam"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, ctl.Stub_CloseUICalls);
                Assert.True(ctl.customUI.gameObject.activeSelf);
            }
        }

        // --- close: VaM's own CloseUI, verified by effect ----------------------------------------

        [Fact]
        public void CloseShutsTheNamedPanelThroughVaMsOwnCloseUI()
        {
            using (var w = new VamWorld())
            {
                var ctl = Session(w, "plugin#14_PM", true);

                JSONNode r = Act(w, Args.Of("mode", "close", "scope", "session", "storable", "plugin#14_PM"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, ctl.Stub_CloseUICalls);
                Assert.False(ctl.customUI.gameObject.activeSelf);
                Assert.Equal("plugin#14_PM", r["content"]["closed"][0].Value);
            }
        }

        [Fact]
        public void CloseWithoutAStorableShutsEVERYOpenPanelInThatScopeAndNoOther()
        {
            using (var w = new VamWorld())
            {
                var a = Session(w, "plugin#14_PM", true);
                var b = Session(w, "plugin#4_Cam", true);
                var shut = Session(w, "plugin#5_Vol", false);
                var scene = Stage(w, "CoreControl", "CoreControl", "plugin#0_Scn", true);

                JSONNode r = Act(w, Args.Of("mode", "close", "scope", "session"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(a.customUI.gameObject.activeSelf);
                Assert.False(b.customUI.gameObject.activeSelf);
                Assert.Equal(0, shut.Stub_CloseUICalls);   // already closed: nothing to do
                Assert.True(scene.customUI.gameObject.activeSelf);
                Assert.Equal(2, r["content"]["closed"].Count);
            }
        }

        [Fact]
        public void ClosingWhenNothingIsOpenIsANoOpReportedAsSuch()
        {
            using (var w = new VamWorld())
            {
                Session(w, "plugin#4_Cam", false);

                JSONNode r = Act(w, Args.Of("mode", "close", "scope", "session"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["closed"].Count);
            }
        }

        [Fact]
        public void CloseNamingAnUnknownStorableIsNotFoundAndNamesWhatIsThere()
        {
            using (var w = new VamWorld())
            {
                Session(w, "plugin#4_Cam", true);

                JSONNode r = Act(w, Args.Of("mode", "close", "scope", "session", "storable", "plugin#9_Nope"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("plugin#4_Cam", r["error"].Value);
            }
        }

        [Fact]
        public void CloseREFUSESWhenThePanelIsStillOpenAfterCloseUI()
        {
            // Verify by effect: a plugin can re-open its own panel from OnDisable; ok:true here would
            // be a success nobody can see.
            using (var w = new VamWorld())
            {
                var ctl = Session(w, "plugin#14_PM", true);
                ctl.Stub_CloseUIIgnored = true;

                JSONNode r = Act(w, Args.Of("mode", "close", "scope", "session", "storable", "plugin#14_PM"));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        [Fact]
        public void CloseWithAnUnknownScopeIsABadRequest()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Act(w, Args.Of("mode", "close", "scope", "everywhere"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void CloseAtAtomScopeIsNarrowedToTheNamedAtom()
        {
            using (var w = new VamWorld())
            {
                var mine = Stage(w, "Person", "Person", "plugin#0_Thing", true);
                var other = Stage(w, "Person#2", "Person", "plugin#0_Thing", true);

                JSONNode r = Act(w, Args.Of("mode", "close", "scope", "atom", "atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(mine.customUI.gameObject.activeSelf);
                Assert.True(other.customUI.gameObject.activeSelf);
            }
        }
    }
}
