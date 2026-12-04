// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-7 + P1-4 (audit 03 rank 4/1; D-039: ONE tool over an allow-list, not one tool per command):
// `command` runs a short allow-list of VaM's own SuperController/Atom methods -- select, clear the
// selection, exit isolate-edit, rename an atom, set its parent -- each verified BY EFFECT (VaM's
// setters return void). Names and argument meaning come from probe_api + IL (2026-11-12):
//   SelectController(fc, focus, focusFlag, alignUpDown, openUI) -- focus MOVES THE USER'S CAMERA and
//   openUI swaps VaM's panel, so this op passes false for both;
//   RenameAtom(atom, name) runs the name through CreateUID, so the result can differ (de-duplicated).
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class CommandOpsTests
    {
        static JSONNode Cmd(VamWorld w, params object[] kv)
        {
            var p = new JSONClass();
            p["tool"] = "command";
            p["arguments"] = Args.Of(kv);
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        [Fact]
        public void SelectSelectsWithoutMovingTheCameraOrOpeningAPanel()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Goth", "headControl");
                JSONNode r = Cmd(w, "command", "select", "atom", "Goth", "controller", "head");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Same(VamWorld.Ctrl(atom, "headControl"), w.Controller.GetSelectedController());
                Assert.Equal("Goth", r["content"]["selection"]["atom"].Value);
                Assert.False(w.Controller.Stub_LastSelectFocus);
                Assert.False(w.Controller.Stub_LastSelectOpenUI);
            }
        }

        [Fact]
        public void SelectWithoutAControllerSelectsTheAtomsMainController()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Goth", "control", "headControl");
                Cmd(w, "command", "select", "atom", "Goth");
                Assert.Same(VamWorld.Ctrl(atom, "control"), w.Controller.GetSelectedController());
            }
        }

        [Fact]
        public void ClearSelectionClearsIt()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Goth", "headControl");
                Cmd(w, "command", "select", "atom", "Goth", "controller", "head");
                JSONNode r = Cmd(w, "command", "clear_selection");
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Null(w.Controller.GetSelectedController());
            }
        }

        [Fact]
        public void RenameReportsTheNameVaMActuallyGave()
        {
            using (var w = new VamWorld())
            {
                var a = w.AddPerson("Goth", "control");
                w.AddPerson("Taken", "control");

                JSONNode r = Cmd(w, "command", "rename_atom", "atom", "Goth", "name", "Taken");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                string given = r["content"]["renamedTo"].Value;
                Assert.NotEqual("Taken", given);              // VaM de-duplicated it
                Assert.True(r["content"]["adjusted"].AsBool);
                Assert.Same(a, w.Controller.GetAtomByUid(given));
                Assert.Null(w.Controller.GetAtomByUid("Goth"));
            }
        }

        [Fact]
        public void SetParentParentsAndAnEmptyParentClears()
        {
            using (var w = new VamWorld())
            {
                var child = w.AddPerson("Goth", "control");
                var parent = w.AddPerson("Bed", "control");

                Assert.True(Cmd(w, "command", "set_parent", "atom", "Goth", "parent", "Bed")["ok"].AsBool);
                Assert.Same(parent, child.parentAtom);

                Assert.True(Cmd(w, "command", "set_parent", "atom", "Goth", "parent", "")["ok"].AsBool);
                Assert.Null(child.parentAtom);
            }
        }

        [Fact]
        public void ExitIsolateEditEndsIt()
        {
            using (var w = new VamWorld())
            {
                w.Controller.isolatedAtom = w.AddPerson("Goth", "control");
                JSONNode r = Cmd(w, "command", "exit_isolate_edit");
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Null(w.Controller.isolatedAtom);
            }
        }

        [Fact]
        public void AnUnknownCommandListsTheAllowedOnes()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Cmd(w, "command", "quit");
                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("select", r["error"].Value);
            }
        }

        [Fact]
        public void AnUnknownAtomIsNotFoundAndChangesNothing()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Cmd(w, "command", "select", "atom", "Nobody");
                Assert.Equal("not_found", r["category"].Value);
                Assert.Null(w.Controller.GetSelectedController());
            }
        }
    }
}
