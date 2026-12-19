// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The stub's `activeInHierarchy` is COMPUTED, as in real Unity -- the object's own activeSelf AND every
// ancestor's -- so a widget under a CLOSED panel reads as hidden, and a unit test can stage a panel
// that is open but not showing.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class HierarchyActiveTests
    {
        static JSONNode Tree(VamWorld w)
        {
            var args = new JSONClass();
            args["mode"] = "tree";
            return w.Bridge.T_UiOp(args, "req-1")["content"];
        }

        [Fact]
        public void AChildOfAnInactiveParentIsNotActiveInHierarchy()
        {
            var panel = new GameObject();
            var child = new GameObject();
            child.transform.parent = panel.transform;

            Assert.True(child.activeInHierarchy);
            panel.SetActive(false);
            Assert.False(child.activeInHierarchy);
            Assert.True(child.activeSelf);   // its OWN flag is untouched, as in Unity
            panel.SetActive(true);
            Assert.True(child.activeInHierarchy);
        }

        [Fact]
        public void AComponentsTransformIsItsGameObjectsTransform()
        {
            var t = new UIDynamicToggle();
            Assert.Same(t.gameObject.transform, t.transform);
            Assert.Same(t.gameObject, t.transform.gameObject);
        }

        [Fact]
        public void UiTreeDoesNotListAWidgetInsideAClosedPanel()
        {
            using (var w = new VamWorld())
            {
                var panel = new GameObject();
                var t = new UIDynamicToggle();
                t.label = "Auto Leg Bend";
                t.toggle = new UnityEngine.UI.Toggle();
                t.transform.parent = panel.transform;
                Resources.Stub_Objects.Add(t);

                panel.SetActive(false);
                Assert.Equal(0, Tree(w)["widgets"].Count);

                panel.SetActive(true);   // the panel opens: the same widget is now on screen
                Assert.Equal(1, Tree(w)["widgets"].Count);
            }
        }
    }
}
