// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-024 (2026-11-14): a plugin panel taller than its view could not be scrolled, so screenshots of
// Embody's Passenger screen (and Trackers with a hand selected) showed only the top. `ui scroll`
// moves the panel's own scroll view -- Unity's ScrollRect.verticalNormalizedPosition (1 = top,
// 0 = bottom) -- to the top, the bottom, a page up or down, or so a given widget is in view, and
// reads the position back. It changes only what is ON SCREEN, like ui_activate/ui_close.
//
// Heights are measured along the CONTENT's own up axis, from world corners, so a tilted VR canvas
// scrolls the same as a flat one.
//
// The hierarchy is staged as Unity has it: widget -> content -> viewport -> scroll view (-> panel).
// Review of 85a4f59: VaM's text-field prefab carries its OWN vertical ScrollRect
// (vam-possession-manager/UI-NOTES.md), so a real panel has several -- the tests below stage that.
using System;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using UnityEngine.UI;
using Xunit;

namespace VamMcp.Tests
{
    public class UiScrollTests
    {
        static JSONNode Ui(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiOp(args, "req-1");
        }

        /// <summary>Corners (bottom-left, top-left, top-right, bottom-right) of a rect from
        /// `bottom` to `top` along `up`, `width` along `right`.</summary>
        static Vector3[] Corners(float bottom, float top, Vector3 up, Vector3 right)
        {
            Vector3 b = up * bottom, t = up * top, r = right * 1f;
            return new[] { b, t, t + r, b + r };
        }

        static readonly Vector3 Up = new Vector3 { x = 0, y = 1, z = 0 };
        static readonly Vector3 Right = new Vector3 { x = 1, y = 0, z = 0 };

        /// <summary>A scroll view: viewport `viewH` tall, content `contentH` tall (top-aligned),
        /// hung under `parent`, with widgets at the given offsets FROM THE CONTENT TOP.</summary>
        static ScrollRect StageScroll(Transform parent, float viewH, float contentH, Vector3 up,
                                      out List<UIDynamicButton> widgets, params float[] widgetTops)
        {
            var sr = new ScrollRect();
            sr.gameObject.Stub_ActiveInHierarchy = true;
            sr.gameObject.Stub_AddComponent(sr);   // so a parent walk finds it on its GameObject
            if (parent != null)
            {
                parent.Stub_Children.Add(sr);
                sr.transform.parent = parent;
            }
            var viewport = new RectTransform { Stub_Corners = Corners(0, viewH, up, Right) };
            var content = new RectTransform
            {
                Stub_Corners = Corners(viewH - contentH, viewH, up, Right),
                rect = new Rect(0, 0, 1, contentH),
            };
            viewport.parent = sr.transform;
            content.parent = viewport;
            sr.viewport = viewport;
            sr.content = content;
            widgets = new List<UIDynamicButton>();
            foreach (float top in widgetTops)
                widgets.Add(StageWidget(content, viewH - top, "w" + top));
            return sr;
        }

        /// <summary>A 40-tall button whose top is at `topY`, under `parent`.</summary>
        static UIDynamicButton StageWidget(Transform parent, float topY, string label)
        {
            var b = new UIDynamicButton { label = label };
            b.gameObject.Stub_ActiveInHierarchy = true;
            b.transform.parent = parent;
            b.gameObject.Stub_AddComponent(new RectTransform
            {
                Stub_Corners = Corners(topY - 40, topY, Up, Right)
            });
            Resources.Stub_Objects.Add(b);
            return b;
        }

        static JSONNode Scroll(VamWorld w, params string[] kv)
        {
            var a = Args.Of("mode", "scroll");
            for (int i = 0; i + 1 < kv.Length; i += 2) a[kv[i]] = kv[i + 1];
            return Ui(w, a);
        }

        /// <summary>An atom running a plugin whose panel is `customUI` (open or closed).</summary>
        static Transform StagePanel(VamWorld w, string atomUid, string storeId, bool open)
        {
            var atom = new Atom { uid = atomUid, type = "Person" };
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
            return customUI;
        }

        [Fact]
        public void ToBottomAndToTopSetVaMsOwnScrollPosition()
        {
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var sr = StageScroll(null, 400, 1400, Up, out ws, 0, 1300);
                string r = w.Bridge.T_RefOf(ws[0]);

                JSONNode down = Scroll(w, "ref", r, "to", "bottom");
                Assert.True(down["ok"].AsBool, down.ToString(""));
                Assert.Equal(0f, sr.verticalNormalizedPosition);
                Assert.Equal(0f, down["content"]["position"].AsFloat);

                JSONNode up = Scroll(w, "ref", r, "to", "top");
                Assert.True(up["ok"].AsBool, up.ToString(""));
                Assert.Equal(1f, sr.verticalNormalizedPosition);
            }
        }

