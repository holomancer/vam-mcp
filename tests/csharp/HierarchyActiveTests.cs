// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Audit 2026-11-12, P05-4 item (a): `activeInHierarchy` is COMPUTED, as in real Unity -- the object's
// own activeSelf AND every ancestor's. It used to be a free flag defaulting true, so a widget under
// a CLOSED panel still read as visible, and the "panel opened but not showing" defect class the
// owner kept hitting could not be expressed in a unit test. P1-6 (UI widening) builds on this.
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
