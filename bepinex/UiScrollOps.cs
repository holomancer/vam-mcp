// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-024 (2026-11-14): `ui scroll` -- move a plugin panel's own scroll view, so a screen taller than
// the panel (Embody's Passenger screen, Trackers with a hand selected) can be seen and captured
// whole. It changes only what is ON SCREEN, like `ui activate` / `ui close`: nothing in the scene.
//
// It wraps Unity's own ScrollRect (UnityEngine.UI; probe_api 2026-11-15): `content`, `viewport`,
// `vertical`, and `verticalNormalizedPosition` (1 = top, 0 = bottom). Heights are measured along the
// CONTENT's own up axis from RectTransform.GetWorldCorners, so a tilted VR canvas scrolls exactly
// like a flat one. The position is READ BACK after the set, in the same frame: a scroll view that
// does not take it is a readback_mismatch, never a reported success. (Same-frame only: a plugin that
// re-lays out its screen on a later frame is not caught here -- the screenshot is the check.)
//
// WHICH scroll view (review of 85a4f59): VaM's text-field prefab carries its OWN vertical
// ScrollRect (vam-possession-manager/UI-NOTES.md), so a panel has several. By storable, the panel's
// is the OUTERMOST vertical one. By ref, it is the nearest VERTICAL one strictly ABOVE the widget --
// never one on the widget itself (a text box), never a horizontal strip.
using System;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using UnityEngine.UI;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        /// <summary>A page step is this much of one view, so the row on a page boundary appears
        /// whole in at least one of the two shots.</summary>
        const float ScrollPageFraction = 0.9f;

        JSONNode UiScroll(JSONNode args)
        {
            string refId = args["ref"].Value;
            string to = args["to"].Value;
            if (!string.IsNullOrEmpty(to) && to != "top" && to != "bottom" && to != "up"
                && to != "down")
                return Err("bad_request",
                    "'to' must be 'top', 'bottom', 'up' or 'down' (a page), or omitted "
                    + "with a 'ref' to bring that widget into view (was '" + to + "')");

            if (!string.IsNullOrEmpty(refId))
            {
                Component widget = ResolveUiRef(refId);
                if (widget == null)
                    return Err("stale_ref",
                        "ref '" + refId + "' no longer resolves -- re-read the tree");
                string expectedLabel = args["label"].Value;
                if (!string.IsNullOrEmpty(expectedLabel))
                {
                    string now = UiLabelOf(widget) ?? "";
                    if (!string.Equals(UiLabelKey(now), UiLabelKey(expectedLabel),
                                       StringComparison.Ordinal))
                        return Err("stale_ref",
                            "ref '" + refId + "': " + LabelDiffers(expectedLabel, now)
                            + " -- the widget's text changed, or a virtualised list reused this "
                            + "object for another row; re-read the tree (nothing was scrolled)");
                }
                ScrollRect sr = ScrollViewAbove(widget);
                if (sr == null)
                    return Err("bad_request",
                        "ref '" + refId + "' is not inside a vertical scroll view, so "
                        + "there is nothing to scroll");
                // With 'to' the widget is reported (where it ends up), not the target.
                return ScrollTo(sr, string.IsNullOrEmpty(to) ? null : to, widget);
            }

            string storeId = args["storable"].Value;
            if (string.IsNullOrEmpty(storeId) || string.IsNullOrEmpty(to))
                return Err("bad_request",
                    "give a widget 'ref' from vam_core_ui_tree (optionally with 'to'), or "
                    + "an open panel's 'storable' (with 'scope', and 'atom' for an atom plugin) plus "
                    + "'to'");
            var found = FilterOwnerCandidates(CollectWidgetOwnerCandidates(), args["scope"].Value,
                                              args["atom"].Value, storeId);
            if (found.Count == 0)
                return Err("not_found",
                    "no plugin panel matches storable '" + storeId + "' (scope '"
                    + args["scope"].Value + "', atom '" + args["atom"].Value + "')");
            // Review I3: two atoms running the same plugin share its storable id. Only an OPEN
            // panel can be scrolled, so narrow to those before choosing.
            Transform openUI = null;
            int open = 0;
            foreach (var c in found)
                if (c.CustomUI != null && c.CustomUI.gameObject.activeInHierarchy)
                {
                    open++;
                    if (openUI == null) openUI = c.CustomUI;
                }
            if (open > 1)
                return Err("bad_request",
                    "" + open + " open panels match storable '" + storeId + "' -- pass "
                    + "'scope' and 'atom' to say which (nothing was scrolled)");
            return ScrollPanel(openUI, to);
        }

        /// <summary>The nearest VERTICAL ScrollRect strictly above `widget` (review I2): not one on
        /// the widget's own GameObject, which for a text field is its own text box.</summary>
        static ScrollRect ScrollViewAbove(Component widget)
        {
            for (Transform t = widget.transform.parent; t != null; t = t.parent)
            {
                ScrollRect sr = t.GetComponent<ScrollRect>();
                if (sr != null && sr.vertical) return sr;
            }
            return null;
        }

        /// <summary>Scroll an OPEN panel's own scroll view: the outermost vertical one (review I1:
        /// a text field's nested scroll view is not the panel's). Two side by side need a `ref`.</summary>
        JSONNode ScrollPanel(Transform customUI, string to)
        {
            if (customUI == null || !customUI.gameObject.activeInHierarchy)
                return Err("precondition_failed",
                    "the panel is not open -- open it with vam_core_ui_panel {mode: 'open'} first");
            var views = new List<ScrollRect>();
            foreach (ScrollRect sr in customUI.GetComponentsInChildren<ScrollRect>())
                if (sr != null && sr.vertical) views.Add(sr);
            var outermost = new List<ScrollRect>();
            foreach (ScrollRect sr in views)
            {
                bool nested = false;
                foreach (ScrollRect other in views)
                    if (other != sr && sr.transform.IsChildOf(other.transform)) { nested = true; break; }
                if (!nested) outermost.Add(sr);
            }
            if (outermost.Count == 0)
                return Err("bad_request", "this panel has no vertical scroll view");
            if (outermost.Count > 1)
                return Err("bad_request",
                    "this panel has " + outermost.Count + " scroll views side by side -- "
                    + "pass the 'ref' of a widget (from vam_core_ui_tree) inside the one to scroll");
            return ScrollTo(outermost[0], to, null);
        }

        /// <summary>Set the scroll view's position to `to` (top/bottom/up/down), or -- `to` null -- so
        /// `widget`'s top is at the top of the view (clamped at the ends), and read it back. A
        /// widget given with `to` is only reported: where it ends up, and whether all of it shows.</summary>
        static JSONNode ScrollTo(ScrollRect sr, string to, Component widget)
        {
            RectTransform content = sr.content;
            // As Unity itself does: the view is the viewport, or the scroll view's own rect.
            RectTransform viewport = sr.viewport != null ? sr.viewport : sr.GetComponent<RectTransform>();
            if (content == null || viewport == null)
                return Err("bad_request",
                    "this scroll view has no content/viewport to measure");
            if (widget != null && !widget.transform.IsChildOf(content))
            {
                if (to == null)
                    return Err("bad_request",
                        "that widget is not in the scroll view's content (a header "
                        + "beside it?), so scrolling cannot move it -- pass 'to' instead");
                widget = null;   // with 'to' it only picked the scroll view; nothing to report
            }
            var c = new Vector3[4];
            var v = new Vector3[4];
            content.GetWorldCorners(c);
            viewport.GetWorldCorners(v);
            Vector3 axis = c[1] - c[0];
            float contentH = axis.magnitude;
            if (contentH <= 1e-6f)
                return Err("bad_request", "the scroll view's content has no height");
            Vector3 up = axis * (1f / contentH);
            float viewH = Vector3.Dot(v[1] - v[0], up);
            float scrollable = contentH - viewH;

            float before = sr.verticalNormalizedPosition;
            var reply = new JSONClass();
            reply["viewportFraction"] = FloatNode(Math.Min(1f, viewH / contentH));
            if (scrollable <= contentH * 1e-4f)
            {
                reply["scrollable"] = BoolNode(false);
                reply["position"] = FloatNode(before);
                reply["note"] = "the whole content already fits in the view: nothing to scroll";
                return Ok(reply);
            }

            float target;
            float widgetBelow = 0f, widgetH = 0f;
            if (widget != null)
            {
                RectTransform wr = widget.GetComponent<RectTransform>();
                if (wr == null)
                    return Err("bad_request", "the widget has no RectTransform to place");
                var wc = new Vector3[4];
                wr.GetWorldCorners(wc);
                widgetBelow = Vector3.Dot(c[1] - wc[1], up);   // its top, from the content top
                widgetH = Vector3.Dot(wc[1] - wc[0], up);
            }
            if (to == null)
                target = 1f - Clamp01(widgetBelow / scrollable);
            else
            {
                float page = ScrollPageFraction * viewH / scrollable;
                switch (to)
                {
                    case "top": target = 1f; break;
                    case "bottom": target = 0f; break;
                    case "down": target = Clamp01(before - page); break;
                    default: target = Clamp01(before + page); break;   // "up"
                }
            }

            sr.verticalNormalizedPosition = target;
            float after = sr.verticalNormalizedPosition;
            reply["scrollable"] = BoolNode(true);
            reply["position"] = FloatNode(after);
            reply["requested"] = FloatNode(target);
            reply["means"] = "position 1 = top, 0 = bottom; viewportFraction = how much of the "
                + "content one view shows";
            if (widget != null)
            {
                // Where the widget's top now sits, from the view's top (content offsets do not
                // depend on the scroll), and whether all of it is visible.
                float top = widgetBelow - (1f - after) * scrollable;
                reply["widgetTop"] = FloatNode(top);
                reply["widgetInView"] = BoolNode(top >= -0.5f && top + widgetH <= viewH + 0.5f);
            }
            // Unity's setter skips a move of 0.01 LOCAL units or less, so allow that much (in
            // position units) beyond float noise, or a nearly-fitting view reads as a refusal.
            float localH = content.rect.height;
            float slack = localH > 1e-6f ? 0.011f * (contentH / localH) / scrollable : 0f;
            if (Math.Abs(after - target) > 1e-3f + slack)
                return Err("readback_mismatch",
                    "asked for position " + target + " but the scroll view reads "
                    + after + " -- it did not take the scroll (nothing else changed)", reply);
            return Ok(reply);
        }
    }
}
