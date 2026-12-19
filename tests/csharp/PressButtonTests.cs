// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Press a scene UIButton atom. Its authored Trigger runs from onClick on the button its
// UIButtonTrigger storable is wired to (IL: Init -> button.onClick.AddListener(OnButtonClick)). That is
// the ONLY button pressed: the atom's hierarchy also holds its edit panel's buttons (Reset, Remove,
// presets, the trigger's Test buttons) and any child atom's button.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class PressButtonTests
    {
        static UnityEngine.UI.Button Stage(VamWorld w, string uid = "Btn")
        {
            var atom = new Atom { uid = uid, type = "UIButton" };
            var b = new UnityEngine.UI.Button();
            atom.Stub_Storables["Trigger"] = new UIButtonTrigger { button = b };
            w.Controller.Stub_Atoms[uid] = atom;
            return b;
        }

        [Fact]
        public void TheTriggersOwnButtonIsPressedOnce()
        {
            using (var w = new VamWorld())
            {
                var b = Stage(w);
                JSONNode r = w.Bridge.T_PressButtonOp(Args.Of("atom", "Btn"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, b.onClick.Stub_InvokeCount);
                Assert.True(r["content"]["pressed"].AsBool);
                Assert.Contains("verify", r["content"]["meansWhat"].Value);
            }
        }

        [Fact]
        public void TheEditPanelsButtonsAreNeverPressed()
        {
            // With the atom selected, its edit panel's Buttons sit in the same hierarchy.
            using (var w = new VamWorld())
            {
                var b = Stage(w);
                var panel = new UnityEngine.UI.Button();
                w.Controller.Stub_Atoms["Btn"].Stub_ChildObjects.Add(panel);

                JSONNode r = w.Bridge.T_PressButtonOp(Args.Of("atom", "Btn"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, b.onClick.Stub_InvokeCount);
                Assert.Equal(0, panel.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void AnAtomThatIsNotAUIButtonIsRefusedEvenWithAButtonInside()
        {
            // A parent atom holding a child's button, or a CUA with a uGUI Button.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Panel", type = "Empty" };
                var inside = new UnityEngine.UI.Button();
                atom.Stub_ChildObjects.Add(inside);
                w.Controller.Stub_Atoms["Panel"] = atom;

                JSONNode r = w.Bridge.T_PressButtonOp(Args.Of("atom", "Panel"));

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("UIButton", r["error"].Value);
                Assert.Equal(0, inside.onClick.Stub_InvokeCount);
            }
        }

        [Theory]
        [InlineData("off")]          // the atom is off: the button's GameObject is inactive
        [InlineData("interactable")] // the button itself is not interactable
        [InlineData("group")]        // a CanvasGroup disallows interaction
        public void WhatAUserCouldNotClickIsRefusedNotPressed(string why)
        {
            using (var w = new VamWorld())
            {
                var b = Stage(w);
                if (why == "off") b.Stub_Active = false;
                if (why == "interactable") b.interactable = false;
                if (why == "group") b.Stub_GroupsAllowInteraction = false;

                JSONNode r = w.Bridge.T_PressButtonOp(Args.Of("atom", "Btn"));

                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Equal(0, b.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void AnUnknownAtomIsNotFound()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = w.Bridge.T_PressButtonOp(Args.Of("atom", "Nope"));
                Assert.Equal("not_found", r["category"].Value);
            }
        }
    }
}
