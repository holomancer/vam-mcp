// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp: the `ui` wire op. One op, mode-dispatched -- tree/activate/close/click/set/scroll -- the
// same shape `camera` uses, so there is one authorization path and one refusal path for the whole
// UI-control surface. File dialogs are the separate `ui_file` op (UiFileOps.cs, a typed adapter
// over uFileBrowser.FileBrowser, whose mechanism shares nothing with the widget traversal below);
// `scroll` is in UiScrollOps.cs.
//
// WHY `tree` EXISTS AT ALL. Nothing else in this server can tell an agent what is currently ON
// SCREEN and touchable -- `describe_atom`/`list_atoms` see the SCENE GRAPH, not VaM's own menus and
// plugin panels. Acting on a widget an agent has not enumerated is acting blind, which is exactly
// how UI automation quietly does the wrong thing.
//
// THE SCAN IS `Resources.FindObjectsOfTypeAll`, not a `GetComponentsInChildren` walk from some
// assumed root: plugins build their UI as `UIDynamic*` components (Assembly-CSharp's own wrapper
// over the UnityEngine.UI control it holds) and VaM's own menus use plain UnityEngine.UI controls
// (plus UIPopup), scattered across whichever canvas currently owns them, with no single parent an
// agent could be expected to know. `FindObjectsOfTypeAll` also returns INACTIVE ones -- prefabs,
// hidden tabs, panels nobody has opened -- which is why every result is filtered on
// `activeInHierarchy` before it is offered as something the caller could press.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // Bounded so a busy VaM (which can have thousands of widgets once every plugin panel is
        // counted) cannot blow the response budget. A caller after one button wants a handful; a
        // caller surveying a whole panel wants more and can raise the limit explicitly.
        const int DefaultUiTreeLimit = 40;

        JSONNode UiOp(JSONNode args, string requestId)
        {
            string mode = args != null ? args["mode"].Value : "";
            JSONNode result;
            switch (mode)
            {
                case "tree":
                    result = UiTree(args);
                    break;
                case "activate":
                    result = UiActivate(args, requestId);
                    break;
                case "close":
                    result = UiClose(args);
                    break;
                case "click":
                    result = UiClick(args);
                    break;
                case "set":
                    result = UiSet(args);
                    break;
                case "scroll":
                    result = UiScroll(args);
                    break;
                default:
                    // Deliberately not "indeterminate": an unknown OP is a caller mistake about
                    // this SERVER (Dispatch's default), but an unknown MODE of a real op is a
                    // caller mistake about ARGUMENTS.
                    result = Err("bad_request",
                        "mode '" + mode + "' is unknown");
                    break;
            }
            return AttachModal(result);
        }

        /// <summary>
        /// `modal`: VaM's current `activeUI` plus whether a FileBrowser is on screen, attached to
        /// EVERY `ui` and `ui_file` reply -- success or error, whichever mode -- not just
        /// `activate`'s. A click aimed at something else while a modal is up would otherwise be
        /// silently swallowed instead of refused; reporting this on every reply is what lets a
        /// later mode (`click`/`set`) refuse honestly instead of guessing whether one is up.
        /// </summary>
        static JSONNode AttachModal(JSONNode result)
        {
            // AsyncPending is a shared sentinel with no `content` to attach to, and mutating it
            // would leak across ops. A coroutine's later reply does NOT pass through here: it must
            // call AttachModal itself, as AtomPanelWaitCo does.
            if (result == null || ReferenceEquals(result, AsyncPending)) return result;
            result["content"]["modal"] = UiModalBlock();
            return result;
        }

        static JSONNode UiModalBlock()
        {
            var sc = SuperController.singleton;
            var modal = new JSONClass();
            // `activeUI` is a real VaM value-type enum (never null) -- guarding it produced a
            // CS0472 "always true" warning from the real build. Only `sc` itself needs the guard.
            modal["activeUI"] = sc != null ? sc.activeUI.ToString() : "";
            // One detector, shared: `ActiveFileBrowser` is the single "is a dialog open" test (it
            // reads `window`, the object `ShowInternal` actually activates), so
            // `modal.fileBrowserOpen` and `ui file` cannot disagree about whether one is open.
            modal["fileBrowserOpen"].AsBool = ActiveFileBrowser() != null;
            // Play vs Edit changes what is ON SCREEN (Edit adds toolbar columns and edit-only
            // panels), so every UI reply says which one an agent is looking at.
            if (sc != null) modal["gameMode"] = GameModeName(sc.gameMode);
            return modal;
        }

        static string GameModeName(SuperController.GameMode m)
        {
            return m == SuperController.GameMode.Edit ? "edit" : "play";
        }

        /// <summary>
        /// `game_mode`: switch VaM between Play and Edit through its own
        /// <c>SuperController.gameMode</c> setter -- the one the HUD's Play/Edit toggles drive. IL of
        /// that setter: a no-op if unchanged; else store, SyncGameMode, and, only while
        /// autoFreezeAnimationOnSwitchToEditMode is on, SetFreezeAnimation(mode == Edit). So switching
        /// to PLAY can UNFREEZE a scene an agent froze; the reply reports freeze before/after so that
        /// is never silent. Verified by reading the mode back.
        /// </summary>
        JSONNode GameModeOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string want = (args != null ? args["mode"].Value : "").Trim().ToLowerInvariant();
            SuperController.GameMode target;
            if (want == "edit") target = SuperController.GameMode.Edit;
            else if (want == "play") target = SuperController.GameMode.Play;
            else
                return Err("bad_request", "'mode' must be 'play' or 'edit' (was '" + want + "')");

            SuperController.GameMode before = sc.gameMode;
            bool frozenBefore = sc.freezeAnimation;
            sc.gameMode = target;
            SuperController.GameMode after = sc.gameMode;

            var content = new JSONClass();
            content["previous"] = GameModeName(before);
            content["mode"] = GameModeName(after);
            content["frozenBefore"].AsBool = frozenBefore;
            content["frozenAfter"].AsBool = sc.freezeAnimation;
            content["autoFreezeOnEditMode"].AsBool = sc.autoFreezeAnimationOnSwitchToEditMode;
            JSONClass paused = PhysicsPausedNode(sc);
            if (paused != null) content["physicsPaused"] = paused;
            if (after != target)
                return Err("readback_mismatch",
                    "asked for '" + want + "' but VaM reads back '" + GameModeName(after) + "'",
                    content);
            return Ok(content);
        }

        /// <summary>
        /// `ui activate`: make a scope's plugin panel reachable. Session and scene route through
        /// VaM's own main-menu tab selector -- `SetActiveUI("MainMenu")` then `SetMainMenuTab(tab)`,
        /// the same two calls VaM's own navigation uses. Atom has no such tab (neither
        /// <see cref="FreeControllerV3"/> nor <see cref="Atom"/> carries a UITabSelector field, and
        /// the assembly has no "TabPlugin" string), so it goes through
        /// <see cref="UiActivateAtom"/> instead.
        /// </summary>
        JSONNode UiActivate(JSONNode args, string requestId = "")
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string scope = args["scope"].Value;
            string tab;
            switch (scope)
            {
                case "session": tab = "TabSessionPlugins"; break;
                case "scene": tab = "TabScenePlugins"; break;
                case "atom": return UiActivateAtom(args, sc, requestId);
                case "menu":
                    // ANY main-menu tab VaM has, checked with VaM's own HasTab BEFORE
                    // anything on screen changes (tab names are prefab data, so never guessed).
                    tab = args["tab"].Value;
                    if (string.IsNullOrEmpty(tab))
                        return Err("bad_request", "scope 'menu' needs a 'tab' (e.g. TabUserPrefs)");
                    if (sc.mainMenuTabSelector == null || !sc.mainMenuTabSelector.HasTab(tab))
                        return Err("not_found",
                            "VaM's main menu has no tab '" + tab + "' (seen in VaM's code: "
                            + "TabSessionPlugins, TabScenePlugins, TabAddAtom, TabUserPrefs, TabSecurity)");
                    break;
                default:
                    return Err("bad_request",
                        "'scope' must be 'session', 'scene', 'atom' or 'menu' (was '"
                        + scope + "')");
            }

            // `storable` names ONE plugin in this scope whose own panel should open. The tab
            // alone only shows the plugin LIST -- each plugin's customUI stays closed until its "Open
            // Custom UI" is pressed (the `activeWidgets: 0` reply). Resolved BEFORE any UI call, so a
            // wrong name changes nothing on screen. Matched on scope
            // AND storeId: storable ids are per-atom ("plugin#0_X" recurs on every atom that loaded X
            // first), so the id alone could open a Person's copy from a session request.
            string storeId = args["storable"].Value;
            WidgetOwnerCandidate target = null;
            List<WidgetOwnerCandidate> inScope = null;
            if (!string.IsNullOrEmpty(storeId))
            {
                inScope = FilterOwnerCandidates(CollectWidgetOwnerCandidates(), scope, null, null);
                foreach (var c in inScope)
                    if ((c.Storable.storeId ?? "") == storeId) { target = c; break; }
                if (target == null)
                {
                    var names = new List<string>();
                    foreach (var c in inScope) names.Add(c.Storable.storeId ?? "");
                    return Err("not_found",
                        "no " + scope + "-scope plugin has storable '" + storeId
                        + "' (or it builds no custom UI). " + scope + "-scope plugins with a panel: "
                        + (names.Count == 0 ? "none" : string.Join(", ", names.ToArray())));
                }
            }

            // `sc` is null-checked at the top of this method; `activeUI` is a real value-type enum
            // and is never itself null (a guard here produced a CS0472 "always true" warning).
            string previous = sc.activeUI.ToString();
            // What to put back when `ui close scope:menu` closes the menu this opened.
            if (previous != "MainMenu") _menuOpenedFrom = previous;
            // A hidden monitor UI (the HUD toggled off) hides the main menu with it, so nothing set
            // below can come up. VaM's own ShowMonitorUI, only when it is actually hidden, and
            // reported.
            bool monitorUiShown, hudShown;
            EnsureHudVisible(sc, out monitorUiShown, out hudShown);
            sc.SetActiveUI("MainMenu");
            sc.SetMainMenuTab(tab);
            // VaM's own OpenUI()/CloseUI() (MVRPluginManager.CreateScriptController wires them to the
            // list's "Open Custom UI" and the panel's Close button). Neither touches any OTHER panel,
            // and they all share the tab's space, so a panel left open is drawn OVER the one just
            // opened (the target reads activeInHierarchy, but the user sees the other one). A human
            // cannot get there (the open panel covers the list, so they close it to
            // reach another Open button); this does what that human would, and reports it.
            var closedOthers = new JSONArray();
            if (target != null)
            {
                foreach (var c in inScope)
                {
                    if (ReferenceEquals(c, target) || !c.CustomUI.gameObject.activeSelf) continue;
                    c.Controller.CloseUI();
                    closedOthers.Add(new JSONData(c.Storable.storeId ?? ""));
                }
                target.Controller.OpenUI();
            }
            // Insurance, not the primary mechanism: the reply below already reflects the assert
            // above, which is the call this op is responsible for. Measured: a FRESH main-menu open
            // runs its own default-tab initialisation a few frames LATER and clobbers a single
            // SetMainMenuTab call, so this fire-and-forget coroutine re-asserts the tab until it
            // has held (UiReassertTabCo) -- long enough that ours is the one that lands last,
            // whether or not this particular main-menu open turns out to be "fresh".
            try { StartCoroutine(UiReassertTabCo(tab)); }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] ui activate reassert coroutine failed to start: "
                    + e.Message);
            }

            var content = new JSONClass();
            content["scope"] = scope;
            content["tab"] = tab;
            content["previousUI"] = previous;
            content["monitorUiShown"].AsBool = monitorUiShown;
            content["hudShown"].AsBool = hudShown;
            // VaM's selector says which tab is showing. Read it back
            // rather than trusting the set -- and the re-assert coroutine keeps reading it.
            if (sc.mainMenuTabSelector != null)
                content["tabShowing"].AsBool = sc.mainMenuTabSelector.activeTabName == tab;
            if (target != null)
            {
                // Verify by effect, the rule atom scope already follows: every call above returns
                // void, so the evidence the panel is showing is the selector's read-back
                // (`tabShowing`, above) and the panel itself (`panelActive`).
                bool shown = target.CustomUI.gameObject.activeInHierarchy;
                content["storable"] = storeId;
                content["panelActive"].AsBool = shown;
                content["closedOthers"] = closedOthers;
                if (!shown)
                    return Err("readback_mismatch",
                        "" + scope + " plugin '" + storeId + "' panel did not come up "
                        + "-- the menu, the tab and the panel were all set, but the panel is still not "
                        + "activeInHierarchy (another UI may own the main menu)", content);
            }
            // Without `storable` nothing is refused here, so this can answer ok with nothing
            // showing: another plugin can occupy the whole `TabSessionPlugins` panel, so a
            // freshly-added session plugin's widgets stay INACTIVE although the tab is set.
            // `tabShowing` says whether the selector took the tab; this count says how many widgets
            // are active and resolvable under the scope right now. ZERO means the tab was set and
            // nothing came up, and the caller can see that instead of inferring success from a call
            // that returned. It is a REPORT, not a refusal: a scope legitimately has no widgets
            // when no plugin is loaded in it, and refusing that would be a different lie.
            // A plugin-widget count means nothing for the menu scope (it is VaM's own chrome).
            if (scope != "menu") content["activeWidgets"].AsInt = UiCountActiveWidgetsInScope(scope);
            content["activeWidgetsMeans"] =
                "Widgets currently ACTIVE and owner-resolvable in this scope, counted AFTER the tab "
                + "was set. 0 means the tab call returned but nothing came up -- another plugin may "
                + "own the panel. 'tabShowing' says whether VaM took the tab.";
            // The reassert loop keeps running AFTER this reply is on the wire (until the tab has
            // held, up to UiReassertMaxSec), with no caller-visible signal that it is doing so --
            // so two back-to-back `activate` calls run COMPETING loops and the second's `ok: true`
            // can be false moments later. Disclosed in-band, following ContentOps'
            // `scheduled`/`scheduledMeans` idiom for the same reason: an effect that outlives its
            // reply has to say so, or the reply is a snapshot presented as a settled state.
            float pending = sc.mainMenuTabSelector != null ? UiReassertMaxSec : UiReassertWindowSec;
            content["reassertPendingSec"].AsFloat = pending;
            content["reassertPendingMeans"] =
                "A background coroutine keeps this tab showing for up to "
                + pending.ToString("0.0", CultureInfo.InvariantCulture)
                + "s after this reply, because VaM's own main-menu init can switch a fresh menu "
                + "back to its default tab some frames later. It re-sets "
                + "the tab whenever VaM has moved it and stops once it has held for "
                + UiReassertHoldSec.ToString("0.0", CultureInfo.InvariantCulture) + "s. Do NOT "
                + "issue a second vam_core_ui_panel mode 'open' for a different tab inside that window: the two "
                + "loops compete. Wait it out, then re-read with vam_core_ui_tree.";
            return Ok(content);
        }

        //: The UI that was up when `ui activate` opened the main menu, for as long as that menu stays
        //: up; null otherwise. A menu a person opened has none, and closing it leaves no panel up.
        string _menuOpenedFrom;

        /// <summary>Once a frame: forget what `ui activate` opened the menu from when that menu is gone,
        /// or closing one the user opens later would bring back a panel from long ago.</summary>
        void NoteMenuClosed()
        {
            if (_menuOpenedFrom == null) return;
            var sc = SuperController.singleton;
            if (sc == null || sc.activeUI.ToString() != "MainMenu") _menuOpenedFrom = null;
        }

        /// <summary>Close VaM's main menu, putting back the UI that was up when the last
        /// `ui activate` opened it (VaM exposes no "close menu" method, so this restores, then
        /// VERIFIES).</summary>
        JSONNode UiCloseMenu()
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            var content = new JSONClass();
            content["scope"] = "menu";
            if (sc.activeUI.ToString() != "MainMenu")
            {
                content["closedMenu"].AsBool = false;
                content["note"] = "the main menu is not open; nothing changed";
                return Ok(content);
            }
            string restore = string.IsNullOrEmpty(_menuOpenedFrom) ? "None" : _menuOpenedFrom;
            sc.SetActiveUI(restore);
            string now = sc.activeUI.ToString();
            content["restoredUI"] = now;
            content["closedMenu"].AsBool = now != "MainMenu";
            if (now == "MainMenu")
                return Err("readback_mismatch", "the main menu is still open after SetActiveUI('"
                    + restore + "')", content);
            return Ok(content);
        }

        /// <summary>
        /// `ui close`: closes plugin panels through VaM's own <c>MVRScriptController.CloseUI()</c> --
        /// the call the panel's own Close button runs -- for one plugin (`storable`) or every open
        /// panel in a scope (`atom` narrows atom scope). Verified by effect: a panel still open
        /// afterwards is a `readback_mismatch`, never `ok`.
        /// </summary>
        JSONNode UiClose(JSONNode args)
        {
            string scope = args["scope"].Value;
            if (scope == "menu") return UiCloseMenu();
            if (scope != "session" && scope != "scene" && scope != "atom")
                return Err("bad_request",
                    "'scope' must be 'session', 'scene', 'atom' or 'menu' (was '" + scope + "')");
            string atomUid = args["atom"].Value;
            string storeId = args["storable"].Value;

            var inScope = FilterOwnerCandidates(CollectWidgetOwnerCandidates(), scope,
                                                string.IsNullOrEmpty(atomUid) ? null : atomUid, null);
            var targets = new List<WidgetOwnerCandidate>();
            foreach (var c in inScope)
                if (string.IsNullOrEmpty(storeId) || (c.Storable.storeId ?? "") == storeId) targets.Add(c);
            if (!string.IsNullOrEmpty(storeId) && targets.Count == 0)
            {
                var names = new List<string>();
                foreach (var c in inScope) names.Add(c.Storable.storeId ?? "");
                return Err("not_found",
                    "no " + scope + "-scope plugin has storable '" + storeId + "' (or it builds "
                    + "no custom UI). " + scope + "-scope plugins with a panel: "
                    + (names.Count == 0 ? "none" : string.Join(", ", names.ToArray())));
            }

            var closed = new JSONArray();
            var stillOpen = new List<string>();
            foreach (var c in targets)
            {
                if (!c.CustomUI.gameObject.activeSelf) continue;   // already closed: nothing to do
                c.Controller.CloseUI();
                if (c.CustomUI.gameObject.activeSelf) stillOpen.Add(c.Storable.storeId ?? "");
                else closed.Add(new JSONData(c.Storable.storeId ?? ""));
            }

            var content = new JSONClass();
            content["scope"] = scope;
            if (!string.IsNullOrEmpty(atomUid)) content["atom"] = atomUid;
            if (!string.IsNullOrEmpty(storeId)) content["storable"] = storeId;
            content["closed"] = closed;
            if (stillOpen.Count > 0)
                return Err("readback_mismatch",
                    "CloseUI ran but these panels are still open: "
                    + string.Join(", ", stillOpen.ToArray())
                    + " (the plugin may re-open its own panel)", content);
            return Ok(content);
        }

        //: How long <see cref="UiReassertTabCo"/> keeps re-asserting when the tab selector cannot be
        //: read. A named constant, not a literal, because the reply DISCLOSES this window to the
        //: caller and a drift between the number told and the number run would be its own small lie.
        const float UiReassertWindowSec = 0.5f;

        //: With VaM's tab selector readable (the normal case), the loop is driven by what it SEES:
        //: it re-sets the tab whenever the selector shows another one, and stops once ours has held
        //: this long. VaM's own default-tab init can switch the menu back AFTER a fixed 0.5 s
        //: window, so a time-only loop is not enough.
        const float UiReassertHoldSec = 1.0f;

        //: A hard cap, so a selector that never accepts the tab cannot keep a coroutine alive.
        const float UiReassertMaxSec = 5.0f;

        /// <summary>
        /// Active, owner-resolvable widgets whose owning atom is in `scope` -- evidence that a
        /// session/scene tab brought something up (see <see cref="UiActivate"/>'s comment). Reuses
        /// the SAME active-only scan (<see cref="ActiveUiWidgets"/>) and the SAME owner walk `ui
        /// tree` builds its rows from, so a widget counted here is one a caller could actually go
        /// on to address.
        /// </summary>
        int UiCountActiveWidgetsInScope(string scope)
        {
            List<WidgetOwnerCandidate> ownerCandidates = CollectWidgetOwnerCandidates();
            int count = 0, ignored;
            foreach (var d in ActiveUiWidgets(out ignored))
            {
                Atom ownerAtom;
                JSONStorable ownerStorable;
                if (!TryResolveWidgetOwner(d, ownerCandidates, out ownerAtom, out ownerStorable))
                    continue;
                if (ScopeOfAtom(ownerAtom) == scope) count++;
            }
            return count;
        }

        /// <summary>
        /// Every plugin panel lives in VaM's HUD, so a hidden HUD hides any panel this op opens. Two
        /// separate switches, each shown only when actually hidden, through VaM's own calls:
        /// the monitor UI (ShowMonitorUI), and the main HUD that Toggle UI turns off (MainHUDVisible /
        /// ShowMainHUDMonitor).
        /// </summary>
        static void EnsureHudVisible(SuperController sc, out bool monitorUiShown, out bool hudShown)
        {
            monitorUiShown = false;
            if (sc.MonitorUI != null && !sc.MonitorUI.gameObject.activeSelf)
            {
                sc.ShowMonitorUI();
                monitorUiShown = true;
            }
            hudShown = false;
            if (!sc.MainHUDVisible)
            {
                sc.ShowMainHUDMonitor();
                hudShown = true;
            }
        }

        IEnumerator UiReassertTabCo(string tab)
        {
            var sc = SuperController.singleton;
            if (sc == null) yield break;
            if (sc.mainMenuTabSelector == null)
            {
                // Nothing readable: the fixed window, re-asserting blind.
                float until = Time.realtimeSinceStartup + UiReassertWindowSec;
                while (Time.realtimeSinceStartup < until)
                {
                    sc.SetMainMenuTab(tab);
                    yield return null;
                }
                yield break;
            }
            float start = Time.realtimeSinceStartup;
            float heldSince = start;
            while (Time.realtimeSinceStartup - start < UiReassertMaxSec)
            {
                var sel = sc.mainMenuTabSelector;
                if (sel == null) yield break;
                if (sel.activeTabName != tab)
                {
                    sc.SetMainMenuTab(tab);
                    heldSince = Time.realtimeSinceStartup;
                }
                else if (Time.realtimeSinceStartup - heldSince >= UiReassertHoldSec)
                {
                    yield break;
                }
                yield return null;
            }
        }

        /// <summary>
        /// Atom scope. A plugin's panel opens through the SAME path as an atom's built-in panels
        /// (<see cref="UiActivateAtomPanel"/>): select the controller, set the Plugins tab, then
        /// activate the plugin's panel. The effect is VERIFIED: if the panel is not
        /// `activeInHierarchy` afterwards despite every call succeeding, it refuses by name instead
        /// of reporting a success nobody can see (an API call is not evidence, the observed effect
        /// is).
        /// </summary>
        JSONNode UiActivateAtom(JSONNode args, SuperController sc, string requestId = "")
        {
            string atomUid = args["atom"].Value;
            if (string.IsNullOrEmpty(atomUid))
                return Err("bad_request", "scope 'atom' requires 'atom' (the atom's uid)");
            Atom atom = sc.GetAtomByUid(atomUid);
            if (atom == null) return Err("not_found", "atom not found: " + atomUid);

            string storeId = args["storable"].Value;
            // No plugin named = the atom's own BUILT-IN panels (Control & Physics,
            // Clothing, Hair, Plugins, ...), optionally on one `tab`.
            if (string.IsNullOrEmpty(storeId)) return UiActivateAtomPanel(args, sc, atom, requestId);
            JSONStorable storable = atom.GetStorableByID(storeId);
            if (storable == null)
                return Err("not_found", "atom '" + atomUid + "' has no storable '" + storeId + "'");

            if (atom.mainController == null)
                return Err("precondition_failed",
                    "atom '" + atomUid + "' has no mainController to select");

            // Reuses the SAME owner-resolution walk `ui tree` uses, rather than a second
            // private-`plugins`-list reflection path: the target IS a customUI Transform
            // exactly like the ones widgets are matched against, just resolved from the storable
            // side instead of the widget side.
            Transform customUI = ResolveAtomPluginCustomUI(atom, storable);
            if (customUI == null)
                return Err("not_found",
                    "atom '" + atomUid + "' storable '" + storeId + "' has no custom UI panel to "
                    + "activate (it may not be a plugin, or it builds no panel)");

            // Setting `mainController.selected = true` and activating the panel in place does not
            // bring a plugin's panel on screen (and leaves the atom's own panel unbuilt). VaM's
            // SelectController does, after which the atom's tab selector has to be waited for and
            // its "Plugins" tab set before the plugin's panel is activated. So a plugin panel opens
            // through the SAME path as the built-in one, then the Plugins tab, then the panel.
            string tab = args["tab"].Value;
            if (!string.IsNullOrEmpty(tab) && tab != PluginsTab)
                return Err("bad_request",
                    "a plugin's own panel is on the atom's '" + PluginsTab + "' tab; "
                    + "drop 'tab' (was '" + tab + "') or drop 'storable' to open that tab instead");
            return UiActivateAtomPanel(args, sc, atom, requestId, storeId, customUI);
        }

        //: The atom panel tab a plugin's panel lives on (the tab VaM shows a plugin's panel on).
        const string PluginsTab = "Plugins";

        //: How long to wait for a panel VaM is still building. The first show of a new
        //: Person's UI is built over frames (root "UIPlaceHolderModel"); one immediate check would refuse
        //: a panel that a second call finds. Bounded, so a panel that never appears is refused.
        const int AtomPanelWaitFrames = 120;
        //: And a real-time cap UNDER the hub's READ-tier deadline (5 s, errors.py), so a slow scene
        //: (120 frames at 20 fps = 6 s) is refused by the bridge rather than timed out by the hub.
        const float AtomPanelWaitSec = 3f;

        /// <summary>
        /// Open an atom's BUILT-IN panels, optionally on one tab. What VaM does here:
        ///   * VaM's own SelectController (which changes the selection) builds the panel (ShowGUI
        ///     over the controller's UITransforms); `selected = true` leaves it inactive.
        ///     `focus` is false, so the user's camera stays where it is;
        ///   * the panel's tab selector is the SHALLOWEST active UITabSelector under UITransforms --
        ///     material and trigger panels nest their own (TabParams/TabShader..., Tab1..3) deeper;
        ///   * tab names are what VaM's HasTab compares: the selector's UITab children, by name.
        /// A panel that does not appear, a tab that does not take, and an unknown tab are refused
        /// by name rather than reported as opened.
        /// </summary>
        JSONNode UiActivateAtomPanel(JSONNode args, SuperController sc, Atom atom, string requestId = "",
            string pluginStore = null, Transform pluginUI = null)
        {
            // Play mode hides an atom's edit panels, so waiting for one would only time out with no
            // reason given. Refuse first, select nothing, and name the remedy.
            if (sc.gameMode == SuperController.GameMode.Play)
                return Err("precondition_failed",
                    "VaM is in Play mode, which hides an atom's built-in panels -- switch "
                    + "to Edit first (vam_core_set_mode {mode: 'edit_mode'})");
            FreeControllerV3 fc = atom.mainController;
            if (fc == null)
                return Err("precondition_failed",
                    "atom '" + atom.uid + "' has no mainController to select");
            if (fc.UITransforms == null || fc.UITransforms.Length == 0)
                return Err("not_found",
                    "atom '" + atom.uid + "' has no built-in panel (no UITransforms)");

            string previous = sc.activeUI.ToString();
            bool monitorUiShown, hudShown;
            EnsureHudVisible(sc, out monitorUiShown, out hudShown);
            sc.SelectController(fc, false, false, false, false);
            sc.SetActiveUI("SelectedOptions");

            // UITabSelector.Start() calls SetActiveTab(startingTabName), and Unity runs Start on the
            // frame AFTER the selector is first active. So on a panel's FIRST show, a tab set in
            // this frame is overwritten one frame later -- the reply would say "Plugins" while the
            // screen shows "Control & Physics 1" (a re-show works: Start has already run). Waiting
            // a frame first avoids that.
            // The tab is therefore validated now but SET only after at least one frame, then held.
            bool pluginMode = pluginStore != null;
            string tab = pluginMode ? PluginsTab : args["tab"].Value;
            UITabSelector selector = AtomPanelSelector(fc);
            if (selector != null)
            {
                JSONNode bad = ValidateAtomPanelTab(atom, selector, tab, pluginMode);
                if (bad != null) return bad;
                if (string.IsNullOrEmpty(tab))
                    return FinishAtomPanel(atom, selector, previous, monitorUiShown, hudShown, 0, 0,
                                           pluginMode, pluginStore, pluginUI);
            }

            // Not showing yet, or a tab to set: finish (or refuse) over the next frames.
            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try
            {
                started = StartCoroutine(AtomPanelWaitCo(reply, atom, fc, previous, monitorUiShown,
                                                         hudShown, tab, pluginMode, pluginStore, pluginUI));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] atom panel wait failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "the panel wait could not be started");
            }
            return AsyncPending;
        }

        //: Consecutive frames the requested tab must read back before the reply: one
        //: frame covers Start(); the rest catch anything else VaM does to a freshly built panel.
        const int AtomPanelTabHoldFrames = 3;

        IEnumerator AtomPanelWaitCo(AsyncReply reply, Atom atom, FreeControllerV3 fc, string previous,
            bool monitorUiShown, bool hudShown, string tab, bool pluginMode, string pluginStore,
            Transform pluginUI)
        {
            float t0 = Time.realtimeSinceStartup;
            int frame = 0;
            UITabSelector selector = null;
            // Step 1: at least one frame (so a first show's Start() has run), until the panel shows.
            while (true)
            {
                yield return null;
                frame++;
                if (frame > AtomPanelWaitFrames || Time.realtimeSinceStartup - t0 > AtomPanelWaitSec)
                {
                    var c = new JSONClass();
                    c["atom"] = atom.uid;
                    if (pluginMode) c["storable"] = pluginStore;
                    reply.Send(AttachModal(Err("readback_mismatch",
                        "atom '" + atom.uid + "' was selected and SelectedOptions set, but "
                        + "its panel did not appear within " + AtomPanelWaitFrames + " frames / "
                        + AtomPanelWaitSec + " s (no active tab selector under its UI)", c)));
                    yield break;
                }
                selector = AtomPanelSelector(fc);
                if (selector != null) break;
            }
            JSONNode bad = ValidateAtomPanelTab(atom, selector, tab, pluginMode);
            if (bad != null) { reply.Send(AttachModal(bad)); yield break; }

            // Step 2: set the tab, then require it to read back for N consecutive frames,
            // re-setting it whenever something else changed it. Bounded by the same budget.
            int reasserts = 0;
            if (!string.IsNullOrEmpty(tab))
            {
                selector.SetActiveTab(tab);
                int held = 0;
                while (held < AtomPanelTabHoldFrames)
                {
                    yield return null;
                    frame++;
                    UITabSelector now = AtomPanelSelector(fc);
                    if (now != null) selector = now;
                    if (selector.activeTabName == tab) { held++; continue; }
                    held = 0;
                    if (frame > AtomPanelWaitFrames || Time.realtimeSinceStartup - t0 > AtomPanelWaitSec)
                    {
                        reply.Send(AttachModal(Err("readback_mismatch",
                            "VaM did not keep atom '" + atom.uid + "' on tab '" + tab
                            + "' (it reads '" + (selector.activeTabName ?? "") + "' after "
                            + reasserts + " re-set(s) over " + frame + " frames)")));
                        yield break;
                    }
                    selector.SetActiveTab(tab);
                    reasserts++;
                }
            }
            reply.Send(AttachModal(FinishAtomPanel(atom, selector, previous, monitorUiShown, hudShown,
                                                   frame, reasserts, pluginMode, pluginStore, pluginUI)));
        }

        /// <summary>The panel's tab names, as VaM's HasTab sees them (the selector's UITab
        /// children, by GameObject name; in Unity a component's name IS its GameObject's).</summary>
        static List<string> AtomPanelTabNames(UITabSelector selector)
        {
            var names = new List<string>();
            for (int i = 0; i < selector.transform.childCount; i++)
            {
                Transform child = selector.transform.GetChild(i);
                if (child.gameObject.GetComponent<UITab>() == null) continue;
                names.Add(child.gameObject.name);
            }
            return names;
        }

        /// <summary>Refuse a tab the panel does not have, before anything is set. A plugin's panel
        /// needs the Plugins tab, so its absence is a missing tab (not_found), not a bad argument.</summary>
        static JSONNode ValidateAtomPanelTab(Atom atom, UITabSelector selector, string tab, bool pluginMode)
        {
            if (string.IsNullOrEmpty(tab) || selector.HasTab(tab)) return null;
            return Err(pluginMode ? "not_found" : "bad_request",
                "atom '" + atom.uid + "' has no panel tab '" + tab + "'. Its tabs: "
                + string.Join(", ", AtomPanelTabNames(selector).ToArray()));
        }

        JSONNode FinishAtomPanel(Atom atom, UITabSelector selector, string previous,
            bool monitorUiShown, bool hudShown, int waitedFrames, int tabReasserts,
            bool pluginMode, string pluginStore, Transform pluginUI)
        {
            if (pluginMode)
            {
                // Unity's == : a plugin removed or reloaded during the wait reads as null here.
                // Not unit-tested: the stub's Object does not overload ==, so a destroyed
                // stub object never reads as null and a mutant dropping this check survives.
                if (pluginUI == null)
                    return Err("not_found",
                        "plugin '" + pluginStore + "' on atom '" + atom.uid + "' lost its "
                        + "panel while VaM built the atom's (removed or reloaded?) -- nothing was opened");
                // The last step of VaM's own MVRScriptController.OpenUI (a bare SetActive),
                // then verify by EFFECT: every call above can succeed with the panel still hidden.
                pluginUI.gameObject.SetActive(true);
                if (!pluginUI.gameObject.activeInHierarchy)
                {
                    var failContent = new JSONClass();
                    failContent["atom"] = atom.uid;
                    failContent["storable"] = pluginStore;
                    failContent["previousUI"] = previous;
                    return Err("readback_mismatch",
                        "atom-scope plugin UI did not activate: the atom was selected through VaM's "
                        + "SelectController, its panel is showing on the '" + PluginsTab + "' tab and "
                        + "the plugin's panel was activated, but it is still not activeInHierarchy "
                        + "afterwards (something above it is hidden). The atom is left selected on "
                        + "that tab", failContent);
                }
            }

            var tabs = new JSONArray();
            foreach (string name in AtomPanelTabNames(selector)) tabs.Add(new JSONData(name));
            var content = new JSONClass();
            content["scope"] = "atom";
            content["atom"] = atom.uid;
            content["panel"] = pluginMode ? "plugin" : "built-in";
            if (pluginMode) content["storable"] = pluginStore;
            content["tabs"] = tabs;
            content["activeTab"] = selector.activeTabName ?? "";
            content["previousUI"] = previous;
            content["monitorUiShown"].AsBool = monitorUiShown;
            content["hudShown"].AsBool = hudShown;
            content["waitedFrames"].AsInt = waitedFrames;
            content["tabReasserts"].AsInt = tabReasserts;
            return Ok(content);
        }

        /// <summary>The shallowest ACTIVE UITabSelector under the controller's UITransforms -- the
        /// panel's own, not a nested material/trigger panel's. Null when none is showing.</summary>
        static UITabSelector AtomPanelSelector(FreeControllerV3 fc)
        {
            UITabSelector best = null;
            int bestDepth = int.MaxValue;
            foreach (Transform root in fc.UITransforms)
            {
                if (root == null) continue;
                foreach (UITabSelector sel in root.GetComponentsInChildren<UITabSelector>(true))
                {
                    if (sel == null || !sel.gameObject.activeInHierarchy) continue;
                    int depth = 0;
                    for (Transform t = sel.transform; t != null && t != root; t = t.parent) depth++;
                    if (depth < bestDepth) { best = sel; bestDepth = depth; }
                }
            }
            return best;
        }

        /// <summary>The target plugin's `customUI` Transform, found the same way a widget's owner is
        /// found in reverse: walk every plugin panel currently reachable and return the one whose
        /// storable IS the one resolved from the atom. Null if the storable exists but is not wired
        /// into any <see cref="MVRPluginManager"/>'s plugin list (it is not a plugin there: one of
        /// VaM's own, for example).</summary>
        static Transform ResolveAtomPluginCustomUI(Atom atom, JSONStorable storable)
        {
            foreach (var candidate in CollectWidgetOwnerCandidates())
                if (ReferenceEquals(candidate.Atom, atom) && ReferenceEquals(candidate.Storable, storable))
                    return candidate.CustomUI;
            return null;
        }

        /// <summary>
        /// `ui tree`: every currently addressable widget, scoped by an optional label `keyword`, an
        /// optional OWNER (`scope`/`atom`/`storable`), and capped by `limit`
        /// (default <see cref="DefaultUiTreeLimit"/>).
        ///
        /// OWNER SCOPING FILTERS THE CANDIDATE LIST BEFORE THE SCAN, not rows after it: the per-call
        /// <see cref="WidgetOwnerCandidate"/> snapshot (see <see cref="CollectWidgetOwnerCandidates"/>)
        /// is narrowed, ONCE, to just the candidates matching every owner field the caller gave, via
        /// <see cref="FilterOwnerCandidates"/> -- BEFORE
        /// <c>Resources.FindObjectsOfTypeAll&lt;UIDynamic&gt;()</c> runs. So a scoped call on a busy
        /// VaM (one with many loaded session plugins) walks a SHORT candidate list per widget
        /// instead of the full one.
        ///
        /// `scope`/`atom`/`storable` AND together: each field the caller gives is one more
        /// constraint every surviving candidate must satisfy, checked in
        /// <see cref="FilterOwnerCandidates"/>. `scope` alone (e.g. "atom" with neither `atom` nor
        /// `storable` given) is a real, useful call on its own: "every atom-scoped plugin widget,
        /// whichever atom owns it."
        ///
        /// WHEN NO OWNER FIELD IS GIVEN, every active widget is listed, INCLUDING one with no
        /// resolvable owner at all -- VaM's own menus, since <see cref="TryResolveWidgetOwner"/>
        /// only ever matches a widget living under a PLUGIN's customUI. Operating VaM's own UI is
        /// one of the things the `ui` op exists for, so an owner filter must never become the only
        /// way to call this tool. With an owner field given, a widget with no plugin owner is
        /// excluded, like any OTHER owner's widget that does not match, with one exception: a plain
        /// row under the atom asked for (its `hostAtom`) matches an `atom` filter given without
        /// `storable` (and with `scope` empty or 'atom'; see <see cref="InOwnerFilter"/>).
        ///
        /// AN OWNER THAT MATCHES NOTHING IS NOT A REFUSAL. `scope`'s three legal values are the only
        /// thing validated as a caller MISTAKE here (`bad_request`, mirroring `ui activate`'s
        /// validation of the same argument) -- an `atom`/`storable` naming something that does not
        /// currently exist, or currently owns no on-screen widget, is a normal, EXPLAINABLE zero
        /// (`ownerFilterMeans` says so explicitly in the reply), the same "a zero must be
        /// explainable" rule `inactiveSkipped` and `UiActivate`'s `activeWidgetsMeans` follow
        /// elsewhere in this file. Refusing it would treat a caller's legitimate probe ("is anything
        /// from this plugin on screen right now") as an error, which it is not.
        /// </summary>
        JSONNode UiTree(JSONNode args)
        {
            string filter = args["keyword"].Value;
            if (!string.IsNullOrEmpty(filter)) filter = filter.ToLowerInvariant();
            int limit = args["limit"] != null && args["limit"].Value != ""
                ? args["limit"].AsInt
                : DefaultUiTreeLimit;
            if (limit <= 0) limit = DefaultUiTreeLimit;

            // Rows whose `hierarchy` contains this (case-insensitive). Only plain rows
            // carry one, so a UIDynamic row (which may have `owner`) never matches it.
            string wantHierarchy = args["hierarchy"].Value;
            // Plain UI.Text rows, read-only. Off by default, so an ordinary tree lists widgets
            // only.
            bool includeText = _Truthy(args["includeText"]);   // never AsBool on the wire
            if (!string.IsNullOrEmpty(wantHierarchy)) wantHierarchy = wantHierarchy.ToLowerInvariant();

            string wantScope = args["scope"].Value;
            string wantAtom = args["atom"].Value;
            string wantStorable = args["storable"].Value;
            if (!string.IsNullOrEmpty(wantScope)
                && wantScope != "session" && wantScope != "scene" && wantScope != "atom")
                return Err("bad_request",
                    "'scope' must be 'session', 'scene' or 'atom' (was '" + wantScope + "')");
            bool ownerFilterActive = !string.IsNullOrEmpty(wantScope) || !string.IsNullOrEmpty(wantAtom)
                || !string.IsNullOrEmpty(wantStorable);

            // The plugin-manager/customUI graph is STATIC for the duration of one `ui tree` call, so
            // it is collected ONCE here, not per row: a full
            // Resources.FindObjectsOfTypeAll<MVRPluginManager>() sweep (plus the nested PluginsOf/
            // scriptControllers walk) per row would run up to `limit` times per call, on an API that
            // is expensive on a busy VaM.
            List<WidgetOwnerCandidate> ownerCandidates = CollectWidgetOwnerCandidates();
            if (ownerFilterActive)
                ownerCandidates = FilterOwnerCandidates(ownerCandidates, wantScope, wantAtom, wantStorable);

            var rows = new JSONArray();
            int total = 0, inactiveSkipped, inactiveTexts = 0;
            var matches = new List<KeyValuePair<Component, string>>();
            var places = new UiPlaces();
            List<Component> widgets = ActiveUiWidgets(out inactiveSkipped);
            foreach (var d in widgets)
            {
                string label = UiLabelOf(d);
                // An UNLABELLED popup also matches on its current choice -- both the raw value and
                // the text it DISPLAYS (a chooser-backed popup shows displayPopupValues) -- so it
                // can be found by what is on screen. Only unlabelled ones: a labelled widget is
                // found by its label. Popups only: a slider's number or a toggle's bool is not
                // something a caller filters on.
                bool byValue = string.IsNullOrEmpty(label);
                if (filter != null && (label ?? "").ToLowerInvariant().IndexOf(filter) < 0
                    && !(byValue && (PopupValueOf(d) ?? "").ToLowerInvariant().IndexOf(filter) >= 0)
                    && !(byValue && (PopupDisplayOf(d) ?? "").ToLowerInvariant().IndexOf(filter) >= 0))
                    continue;
                if (!string.IsNullOrEmpty(wantHierarchy))
                {
                    string place = d is UIDynamic ? null : places.Full(d);
                    if (place == null || place.ToLowerInvariant().IndexOf(wantHierarchy) < 0) continue;
                }

                // When an owner filter is active, a widget that fails InOwnerFilter is out of
                // scope -- whether that is because it belongs to a DIFFERENT owner or to none at
                // all, both read the same way to a caller who asked for "just this owner's
                // widgets".
                if (ownerFilterActive
                    && !InOwnerFilter(d, ownerCandidates, wantScope, wantAtom, wantStorable))
                    continue;

                matches.Add(new KeyValuePair<Component, string>(d, label));
            }
            if (includeText)
            {
                foreach (var t in ActiveUiTexts(widgets, out inactiveTexts))
                {
                    if (filter != null && t.text.ToLowerInvariant().IndexOf(filter) < 0) continue;
                    if (!string.IsNullOrEmpty(wantHierarchy)
                        && places.Full(t).ToLowerInvariant().IndexOf(wantHierarchy) < 0)
                        continue;
                    if (ownerFilterActive
                        && !InOwnerFilter(t, ownerCandidates, wantScope, wantAtom, wantStorable))
                        continue;
                    matches.Add(new KeyValuePair<Component, string>(t, null));
                }
                // Transform order (parents before children, siblings in order), so a
                // panel's rows are grouped and stable between calls.
                matches = InTransformOrder(matches);
            }
            foreach (var m in matches)
            {
                total++;
                if (rows.Count >= limit) continue;   // still counted toward `total`, not added
                var text = m.Key as UnityEngine.UI.Text;
                rows.Add(text != null
                    ? UiTextRow(text, ownerCandidates, places, filter)
                    : UiRow(m.Key, m.Value, ownerCandidates, places));
            }

            var content = new JSONClass();
            content["widgets"] = rows;
            content["total"].AsInt = total;
            content["inactiveSkipped"].AsInt = inactiveSkipped;
            // Inactive Texts (a closed panel's, a prefab's) are counted apart, so
            // they cannot swell the widgets' count.
            if (includeText) content["inactiveTextsSkipped"].AsInt = inactiveTexts;
            // A silently truncated list reads as a complete answer, and a false negative follows.
            // Reporting the real total IN-BAND is what tells "there are 3" apart from "I am
            // showing you 3 of 10".
            if (total > rows.Count)
                content["truncated"] = "showing " + rows.Count + " of " + total
                    + " matches; 'total' is the real count";
            if (ownerFilterActive)
            {
                var of = new JSONClass();
                if (!string.IsNullOrEmpty(wantScope)) of["scope"] = wantScope;
                if (!string.IsNullOrEmpty(wantAtom)) of["atom"] = wantAtom;
                if (!string.IsNullOrEmpty(wantStorable)) of["storable"] = wantStorable;
                content["ownerFilter"] = of;
                // The explainable-zero requirement: an empty result here must not
                // read the same as "this owner does not exist" -- it commonly means the panel is
                // simply not open right now (see UiActivate's activeWidgetsMeans for the same shape
                // of caveat).
                content["ownerFilterMeans"] =
                    "Widgets narrowed to this owner BEFORE the scan; 'total' counts only widgets "
                    + "whose resolved owner matches EVERY field given here. A widget no plugin "
                    + "owns, e.g. one of VaM's own menus, is excluded too, except that 'atom' without "
                    + "'storable' also matches the built-in controls of that atom's panel. A "
                    + "zero here does NOT mean the owner does not exist -- it means nothing owned by "
                    + "it is currently ON SCREEN. TWO causes, needing different fixes: its panel "
                    + "may not be open (open it with vam_core_ui_panel), OR the plugin builds its UI "
                    + "OUTSIDE the customUI ancestry owner resolution walks, so its widgets have "
                    + "no resolvable owner and no 'storable' or 'scope' filter can match them, "
                    + "though an UNFILTERED tree lists them. Then drop the owner fields and use "
                    + "'keyword' on the label, or drive the plugin via vam_core_bindings, which "
                    + "does not depend on widgets at all.";
            }
            return Ok(content);
        }

        /// <summary>
        /// Every widget currently ON SCREEN that this op can address: VaM's <see cref="UIDynamic"/>
        /// wrappers (what plugins build) AND VaM's own plain controls (Button, Toggle, Slider,
        /// InputField, UIPopup) -- "Open Custom UI...", Reload, Remove, a panel's Close, the menu
        /// tabs -- which are not UIDynamic, so they need their own scan. A plain control
        /// that belongs to a UIDynamic (its own button, a popup's) is skipped:
        /// its UIDynamic row already covers it, and listing it twice would offer two refs for one
        /// control. ONE scan shared by tree, ref resolution, scope counts and the click's before/after
        /// snapshot, so none of them can disagree about what is on screen.
        /// </summary>
        static List<Component> ActiveUiWidgets(out int inactiveSkipped)
        {
            var found = new List<Component>();
            inactiveSkipped = 0;
            foreach (var d in Resources.FindObjectsOfTypeAll<UIDynamic>())
            {
                if (d == null) continue;
                // An inactive widget cannot be pressed -- offering a ref to one would be offering
                // something that cannot work, and the caller would have no way to tell which refs
                // from the same reply were real. See ANonInteractableWidgetIsLISTEDButMarkedSo for
                // the DIFFERENT case (present but greyed out) that stays IN the list on purpose.
                if (!d.gameObject.activeInHierarchy) { inactiveSkipped++; continue; }
                if (UiLabelOf(d) == null) continue;   // an unrecognised UIDynamic subtype
                found.Add(d);
            }
            foreach (var b in Resources.FindObjectsOfTypeAll<UnityEngine.UI.Button>())
            {
                if (b == null || b.GetComponentInParent<UIDynamic>() != null) continue;
                if (!b.gameObject.activeInHierarchy) { inactiveSkipped++; continue; }
                if (UiLabelOf(b) == null) continue;
                found.Add(b);
            }
            // VaM's own plain Toggles (preferences, the main-menu side tabs). One owned by
            // a UIDynamicToggle is skipped -- that row already covers it.
            foreach (var tg in Resources.FindObjectsOfTypeAll<UnityEngine.UI.Toggle>())
            {
                if (tg == null || tg.GetComponentInParent<UIDynamic>() != null) continue;
                if (!tg.gameObject.activeInHierarchy) { inactiveSkipped++; continue; }
                if (UiLabelOf(tg) == null) continue;
                found.Add(tg);
            }
            // VaM's own plain Sliders, InputFields and UIPopups (the preference panels).
            // One owned by a UIDynamic is skipped, same as above.
            AddPlainWidgets(Resources.FindObjectsOfTypeAll<UnityEngine.UI.Slider>(), found, ref inactiveSkipped);
            AddPlainWidgets(Resources.FindObjectsOfTypeAll<UnityEngine.UI.InputField>(), found, ref inactiveSkipped);
            AddPlainWidgets(Resources.FindObjectsOfTypeAll<UIPopup>(), found, ref inactiveSkipped);
            return found;
        }

        static void AddPlainWidgets<T>(T[] all, List<Component> found, ref int inactiveSkipped)
            where T : Component
        {
            foreach (T c in all)
            {
                if (c == null || c.GetComponentInParent<UIDynamic>() != null) continue;
                if (!c.gameObject.activeInHierarchy) { inactiveSkipped++; continue; }
                if (UiLabelOf(c) == null) continue;
                found.Add(c);
            }
        }

        /// <summary>
        /// The caption of one of VaM's own plain controls, by the rules its preference
        /// panels follow (see UiPlainControlTests.cs):
        /// a Slider or InputField is captioned by the first Text-bearing child of its ROW (its
        /// siblings: "Text"=Render Scale before "Value Text"=1.00; "Header Text"=Your Creator Name);
        /// a UIPopup leaves `labelText` null and captions itself with a DIRECT child Text, its value
        /// living inside topButton and its list items deeper under the panel. Direct children only,
        /// so an OPEN popup's items can never be read as its caption. Null when there is none.
        /// </summary>
        static string FirstChildCaption(Transform parent, Transform skip)
        {
            UnityEngine.UI.Text text = FirstChildCaptionText(parent, skip);
            return text != null ? text.text : null;
        }

        /// <summary>The Text <see cref="FirstChildCaption"/> reads -- by identity, so `includeText`
        /// can leave out exactly the caption a listed widget already shows.</summary>
        static UnityEngine.UI.Text FirstChildCaptionText(Transform parent, Transform skip)
        {
            if (parent == null) return null;
            for (int i = 0; i < parent.childCount; i++)
            {
                Transform child = parent.GetChild(i);
                if (child == skip || !child.gameObject.activeInHierarchy) continue;
                var text = child.gameObject.GetComponent<UnityEngine.UI.Text>();
                if (text != null && !string.IsNullOrEmpty(text.text)) return text;
            }
            return null;
        }

        /// <summary>A caption a listed widget reads from OUTSIDE itself -- a plain
        /// Slider's or InputField's row sibling, a UIPopup's labelText. Null when it has none
        /// (a Text under the widget is excluded separately, by ancestry).</summary>
        static UnityEngine.UI.Text UiOutsideCaptionOf(Component c)
        {
            if (c is UnityEngine.UI.Slider || c is UnityEngine.UI.InputField)
                return FirstChildCaptionText(c.transform.parent, c.transform);
            var popup = c as UIPopup;
            if (popup != null) return popup.labelText;
            return null;
        }

        static string BracketedName(Component c)
        {
            string name = c.gameObject != null ? c.gameObject.name : null;
            return string.IsNullOrEmpty(name) ? null : "[" + name + "]";
        }

        static string PlainSliderLabel(UnityEngine.UI.Slider s)
        {
            return FirstChildCaption(s.transform.parent, s.transform) ?? BracketedName(s);
        }

        static string PlainInputLabel(UnityEngine.UI.InputField f)
        {
            string caption = FirstChildCaption(f.transform.parent, f.transform);
            if (caption != null) return caption;
            var placeholder = f.placeholder as UnityEngine.UI.Text;
            if (placeholder != null && !string.IsNullOrEmpty(placeholder.text)) return placeholder.text;
            return BracketedName(f);
        }

        static string PlainPopupLabel(UIPopup p)
        {
            string own = p.label;   // VaM's own: labelText's text, when VaM set one
            if (!string.IsNullOrEmpty(own)) return own;
            return FirstChildCaption(p.transform, p.topButton != null ? p.topButton.transform : null)
                ?? BracketedName(p);
        }

        /// <summary>WHICH plugin a plain button in VaM's plugin list acts on. Every row there reads
        /// the same ("Open Custom UI...", Reload, Remove), so the label alone can neither tell an
        /// agent which to press nor catch a recycled row. VaM's own row objects hold the answer:
        /// MVRScriptControllerUI.label (the plugin's storable name) and MVRPluginUI.uidText
        /// ("plugin#N"). Null for every other widget.</summary>
        static string UiContextOf(Component d)
        {
            var b = d as UnityEngine.UI.Button;
            if (b == null) return null;
            var row = b.GetComponentInParent<MVRScriptControllerUI>();
            if (row != null && row.label != null && !string.IsNullOrEmpty(row.label.text))
                return row.label.text;
            var plugin = b.GetComponentInParent<MVRPluginUI>();
            if (plugin != null && plugin.uidText != null && !string.IsNullOrEmpty(plugin.uidText.text))
                return plugin.uidText.text;
            return null;
        }

        /// <summary>An UNLABELLED DROPDOWN's row -- the nearest PRECEDING labelled sibling
        /// under the same parent, plus this dropdown's position among the unlabelled widgets after
        /// it: "Tracker 3 #2". Plugins lay a row out exactly so (a label button,
        /// then the atom and controller dropdowns, all children of one row host). In a plain
        /// one-column plugin UI every widget shares a parent, so the anchor is simply the nearest
        /// labelled widget ABOVE it. What counts is only what `ui tree` lists: inactive
        /// siblings and spacers (a bare UIDynamic) are skipped, and a text field is never the
        /// anchor or counted (its text is content, a live status line would change the
        /// row every frame). Null for a labelled widget, for anything but a dropdown (only a
        /// dropdown accepts `row`), and for a dropdown with no labelled sibling before it
        /// (it stays refused).</summary>
        static string UiRowOf(Component d)
        {
            if (d == null || PopupOf(d) == null || !string.IsNullOrEmpty(UiLabelOf(d))) return null;
            Transform self = d.transform;
            Transform parent = self != null ? self.parent : null;
            if (parent == null) return null;
            int unlabelledBefore = 0;
            for (int i = self.GetSiblingIndex() - 1; i >= 0; i--)
            {
                Transform t = parent.GetChild(i);
                if (t == null || !t.gameObject.activeInHierarchy) continue;
                UIDynamic sibling = t.GetComponent<UIDynamic>();
                if (!IsRowWidget(sibling)) continue;
                string label = UiLabelOf(sibling);
                if (!string.IsNullOrEmpty(label))
                    return label + " #" + (unlabelledBefore + 1);
                unlabelledBefore++;
            }
            return null;
        }

        /// <summary>The widgets a row anchors on and counts: the labelled kinds `ui tree` lists.
        /// Not a bare UIDynamic (a spacer) and not a text field (its text is content).</summary>
        static bool IsRowWidget(UIDynamic w)
        {
            return w is UIDynamicButton || w is UIDynamicToggle || w is UIDynamicSlider
                || w is UIDynamicPopup || w is UIDynamicColorPicker;
        }

        /// <summary>A plain Button's caption: its child Text, as VaM builds them. An icon-only button
        /// has none, so it falls back to its GameObject name in brackets -- still a stable identity
        /// for the recycled-ref check, and visibly not a caption.</summary>
        static string PlainButtonLabel(UnityEngine.UI.Button b) { return PlainCaption(b); }

        /// <summary>The same caption rule for any plain control (Button, Toggle).</summary>
        static string PlainCaption(Component c)
        {
            var text = c.GetComponentInChildren<UnityEngine.UI.Text>();
            if (text != null && !string.IsNullOrEmpty(text.text)) return text.text;
            string name = c.gameObject != null ? c.gameObject.name : null;
            return string.IsNullOrEmpty(name) ? null : "[" + name + "]";
        }

        /// <summary>The subset of `candidates` whose atom/storable satisfies every non-empty field
        /// given -- an AND, not an OR: combining fields narrows, it does not conflict. A blank
        /// field imposes no constraint. Extracted so <see cref="UiTree"/>'s own
        /// body stays about the SCAN, not this.</summary>
        static List<WidgetOwnerCandidate> FilterOwnerCandidates(List<WidgetOwnerCandidate> candidates,
            string wantScope, string wantAtom, string wantStorable)
        {
            var narrowed = new List<WidgetOwnerCandidate>();
            foreach (var c in candidates)
            {
                if (!string.IsNullOrEmpty(wantScope) && ScopeOfAtom(c.Atom) != wantScope) continue;
                if (!string.IsNullOrEmpty(wantAtom) && (c.Atom.uid ?? "") != wantAtom) continue;
                if (!string.IsNullOrEmpty(wantStorable) && (c.Storable.storeId ?? "") != wantStorable)
                    continue;
                narrowed.Add(c);
            }
            return narrowed;
        }

        /// <summary>
        /// The label `ui tree` reports and filters on. Switches on the CONCRETE type because VaM's
        /// UIDynamic* subtypes each carry it under a different name (a text field's identity IS its
        /// `text`, not a separate label) -- returns null for a subtype this op does not yet
        /// recognise, which UiTree treats as "nothing to show", not an error.
        /// </summary>
        static string UiLabelOf(Component d)
        {
            var button = d as UIDynamicButton;
            if (button != null) return button.label;
            var toggle = d as UIDynamicToggle;
            if (toggle != null) return toggle.label;
            var slider = d as UIDynamicSlider;
            if (slider != null) return slider.label;
            var textField = d as UIDynamicTextField;
            if (textField != null) return textField.text;
            var popup = d as UIDynamicPopup;
            if (popup != null) return popup.label;
            var colorPicker = d as UIDynamicColorPicker;
            if (colorPicker != null) return colorPicker.label;
            var plain = d as UnityEngine.UI.Button;
            if (plain != null) return PlainButtonLabel(plain);
            var plainToggle = d as UnityEngine.UI.Toggle;
            if (plainToggle != null) return PlainCaption(plainToggle);
            var plainSlider = d as UnityEngine.UI.Slider;
            if (plainSlider != null) return PlainSliderLabel(plainSlider);
            var plainInput = d as UnityEngine.UI.InputField;
            if (plainInput != null) return PlainInputLabel(plainInput);
            var plainPopup = d as UIPopup;
            if (plainPopup != null) return PlainPopupLabel(plainPopup);
            return null;
        }

        /// <summary>
        /// Whether the widget can currently be pressed/edited.
        ///
        /// Judged for Button, Toggle and Slider (the UIDynamic wrappers and VaM's plain controls) and
        /// the plain InputField: all of them derive from `Selectable` and carry its `interactable`
        /// property, reached one hop in (`toggle.toggle`, `slider.slider`). Everything else returns
        /// `true`. `ui tree` reports this value, and guard 3 in <see cref="ValidateUiActionTarget"/>
        /// refuses on it: a greyed-out button for `ui click`; a greyed-out toggle, slider or plain
        /// input field for `ui set`.
        ///
        /// TextField/Popup/ColorPicker are unmodelled and default to `true`: none of them holds a
        /// `Selectable` DIRECTLY -- TextField has only `text`/`UItext`/colours, Popup holds VaM's own
        /// `UIPopup`, ColorPicker holds VaM's own `HSVColorPicker`. Two hops in the flag does exist:
        /// `UIPopup` holds a `Button topButton` and `HSVColorPicker` holds four `Slider`s. But
        /// whether VaM actually greys a popup or colour picker by disabling those is UNVERIFIED --
        /// it is a runtime fact about VaM's construction code, not a type-shape fact -- and reading
        /// a member because it EXISTS, without evidence that it carries the meaning being read, is
        /// a guess about VaM's conventions. So the default stays `true` until a live check proves
        /// the convention.
        ///
        /// Consequence: a `set` on a disabled popup or colour picker is NOT refused for that reason
        /// (by `ui tree`'s reported field or `ui set`'s guard 3 -- same function, so they cannot
        /// disagree with each other); the one exception is an unlabelled dropdown, whose `topButton`
        /// `ui set` checks itself. Documented for the caller in `docs/ui-control-limits.md`
        /// sec. 4, and pinned by UiInteractableTests.cs (a disabled `topButton`/slider must NOT flip
        /// either the tree row or the `set` guard).
        /// </summary>
        static bool UiInteractable(Component d)
        {
            var button = d as UIDynamicButton;
            if (button != null) return button.button == null || button.button.interactable;
            var toggle = d as UIDynamicToggle;
            if (toggle != null) return toggle.toggle == null || toggle.toggle.interactable;
            var slider = d as UIDynamicSlider;
            if (slider != null) return slider.slider == null || slider.slider.interactable;
            var plain = d as UnityEngine.UI.Button;
            if (plain != null) return plain.interactable;
            var plainToggle = d as UnityEngine.UI.Toggle;
            if (plainToggle != null) return plainToggle.interactable;
            var plainSlider = d as UnityEngine.UI.Slider;
            if (plainSlider != null) return plainSlider.interactable;
            var plainInput = d as UnityEngine.UI.InputField;
            if (plainInput != null) return plainInput.interactable;
            // A plain UIPopup falls through to `true` (see above), as UIDynamicPopup does.
            return true;
        }

        /// <summary>The widget's current value, where the type has one. Null (omitted from the row)
        /// for a type with nothing to report, e.g. a button.</summary>
        static JSONNode UiValueOf(Component d)
        {
            var toggle = d as UIDynamicToggle;
            if (toggle != null && toggle.toggle != null) return BoolNode(toggle.toggle.isOn);
            var slider = d as UIDynamicSlider;
            if (slider != null && slider.slider != null) return FloatNode(slider.slider.value);
            var textField = d as UIDynamicTextField;
            if (textField != null) return StrNode(textField.text);
            // A plugin's popup. Its label can be blank (a plugin may leave the caption
            // empty), so its current value is often the only thing that tells two of them apart.
            var dynPopup = d as UIDynamicPopup;
            if (dynPopup != null && dynPopup.popup != null) return StrNode(dynPopup.popup.currentValue);
            var plainToggle = d as UnityEngine.UI.Toggle;
            if (plainToggle != null) return BoolNode(plainToggle.isOn);
            var plainSlider = d as UnityEngine.UI.Slider;
            if (plainSlider != null) return FloatNode(plainSlider.value);
            var plainInput = d as UnityEngine.UI.InputField;
            if (plainInput != null) return StrNode(plainInput.text);
            var plainPopup = d as UIPopup;
            if (plainPopup != null) return StrNode(plainPopup.currentValue);
            return null;
        }

        JSONNode UiRow(Component d, string label, List<WidgetOwnerCandidate> ownerCandidates,
                       UiPlaces places = null)
        {
            var n = new JSONClass();
            // `GetInstanceID()` is what makes the ref self-invalidating for free: when VaM rebuilds
            // a panel the old widget dies and the id stops resolving, so a stale ref fails loudly
            // instead of silently landing on whatever now occupies that slot (the label re-check
            // in ValidateUiActionTarget covers what this alone does not).
            n["ref"] = "ui_" + d.GetInstanceID();
            n["type"] = d.GetType().Name;
            n["label"] = label;
            string context = UiContextOf(d);
            if (context != null) n["context"] = context;
            string row = UiRowOf(d);
            if (row != null) n["row"] = row;
            n["interactable"].AsBool = UiInteractable(d);
            n["active"].AsBool = d.gameObject.activeInHierarchy;
            JSONNode value = UiValueOf(d);
            if (value != null) n["value"] = value;
            string display = PopupDisplayOf(d);
            if (display != null && display != PopupValueOf(d)) n["display"] = display;

            Atom ownerAtom;
            JSONStorable ownerStorable;
            bool hasOwner = TryResolveWidgetOwner(d, ownerCandidates, out ownerAtom, out ownerStorable);
            if (hasOwner)
            {
                var owner = new JSONClass();
                owner["scope"] = ScopeOfAtom(ownerAtom);
                owner["atom"] = ownerAtom.uid ?? "";
                owner["storable"] = ownerStorable.storeId ?? "";
                n["owner"] = owner;
            }
            n["prefer"] = WidgetPrefer(label, hasOwner ? ownerStorable : null);
            // A plain row's place and its atom, so two identical captions are told apart. UIDynamic
            // rows may have `owner` instead.
            if (!(d is UIDynamic))
            {
                n["hierarchy"] = (places ?? new UiPlaces()).Shown(d);
                string host = HostAtomUid(d);
                if (host != null) n["hostAtom"] = host;
            }
            return n;
        }

        /// <summary>Every ACTIVE, non-blank UI.Text that is not a listed widget's own
        /// caption. "Own caption" is by IDENTITY: any Text under a listed widget
        /// (found both ways -- the components below it, and the Text's own ancestry) plus the one a
        /// widget reads from outside itself. A Text under an unrecognised UIDynamic is a row.
        /// Inactive ones are counted in `inactiveTexts`, apart from widgets.</summary>
        static List<UnityEngine.UI.Text> ActiveUiTexts(List<Component> widgets, out int inactiveTexts)
        {
            inactiveTexts = 0;
            var captions = new HashSet<UnityEngine.UI.Text>();
            var widgetPlaces = new HashSet<Transform>();
            foreach (var w in widgets)
            {
                widgetPlaces.Add(w.transform);
                foreach (var t in w.GetComponentsInChildren<UnityEngine.UI.Text>()) captions.Add(t);
                UnityEngine.UI.Text outside = UiOutsideCaptionOf(w);
                if (outside != null) captions.Add(outside);
            }
            var found = new List<UnityEngine.UI.Text>();
            foreach (var t in Resources.FindObjectsOfTypeAll<UnityEngine.UI.Text>())
            {
                if (t == null || captions.Contains(t)) continue;
                if (!t.gameObject.activeInHierarchy) { inactiveTexts++; continue; }
                if (string.IsNullOrEmpty(t.text) || t.text.Trim().Length == 0) continue;
                if (UnderAny(t.transform, widgetPlaces)) continue;
                found.Add(t);
            }
            return found;
        }

        static bool UnderAny(Transform t, HashSet<Transform> places)
        {
            for (int depth = 0; t != null && depth < 256; depth++, t = t.parent)
                if (places.Contains(t)) return true;
            return false;
        }

        /// <summary>`matches` in transform order -- each one's sibling-index path from
        /// its root, compared element by element (a parent's path is a prefix of its child's, so it
        /// sorts first). Stable: equal paths keep their scan order.</summary>
        static List<KeyValuePair<Component, string>> InTransformOrder(
            List<KeyValuePair<Component, string>> matches)
        {
            var keyed = new List<KeyValuePair<List<int>, int>>();
            for (int i = 0; i < matches.Count; i++)
            {
                var path = new List<int>();
                Transform root = null;
                for (Transform t = matches[i].Key.transform; t != null && path.Count < 256; t = t.parent)
                {
                    path.Add(t.GetSiblingIndex());
                    root = t;
                }
                path.Reverse();
                // A root's sibling index is unique only within its scene (a
                // DontDestroyOnLoad root shares 0 with the main scene's), so the root's identity
                // breaks the tie before its children are compared.
                path.Insert(1, root != null ? root.GetInstanceID() : 0);
                keyed.Add(new KeyValuePair<List<int>, int>(path, i));
            }
            keyed.Sort((a, b) =>
            {
                int n = Math.Min(a.Key.Count, b.Key.Count);
                for (int k = 0; k < n; k++)
                    if (a.Key[k] != b.Key[k]) return a.Key[k].CompareTo(b.Key[k]);
                if (a.Key.Count != b.Key.Count) return a.Key.Count.CompareTo(b.Key.Count);
                return a.Value.CompareTo(b.Value);
            });
            var ordered = new List<KeyValuePair<Component, string>>(matches.Count);
            foreach (var k in keyed) ordered.Add(matches[k.Value]);
            return ordered;
        }

        /// <summary>A read-only Text row -- no ref (nothing to click). `text` is
        /// plugin-supplied: the hub scans it as prose (stripped, capped, flagged).</summary>
        JSONNode UiTextRow(UnityEngine.UI.Text t, List<WidgetOwnerCandidate> ownerCandidates,
                           UiPlaces places, string filter)
        {
            var n = new JSONClass();
            n["type"] = "Text";
            // Cut here, at the hub's prose cap, saying how long it was and when the
            // keyword matched only in the cut part -- a match the agent could not otherwise see.
            string text = t.text;
            if (text.Length > UiTextMaxLen)
            {
                string shown = text.Substring(0, UiTextMaxLen);
                n["text"] = shown;
                n["textLength"].AsInt = text.Length;
                if (filter != null && shown.ToLowerInvariant().IndexOf(filter) < 0)
                    n["matchAfterCut"].AsBool = true;
            }
            else n["text"] = text;
            n["hierarchy"] = places.Shown(t);
            string host = HostAtomUid(t);
            if (host != null) n["hostAtom"] = host;
            Atom ownerAtom;
            JSONStorable ownerStorable;
            if (TryResolveWidgetOwner(t, ownerCandidates, out ownerAtom, out ownerStorable))
            {
                var owner = new JSONClass();
                owner["scope"] = ScopeOfAtom(ownerAtom);
                owner["atom"] = ownerAtom.uid ?? "";
                owner["storable"] = ownerStorable.storeId ?? "";
                n["owner"] = owner;
            }
            return n;
        }

        /// <summary>A Text row's text is cut at this many characters -- the hub's
        /// prose cap (untrusted_text.PROSE_MAX_LEN, pinned by a test).</summary>
        internal const int UiTextMaxLen = 1024;

        /// <summary>How many named ancestors `hierarchy` names between the row's own
        /// GameObject and the root canvas (enough for a plugin's value Texts).</summary>
        internal const int UiHierarchyAncestors = 4;

        /// <summary>The row's place -- the root canvas (the TOPMOST ancestor carrying a
        /// Canvas), up to <see cref="UiHierarchyAncestors"/> nearest NAMED ancestors below it, then
        /// the row's own GameObject NAME (never its label), joined with '/'. A name shared with a
        /// sibling gets '#' + its sibling index (`Row(Clone)#3`), so cloned rows never collide.
        /// Unnamed ancestors are skipped; named ones left out between the canvas and the four are
        /// marked "..."; with no canvas the named ancestors stand alone.</summary>
        internal static string UiHierarchy(Component c) { return new UiPlaces().Shown(c); }

        /// <summary>The places of one `ui tree` call, computed once each: a parent's child-name
        /// counts are read ONCE, not once per row (an N-row grid would otherwise cost O(N^2)
        /// native name reads on the main thread), and a row's place is not recomputed for its row
        /// after the filter used it. <see cref="Full"/> -- the canvas and EVERY named ancestor below
        /// it -- is what the `hierarchy` filter matches, so a deep row of the named panel is found
        /// although its shown form is capped.</summary>
        internal sealed class UiPlaces
        {
            readonly Dictionary<Transform, Dictionary<string, int>> _names =
                new Dictionary<Transform, Dictionary<string, int>>();
            readonly Dictionary<Component, string[]> _places = new Dictionary<Component, string[]>();

            public string Shown(Component c) { return Of(c)[0]; }
            public string Full(Component c) { return Of(c)[1]; }

            string[] Of(Component c)
            {
                string[] place;
                if (_places.TryGetValue(c, out place)) return place;
                Transform own = c.transform;
                var chain = new List<Transform>();
                for (Transform p = own.parent; p != null && chain.Count < 256; p = p.parent) chain.Add(p);
                Transform canvas = null;
                foreach (Transform p in chain)
                    if (p.GetComponent<Canvas>() != null) canvas = p;   // the last one is the root
                var named = new List<string>();   // nearest first, below the canvas
                foreach (Transform p in chain)
                {
                    if (p == canvas) break;
                    string seg = Segment(p, false);
                    if (seg != null) named.Add(seg);
                }
                string self = Segment(own, true);
                string top = canvas != null ? Segment(canvas, true) : null;

                var shown = new List<string>();
                if (top != null) shown.Add(top);
                int keep = Math.Min(named.Count, UiHierarchyAncestors);
                if (named.Count > keep) shown.Add("...");
                for (int k = keep - 1; k >= 0; k--) shown.Add(named[k]);
                shown.Add(self);

                var full = new List<string>();
                if (top != null) full.Add(top);
                for (int k = named.Count - 1; k >= 0; k--) full.Add(named[k]);
                full.Add(self);

                place = new[] { string.Join("/", shown.ToArray()), string.Join("/", full.ToArray()) };
                _places[c] = place;
                return place;
            }

            /// <summary>One segment: the GameObject's name, '#' + sibling index when a sibling
            /// shares it. An unnamed one is null (skipped), or "(unnamed)" where it must appear (the
            /// row itself, the canvas).</summary>
            string Segment(Transform t, bool required)
            {
                string name = t.gameObject.name;
                if (string.IsNullOrEmpty(name)) return required ? "(unnamed)" : null;
                Transform parent = t.parent;
                if (parent != null)
                {
                    Dictionary<string, int> counts;
                    if (!_names.TryGetValue(parent, out counts))
                    {
                        counts = new Dictionary<string, int>();
                        for (int i = 0; i < parent.childCount; i++)
                        {
                            string n = parent.GetChild(i).gameObject.name ?? "";
                            int have;
                            counts.TryGetValue(n, out have);
                            counts[n] = have + 1;
                        }
                        _names[parent] = counts;
                    }
                    int same;
                    if (counts.TryGetValue(name, out same) && same > 1) name += "#" + t.GetSiblingIndex();
                }
                return name;
            }
        }

        /// <summary>Whether a row passes `ui tree`'s owner filter: its plugin owner resolves against
        /// the narrowed candidates, OR it is a plain row with no
        /// plugin owner whose hostAtom is the `atom` asked for. A plain row has no storable, so a
        /// `storable` filter (or a scope other than 'atom') still needs a plugin owner.</summary>
        bool InOwnerFilter(Component c, List<WidgetOwnerCandidate> ownerCandidates,
            string wantScope, string wantAtom, string wantStorable)
        {
            Atom ownerAtom;
            JSONStorable ownerStorable;
            if (TryResolveWidgetOwner(c, ownerCandidates, out ownerAtom, out ownerStorable)) return true;
            if (string.IsNullOrEmpty(wantAtom) || !string.IsNullOrEmpty(wantStorable)) return false;
            if (!string.IsNullOrEmpty(wantScope) && wantScope != "atom") return false;
            return HostAtomUid(c) == wantAtom;
        }

        /// <summary>The uid of the atom up the row's parent chain (a plugin may build
        /// its canvas under its own atom), or null. NOT `owner`: that stays the plugin owner.</summary>
        internal static string HostAtomUid(Component c)
        {
            Atom a = c.GetComponentInParent<Atom>();
            return a != null ? a.uid : null;
        }

        // Test-only seam: when a widget has an entry here, it is used as-is instead of running the
        // real customUI-ancestry walk below. Null for every widget in production and in every test
        // that does not explicitly call T_SetWidgetOwner -- the walk always runs for real otherwise,
        // and it is what the ancestry test in UiTreeTests.cs proves on its own.
        Dictionary<Component, KeyValuePair<Atom, JSONStorable>> _widgetOwnerOverride = null;

        /// <summary>One plugin panel's `customUI` root plus the atom/storable it belongs to -- the
        /// per-call snapshot <see cref="CollectWidgetOwnerCandidates"/> builds ONCE, so a widget's
        /// owner is found by walking THIS short list rather than re-sweeping the whole plugin-manager
        /// graph for every row.</summary>
        sealed class WidgetOwnerCandidate
        {
            public Transform CustomUI;
            public Atom Atom;
            public JSONStorable Storable;
            // The controller VaM itself opens/closes this panel through (OpenUI/CloseUI, wired by
            // MVRPluginManager.CreateScriptController to the list's Open button and the panel's
            // Close button) -- kept so `activate`/`close` wrap VaM's call instead of poking SetActive.
            public MVRScriptController Controller;
        }

        /// <summary>
        /// Every plugin panel currently reachable, as a flat list of <see cref="WidgetOwnerCandidate"/>.
        /// Walks every <see cref="MVRScriptController"/> reachable via the same <see cref="PluginsOf"/>
        /// sweep the manifest scan uses. It runs once per `ui tree` call rather than per row, since
        /// the plugin-manager graph does not change mid-call and `Resources.FindObjectsOfTypeAll` is
        /// the expensive call. A controller whose `script.containingAtom` is null (a
        /// prefab/template copy -- the same reject <see cref="Consider"/> applies) is skipped, not
        /// collected.
        /// </summary>
        static List<WidgetOwnerCandidate> CollectWidgetOwnerCandidates()
        {
            var candidates = new List<WidgetOwnerCandidate>();
            foreach (var pm in Resources.FindObjectsOfTypeAll<MVRPluginManager>())
            {
                if (pm == null) continue;
                foreach (var mp in PluginsOf(pm))
                {
                    if (mp.scriptControllers == null) continue;
                    foreach (MVRScriptController ctl in mp.scriptControllers)
                    {
                        if (ctl == null || ctl.script == null || ctl.customUI == null) continue;
                        var ownerAtom = ctl.script.containingAtom;
                        if (ownerAtom == null) continue;   // same "prefab/unwired" reject as Consider()
                        candidates.Add(new WidgetOwnerCandidate
                        {
                            CustomUI = ctl.customUI,
                            Atom = ownerAtom,
                            Storable = ctl.script,
                            Controller = ctl,
                        });
                    }
                }
            }
            return candidates;
        }

        /// <summary>
        /// The plugin, if any, whose custom UI panel a widget's transform lives under: the FIRST
        /// candidate in `ownerCandidates` whose `customUI` Transform is an ancestor of the widget's
        /// own transform -- the same relationship VaM itself builds when it parents a plugin's panel
        /// under its `customUI` root. A widget belongs to exactly one panel.
        /// </summary>
        bool TryResolveWidgetOwner(Component d, List<WidgetOwnerCandidate> ownerCandidates,
                                    out Atom atom, out JSONStorable storable)
        {
            if (_widgetOwnerOverride != null)
            {
                KeyValuePair<Atom, JSONStorable> ov;
                if (_widgetOwnerOverride.TryGetValue(d, out ov))
                {
                    atom = ov.Key;
                    storable = ov.Value;
                    return true;
                }
            }

            Transform widgetTransform = d.transform;
            foreach (var candidate in ownerCandidates)
            {
                if (!IsAncestorOf(candidate.CustomUI, widgetTransform)) continue;
                atom = candidate.Atom;
                storable = candidate.Storable;
                return true;
            }

            atom = null;
            storable = null;
            return false;
        }

        /// <summary>Walks `t`, then `t.parent`, `t.parent.parent`, ... looking for `ancestor` by
        /// REFERENCE. Includes `t` itself so a widget that IS a panel's customUI root still counts.</summary>
        static bool IsAncestorOf(Transform ancestor, Transform t)
        {
            for (var cur = t; cur != null; cur = cur.parent)
                if (ReferenceEquals(cur, ancestor)) return true;
            return false;
        }

        /// <summary>
        /// `prefer`: the model route inferred for a widget, honestly graded. VaM does not record
        /// which action a button was built from, so this MATCHES the widget's label against the
        /// owning storable's registered names rather than asserting one -- exact (ordinal,
        /// case-insensitive) beats fuzzy (contains/contained-in) beats "we don't know". A confident
        /// wrong guess is worse than an honest "none": "none" tells the caller to fall back to the
        /// widget click; a plausible wrong action name invites a call into the wrong function.
        /// </summary>
        static JSONNode WidgetPrefer(string label, JSONStorable storable)
        {
            var p = new JSONClass();
            p["storable"] = storable != null ? (storable.storeId ?? "") : "";
            if (storable == null)
            {
                p["confidence"] = "none";
                return p;
            }

            List<string> actionNames = storable.GetActionNames() ?? new List<string>();
            List<string> allNames = storable.GetAllParamAndActionNames() ?? new List<string>();

            // Actions are checked before the full param+action list on EACH pass: an action is
            // directly, deterministically callable (CallAction), while a bare param match is a
            // weaker "this name exists" signal -- so when a label matches both, the action route
            // is what gets reported.
            string match = FindExactNameMatch(label, actionNames);
            if (match != null) { p["action"] = match; p["confidence"] = "exact"; return p; }

            match = FindExactNameMatch(label, allNames);
            if (match != null) { p["param"] = match; p["confidence"] = "exact"; return p; }

            match = FindFuzzyNameMatch(label, actionNames);
            if (match != null) { p["action"] = match; p["confidence"] = "fuzzy"; return p; }

            match = FindFuzzyNameMatch(label, allNames);
            if (match != null) { p["param"] = match; p["confidence"] = "fuzzy"; return p; }

            p["confidence"] = "none";
            return p;
        }

        static string FindExactNameMatch(string label, List<string> names)
        {
            if (string.IsNullOrEmpty(label) || names == null) return null;
            foreach (var name in names)
                if (!string.IsNullOrEmpty(name)
                    && string.Equals(label, name, StringComparison.OrdinalIgnoreCase))
                    return name;
            return null;
        }

        //: The shortest needle a fuzzy match will consider. Containment in either direction with no
        //: minimum and no boundary would let the label "Set" match the param "Reset" and a one-character
        //: label "X" match "Export", and an agent following `prefer` could then fire the wrong action.
        //: Four is the shortest length at which a substring stops being noise in this vocabulary
        //: ("Set"/"Add"/"Off"/"X" are exactly the accidents).
        const int MinFuzzyMatchLength = 4;

        /// <summary>
        /// A fuzzy `prefer` candidate: one string contains the other, the CONTAINED (shorter) one is
        /// at least <see cref="MinFuzzyMatchLength"/> characters, AND it sits on a word boundary in
        /// the longer one. All three conditions, not just containment -- see
        /// <see cref="MinFuzzyMatchLength"/> for two false positives they stop.
        /// "fuzzy" is a HINT TO VERIFY, never a route to take on faith; only `exact` is offered as
        /// a route.
        /// </summary>
        static string FindFuzzyNameMatch(string label, List<string> names)
        {
            if (string.IsNullOrEmpty(label) || names == null) return null;
            string a = label.ToLowerInvariant();
            foreach (var name in names)
            {
                if (string.IsNullOrEmpty(name)) continue;
                string b = name.ToLowerInvariant();
                // The LOWERED strings drive the case-insensitive containment search; the
                // ORIGINAL-case strings are passed through too, purely so FuzzyContains can see a
                // camelCase transition at the boundary it finds -- see its own comment.
                if (FuzzyContains(a, b, label) || FuzzyContains(b, a, name)) return name;
            }
            return null;
        }

        /// <summary>`needle` occurs in `haystack`, is long enough to mean something, and starts and
        /// ends on a word boundary there -- so "reset" contains "set" as TEXT but not as a WORD, and
        /// is rejected. `haystack`/`needle` are already lower-invariant (the search is case-
        /// insensitive); `haystackOriginal` is the SAME string before lowering, same length and
        /// character positions, passed through only so <see cref="IsWordBoundary"/> can see a
        /// camelCase transition -- lowering erases exactly the signal that detects.
        ///
        /// camelCase is the dominant MVRScript action-naming style ("ResetPose", "SetOn"), so the
        /// boundary check must see a case transition: "Reset" matches "ResetPose", while "Set" does
        /// not match "Reset" (both look like a plain mid-word substring once lowered). The
        /// camelCase rule ADDS a boundary condition; it does not loosen the length and boundary
        /// conditions that stop `"Set"`/`"Reset"` and `"X"`/`"Export"`.</summary>
        static bool FuzzyContains(string haystack, string needle, string haystackOriginal)
        {
            if (needle.Length < MinFuzzyMatchLength || needle.Length > haystack.Length) return false;
            for (int i = haystack.IndexOf(needle, StringComparison.Ordinal); i >= 0;
                 i = haystack.IndexOf(needle, i + 1, StringComparison.Ordinal))
            {
                if (IsWordBoundary(haystackOriginal, i - 1) && IsWordBoundary(haystackOriginal, i + needle.Length))
                    return true;
            }
            return false;
        }

        /// <summary>Whether position `i` in `s` is off the end, a non-alphanumeric character, or a
        /// camelCase transition touching `i` (`s[i-1]` lower and `s[i]` upper, e.g. the boundary
        /// inside "ResetPose" right before "Pose"; or `s[i]` lower and `s[i+1]` upper, the same
        /// boundary seen from the "Reset" side). Off the end counts: a needle at the very start or end
        /// of the haystack IS on a boundary. `s` must be the ORIGINAL-case string -- lowering it first
        /// would erase the case transition this checks for.</summary>
        static bool IsWordBoundary(string s, int i)
        {
            if (i < 0 || i >= s.Length) return true;
            if (!char.IsLetterOrDigit(s[i])) return true;
            if (i > 0 && char.IsLower(s[i - 1]) && char.IsUpper(s[i])) return true;
            if (i + 1 < s.Length && char.IsLower(s[i]) && char.IsUpper(s[i + 1])) return true;
            return false;
        }

        // --- `ui click`: the safety core of the `ui` op -------------------------------------------

        /// <summary>Is this widget one of VaM's security controls (or the terms-of-use acceptance,
        /// which stays the user's)? Public fields of UserPreferences are compared BY REFERENCE, so
        /// a label, a translation or a rebuilt panel cannot dodge that. Toggles are also recognised
        /// by place (under the Security tab) and by name ("network"), because the network-access
        /// toggles are private fields with no public handle. Plain Toggles go through here too.
        /// False with `unknown` set when it cannot be told: VaM's preferences, which hold the
        /// controls to compare with, are not loaded yet.</summary>
        static bool IsVamSecurityControl(Component widget, out bool unknown)
        {
            unknown = false;
            if (widget == null) return false;
            // A UIDynamicToggle's control, or a plain Toggle itself.
            var dyn = widget as UIDynamicToggle;
            UnityEngine.UI.Toggle t = dyn != null ? dyn.toggle : widget as UnityEngine.UI.Toggle;
            // By place and by name, through public Unity API, BEFORE anything needs the
            // preferences singleton.
            if (t != null && (IsInSecurityTab(t) || IsNetworkAccessToggleByName(widget, t)))
                return true;
            var btn = widget as UnityEngine.UI.Button;
            var dynBtn = widget as UIDynamicButton;
            if (dynBtn != null) btn = dynBtn.button;
            // VaM creates the preferences as it starts.
            UserPreferences p = UserPreferences.singleton;
            if (p == null)
            {
                unknown = t != null || btn != null;
                return false;
            }
            // The terms-and-settings "accepted" button: accepting VaM's terms stays the user's.
            if (btn != null && p.termsAndSettingsAcceptedButton != null
                && ReferenceEquals(btn, p.termsAndSettingsAcceptedButton))
                return true;
            if (t == null) return false;
            UnityEngine.UI.Toggle[] security =
            {
                p.enableWebBrowserToggle, p.enableWebBrowserToggleAlt,
                p.allowNonWhitelistDomainsToggle, p.allowNonWhitelistDomainsToggleAlt,
                p.allowNonWhitelistDomainsToggleAlt2, p.allowNonWhitelistDomainsToggleAlt3,
                p.enableWebBrowserProfileToggle, p.enableWebBrowserProfileToggleAlt,
                p.enableWebMiscToggle, p.enableWebMiscToggleAlt,
                p.enableHubToggle, p.enableHubToggleAlt,
                p.enableHubDownloaderToggle, p.enableHubDownloaderToggleAlt,
                p.enablePluginsToggle, p.enablePluginsToggleAlt,
                p.alwaysAllowPluginsDownloadedFromHubToggle,
                p.alwaysAllowPluginsDownloadedFromHubToggleAlt,
                // The terms of use stay the user's own act.
                p.termsOfUseAcceptedToggle,
            };
            for (int i = 0; i < security.Length; i++)
                if (security[i] != null && ReferenceEquals(security[i], t)) return true;
            return false;
        }

        /// <summary>In VaM 1.x's Preferences > Security tab every security toggle sits under
        /// the tab panel "TabSecurity#13/Panel" -- the plugin network-access toggle
        /// ("AlwaysPluginsNetworkAccessToggle", one copy, no Alt), the Hub, the downloader, the
        /// browser and the plugin switches. A toggle with an ANCESTOR whose object name starts with
        /// "TabSecurity" is a VaM security control. The sub-tab selector ("Security", object
        /// "TabSecurity#12") has no such ancestor (its own name does not count), so it stays
        /// settable: it only switches the tab.</summary>
        static bool IsInSecurityTab(UnityEngine.UI.Toggle t)
        {
            Transform up = t.transform.parent;
            for (int depth = 0; up != null && depth < 64; depth++, up = up.parent)
            {
                string n = up.gameObject.name;
                if (n != null && n.StartsWith("TabSecurity", StringComparison.Ordinal)) return true;
            }
            return false;
        }

        /// <summary>VaM's plugin network-access toggles (allowPluginsNetworkAccessToggle and its Alt)
        /// are PRIVATE fields of UserPreferences (only UserPreferences.InitUI reads them, wiring
        /// their listeners to the private setter), so there is no public handle to
        /// compare by reference, and reflection is not used. They are
        /// recognised by NAME instead, through public Unity API only: the toggle's own GameObject
        /// name, its parent's, the label VaM or a tree row gives it, and the text of its own child
        /// Text components. Any of them containing "network" (ignoring case) marks it. This errs
        /// toward refusing: a toggle labelled "Network" in a plugin's UI is refused too, and the
        /// user clicks that one themselves.</summary>
        static bool IsNetworkAccessToggleByName(Component widget, UnityEngine.UI.Toggle t)
        {
            if (t == null) return false;
            if (NamesNetwork(UiLabelOf(widget))) return true;
            if (NamesNetwork(t.name) || NamesNetwork(t.gameObject.name)) return true;
            Transform parent = t.transform.parent;
            if (parent != null && NamesNetwork(parent.gameObject.name)) return true;
            UnityEngine.UI.Text[] texts = t.GetComponentsInChildren<UnityEngine.UI.Text>(true);
            for (int i = 0; texts != null && i < texts.Length; i++)
                if (texts[i] != null && NamesNetwork(texts[i].text)) return true;
            return false;
        }

        static bool NamesNetwork(string s)
        {
            return !string.IsNullOrEmpty(s)
                && s.IndexOf("network", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        /// <summary>The current value of a popup (a plugin's UIDynamicPopup or VaM's own
        /// UIPopup), or null for anything else.</summary>
        static string PopupValueOf(Component d)
        {
            UIPopup p = PopupOf(d);
            return p == null ? null : p.currentValue;
        }

        /// <summary>The text a popup DISPLAYS for its current value --
        /// displayPopupValues at the value's index in popupValues -- or null when it shows the raw
        /// value (or is not a popup).</summary>
        static string PopupDisplayOf(Component d)
        {
            UIPopup p = PopupOf(d);
            if (p == null) return null;
            string[] values = p.popupValues, shown = p.displayPopupValues;
            if (values == null || shown == null) return null;
            int i = Array.IndexOf(values, p.currentValue);
            return i >= 0 && i < shown.Length ? shown[i] : null;
        }

        /// <summary>The words an unlabelled dropdown's guards read for a CHOICE: its raw value, plus
        /// the text the list shows for it when that differs (displayPopupValues).</summary>
        static string PopupChoiceText(Component d, string choice)
        {
            UIPopup p = PopupOf(d);
            if (p == null || p.popupValues == null || p.displayPopupValues == null) return choice;
            int i = Array.IndexOf(p.popupValues, choice);
            string shown = i >= 0 && i < p.displayPopupValues.Length ? p.displayPopupValues[i] : null;
            return string.IsNullOrEmpty(shown) || shown == choice ? choice : choice + " (\"" + shown + "\")";
        }

        /// <summary>The first output-state audio pattern named by the choice being made,
        /// the popup's current value, or ANY of its choices (raw or displayed). Null when none.</summary>
        static string PopupAudioStateMatch(UIPopup p, string choiceText)
        {
            string m = UiAudioStateMatch(choiceText);
            if (m != null || p == null) return m;
            m = UiAudioStateMatch(p.currentValue);
            if (m != null) return m;
            foreach (string[] list in new[] { p.popupValues, p.displayPopupValues })
            {
                if (list == null) continue;
                foreach (string s in list)
                {
                    m = UiAudioStateMatch(s);
                    if (m != null) return m;
                }
            }
            return null;
        }

        static UIPopup PopupOf(Component d)
        {
            var dyn = d as UIDynamicPopup;
            if (dyn != null) return dyn.popup;
            return d as UIPopup;
        }

        /// <summary>The form a label is COMPARED in -- "\r\n" and a lone "\r"
        /// become "\n" (some plugins' labels hold "\r\n", a client sends "\n"). Rich-text
        /// tags stay: a tag-only difference is a different label, so two distinct buttons never
        /// merge.</summary>
        internal static string UiLabelKey(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            return s.Replace("\r\n", "\n").Replace("\r", "\n");
        }

        /// <summary>The words every label mismatch starts with: both texts, as given.</summary>
        internal static string LabelDiffers(string expected, string now)
        {
            return "label differs: recorded '" + (expected ?? "") + "', now '" + (now ?? "") + "'";
        }

        /// <summary>
        /// Guards shared by every `ui` ACTION mode (`click`, `set`): resolve the ref, confirm its
        /// label still matches what the caller recorded (the recycled-object guard), refuse VaM's
        /// own security switches and, when asked, audio output controls, confirm it is currently
        /// interactable, and confirm no modal is blocking input. `set` goes through the SAME chain
        /// as `click` rather than a second copy that could drift from it -- a widget a caller
        /// cannot click for one of these reasons cannot be set for the same reason either.
        ///
        /// Returns null with `widget` set to the resolved widget when every guard passes;
        /// otherwise the Err node to return as-is, with `widget` left null. `verb` names the
        /// mode in the refusal text only ("click"/"set") -- every substring a caller-facing test
        /// depends on (stale_ref/"rebuilt", "recycled", "interactable", "modal") is mode-independent.
        /// </summary>
        JSONNode ValidateUiActionTarget(string verb, string refId, string expectedLabel, bool blockAudio,
                                        out Component widget, string expectedPopupValue = null,
                                        string expectedRow = null, bool requireAudio = false)
        {
            widget = null;
            if (string.IsNullOrEmpty(refId))
                return Err("bad_request", "'ref' is required (from vam_core_ui_tree)");
            // An UNLABELLED POPUP may be re-checked by its current VALUE instead -- for
            // opening/closing its list (`ui click open`, which chooses nothing) and for `ui set`
            // (whose own guards then read the CHOICE, see UiSet). The value does
            // the label's job in guard 2 -- a pooled row now showing a different dropdown no longer
            // matches. What the later guards add for a popup is LIMITED, and said plainly:
            // the security check covers toggles and the terms-accepted button, never a popup; the
            // audio check has no label to match; and UiInteractable is true for every popup -- so
            // UiOpenPopup checks the popup's own topButton, and the open-file-dialog check is the
            // one later guard that bites. An EMPTY value is no re-check at all ("" == "" proves
            // nothing), so it falls through to the refusal. Anything else unlabelled keeps that
            // refusal too.
            bool popupRechecked = false;
            Component recheckedWidget = null;
            // An unlabelled POPUP may instead be re-checked by its ROW (see UiRowOf), which
            // works when its value is empty. A `current`/`value` given alongside is re-checked too.
            if (string.IsNullOrEmpty(expectedLabel) && !string.IsNullOrEmpty(expectedRow))
            {
                Component candidate = ResolveUiRef(refId);
                if (candidate == null)
                    return Err("stale_ref",
                        "ref '" + refId + "' (row '" + expectedRow + "') no longer "
                        + "resolves -- the panel was rebuilt or closed; re-read the tree (nothing was "
                        + "changed)");
                if (PopupOf(candidate) != null && string.IsNullOrEmpty(UiLabelOf(candidate)))
                {
                    string nowRow = UiRowOf(candidate);
                    if (nowRow != expectedRow)
                        return Err("stale_ref",
                            "ref '" + refId + "' is an unlabelled popup now in row '"
                            + (nowRow ?? "(none)") + "', not the recorded '" + expectedRow + "' -- "
                            + "the row was recycled or rebuilt; re-read the tree (nothing was "
                            + "changed)");
                    // Row AND value is strictly stronger than row alone (a pooled popup
                    // rebound in place under an unchanged anchor keeps its row, not its value). So
                    // a dropdown that SHOWS a value must have it given too; `row` alone is for the
                    // empty one, which is what it exists for.
                    string shownValue = PopupValueOf(candidate) ?? "";
                    if (expectedPopupValue == null && shownValue.Length > 0)
                        return Err("bad_request",
                            "ref '" + refId + "' (row '" + expectedRow + "') shows '"
                            + shownValue + "' -- pass that value as '"
                            + (verb == "set" ? "current" : "value") + "' too; a row alone is "
                            + "accepted only for an EMPTY dropdown (nothing was changed)");
                    if (expectedPopupValue != null)
                    {
                        string nowValue = shownValue;
                        if (nowValue != expectedPopupValue)
                            return Err("stale_ref",
                                "ref '" + refId + "' (row '" + expectedRow
                                + "') now shows '" + nowValue + "', not the recorded '"
                                + expectedPopupValue + "' -- re-read the tree (nothing was changed)");
                    }
                    expectedLabel = "";
                    popupRechecked = true;
                    recheckedWidget = candidate;
                }
            }
            if (!popupRechecked && string.IsNullOrEmpty(expectedLabel)
                && !string.IsNullOrEmpty(expectedPopupValue))
            {
                Component candidate = ResolveUiRef(refId);
                if (candidate != null && PopupOf(candidate) != null
                    && string.IsNullOrEmpty(UiLabelOf(candidate)))
                {
                    string nowValue = PopupValueOf(candidate) ?? "";
                    if (nowValue != expectedPopupValue)
                        return Err("stale_ref",
                            "ref '" + refId + "' is an unlabelled popup now showing '"
                            + nowValue + "', not the recorded '" + expectedPopupValue + "' -- the row "
                            + "was recycled or its value changed; re-read the tree (nothing was "
                            + "changed)");
                    expectedLabel = UiLabelOf(candidate) ?? "";
                    popupRechecked = true;
                    recheckedWidget = candidate;
                }
            }
            if (!popupRechecked && string.IsNullOrEmpty(expectedLabel))
            {
                // A widget whose label really is empty (a plugin's grid may put the label in a
                // separate text cell) is still refused, fail closed, because all three label-keyed
                // guards below -- recycling, destructive, audio -- would pass "" for anything. But
                // "'label' is required" cannot be satisfied by a caller who passed exactly what the
                // tree reported, so name the real cause and the route that does work.
                Component unlabelled = ResolveUiRef(refId);
                if (unlabelled != null && string.IsNullOrEmpty(UiLabelOf(unlabelled)))
                {
                    Atom ownerAtom;
                    JSONStorable ownerStorable;
                    string route = TryResolveWidgetOwner(unlabelled, CollectWidgetOwnerCandidates(),
                                                         out ownerAtom, out ownerStorable)
                        ? "drive its param with vam_core_set_param (scope '" + ScopeOfAtom(ownerAtom)
                          + "', atom '" + (ownerAtom.uid ?? "") + "', storable '"
                          + (ownerStorable.storeId ?? "") + "'; vam_core_describe_atom lists its params)"
                        : "drive the owning param with vam_core_set_param instead";
                    return Err("bad_request",
                        "ref '" + refId + "' is a " + unlabelled.GetType().Name
                        + " with no label, so the recycled-widget, destructive and audio guards have "
                        + "nothing to check and it was NOT changed -- " + route);
                }
                return Err("bad_request",
                    "'label' is required -- the label recorded alongside the ref "
                    + "when the tree was read, so a recycled widget can be told apart from the one "
                    + "the caller meant");
            }

            // Guard 1: the ref itself, looked up in the same active-only scan `ui tree` lists from
            // (ActiveUiWidgets) -- if VaM rebuilt the panel, the old widget is gone (or merely
            // inactive, e.g. the panel closed) and the id stops resolving. Either way the
            // caller's ref is stale and re-reading the tree is the only honest next step.
            // The value re-check above already resolved this ref in this frame;
            // reuse it rather than scanning every widget a second time.
            Component resolved = recheckedWidget ?? ResolveUiRef(refId);
            if (resolved == null)
                return Err("stale_ref",
                    "ref '" + refId + "' no longer resolves -- the panel was "
                    + "rebuilt; re-read the tree and " + verb + " the fresh ref");

            // VaM's own SECURITY switches are human-only, whatever the label.
            bool unknown;
            if (IsVamSecurityControl(resolved, out unknown))
                return Err("permission_denied",
                    "'" + UiLabelOf(resolved) + "' is one of VaM's security "
                    + "settings (plugins, Hub, web access), which the UI tools never change; it "
                    + "was NOT changed. Changing one is the user's own act in VaM's preferences; "
                    + "vam_core_security_pref reads them.");
            if (unknown)
                return Err("indeterminate",
                    "VaM's preferences are not loaded yet, so it can't be told whether '"
                    + UiLabelOf(resolved) + "' is one of VaM's security settings; nothing was "
                    + "pressed. Retry once VaM has finished starting");

            // Guard 2: THE SAFETY CORE. VaM pools and recycles UI objects -- a virtualised list
            // reuses one GameObject to display a different row as it scrolls -- so the instance id
            // can resolve PERFECTLY while the widget now means something else entirely. Re-reading
            // the widget's CURRENT label and comparing it against the one the caller recorded is the
            // only thing standing between "click Delete Alice" and "click Delete Bob" with every
            // other check green.
            // After a value re-check this would compare the widget's label with itself (same object,
            // same frame); the value comparison above was the identity check there.
            string currentLabel = UiLabelOf(resolved);
            if (!popupRechecked && !string.Equals(UiLabelKey(currentLabel), UiLabelKey(expectedLabel),
                                                  StringComparison.Ordinal))
            {
                // NAME THE RIGHT CAUSE. A TEXT FIELD'S LABEL IS ITS CONTENT (`UiLabelOf` returns
                // `textField.text`), so ANY edit changes it -- including a SUCCESSFUL `ui set`
                // through this very op. Reporting that as "recycled by a virtualised list" would be
                // a confident, false diagnosis of something the caller just did themselves, and
                // would send them hunting a pooling bug that is not there (set a field, then set it
                // again, is the ordinary workflow that hits it).
                if (resolved is UIDynamicTextField)
                    return Err("stale_ref",
                        "ref '" + refId + "': " + LabelDiffers(expectedLabel, currentLabel)
                        + ". This is a TEXT FIELD, whose "
                        + "label IS its content -- so any edit changes it, including a successful "
                        + "set through this op. Your own write almost certainly invalidated this "
                        + "ref; that is expected, not a fault. Re-read the tree for a fresh ref, or "
                        + "drive the owning param with vam_core_set_param, which does not depend on what the "
                        + "field displays");
                // The label differs -- say so with both texts. It may be the widget's
                // own text changing (a counter, a status) as much as a pooled row, so name both.
                return Err("stale_ref",
                    "ref '" + refId + "': " + LabelDiffers(expectedLabel, currentLabel)
                    + " -- the widget's text changed, or a virtualised list reused this object for "
                    + "another row; re-read the tree and " + verb + " the fresh ref");
            }

            // Guard: audio OUTPUT state (mute, volume, device) is set only through
            // vam_core_audio_output, because the user's MCP client gates that one tool. A click or
            // set whose LABEL names output state is refused here, and `confirm` never satisfies it
            // (unlike the destructive gate). It is a label check (an unlabelled dropdown is judged
            // by its choices or row, below): a control worded differently ("Silence", an icon)
            // is not caught.
            // It runs only when the caller sends `blockAudioOutput: true` (the wire name). The hub
            // sends it with every guarded vam_core_ui_click and vam_core_ui_set; a caller that
            // talks to the bridge directly (scripts/ui_live.py) and does not send it gets no audio
            // check. The bridge repeats the hub's check because it sees what the hub cannot: the
            // widget's real label and an unlabelled dropdown's choices.
            // The word list matches the hub's (`_UI_AUDIO_STATE_LABEL_PATTERNS` in core_tools.py),
            // pinned against the Python source by UiAudioLabelPatternPinTests.cs. Placed
            // after guard 2 on purpose: `expectedLabel` is only trustworthy once it is proven to
            // match the widget's CURRENT label, so a caller cannot dodge this by lying about it.
            // Playing a sound is not gated.
            //
            // vam_core_audio_output's click and ui modes send the INVERSE, requireAudioOutput: the
            // control must BE sound, judged on its REAL label (re-checked against the widget
            // above), so no decoy argument can launder an ordinary control
            // through the audio tool. An unlabelled dropdown is judged by its choices or its row
            // (UiSet, and UiClick for `open`).
            if (requireAudio && !string.IsNullOrEmpty(expectedLabel)
                && UiAudioStateMatch(expectedLabel) == null)
                return UiNotSoundErr(verb, expectedLabel);
            string audioMatch = blockAudio ? UiAudioStateMatch(expectedLabel) : null;
            if (audioMatch != null)
                return Err("permission_denied",
                    "'" + expectedLabel + "' looks like it controls audio OUTPUT "
                    + "STATE (matched '" + audioMatch + "': mute/volume/device). Output state "
                    + "changes only through vam_core_audio_output, so the user's client can gate it: "
                    + "use its mode '" + (verb == "click" ? "click" : "ui") + "' with the "
                    + "same arguments. Nothing was changed.");

            // Guard 3: `interactable`, checked EXPLICITLY. Unity's Button.onClick.Invoke() fires
            // regardless of `interactable` -- that check lives in the event system (it never raises
            // the pointer event on a disabled control), not on the event itself. A greyed-out control
            // is one the plugin has declared invalid in this state; running its handler (or changing
            // its value) anyway is not control, it is a way to reach states the author excluded.
            if (!UiInteractable(resolved))
                return Err("bad_request",
                    "'" + expectedLabel + "' is not interactable right now -- it "
                    + "was NOT changed");

            // Guard 4: an open modal swallows input meant for anything else. The dialog's own plain
            // buttons and name field may resolve here too; they are refused as well, because
            // vam_core_ui_file is the route that drives the dialog (with its own confirm and scope
            // checks).
            JSONNode modal = UiModalBlock();
            if (modal["fileBrowserOpen"].AsBool)
                return Err("bad_request",
                    "blocked by an open modal: FileBrowser -- close it (or drive it "
                    + "via vam_core_ui_file) before " + verb + "ing anything else");

            widget = resolved;
            return null;
        }

        /// <summary>The refusal for an audio click/ui mode aimed at a control that is not sound.</summary>
        JSONNode UiNotSoundErr(string verb, string what)
        {
            bool click = verb == "click";
            return Err("bad_request",
                "'" + what + "' is not a sound control (mute/volume/speaker/audio "
                + "device), and vam_core_audio_output (mode '" + (click ? "click" : "ui") + "') "
                + "changes only those -- use vam_core_ui_" + (click ? "click" : "set")
                + ". Nothing was changed.");
        }

        /// <summary>
        /// `ui click`: validate a ref, then press it. Every check below exists because "the API call
        /// succeeded" is not evidence a click did what the caller intended -- see the ordered guards
        /// in <see cref="ValidateUiActionTarget"/> and their comments for what each one protects
        /// against.
        /// </summary>
        JSONNode UiClick(JSONNode args)
        {
            string refId = args["ref"].Value;
            string expectedLabel = args["label"].Value;

            Component widget;
            // `open` shows (or hides) a popup's list. Only then may an unlabelled popup be
            // re-checked by its `value` or its `row`.
            bool openRequested = HasNode(args["open"]);
            var argObj = args as JSONClass;
            string popupValue = openRequested && argObj != null && argObj.HasKey("value")
                ? args["value"].Value : null;
            string popupRow = openRequested && argObj != null && argObj.HasKey("row")
                ? args["row"].Value : null;
            bool requireAudio = _TruthyOr(args["requireAudioOutput"], false);
            JSONNode guardErr = ValidateUiActionTarget("click", refId, expectedLabel,
                _TruthyOr(args["blockAudioOutput"], false), out widget, popupValue, popupRow,
                requireAudio);
            if (guardErr != null) return guardErr;
            if (requireAudio && string.IsNullOrEmpty(expectedLabel)
                && PopupAudioStateMatch(PopupOf(widget), popupValue ?? "") == null
                && (popupRow == null || UiAudioStateMatch(popupRow) == null))
                return UiNotSoundErr("click", popupRow ?? popupValue ?? refId);
            if (openRequested)
            {
                // Only a boolean: "open": "open" would otherwise read as false and CLOSE it.
                string rawOpen = (args["open"].Value ?? "").ToLowerInvariant();
                if (rawOpen != "true" && rawOpen != "false")
                    return Err("bad_request",
                        "'open' must be true or false, not '" + args["open"].Value
                        + "' -- nothing was changed");
                return UiOpenPopup(refId, expectedLabel, widget, rawOpen == "true");
            }

            // The recycling guard's second half for rows whose labels are all identical: a caller
            // that passes the `context` it read from the tree gets it checked against the widget's
            // CURRENT context, so "Open Custom UI..." cannot land on a different plugin's row.
            string wantContext = args["context"].Value;
            if (!string.IsNullOrEmpty(wantContext))
            {
                string nowContext = UiContextOf(widget) ?? "";
                if (nowContext != wantContext)
                    return Err("stale_ref",
                        "ref '" + refId + "' now acts on '" + nowContext + "', not the recorded '"
                        + wantContext + "' -- the row was recycled; re-read the tree and click the fresh "
                        + "ref (it was NOT pressed)");
            }

            // Either VaM's UIDynamicButton (what plugins build) or one of VaM's own plain
            // Buttons. Both go through the SAME guard chain above.
            var dynButton = widget as UIDynamicButton;
            UnityEngine.UI.Button pressable = dynButton != null ? dynButton.button
                                                                : widget as UnityEngine.UI.Button;
            if (pressable == null)
                return Err("bad_request",
                    "ref '" + refId + "' ('" + expectedLabel + "') is a "
                    + widget.GetType().Name + ", not a clickable button");

            // Verification, given a lambda's effect is unknowable in advance: capture the owning
            // storable's params before and after, where the owner is known at all, and report the
            // diff rather than a plain success. The absence of an error is not evidence of an
            // effect.
            Atom ownerAtom;
            JSONStorable ownerStorable;
            bool hasOwner = TryResolveWidgetOwner(widget, CollectWidgetOwnerCandidates(),
                                                   out ownerAtom, out ownerStorable);
            Dictionary<string, string> before =
                hasOwner ? SnapshotStorableParams(ownerStorable) : null;

            // Guard 5: destructive-label escalation. Placed LAST, right before the invoke
            // -- every guard above it rules out a reason the click could not fire AT ALL (stale ref,
            // recycled object, not a button, not interactable, a modal in the way); this one is
            // different in kind, a POLICY question about whether to fire it, and only makes sense to
            // ask once every one of those structural reasons is already ruled out (a greyed-out
            // "Delete" button is refused as NOT INTERACTABLE, not as "needs confirmation" -- it
            // cannot be pressed regardless of `confirm`). `UiLooksDestructive` is a LABEL HEURISTIC,
            // not a guarantee: a badly-named destructive control evades it, same as any string match
            // would. It still catches the overwhelmingly common case, where a destructive control
            // says so in its own label. `confirm` is read with `_TruthyOr`, NEVER `AsBool` --
            // SimpleJSON's `AsBool` reads the strings "0" and "no" as TRUE (see CaptureOps.cs),
            // which would let a caller who typed `confirm: "no"` have their delete confirmed anyway.
            if (UiLooksDestructive(expectedLabel, true) && !_TruthyOr(args["confirm"], false))
                return Err("confirm_required",
                    "'" + expectedLabel + "' looks destructive -- resend with "
                    + "confirm: true to proceed (its handler was NOT invoked)");

            // What is on screen, before and after. A click's usual effect IS a UI change -- a screen
            // switch, a panel opening -- and the params diff alone would report those as "none".
            Dictionary<int, Component> uiBefore = SnapshotUi();
            pressable.onClick.Invoke();
            Dictionary<int, Component> uiAfter = SnapshotUi();

            var content = new JSONClass();
            content["ref"] = refId;
            content["label"] = expectedLabel;
            // A "Load ...<ellipsis>" click passes unconfirmed on the ASSUMPTION that
            // it opens VaM's file browser, whose pick needs confirm. Check that by effect and say
            // so, so a caller never assumes a gated picker is next when there is none.
            if (UiLooksDestructive(expectedLabel) && !_TruthyOr(args["confirm"], false))
            {
                bool opened = ActiveFileBrowser() != null;
                content["pickerOpened"].AsBool = opened;
                if (!opened)
                    content["warning"] = "'" + expectedLabel + "' was pressed without confirm because "
                        + "a 'Load ...' button usually opens VaM's file browser (whose pick needs "
                        + "confirm), but no file browser is open. If it opened the plugin's own list, "
                        + "choosing from that list loads with no further confirm.";
            }
            // "We diffed and nothing moved" and "we had no instrument to diff with" are DIFFERENT
            // STATES and must not share a word. `TryResolveWidgetOwner` only matches widgets under
            // a PLUGIN's customUI, so EVERY widget in VaM's own menus lands here without an owning
            // storable. Answering "none" for those would read as "it fired and did nothing", the
            // most misleading thing this reply could say, because the caller's next move is to
            // click again.
            //
            // Two instruments: the owning plugin's params (when an owner resolves) and what is ON
            // SCREEN (always). `observedChange` is "none" only when every instrument that ran saw
            // nothing; without an owner it says the params half could not be compared.
            JSONClass uiChange = DescribeUiDiff(uiBefore, uiAfter);
            var parts = new List<string>();
            if (hasOwner)
            {
                string paramDiff = DescribeParamDiff(before, SnapshotStorableParams(ownerStorable));
                if (paramDiff != "none") parts.Add("params: " + paramDiff);
            }
            int appeared = uiChange["appearedCount"].AsInt, disappeared = uiChange["disappearedCount"].AsInt;
            if (appeared > 0 || disappeared > 0)
                parts.Add("ui: " + appeared + " widget(s) appeared, " + disappeared + " disappeared");
            if (parts.Count > 0) content["observedChange"] = string.Join("; ", parts.ToArray());
            else content["observedChange"] = hasOwner
                ? "none"
                : "none on screen; no owning plugin, so no params to compare";
            content["observable"].AsBool = true;
            content["paramsCompared"].AsBool = hasOwner;
            content["uiChange"] = uiChange;
            return Ok(content);
        }

        /// <summary>Show or hide a popup's list through VaM's own `UIPopup.visible` setter
        /// (IL: on open it fires the plugin's onOpenPopupHandlers -- how the list is filled -- then
        /// highlights the current value and makes the panel visible). Chooses nothing. Read back
        /// from the panel being on screen, not from the flag: an `alwaysOpen` popup silently
        /// refuses to close.</summary>
        static JSONNode UiOpenPopup(string refId, string label, Component widget, bool open)
        {
            UIPopup popup = PopupOf(widget);
            if (popup == null)
                return Err("bad_request",
                    "'open' shows a dropdown's list, and ref '" + refId + "' ('" + label
                    + "') is a " + widget.GetType().Name + ", not a popup -- nothing was pressed");

            // A human opens the list through topButton. A plugin that greyed it out does
            // not want the list opened, and setting `visible` directly would skip that.
            if (open && popup.topButton != null && !popup.topButton.interactable)
                return Err("bad_request",
                    "'" + label + "' is greyed out (its dropdown button is not "
                    + "interactable), so the plugin does not offer its list right now -- it was "
                    + "NOT opened");

            string before = popup.currentValue;
            try
            {
                popup.visible = open;
            }
            catch (Exception e)
            {
                // set_visible stores the flag BEFORE the plugin's open handler runs, so a
                // handler that throws leaves `visible` true with no list on screen.
                return Err("indeterminate",
                    "the plugin's own open handler threw (" + e.GetType().Name + ": "
                    + e.Message + "), so the list was not shown; VaM's flag may now read open "
                    + "anyway");
            }

            // The PANEL is the effect. `visible` is only the field the setter just wrote.
            bool onScreen = popup.popupPanel != null && popup.popupPanel.gameObject != null
                && popup.popupPanel.gameObject.activeInHierarchy;
            var content = new JSONClass();
            content["ref"] = refId;
            content["label"] = label;
            content["value"] = StrNode(popup.currentValue);
            content["open"] = BoolNode(onScreen);
            string[] choices = popup.popupValues;
            content["choices"].AsInt = choices == null ? 0 : choices.Length;
            if (onScreen != open)
                return Err("readback_mismatch",
                    "asked to " + (open ? "open" : "close") + " the list but it is "
                    + (onScreen ? "on screen" : "not on screen") + (popup.alwaysOpen && !open
                        ? " -- this popup is alwaysOpen, so VaM ignores a close" : ""), content);
            if (popup.currentValue != before)
                return Err("readback_mismatch",
                    "opening the list changed its value from '" + before + "' to '"
                    + popup.currentValue + "' (the plugin's own open handler did it); the list was "
                    + "left open", content);
            return Ok(content);
        }

        //: How many appeared/disappeared widgets a click reply names. The counts are always exact.
        const int UiDiffSampleLimit = 8;

        /// <summary>Every on-screen widget by instance id -- the same scan `ui tree` lists from.</summary>
        static Dictionary<int, Component> SnapshotUi()
        {
            var snap = new Dictionary<int, Component>();
            int ignored;
            foreach (var d in ActiveUiWidgets(out ignored)) snap[d.GetInstanceID()] = d;
            return snap;
        }

        /// <summary>What appeared and disappeared between two snapshots, with up to
        /// <see cref="UiDiffSampleLimit"/> of each named (ref + label + type, so an agent can act on an
        /// appeared widget without a fresh tree). Measured in the SAME frame as the click: a handler
        /// that defers its UI work to a later frame shows here as no change, and says so.</summary>
        static JSONClass DescribeUiDiff(Dictionary<int, Component> before, Dictionary<int, Component> after)
        {
            var appeared = new JSONArray();
            var disappeared = new JSONArray();
            int appearedCount = 0, disappearedCount = 0;
            foreach (var kv in after)
            {
                if (before.ContainsKey(kv.Key)) continue;
                appearedCount++;
                if (appeared.Count < UiDiffSampleLimit) appeared.Add(UiDiffEntry(kv.Value));
            }
            foreach (var kv in before)
            {
                if (after.ContainsKey(kv.Key)) continue;
                disappearedCount++;
                if (disappeared.Count < UiDiffSampleLimit) disappeared.Add(UiDiffEntry(kv.Value));
            }
            var o = new JSONClass();
            o["appearedCount"].AsInt = appearedCount;
            o["disappearedCount"].AsInt = disappearedCount;
            o["appeared"] = appeared;
            o["disappeared"] = disappeared;
            o["measured"] =
                "Same frame as the click. A handler that changes the UI on a LATER frame shows as no "
                + "change here; re-read with vam_core_ui_tree.";
            return o;
        }

        static JSONClass UiDiffEntry(Component d)
        {
            var e = new JSONClass();
            e["ref"] = "ui_" + d.GetInstanceID();
            e["label"] = UiLabelOf(d) ?? "";
            e["type"] = d.GetType().Name;
            string context = UiContextOf(d);
            if (context != null) e["context"] = context;
            return e;
        }

        // --- destructive-label escalation ---------------------------------------------------------

        //: The substrings a widget's label is checked against, case-insensitively: the seven general
        //: ones (delete/remove/overwrite/save/reset/clear/erase), then the File-tab words below. Not
        //: a guess at synonyms, and not word-boundary-matched (a label containing one of these as
        //: a substring, e.g. "Deleting", still counts): a false positive costs the caller one extra
        //: `confirm: true`, a false negative fires an unconfirmed destructive action.
        static readonly string[] DestructiveLabelPatterns =
        {
            "delete", "remove", "overwrite", "save", "reset", "clear", "erase",
            // VaM's own File-tab buttons are pressable, and each of these throws away the scene or
            // ends the session. "load" also catches "Merge Load Scene", which adds to the scene
            // (and Reload/Download, which costs a caller one confirm -- the cheap direction).
            "quit", "exit", "new scene", "new empty", "load",
        };

        /// <summary>
        /// Whether `label` reads like it destroys something. THIS IS A LABEL HEURISTIC, NOT A
        /// GUARANTEE: a badly-named destructive control (whatever the author called it) evades it
        /// exactly like any string match would. It still catches the overwhelmingly common case,
        /// where a destructive control's own label says so -- see <see cref="UiClick"/>'s guard 5.
        /// It reads the text it is given: a label, or for `ui set` on a dropdown also the option
        /// chosen or its row (see UiSet).
        /// </summary>
        static bool UiLooksDestructive(string label, bool opensPicker = false)
        {
            if (string.IsNullOrEmpty(label)) return false;
            string lower = label.ToLowerInvariant();
            // Words that CONTAIN a pattern without meaning it are blanked first, so
            // "Manage Presets..." does not read as "reset" (while "Reset Presets" still does).
            foreach (var benign in BenignLabelWords)
                lower = lower.Replace(benign, new string(' ', benign.Length));
            bool onlyWordStartLoad = true;
            bool any = false;
            foreach (var pattern in DestructiveLabelPatterns)
            {
                for (int at = lower.IndexOf(pattern, StringComparison.Ordinal); at >= 0;
                     at = lower.IndexOf(pattern, at + 1, StringComparison.Ordinal))
                {
                    any = true;
                    if (pattern != "load" || (at > 0 && char.IsLetter(lower[at - 1])))
                        onlyWordStartLoad = false;
                }
            }
            if (!any) return false;
            // "Load Profile..." / "Merge Load Scene..." -- a LOAD word behind a trailing
            // ellipsis is, by the usual UI convention, a button that opens a picker; the load
            // itself happens when the dialog is confirmed through ui_file (select, or a pick that
            // confirms), which always needs confirm.
            // Only "load" (as a word, so "Reload..." stays gated) earns this: a "Save ...As..."
            // can still overwrite, and any other word keeps the gate. Known gap: a plugin
            // whose "Load X..." loads at once, with no picker, fires without confirm.
            // Only a CLICK opens a picker: `ui set` acts the moment the value changes, and a
            // Keybindings command runs at once, so neither earns this.
            return !(opensPicker && onlyWordStartLoad && EndsWithEllipsis(lower));
        }

        //: Words that contain a destructive pattern but do not mean it ("preset" contains "reset").
        static readonly string[] BenignLabelWords = { "preset" };

        /// <summary>Whether the label ends in "..." or the single ellipsis character.</summary>
        static bool EndsWithEllipsis(string lower)
        {
            string t = lower.TrimEnd();
            return t.EndsWith("...", StringComparison.Ordinal)
                || t.EndsWith(((char)0x2026).ToString(), StringComparison.Ordinal);
        }

        // --- audio output state: the word list shared with the hub ----------------------------------

        //: THE SAME SEVEN PATTERNS AS `_UI_AUDIO_STATE_LABEL_PATTERNS` in src/vam_mcp/core_tools.py,
        //: matched by word (see UiAudioStateMatch), not as plain substrings. Pinned against that
        //: file by UiAudioLabelPatternPinTests.cs (which reads the Python source directly, the same
        //: technique tests/test_wire_categories.py uses to pin error categories the other
        //: direction) so the two lists cannot silently drift apart. NOT "play"/"sound"/"trigger":
        //: only audio OUTPUT-STATE changes (un-muting, raising volume, re-enabling a device) are
        //: blocked -- a clip firing at the level the user already chose is allowed, and widening
        //: toward those words would ban it for no safety gain. Do not add to this list without
        //: adding to the Python one in the same change; do not remove from it without checking the
        //: Python one is not still relying on it.
        static readonly string[] UiAudioStateLabelPatterns =
        {
            "mute", "volume", "speaker", "audio device", "audio output", "output device",
            "sound device",
        };

        //: A body or morph word: a "Breast Volume" is a size, not sound. Pinned to audio.py's
        //: _BODY_WORDS by UiAudioLabelPatternPinTests.cs.
        static readonly string[] UiAudioBodyWords =
        {
            "breast", "breasts", "glute", "glutes", "butt", "belly", "penis", "testicle", "nipple",
            "areola",
        };

        static readonly string[] UiNotMute = { "commut", "transmut", "permut", "mutex" };

        /// <summary>The first audio output-state pattern `label` names, or null. Mirrors the hub's
        /// `_ui_audio_state_match` exactly (both are run over
        /// tests/fixtures/ui_audio_labels.json): matched by WORD -- ASCII letters and digits, split at
        /// camelCase -- so "Breast Volume" (a size), "Commute", "Volumetric" and "Throughput Device"
        /// do not read as sound. A phrase matches adjacent words, its last one plural too;
        /// "mute" is the mute family (mute, muted, unmute; not commute or mutex); "volume" is a word
        /// holding volume (not volumetric) or loudness, unless the label names a body part;
        /// "speaker" is a word holding speaker (Loudspeaker, speakerphone).</summary>
        static string UiAudioStateMatch(string label)
        {
            if (label == null) return null;
            List<string> words = UiAudioWords(label);
            if (words.Count == 0) return null;
            bool body = false;
            foreach (string w in words)
                if (Array.IndexOf(UiAudioBodyWords, w) >= 0) body = true;
            foreach (var pattern in UiAudioStateLabelPatterns)
            {
                int space = pattern.IndexOf(' ');
                if (space >= 0)
                {
                    string first = pattern.Substring(0, space);
                    string last = pattern.Substring(space + 1);
                    for (int i = 0; i + 1 < words.Count; i++)
                        if (words[i] == first && (words[i + 1] == last || words[i + 1] == last + "s"))
                            return pattern;
                }
                else if (pattern == "mute")
                {
                    foreach (string w in words) if (UiIsMuteWord(w)) return pattern;
                }
                else if (pattern == "volume")
                {
                    if (!body)
                        foreach (string w in words)
                            if ((w.IndexOf("volume", StringComparison.Ordinal) >= 0
                                    && w.IndexOf("volumetric", StringComparison.Ordinal) < 0)
                                || w.IndexOf("loudness", StringComparison.Ordinal) >= 0)
                                return pattern;
                }
                else
                {
                    foreach (string w in words)
                        if (w.IndexOf(pattern, StringComparison.Ordinal) >= 0) return pattern;
                }
            }
            return null;
        }

        /// <summary>A label's lower-case words, split as audio.py's `_words` splits them: before an
        /// upper-case letter that follows a lower-case letter or digit, and at anything that is not
        /// a letter or digit.</summary>
        static List<string> UiAudioWords(string text)
        {
            var words = new List<string>();
            var cur = new System.Text.StringBuilder();
            char prev = '\0';
            foreach (char c in text)
            {
                bool alnum = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9');
                bool upper = c >= 'A' && c <= 'Z';
                bool prevLowerOrDigit = (prev >= 'a' && prev <= 'z') || (prev >= '0' && prev <= '9');
                if (!alnum || (upper && prevLowerOrDigit))
                {
                    if (cur.Length > 0) { words.Add(cur.ToString()); cur.Length = 0; }
                }
                if (alnum) cur.Append(char.ToLowerInvariant(c));
                prev = c;
            }
            if (cur.Length > 0) words.Add(cur.ToString());
            return words;
        }

        /// <summary>mute / muted / unmute / mutes / muting -- but not commute, transmute,
        /// permute or mutex.</summary>
        static bool UiIsMuteWord(string w)
        {
            foreach (string not in UiNotMute)
                if (w.IndexOf(not, StringComparison.Ordinal) >= 0) return false;
            return w.IndexOf("mute", StringComparison.Ordinal) >= 0
                || w.IndexOf("muted", StringComparison.Ordinal) >= 0
                || w.IndexOf("mutes", StringComparison.Ordinal) >= 0
                || w.IndexOf("muting", StringComparison.Ordinal) >= 0;
        }

        /// <summary>The widget currently behind a `ui tree` ref, or null if none resolves -- the same
        /// active-only scan `ui tree` builds its rows from, so a ref that would not have appeared in
        /// a fresh tree read cannot resolve here either.</summary>
        static Component ResolveUiRef(string refId)
        {
            if (string.IsNullOrEmpty(refId)) return null;
            int ignored;
            foreach (var d in ActiveUiWidgets(out ignored))
                if ("ui_" + d.GetInstanceID() == refId) return d;
            return null;
        }

        /// <summary>Every param `ui click` knows how to read, name-prefixed by kind so a float and a
        /// chooser that happen to share a name cannot collide. Read through the same typed JSON-param
        /// accessors the rest of the plugin uses: float/bool/chooser/url/STRING/COLOUR.
        ///
        /// A plugin button whose handler updates a status string or a colour must show that in
        /// `observedChange`: reporting "none" invites a second click, which double-fires a handler
        /// that may not be idempotent. JSONStorable exposes `GetStringParamNames` and
        /// `GetColorParamNames`, so string and colour params are snapshotted like the others.</summary>
        static Dictionary<string, string> SnapshotStorableParams(JSONStorable storable)
        {
            var snap = new Dictionary<string, string>();
            if (storable == null) return snap;

            List<string> names = storable.GetFloatParamNames();
            if (names != null)
                foreach (var n in names)
                {
                    JSONStorableFloat p = storable.GetFloatJSONParam(n);
                    if (p != null) snap["float:" + n] = FloatNode(p.val).Value;
                }

            names = storable.GetBoolParamNames();
            if (names != null)
                foreach (var n in names)
                {
                    JSONStorableBool p = storable.GetBoolJSONParam(n);
                    if (p != null) snap["bool:" + n] = BoolNode(p.val).Value;
                }

            names = storable.GetStringChooserParamNames();
            if (names != null)
                foreach (var n in names)
                {
                    JSONStorableStringChooser p = storable.GetStringChooserJSONParam(n);
                    if (p != null) snap["chooser:" + n] = StrNode(p.val).Value;
                }

            names = storable.GetUrlParamNames();
            if (names != null)
                foreach (var n in names)
                {
                    JSONStorableUrl p = storable.GetUrlJSONParam(n);
                    if (p != null) snap["url:" + n] = StrNode(p.val).Value;
                }

            names = storable.GetStringParamNames();
            if (names != null)
                foreach (var n in names)
                {
                    JSONStorableString p = storable.GetStringJSONParam(n);
                    if (p != null) snap["string:" + n] = StrNode(p.val).Value;
                }

            names = storable.GetColorParamNames();
            if (names != null)
                foreach (var n in names)
                {
                    JSONStorableColor p = storable.GetColorJSONParam(n);
                    // HsvText, not ColorNode: the snapshot is a STRING map compared with `!=`, and
                    // HsvText is the same F3-rounded text NoEffectErr already reports a colour
                    // mismatch with -- one representation, so a diff and a refusal cannot disagree
                    // about whether two colours are "the same".
                    if (p != null) snap["color:" + n] = HsvText(p.val);
                }

            return snap;
        }

        /// <summary>"none" when nothing in `after` differs from `before` (same keys, same values);
        /// otherwise a sorted, human-readable list of what changed -- added, removed, or moved from
        /// one value to another. Sorted so the summary is deterministic rather than dictionary-order
        /// dependent, which would make two identical clicks read as different results.</summary>
        static string DescribeParamDiff(Dictionary<string, string> before, Dictionary<string, string> after)
        {
            var changes = new List<string>();
            foreach (var kv in after)
            {
                string prev;
                if (!before.TryGetValue(kv.Key, out prev))
                    changes.Add(kv.Key + ": (new) -> " + kv.Value);
                else if (prev != kv.Value)
                    changes.Add(kv.Key + ": " + prev + " -> " + kv.Value);
            }
            foreach (var kv in before)
                if (!after.ContainsKey(kv.Key))
                    changes.Add(kv.Key + ": " + kv.Value + " -> (removed)");

            if (changes.Count == 0) return "none";
            changes.Sort(StringComparer.Ordinal);
            return string.Join("; ", changes.ToArray());
        }

        // --- `ui set`: values -----------------------------------------------------------------------
        //
        // WHY `route` EXISTS: a popup, colour picker or text field almost always backs onto a
        // JSONStorableStringChooser / JSONStorableColor / JSONStorableString. Setting THAT is exact;
        // driving the widget control is fiddly and can desync from what the plugin actually reads.
        // So for those three `set` uses the owner's storable when one resolves, falls back to the
        // widget where that is safe (a popup, a colour picker), and REPORTS which route it took -- a
        // reader must never have to guess how the value got there. This is the same "prefer the
        // model over the view" policy `prefer` encodes in a `ui tree` row, applied at the moment of
        // action. Toggles and sliders do NOT take this route: they always drive the control itself
        // (`route: "widget"`), whose own setter fires onValueChanged, which is how VaM hears the
        // change.
        //
        // TEXT FIELDS: there is no "set .text then fire onEndEdit" for a plugin's text field. The
        // real UIDynamicTextField has no InputField reference and no onEndEdit-shaped event --
        // only `text`/`UItext`/`backgroundColor`/`textColor`/`backgroundImage`. IL for
        // `MVRScript.CreateTextField` shows the wiring runs the OTHER direction: the widget is
        // built from a `JSONStorableString` and stored in `textFieldToJSONStorableString`, then
        // `param.dynamicText = widget` -- the STORABLE drives the DISPLAY, not the reverse. So
        // a text field is set through the owner's matching string param, as popups and colour
        // pickers are, and there is no bare-widget fallback (see UiSetTextField).
        JSONNode UiSet(JSONNode args)
        {
            string refId = args["ref"].Value;
            string expectedLabel = args["label"].Value;

            // Same guard chain as click (ValidateUiActionTarget): a widget that cannot be clicked
            // for one of those reasons cannot be set for it either.
            Component widget;
            // An UNLABELLED DROPDOWN may be set when the caller gives its current value from the
            // tree in `current` (`value` is the NEW choice here), or its `row` (alone only when
            // its value is empty), re-checked in place of the missing label exactly as
            // `ui click open` does. Anything else unlabelled is
            // still refused inside ValidateUiActionTarget.
            var argObj = args as JSONClass;
            string popupCurrent = argObj != null && argObj.HasKey("current") ? args["current"].Value : null;
            bool blockAudio = _TruthyOr(args["blockAudioOutput"], false);
            string popupRow = argObj != null && argObj.HasKey("row") ? args["row"].Value : null;
            bool requireAudio = _TruthyOr(args["requireAudioOutput"], false);
            JSONNode guardErr = ValidateUiActionTarget("set", refId, expectedLabel, blockAudio,
                out widget, popupCurrent, popupRow, requireAudio);
            if (guardErr != null) return guardErr;

            JSONNode valueArg = args["value"];

            // What each kind of dropdown is checked on.
            //   Destructive words (`confirm`): the option chosen (raw value and the text the list
            //   shows for it), and what names the dropdown: its label, or its `row` without one.
            //   Audio words (only when `blockAudioOutput` is sent): the hub reads a labelled
            //   dropdown's label and chosen value, an unlabelled one's value, `current` and `row`.
            //   The bridge reads a labelled one's label only; an unlabelled one's chosen option,
            //   current value and every choice, and its row.
            string guardText = expectedLabel;
            // The checks below read the list, and many lists are filled only when they are opened:
            // a choice it does not have yet could not be read as the list shows it. A greyed-out one
            // cannot be opened, so it is judged by the list it has.
            UIPopup dropdown = PopupOf(widget);
            string fillFailed = null;
            if (dropdown != null
                && (dropdown.topButton == null || dropdown.topButton.interactable)
                && (dropdown.popupValues == null
                    || Array.IndexOf(dropdown.popupValues, valueArg.Value ?? "") < 0))
                fillFailed = FillList(dropdown.onOpenPopupHandlers);
            if (string.IsNullOrEmpty(expectedLabel))
            {
                guardText = PopupChoiceText(widget, valueArg.Value ?? "");
                // A human cannot open a dropdown whose topButton is disabled
                // (UiInteractable reports every popup as interactable, so check it here).
                UIPopup unlabelledPopup = PopupOf(widget);
                if (unlabelledPopup != null && unlabelledPopup.topButton != null
                    && !unlabelledPopup.topButton.interactable)
                    return Err("bad_request",
                        "the unlabelled dropdown '" + refId + "' is not interactable (greyed "
                        + "out) -- nothing was changed");
                // A LABELLED "Volume" control is refused whichever way it moves. With no
                // label, what says the control IS an audio control is its choices, so the audio
                // guard reads the current value and EVERY choice, not just the new one ("Muted" ->
                // "Normal" un-mutes, and "Normal" names nothing).
                if (requireAudio && PopupAudioStateMatch(unlabelledPopup, guardText) == null
                    && (string.IsNullOrEmpty(popupRow) || UiAudioStateMatch(popupRow) == null))
                    return UiNotSoundErr("set", popupRow ?? guardText);
                string audioMatch = blockAudio ? PopupAudioStateMatch(unlabelledPopup, guardText) : null;
                if (audioMatch != null)
                    return Err("permission_denied",
                        "this unlabelled dropdown looks like it controls audio OUTPUT STATE "
                        + "(its choices matched '" + audioMatch + "'), as a labelled one would; "
                        + "output state changes only through vam_core_audio_output (mode 'ui', the "
                        + "same arguments), so the user's client can gate it. Nothing was changed.");
                // Identified by its ROW, the row is the only NAME the control
                // has, so the label-keyed checks read it too: a dropdown in a "Volume" row is an
                // audio control, one in a "Delete" row is destructive.
                if (!string.IsNullOrEmpty(popupRow))
                {
                    string rowAudio = blockAudio ? UiAudioStateMatch(popupRow) : null;
                    if (rowAudio != null)
                        return Err("permission_denied",
                            "this unlabelled dropdown sits in row '" + popupRow + "', which "
                            + "names audio OUTPUT STATE ('" + rowAudio + "'); output state "
                            + "changes only through vam_core_audio_output (mode 'ui'), "
                            + "so the user's client can gate it. Nothing was changed.");
                    if (UiLooksDestructive(popupRow) && !_TruthyOr(args["confirm"], false))
                        return Err("confirm_required",
                            "row '" + popupRow + "' looks destructive -- resend with "
                            + "confirm: true to proceed (its value was NOT changed)");
                }
            }
            // "Action" says nothing; choosing "Delete all" in it is what acts.
            else if ((widget is UIDynamicPopup || widget is UIPopup)
                     && !UiLooksDestructive(expectedLabel))
                guardText = PopupChoiceText(widget, valueArg.Value ?? "");

            // Guard 5, shared with click: a slider labelled "Reset pose" is exactly as
            // destructive as a button by the same name. Checked ONCE here, before the per-type
            // dispatch below, rather than duplicated into every branch. `guardText` is the label,
            // or for a dropdown the option chosen (unless its label is already destructive; an
            // unlabelled one's row was checked above).
            if (UiLooksDestructive(guardText) && !_TruthyOr(args["confirm"], false))
                return Err("confirm_required",
                    "'" + guardText + "' looks destructive -- resend with confirm: true "
                    + "to proceed (its value was NOT changed)");

            var toggle = widget as UIDynamicToggle;
            if (toggle != null) return UiSetToggle(refId, expectedLabel, toggle.toggle, valueArg);
            var plainToggle = widget as UnityEngine.UI.Toggle;
            if (plainToggle != null) return UiSetToggle(refId, expectedLabel, plainToggle, valueArg);

            var slider = widget as UIDynamicSlider;
            if (slider != null) return UiSetSlider(refId, expectedLabel, slider.slider, valueArg);
            var plainSlider = widget as UnityEngine.UI.Slider;
            if (plainSlider != null) return UiSetSlider(refId, expectedLabel, plainSlider, valueArg);

            var plainInput = widget as UnityEngine.UI.InputField;
            if (plainInput != null) return UiSetInputField(refId, expectedLabel, plainInput, valueArg);

            var plainPopup = widget as UIPopup;
            if (plainPopup != null)
                return UiSetPopupWidget(refId, expectedLabel, plainPopup, valueArg.Value ?? "",
                    fillFailed);

            var textField = widget as UIDynamicTextField;
            if (textField != null) return UiSetTextField(refId, expectedLabel, textField, valueArg);

            var popup = widget as UIDynamicPopup;
            if (popup != null) return UiSetPopup(refId, expectedLabel, popup, valueArg, fillFailed);

            var colorPicker = widget as UIDynamicColorPicker;
            if (colorPicker != null)
                return UiSetColorPicker(refId, expectedLabel, colorPicker, valueArg);

            return Err("bad_request",
                "ref '" + refId + "' ('" + expectedLabel + "') is a " + widget.GetType().Name
                + ", which vam_core_ui_set does not know how to set");
        }

        static JSONClass UiSetContentBase(string refId, string label)
        {
            var content = new JSONClass();
            content["ref"] = refId;
            content["label"] = label;
            return content;
        }

        /// <summary>Toggles drive the Unity control directly -- real
        /// UnityEngine.UI.Toggle fires its own onValueChanged as a side effect of the assignment, so
        /// VaM's live storable binding picks the change up without a separate commit step here.
        /// Always `route: "widget"`: a toggle has no storable-preferred branch, unlike
        /// popup/colour-picker/text field. The value read back is the control's own.</summary>
        static JSONNode UiSetToggle(string refId, string label, UnityEngine.UI.Toggle toggle, JSONNode valueArg)
        {
            if (toggle == null)
                return Err("bad_request", "'" + label + "' has no live toggle to set");
            toggle.isOn = _Truthy(valueArg);
            var content = UiSetContentBase(refId, label);
            content["value"] = BoolNode(toggle.isOn);
            content["route"] = "widget";
            return Ok(content);
        }

        /// <summary>Sliders clamp to `[minValue, maxValue]` and REPORT the clamp: a silently
        /// clamped value is a wrong reading returned as fact. Always
        /// `route: "widget"`, same reasoning as toggle above.</summary>
        static JSONNode UiSetSlider(string refId, string label, UnityEngine.UI.Slider slider, JSONNode valueArg)
        {
            if (slider == null)
                return Err("bad_request", "'" + label + "' has no live slider to set");
            float want = valueArg.AsFloat;
            float min = slider.minValue, max = slider.maxValue;
            float clamped = want < min ? min : (want > max ? max : want);
            // Unity's own setter: it fires onValueChanged, which is how VaM hears the move.
            slider.value = clamped;

            var content = UiSetContentBase(refId, label);
            content["value"] = FloatNode(slider.value);
            content["route"] = "widget";
            // Only when clamping actually changed the value: a request already inside range gets no
            // note, so a note's PRESENCE is itself the signal something was constrained, not routine
            // decoration on every set.
            if (clamped != want)
                content["note"] = "requested " + want.ToString("R", CultureInfo.InvariantCulture)
                    + " was clamped to the slider's range ["
                    + min.ToString("R", CultureInfo.InvariantCulture) + ", "
                    + max.ToString("R", CultureInfo.InvariantCulture) + "]";
            return Ok(content);
        }

        /// <summary>TextField: set through the owner's <see cref="JSONStorableString"/> matching the
        /// widget's label, if one resolves, via VaM's own setter and VERIFIED BY READBACK
        /// (`route: "storable"`, `ok: true` only when the readback confirms).
        ///
        /// THE WIDGET ROUTE IS A REFUSAL, NOT A SUCCESS. A direct `.text` write never notifies any
        /// storable: `MVRScript.CreateTextField` builds the widget from a `JSONStorableString`, so
        /// the storable drives the display and not the reverse, and `UIDynamicTextField.set_text`
        /// is a bare `UItext.text = value` assignment with NO callback. When no storable resolves
        /// (the widget's CURRENT text is its label, so it no longer matches any registered param
        /// name after the field's first edit) there is also no reliable way to tell which param
        /// backs it: `JSONStorable` has no reverse "find the param whose value used to equal this
        /// label" lookup, and inventing one would mean GUESSING which param to trust. So this route
        /// refuses honestly (`readback_mismatch`) rather than claim an effect nobody can observe:
        /// the caller still sees `route: "widget"` and the widget's new display value, but `ok` is
        /// false, which is the field callers actually check.</summary>
        JSONNode UiSetTextField(string refId, string label, UIDynamicTextField textField, JSONNode valueArg)
        {
            // A plugin's text field is text: its storable is a string param, never a browser's url.
            string want = valueArg.Value ?? "";
            Atom ownerAtom;
            JSONStorable ownerStorable;
            bool hasOwner = TryResolveWidgetOwner(textField, CollectWidgetOwnerCandidates(),
                                                   out ownerAtom, out ownerStorable);
            JSONStorableString param = hasOwner ? ownerStorable.GetStringJSONParam(label) : null;

            if (param != null)
            {
                param.val = want;
                // Verify by effect, as Popup/ColorPicker below do: VaM stores any string here, but
                // the param's own callback can put another value back, and trusting the assignment
                // without reading it back would take an API call as evidence of an effect.
                if (param.val != want) return NoEffectErr(label, want, param.val ?? "");
                var okContent = UiSetContentBase(refId, label);
                okContent["value"] = StrNode(param.val);
                okContent["route"] = "storable";
                return Ok(okContent);
            }

            textField.text = want;
            var failContent = UiSetContentBase(refId, label);
            failContent["value"] = StrNode(textField.text);
            failContent["route"] = "widget";
            return Err("readback_mismatch",
                "'" + label + "' was written to the WIDGET's displayed text only -- no "
                + "owning storable could be identified (its current text no longer matches any "
                + "registered param name), so the change is COSMETIC: the plugin that owns this "
                + "field will not observe it, and it will be lost on the next repaint. This op "
                + "cannot RE-DERIVE the backing param once the displayed text has diverged from the "
                + "registered name -- but vam_core_ui_tree reports it as "
                + "`prefer.param` while the text still matches. Use vam_core_set_param with that name; it "
                + "works regardless of what the field currently displays.",
                failContent);
        }

        /// <summary>Popup: the owner's
        /// <see cref="JSONStorableStringChooser"/> matching the widget's label, if one resolves, is
        /// set via VaM's own <c>SetStringChooserParamValue</c> (wrapping VaM rather than reimplementing
        /// its popup). As in `set_param`, a value that is not one of its choices is refused before
        /// the write (<see cref="ChooserChoiceRefusal"/>), and the write is verified by read-back
        /// (<see cref="NoEffectErr"/>), since the param's own callback can put another value back.
        /// Otherwise the widget's own <see cref="UIPopup.currentValue"/> is written
        /// directly.</summary>
        JSONNode UiSetPopup(string refId, string label, UIDynamicPopup popup, JSONNode valueArg,
            string fillFailed)
        {
            string want = valueArg.Value ?? "";
            Atom ownerAtom;
            JSONStorable ownerStorable;
            bool hasOwner = TryResolveWidgetOwner(popup, CollectWidgetOwnerCandidates(),
                                                   out ownerAtom, out ownerStorable);
            JSONStorableStringChooser chooser =
                hasOwner ? ownerStorable.GetStringChooserJSONParam(label) : null;

            var content = UiSetContentBase(refId, label);
            if (chooser != null)
            {
                JSONNode refusal = ChooserChoiceRefusal(ownerStorable, label, chooser, want);
                if (refusal != null) return refusal;
                ownerStorable.SetStringChooserParamValue(label, want);
                if (chooser.val != want) return NoEffectErr(label, want, chooser.val ?? "");
                content["value"] = StrNode(chooser.val);
                content["route"] = "storable";
            }
            else
            {
                if (popup.popup == null)
                    return Err("bad_request", "'" + label + "' has no live popup to set");
                return UiSetPopupWidget(refId, label, popup.popup, want, fillFailed);
            }
            return Ok(content);
        }

        /// <summary>
        /// Write a popup through VaM's own <see cref="UIPopup.currentValue"/> -- SHARED by a
        /// plain popup and a UIDynamicPopup with no backing chooser, so the check below cannot be
        /// on one route and missing from the other.
        ///
        /// THE CHECK IS OURS BECAUSE VaM HAS NONE: `set_currentValue` -> `SetCurrentValue` (per its
        /// IL) stores ANY string and fires onValueChangeHandlers with it; it only looks the
        /// value up in popupValues afterwards, to move the highlight. So "Physics Rate = 999 HZ"
        /// would reach VaM's preference handler. A value that is not one of popupValues is refused
        /// before anything is written, and the refusal lists the real choices. A popup with no
        /// popupValues has no choice that could be checked, so it is refused too.
        /// </summary>
        static JSONNode UiSetPopupWidget(string refId, string label, UIPopup popup, string want,
            string fillFailed)
        {
            string[] choices = popup.popupValues;
            if (choices == null || Array.IndexOf(choices, want) < 0)
                return Err("bad_request",
                    "'" + want + "' is not one of the choices of '" + label + "' ("
                    + (choices == null || choices.Length == 0 ? "it has none"
                        : string.Join(", ", choices)) + ") -- nothing was written. VaM's popup "
                    + "would accept any string and pass it to its handlers, so this is checked here."
                    + FillFailedNote(fillFailed));

            popup.currentValue = want;
            if (popup.currentValue != want) return NoEffectErr(label, want, popup.currentValue ?? "");
            var content = UiSetContentBase(refId, label);
            content["value"] = StrNode(popup.currentValue);
            content["route"] = "widget";
            return Ok(content);
        }

        /// <summary>The url param whose own text box `field` is (its inputField or inputFieldAlt),
        /// or null: a browser's address bar, an image panel's url box, whatever the atom type.
        /// `owner` is the storable holding it.</summary>
        static JSONStorableUrl UrlParamOfField(UnityEngine.UI.InputField field, out JSONStorable owner,
            out string name)
        {
            owner = null;
            name = null;
            var sc = SuperController.singleton;
            if (sc == null || field == null) return null;
            foreach (Atom atom in sc.GetAtoms())
            {
                foreach (string id in atom.GetStorableIDs())
                {
                    JSONStorable st = atom.GetStorableByID(id);
                    if (st == null) continue;
                    List<string> names = st.GetUrlParamNames();
                    if (names == null) continue;
                    foreach (string n in names)
                    {
                        JSONStorableUrl u = st.GetUrlJSONParam(n);
                        if (u != null && (u.inputField == field || u.inputFieldAlt == field))
                        {
                            owner = st;
                            name = n;
                            return u;
                        }
                    }
                }
            }
            return null;
        }

        /// <summary>
        /// One of VaM's own plain text fields. Assigning `text` is not enough: Unity's
        /// setter fires only onValueChanged, and VaM listens on onEndEdit (UserPreferences.InitUI IL:
        /// creatorNameInputField.onEndEdit -> set_creatorName). So this does what typing and
        /// pressing Enter does -- set the text, then raise onEndEdit with it -- and reads the text
        /// back, because the field's own validation (content type, character limit) may change it.
        /// A read-only field is refused untouched. A field that is a url param's own text box is
        /// written through that param instead, under the url scope rule.
        /// </summary>
        JSONNode UiSetInputField(string refId, string label, UnityEngine.UI.InputField field,
            JSONNode valueArg)
        {
            if (field.readOnly)
                return Err("bad_request", "'" + label + "' is a read-only field -- nothing "
                    + "was written");
            string want = valueArg.Value ?? "";
            // A url param's own text box (a browser's address bar, an image panel's url box) takes
            // the url rule, whatever the atom. VaM sets disableOnEndEdit on those params
            // (VRWebBrowser.Init, ImageControl.Init IL): they commit only on Enter, so onEndEdit
            // would change nothing and report it done. The write goes through the param instead,
            // verified by read-back. Any other field is text.
            JSONStorable urlOwner;
            string urlName;
            JSONStorableUrl url = UrlParamOfField(field, out urlOwner, out urlName);
            if (url != null)
            {
                string scopeErr = UrlScopeError(want);
                if (scopeErr != null)
                    return Err("permission_denied", "'" + label + "' is the text box of url "
                        + "param '" + urlName + "': " + scopeErr
                        + BrowserRouteHint(urlOwner, urlName) + ". Nothing was written.");
                string beforeU = urlOwner.GetUrlParamValue(urlName) ?? "";
                urlOwner.SetUrlParamValue(urlName, want);
                string gotU = urlOwner.GetUrlParamValue(urlName) ?? "";
                if (gotU != want && gotU == beforeU) return NoEffectErr(label, want, gotU);
                var urlContent = UiSetContentBase(refId, label);
                urlContent["value"] = StrNode(gotU);
                urlContent["route"] = "storable";
                urlContent["param"] = urlName;
                urlContent["note"] = "written through url param '" + urlName + "', which VaM "
                    + "commits only on Enter";
                return Ok(urlContent);
            }
            field.text = want;
            field.onEndEdit.Invoke(field.text);
            if (field.text != want) return NoEffectErr(label, want, field.text ?? "");
            var content = UiSetContentBase(refId, label);
            content["value"] = StrNode(field.text);
            content["route"] = "widget";
            content["note"] = "committed through the field's onEndEdit, as pressing Enter does";
            return Ok(content);
        }

        /// <summary>ColorPicker: the same storable-preferred shape as Popup, over
        /// <see cref="JSONStorableColor"/> instead of a chooser. Parses the caller's colour with the
        /// SAME helper `set_param`'s colour branch uses (<see cref="TryParseColor"/>) so '#RRGGBB' and
        /// 'r,g,b' behave identically here, rather than a second, possibly-diverging parser.</summary>
        JSONNode UiSetColorPicker(string refId, string label, UIDynamicColorPicker picker, JSONNode valueArg)
        {
            HSVColor hsv;
            string why;
            if (!TryParseColor(valueArg.Value, out hsv, out why))
                return Err("bad_request",
                    "colour '" + (valueArg.Value ?? "") + "' not understood: " + why
                    + ". Use '#RRGGBB' or 'r,g,b' (0-1 floats, or 0-255 if any value exceeds 1).");

            Atom ownerAtom;
            JSONStorable ownerStorable;
            bool hasOwner = TryResolveWidgetOwner(picker, CollectWidgetOwnerCandidates(),
                                                   out ownerAtom, out ownerStorable);
            JSONStorableColor colorParam = hasOwner ? ownerStorable.GetColorJSONParam(label) : null;

            var content = UiSetContentBase(refId, label);
            if (colorParam != null)
            {
                ownerStorable.SetColorParamValue(label, hsv);
                HSVColor got = ownerStorable.GetColorParamValue(label);
                if (!HsvNearlyEqual(got, hsv)) return NoEffectErr(label, HsvText(hsv), HsvText(got));
                content["value"] = ColorNode(got);
                content["route"] = "storable";
            }
            else
            {
                if (picker.colorPicker == null)
                    return Err("bad_request",
                        "'" + label + "' has no live colour picker to set");
                picker.colorPicker.SetHSV(hsv, true);
                content["value"] = ColorNode(picker.colorPicker.currentHSVColor);
                content["route"] = "widget";
            }
            return Ok(content);
        }
    }
}
