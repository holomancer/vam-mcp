// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-10 (audit 02 I3a, 08; D-039): `get_state` -- ONE read for VaM's session state, the missing
// "get" half of game_mode, scene_stop/scene_play, ui_activate/ui_close and the selection. Every
// field is read from VaM's own members; nothing here changes anything.
using System;
using System.Collections.Generic;
using System.Reflection;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        JSONNode GetStateOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            var content = new JSONClass();
            content["gameMode"] = GameModeName(sc.gameMode);
            // freezeAnimation is VaM's AGGREGATE (flag || loading || resetSimulation || !autoSimulation,
            // IL), so `frozen` answers "is the scene frozen", whatever froze it.
            content["frozen"].AsBool = sc.freezeAnimation;
            content["autoSimulation"].AsBool = sc.autoSimulation;
            JSONClass paused = PhysicsPausedNode(sc);   // G-037 item 7: what holds it, and the route
            if (paused != null) content["physicsPaused"] = paused;
            content["loading"].AsBool = sc.isLoading;
            content["ready"].AsBool = Ready();
            content["scene"] = sc.LoadedSceneName ?? "";
            // P1-7 (b): the state `command show_hidden_atoms` sets.
            content["showHiddenAtoms"].AsBool = sc.showHiddenAtoms;
            // G-018: the sphere pick VaM is waiting on (Off when none), so a caller can see a plugin
            // started one before answering it with `command select_target`, and see it end after.
            content["selectMode"] = SelectModeName(sc) ?? "unknown";
            string activeUI = sc.activeUI.ToString();
            content["activeUI"] = activeUI;
            // The tab is only meaningful while the main menu is what is up.
            string tab = "";
            if (activeUI == "MainMenu" && sc.mainMenuTabSelector != null)
            {
                try { tab = sc.mainMenuTabSelector.activeTabName ?? ""; }
                catch (Exception) { tab = ""; }
            }
            content["mainMenuTab"] = tab;
            content["fileBrowserOpen"].AsBool = ActiveFileBrowser() != null;

            var selection = new JSONClass();
            Atom selAtom = null;
            FreeControllerV3 selCtrl = null;
            try { selAtom = sc.GetSelectedAtom(); } catch (Exception) { }
            try { selCtrl = sc.GetSelectedController(); } catch (Exception) { }
            selection["atom"] = selAtom != null ? (selAtom.uid ?? "") : "";
            selection["controller"] = selCtrl != null ? (selCtrl.name ?? "") : "";
            content["selection"] = selection;

            // Which plugin panels are ON SCREEN: a panel counts only if its customUI is active in the
            // whole hierarchy (an open panel under a closed tab is not visible).
            var panels = new JSONArray();
            foreach (var c in CollectWidgetOwnerCandidates())
            {
                if (c.CustomUI == null || !c.CustomUI.gameObject.activeInHierarchy) continue;
                var row = new JSONClass();
                row["scope"] = ScopeOfAtom(c.Atom);
                row["atom"] = c.Atom != null ? (c.Atom.uid ?? "") : "";
                row["storable"] = c.Storable != null ? (c.Storable.storeId ?? "") : "";
                panels.Add(row);
            }
            content["openPanels"] = panels;
            // G-028: which controller each of VaM's possession SLOTS holds.
            content["possession"] = PossessionSlots(sc);
            return Ok(content);
        }

        // G-028: VaM keeps its possession slots in PRIVATE SuperController fields (IL of
        // ClearPossess, 2026-11-14) with no public accessor. READ-only (GetValue, never SetValue),
        // each name a compile-time literal resolved once (source_lint's REFLECTION_ALLOWLIST). A
        // field this VaM build lacks reads "unavailable" rather than a confident "".
        static readonly KeyValuePair<string, FieldInfo>[] PossessionSlotFields =
        {
            Slot("head", typeof(SuperController).GetField("headPossessedController", AnyInstance)),
            Slot("leftHand", typeof(SuperController).GetField("leftPossessedController", AnyInstance)),
            Slot("rightHand", typeof(SuperController).GetField("rightPossessedController", AnyInstance)),
            Slot("leapLeftHand", typeof(SuperController).GetField("leapLeftPossessedController", AnyInstance)),
            Slot("leapRightHand", typeof(SuperController).GetField("leapRightPossessedController", AnyInstance)),
            Slot("tracker1", typeof(SuperController).GetField("tracker1PossessedController", AnyInstance)),
            Slot("tracker2", typeof(SuperController).GetField("tracker2PossessedController", AnyInstance)),
            Slot("tracker3", typeof(SuperController).GetField("tracker3PossessedController", AnyInstance)),
            Slot("tracker4", typeof(SuperController).GetField("tracker4PossessedController", AnyInstance)),
            Slot("tracker5", typeof(SuperController).GetField("tracker5PossessedController", AnyInstance)),
            Slot("tracker6", typeof(SuperController).GetField("tracker6PossessedController", AnyInstance)),
            Slot("tracker7", typeof(SuperController).GetField("tracker7PossessedController", AnyInstance)),
            Slot("tracker8", typeof(SuperController).GetField("tracker8PossessedController", AnyInstance)),
        };

        /// <summary>A slot whose field is missing, or is not a FreeControllerV3 in this VaM build,
        /// keeps a NULL FieldInfo -- it reads "unavailable", never a confident "" (review 4).</summary>
        static KeyValuePair<string, FieldInfo> Slot(string key, FieldInfo f)
        {
            if (f != null && !typeof(FreeControllerV3).IsAssignableFrom(f.FieldType)) f = null;
            return new KeyValuePair<string, FieldInfo>(key, f);
        }

        static JSONClass PossessionSlots(SuperController sc)
        {
            return PossessionSlots(sc, PossessionSlotFields);
        }

        static JSONClass PossessionSlots(SuperController sc, KeyValuePair<string, FieldInfo>[] table)
        {
            var slots = new JSONClass();
            foreach (var kv in table)
            {
                if (kv.Value == null) { slots[kv.Key] = "unavailable"; continue; }
                FreeControllerV3 fc = null;
                try { fc = kv.Value.GetValue(sc) as FreeControllerV3; }
                catch (Exception) { slots[kv.Key] = "unavailable"; continue; }
                slots[kv.Key] = fc == null ? ""
                    : (fc.containingAtom != null ? fc.containingAtom.uid + ":" + fc.name : fc.name);
            }
            return slots;
        }
    }
}
