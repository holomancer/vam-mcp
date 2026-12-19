// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// `command` is ONE op over a short allow-list of VaM's own SuperController/Atom methods, each
// verified BY EFFECT (they return void). Here: select, clear the selection, exit isolate-edit,
// rename an atom, set its parent. Names and argument meaning come from VaM's API and IL:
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
                var atom = w.AddPerson("Girl", "headControl");
                JSONNode r = Cmd(w, "command", "select", "atom", "Girl", "controller", "head");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Same(VamWorld.Ctrl(atom, "headControl"), w.Controller.GetSelectedController());
                Assert.Equal("Girl", r["content"]["selection"]["atom"].Value);
                Assert.False(w.Controller.Stub_LastSelectFocus);
                Assert.False(w.Controller.Stub_LastSelectOpenUI);
            }
        }

        [Fact]
        public void SelectWithoutAControllerSelectsTheAtomsMainController()
        {
            using (var w = new VamWorld())
            {
                var atom = w.AddPerson("Girl", "control", "headControl");
                Cmd(w, "command", "select", "atom", "Girl");
                Assert.Same(VamWorld.Ctrl(atom, "control"), w.Controller.GetSelectedController());
            }
        }

        [Fact]
        public void ClearSelectionClearsIt()
        {
            using (var w = new VamWorld())
            {
                w.AddPerson("Girl", "headControl");
                Cmd(w, "command", "select", "atom", "Girl", "controller", "head");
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
                var a = w.AddPerson("Girl", "control");
                w.AddPerson("Taken", "control");

                JSONNode r = Cmd(w, "command", "rename_atom", "atom", "Girl", "name", "Taken");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                string given = r["content"]["renamedTo"].Value;
                Assert.NotEqual("Taken", given);              // VaM de-duplicated it
                Assert.True(r["content"]["adjusted"].AsBool);
                Assert.Same(a, w.Controller.GetAtomByUid(given));
                Assert.Null(w.Controller.GetAtomByUid("Girl"));
            }
        }

        [Fact]
        public void SetParentParentsAndAnEmptyParentClears()
        {
            using (var w = new VamWorld())
            {
                var child = w.AddPerson("Girl", "control");
                var parent = w.AddPerson("Bed", "control");

                Assert.True(Cmd(w, "command", "set_parent", "atom", "Girl", "parent", "Bed")["ok"].AsBool);
                Assert.Same(parent, child.parentAtom);

                Assert.True(Cmd(w, "command", "set_parent", "atom", "Girl", "parent", "")["ok"].AsBool);
                Assert.Null(child.parentAtom);
            }
        }

        [Fact]
        public void ExitIsolateEditEndsIt()
        {
            using (var w = new VamWorld())
            {
                w.Controller.isolatedAtom = w.AddPerson("Girl", "control");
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