        [Fact]
        public void APageIsNineTenthsOfAViewSoTheBoundaryRowIsInBothShots()
        {
            // 1400 content, 400 view -> 1000 scrollable; a page (0.9 x 400 = 360) is 0.36 of it.
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var sr = StageScroll(null, 400, 1400, Up, out ws, 0);
                string r = w.Bridge.T_RefOf(ws[0]);

                Scroll(w, "ref", r, "to", "down");
                Assert.Equal(0.64f, sr.verticalNormalizedPosition, 3);
                Scroll(w, "ref", r, "to", "down");
                Scroll(w, "ref", r, "to", "down");
                Assert.Equal(0f, sr.verticalNormalizedPosition, 3);   // clamped at the bottom
                Scroll(w, "ref", r, "to", "up");
                Assert.Equal(0.36f, sr.verticalNormalizedPosition, 3);
            }
        }

        [Fact]
        public void ARefAloneScrollsSoThatWidgetIsAtTheTopOfTheView()
        {
            // A widget 700 below the content top: scrolled 700 of 1000 -> position 0.3.
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var sr = StageScroll(null, 400, 1400, Up, out ws, 0, 700);

                JSONNode r = Scroll(w, "ref", w.Bridge.T_RefOf(ws[1]));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0.3f, sr.verticalNormalizedPosition, 3);
                Assert.True(r["content"]["widgetInView"].AsBool);
                Assert.Equal(0f, r["content"]["widgetTop"].AsFloat, 3);
            }
        }

        [Fact]
        public void AWidgetNearTheBottomSaysWhereItEndsUp()
        {
            // At 1300 it cannot reach the top (the scroll clamps at 0): it lands 300 below the
            // view top, still inside the 400-tall view. Scrolled to the top, it is out of view.
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var sr = StageScroll(null, 400, 1400, Up, out ws, 1300);
                string r = w.Bridge.T_RefOf(ws[0]);

                JSONNode near = Scroll(w, "ref", r);
                Assert.Equal(0f, sr.verticalNormalizedPosition, 3);
                Assert.True(near["content"]["widgetInView"].AsBool, near.ToString(""));
                Assert.Equal(300f, near["content"]["widgetTop"].AsFloat, 2);

                JSONNode top = Scroll(w, "ref", r, "to", "top");
                Assert.Equal("false", top["content"]["widgetInView"].Value);
                Assert.Equal(1300f, top["content"]["widgetTop"].AsFloat, 2);
            }
        }

        [Fact]
        public void AWidgetCutByTheViewsBottomEdgeIsNotInView()
        {
            // Its top shows (380 of 400) but its bottom (420) does not.
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                StageScroll(null, 400, 1400, Up, out ws, 380);

                JSONNode r = Scroll(w, "ref", w.Bridge.T_RefOf(ws[0]), "to", "top");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("false", r["content"]["widgetInView"].Value);
            }
        }

        [Fact]
        public void ATiltedCanvasScrollsTheSameAsAFlatOne()
        {
            // A VR canvas tilted 45 degrees: heights are measured along the content's own axis.
            using (var w = new VamWorld())
            {
                var tilted = new Vector3 { x = 0, y = 0.70710678f, z = 0.70710678f };
                List<UIDynamicButton> ws;
                var sr = StageScroll(null, 400, 1400, tilted, out ws, 0);
                var deep = new UIDynamicButton { label = "deep" };
                deep.gameObject.Stub_ActiveInHierarchy = true;
                deep.transform.parent = sr.content;
                deep.gameObject.Stub_AddComponent(new RectTransform
                {
                    Stub_Corners = Corners(400 - 700 - 40, 400 - 700, tilted, Right)
                });
                Resources.Stub_Objects.Add(deep);

                Scroll(w, "ref", w.Bridge.T_RefOf(deep));

                Assert.Equal(0.3f, sr.verticalNormalizedPosition, 3);
            }
        }

        [Fact]
        public void APanelScrollsByItsStorable()
        {
            using (var w = new VamWorld())
            {
                Transform customUI = StagePanel(w, "Goth", "plugin#1_Embody", true);
                List<UIDynamicButton> ws;
                var sr = StageScroll(customUI, 400, 1400, Up, out ws, 0);

                JSONNode r = Scroll(w, "scope", "atom", "atom", "Goth", "storable", "plugin#1_Embody",
                                    "to", "bottom");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0f, sr.verticalNormalizedPosition);
            }
        }

        [Fact]
        public void APanelWithATextFieldStillScrollsByItsStorable()
        {
            // Review I1: a text field's own scroll view sits INSIDE the panel's. Counting scroll
            // views refused every such panel; the outermost one is the panel's.
            using (var w = new VamWorld())
            {
                Transform customUI = StagePanel(w, "Goth", "plugin#1_Embody", true);
                List<UIDynamicButton> ws;
                var panel = StageScroll(customUI, 400, 1400, Up, out ws, 0);
                var textBox = StageScroll(customUI, 50, 300, Up, out ws);
                textBox.transform.parent = panel.content;   // nested, as the text-field prefab is

                JSONNode r = Scroll(w, "storable", "plugin#1_Embody", "to", "bottom");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0f, panel.verticalNormalizedPosition);
                Assert.Equal(0, textBox.Stub_SetCount);
            }
        }

        [Fact]
        public void APanelWithTwoSideBySideScrollViewsNeedsARef()
        {
            using (var w = new VamWorld())
            {
                var customUI = new Transform();
                customUI.gameObject.SetActive(true);
                List<UIDynamicButton> ws;
                StageScroll(customUI, 400, 1400, Up, out ws, 0);
                StageScroll(customUI, 400, 900, Up, out ws, 0);

                JSONNode r = w.Bridge.T_ScrollPanel(customUI, "bottom");

                Assert.False(r["ok"].AsBool);
                Assert.Contains("ref", r["error"].Value);
            }
        }

        [Fact]
        public void TheOpenPanelIsScrolledWhenTwoAtomsRunTheSamePlugin()
        {
            // Review I3: two Persons each running Embody share the storable id. The closed one
            // used to be picked and reported as "not open".
            using (var w = new VamWorld())
            {
                Transform closed = StagePanel(w, "Ann", "plugin#0_Embody", false);
                Transform open = StagePanel(w, "Bea", "plugin#0_Embody", true);
                List<UIDynamicButton> ws;
                var closedSr = StageScroll(closed, 400, 1400, Up, out ws, 0);
                var openSr = StageScroll(open, 400, 1400, Up, out ws, 0);

                JSONNode r = Scroll(w, "storable", "plugin#0_Embody", "to", "bottom");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0f, openSr.verticalNormalizedPosition);
                Assert.Equal(0, closedSr.Stub_SetCount);
            }
        }

        [Fact]
        public void TwoOpenPanelsWithTheSameStorableNeedTheAtom()
        {
            using (var w = new VamWorld())
            {
                Transform a = StagePanel(w, "Ann", "plugin#0_Embody", true);
                Transform b = StagePanel(w, "Bea", "plugin#0_Embody", true);
                List<UIDynamicButton> ws;
                var sa = StageScroll(a, 400, 1400, Up, out ws, 0);
                var sb = StageScroll(b, 400, 1400, Up, out ws, 0);

                JSONNode r = Scroll(w, "storable", "plugin#0_Embody", "to", "bottom");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("atom", r["error"].Value);
                Assert.Equal(0, sa.Stub_SetCount + sb.Stub_SetCount);
            }
        }

        [Fact]
        public void AClosedPanelIsSaidToBeClosed()
        {
            using (var w = new VamWorld())
            {
                Transform closed = StagePanel(w, "Ann", "plugin#0_Embody", false);
                List<UIDynamicButton> ws;
                StageScroll(closed, 400, 1400, Up, out ws, 0);

                JSONNode r = Scroll(w, "storable", "plugin#0_Embody", "to", "bottom");

                Assert.Equal("precondition_failed", r["category"].Value);
            }
        }

        [Fact]
        public void ARefScrollsTheViewItSitsInNotAScrollViewOfItsOwn()
        {
            // Review I2: GetComponentInParent includes the widget itself, so a text field whose
            // own ScrollRect is on its root scrolled its text box instead of the panel.
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var panel = StageScroll(null, 400, 1400, Up, out ws, 700);
                var own = new ScrollRect();
                ws[0].gameObject.Stub_AddComponent(own);

                JSONNode r = Scroll(w, "ref", w.Bridge.T_RefOf(ws[0]));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0.3f, panel.verticalNormalizedPosition, 3);
                Assert.Equal(0, own.Stub_SetCount);
            }
        }

        [Fact]
        public void AHorizontalOnlyScrollViewOnTheWayUpIsSkipped()
        {
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var panel = StageScroll(null, 400, 1400, Up, out ws);
                var strip = new ScrollRect { vertical = false };
                strip.gameObject.Stub_AddComponent(strip);
                strip.transform.parent = panel.content;
                UIDynamicButton b = StageWidget(strip.transform, 400 - 700, "in a strip");

                JSONNode r = Scroll(w, "ref", w.Bridge.T_RefOf(b));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0.3f, panel.verticalNormalizedPosition, 3);
                Assert.Equal(0, strip.Stub_SetCount);
            }
        }

        [Fact]
        public void AWidgetOutsideTheScrolledContentIsRefused()
        {
            // A header under the scroll view but not in its content has no place in the scroll.
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var sr = StageScroll(null, 400, 1400, Up, out ws);
                UIDynamicButton header = StageWidget(sr.transform, 400, "header");

                JSONNode r = Scroll(w, "ref", w.Bridge.T_RefOf(header));

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(0, sr.Stub_SetCount);

                // With 'to' the header only names the scroll view: that works, nothing reported.
                JSONNode paged = Scroll(w, "ref", w.Bridge.T_RefOf(header), "to", "bottom");
                Assert.True(paged["ok"].AsBool, paged.ToString(""));
                Assert.Equal(0f, sr.verticalNormalizedPosition);
                Assert.Equal("", paged["content"]["widgetInView"].Value);
            }
        }

        [Fact]
        public void AScrollViewWithNoViewportIsMeasuredByItsOwnRect()
        {
            // As Unity does: viewRect = viewport ?? the ScrollRect's own RectTransform.
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var sr = StageScroll(null, 400, 1400, Up, out ws, 700);
                sr.viewport = null;
                sr.gameObject.Stub_AddComponent(new RectTransform { Stub_Corners = Corners(0, 400, Up, Right) });

                JSONNode r = Scroll(w, "ref", w.Bridge.T_RefOf(ws[0]));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0.3f, sr.verticalNormalizedPosition, 3);
            }
        }

        [Fact]
        public void ATinyMoveUnitySkipsIsNotAFalseMismatch()
        {
            // Unity's setter skips a move of 0.01 local units or less. With 5 units hidden, going
            // from 0.0019 to the bottom is that small: the readback stays 0.0019, which is as close as
            // the view CAN get -- not a refusal.
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var sr = StageScroll(null, 400, 405, Up, out ws, 0);
                sr.verticalNormalizedPosition = 0.0019f;   // a 0.0095-unit move: Unity skips it
                sr.Stub_OnSet = (old, v) => Math.Abs(old - v) * 5f <= 0.01f ? old : v;

                JSONNode r = Scroll(w, "ref", w.Bridge.T_RefOf(ws[0]), "to", "bottom");

                Assert.True(r["ok"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void NothingToScrollIsSaidNotFailed()
        {
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var sr = StageScroll(null, 400, 300, Up, out ws, 0);

                JSONNode r = Scroll(w, "ref", w.Bridge.T_RefOf(ws[0]), "to", "bottom");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(r["content"]["scrollable"].AsBool);
                Assert.Equal(0, sr.Stub_SetCount);
            }
        }

        [Fact]
        public void AScrollViewThatIgnoresTheSetIsAReadbackMismatch()
        {
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var sr = StageScroll(null, 400, 1400, Up, out ws, 0);
                sr.Stub_IgnoreSet = true;

                JSONNode r = Scroll(w, "ref", w.Bridge.T_RefOf(ws[0]), "to", "bottom");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        [Fact]
        public void ALabelThatNoLongerMatchesIsAStaleRef()
        {
            // A recycled ref would scroll to a different widget; the label re-check catches it.
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                var sr = StageScroll(null, 400, 1400, Up, out ws, 700);
                string r = w.Bridge.T_RefOf(ws[0]);

                Assert.Equal("stale_ref", Scroll(w, "ref", r, "label", "other row")["category"].Value);
                Assert.Equal(0, sr.Stub_SetCount);
                Assert.True(Scroll(w, "ref", r, "label", "w700")["ok"].AsBool);
            }
        }

        [Fact]
        public void AnUnknownDirectionAndAMissingTargetAreRefused()
        {
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                StageScroll(null, 400, 1400, Up, out ws, 0);
                string r = w.Bridge.T_RefOf(ws[0]);

                Assert.Equal("bad_request", Scroll(w, "ref", r, "to", "sideways")["category"].Value);
                Assert.Equal("bad_request", Scroll(w, "to", "top")["category"].Value);
                Assert.Equal("stale_ref", Scroll(w, "ref", "ui_999999", "to", "top")["category"].Value);
            }
        }

        [Fact]
        public void ACrlfLabelScrollsWithAnLfLabel()
        {
            using (var w = new VamWorld())
            {
                List<UIDynamicButton> ws;
                StageScroll(null, 400, 1400, Up, out ws, 700);
                ws[0].label = "w\r\n700";
                JSONNode r = Scroll(w, "ref", w.Bridge.T_RefOf(ws[0]), "label", "w\n700");
                Assert.True(r["ok"].AsBool, r.ToString(""));
                ws[0].label = "w701";
                JSONNode bad = Scroll(w, "ref", w.Bridge.T_RefOf(ws[0]), "label", "w\n700");
                Assert.Equal("stale_ref", bad["category"].Value);
                Assert.Contains("label differs: recorded 'w\n700', now 'w701'", bad["error"].Value);
            }
        }

    }
}
