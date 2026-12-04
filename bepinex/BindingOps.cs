// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
//
// P4-29 -- the `bindings` op: plugin commands published through the Keybindings actions-provider
// protocol, which the storable-based `invoke_action` structurally cannot see.
//
// HOW THIS WAS FOUND, and why the storable view is not enough. BrowserAssist's source constructs 42
// named JSONStorableActions ("Open UI", "Open UI: Scenes", "Next Results Page", ...). Its LIVE
// storable exposes 16 -- fifteen of them JSONStorable's own inherited SaveToStore/Restore defaults,
// and exactly ONE of BA's ("ToggleLocalFolderFilter", the only one it passes to RegisterAction).
// The other 42 are never registered anywhere: they are minted inside
//
//     public void OnBindingsListRequested(List<object> bindings)
//
// and handed to whoever asks. That is acidbubbles' Keybindings protocol, and it is how a large part
// of the ecosystem publishes its commands (BrowserAssist, UIAssist, Timeline, Embody). A plugin
// surface built only on registered actions therefore misses nearly everything those plugins can do,
// and clicking their widgets is not a substitute -- half of these commands have no widget at all.
//
// THE MECHANISM IS VaM'S OWN. Providers announce themselves with
// `SuperController.singleton.BroadcastMessage("OnActionsProviderAvailable", this)`; a consumer then
// calls `OnBindingsListRequested` on them. We ask the same question the same way, with Unity's
// SendMessage and a HARD-CODED method name. The name is a compile-time literal and can never come
// from a caller -- source_lint enforces that (a SendMessage whose first argument is not a string
// literal is a banned dynamic-invoke primitive), so this cannot become a call-anything gadget.
//
// WHAT THIS OP DELIBERATELY DOES NOT DO. It does not claim to observe an effect. A binding is an
// opaque delegate with no backing param, so unlike `ui click` there is nothing to diff -- the reply
// says so in `verifyMeans` rather than reporting a change it never measured.
using System;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        /// <summary>
        /// `bindings`: list, or invoke, the commands a plugin publishes to Keybindings.
        ///
        /// Targeting reuses <see cref="ResolveAtom"/> -- the same scope/atom vocabulary as
        /// invoke_action, and the same reason for it: a SESSION plugin's host atom has an empty uid,
        /// so `scope: "session"` is the only way to name BrowserAssist and friends at all.
        ///
        /// Omit `name` to LIST (the same discovery idiom invoke_action uses). Give `name` with a
        /// `storable` to invoke.
        /// </summary>
        JSONNode BindingsOp(JSONNode args)
        {
            string aerr, acategory;
            var atom = ResolveAtom(args, out aerr, out acategory);
            // The CATEGORY comes from the resolver, not from a blanket "not_found": telling a
            // caller their arguments are ambiguous is a different instruction from telling them the
            // atom does not exist, and only one of the two is fixable by changing the atom.
            if (atom == null) return Err(acategory, aerr);

            string wantStorable = args["storable"].Value;
            string name = args["name"].Value;

            // THE AUDIO GUARD RUNS FIRST -- before the storable is resolved, before the command is
            // looked up, on the caller's requested NAME alone (D-029). Twice now it has been found
            // sitting behind a lookup, where the answer to "is this refused?" depended on state
            // that has nothing to do with audio: first behind the COMMAND lookup (live: "Toggle
            // Mute" against a plugin publishing no such command came back not_found), then behind
            // the STORABLE lookup (same shape, mistyped storable). Nothing could have been invoked
            // in either case, but a guard whose category varies with unrelated state is not a
            // guarantee -- and the next reordering might not be harmless.
            //
            // Same word list as `ui click`'s, through the same helper. `confirm` can never satisfy
            // it: a binding is an opaque delegate with no readable value, so a REDUCTION -- the one
            // direction D-029 allows -- can never be proven.
            //
            // D-048: the hub sends `blockAudioOutput: true` with every binding call; output state
            // changes only through vam_core_audio_output. See UiOps' guard for the residual this
            // carries for callers that bypass the hub.
            if (!string.IsNullOrEmpty(name) && _TruthyOr(args["blockAudioOutput"], false))
            {
                string audioMatch = UiAudioStateMatch(name);
                if (audioMatch != null)
                    return Err("permission_denied",
                        "'" + name + "' looks like it controls audio OUTPUT STATE "
                        + "(matched '" + audioMatch + "': mute/volume/device); output state "
                        + "changes only through vam_core_audio_output (mode 'binding'), so the "
                        + "user's client can gate it (D-048). Nothing was invoked, looked up or "
                        + "resolved.");
            }

            // A named storable that does not exist is a typo, and answering "no commands" for it
            // would look exactly like a plugin that publishes none.
            if (!string.IsNullOrEmpty(wantStorable) && BindingCandidates(atom, wantStorable).Count == 0)
            {
                var e = new JSONClass();
                e["atom"] = atom.uid;
                e["storable"] = wantStorable;
                e["storables"] = StringsToArray(atom.GetStorableIDs());
                return Err("not_found",
                    "atom '" + atom.uid + "' has no storable '" + wantStorable + "'.", e);
            }

            if (string.IsNullOrEmpty(name)) return BindingsList(atom, wantStorable);

            // INVOKE. `storable` is REQUIRED even when only one provider currently publishes the
            // name: "Open UI" is not a rare command, and resolving a bare name across providers
            // would fire the right plugin today and the wrong one the day a second plugin publishes
            // it -- silently, behind a successful-looking reply.
            if (string.IsNullOrEmpty(wantStorable))
                return Err("bad_request",
                    "invoking requires 'storable' as well as 'name'. Command names are "
                    + "not unique across plugins ('Open UI' is published by several), so a bare "
                    + "name could fire the wrong plugin's command. Omit 'name' to list what each "
                    + "storable publishes, then invoke with both.");

            return BindingsInvoke(atom, wantStorable, name, args);
        }

        /// <summary>Every provider under `atom` (or just `wantStorable`), with the command names it
        /// publishes right now.</summary>
        JSONNode BindingsList(Atom atom, string wantStorable)
        {
            var providers = new JSONArray();
            int probed = 0;
            foreach (JSONStorable storable in BindingCandidates(atom, wantStorable))
            {
                string id = storable.storeId ?? "";
                probed++;

                List<JSONStorableAction> actions;
                List<object> raw = AskForBindings(storable, out actions);
                // NOT a provider: it ignored the message. Listing it with an empty command array
                // would read as "this plugin has no commands", which is a different claim.
                if (raw == null || raw.Count == 0) continue;

                var row = new JSONClass();
                row["storable"] = id;
                var names = new JSONArray();
                foreach (var a in actions) names.Add(new JSONData(a.name ?? ""));
                row["commands"] = names;

                // Keybindings lets a provider prepend metadata (its "Namespace" string). It is not
                // invokable -- there is no delegate behind it -- so it is reported apart from the
                // commands rather than mixed in with them.
                var meta = new JSONArray();
                foreach (object o in raw)
                {
                    var s = o as JSONStorableString;
                    if (s == null) continue;
                    var m = new JSONClass();
                    m["name"] = s.name ?? "";
                    m["value"] = s.val ?? "";
                    meta.Add(m);
                }
                if (meta.Count > 0) row["metadata"] = meta;
                providers.Add(row);
            }

            var content = new JSONClass();
            content["atom"] = atom.uid;
            content["providers"] = providers;
            content["probed"].AsInt = probed;
            if (providers.Count == 0)
                // An unexplained zero is the failure mode this project keeps meeting. It is
                // especially misleading HERE, because a zero from a host whose plugins are all
                // non-providers looks identical to a zero from a host we failed to enumerate --
                // which is exactly the bug the live run found.
                content["zeroMeans"] =
                    "No storable here ANSWERED the protocol. `probed` says how many were asked: a "
                    + "zero there means none could be found to ask (check `scope`/`atom`), while a "
                    + "non-zero means they were asked and none speaks this protocol -- try "
                    + "vam_core_invoke_action for their registered actions instead.";
            content["providersMeans"] =
                "Commands published via the Keybindings actions-provider protocol -- SEPARATE from "
                + "vam_core_invoke_action's registered actions, and usually far more numerous. "
                + "'probed' counts storables asked; only those that ANSWERED are listed, so a "
                + "storable's absence means it does not speak this protocol, not that it has no "
                + "commands. The list is rebuilt by the plugin on each request, so it can change "
                + "with the plugin's state.";
            return Ok(content);
        }

        /// <summary>
        /// The storables to ask, as the UNION of two sources -- because neither alone is complete.
        ///
        /// MEASURED LIVE: on the SESSION host, `GetStorableIDs()` returns EMPTY while
        /// `GetStorableByID(id)` returns the real script. So a sweep that trusted the enumeration
        /// reported `probed: 0` for BrowserAssist and then invoked one of its commands successfully
        /// moments later. When a `storable` is NAMED, resolve it directly; when sweeping, add the
        /// scripts hanging off the atom's PluginManager -- the route `list_plugins` already walks,
        /// and where session plugins actually live.
        /// </summary>
        static List<JSONStorable> BindingCandidates(Atom atom, string wantStorable)
        {
            var found = new List<JSONStorable>();
            var seen = new List<string>();
            if (!string.IsNullOrEmpty(wantStorable))
            {
                var only = atom.GetStorableByID(wantStorable);
                if (only != null) { found.Add(only); return found; }
                // The direct lookup MISSING is not the end of it: the sweep also reaches scripts
                // through the PluginManager, and a storable it advertised must stay addressable
                // here. Falling straight through to "no such storable" is what made the listing
                // name targets its sibling call could not find.
                var byManager = atom.GetStorableByID("PluginManager") as MVRPluginManager;
                if (byManager != null)
                {
                    foreach (var plugin in PluginsOf(byManager))
                    {
                        if (plugin == null || plugin.scriptControllers == null) continue;
                        foreach (var controller in plugin.scriptControllers)
                        {
                            if (controller == null || controller.script == null) continue;
                            if ((controller.script.storeId ?? "") != wantStorable) continue;
                            found.Add(controller.script);
                            return found;
                        }
                    }
                }
                return found;
            }
            foreach (string id in atom.GetStorableIDs())
            {
                var storable = atom.GetStorableByID(id);
                if (storable == null) continue;
                found.Add(storable);
                seen.Add(storable.storeId ?? id);
            }
            var pm = atom.GetStorableByID("PluginManager") as MVRPluginManager;
            if (pm != null)
            {
                foreach (var mp in PluginsOf(pm))
                {
                    if (mp == null || mp.scriptControllers == null) continue;
                    foreach (var sc in mp.scriptControllers)
                    {
                        if (sc == null || sc.script == null) continue;
                        string sid = sc.script.storeId ?? "";
                        if (seen.Contains(sid)) continue;   // already enumerated -- ask it once
                        seen.Add(sid);
                        found.Add(sc.script);
                    }
                }
            }
            return found;
        }

        /// <summary>Fire one published command, after the same guards `ui click` applies to a
        /// label -- for the same reason: a NAME is all we have to judge by.</summary>
        JSONNode BindingsInvoke(Atom atom, string storableId, string name, JSONNode args)
        {
            var content = new JSONClass();
            content["atom"] = atom.uid;
            content["storable"] = storableId;
            content["name"] = name;

            // THROUGH THE SAME CANDIDATE SET THE LISTING USES, not `GetStorableByID` alone. The
            // listing unions the enumeration with the PluginManager's scripts; resolving the invoke
            // through only one of those two meant a storable the listing had just ADVERTISED could
            // come back `not_found` here (review seat). A reply that names a target its sibling call
            // cannot find is worse than one that never named it.
            JSONStorable storable = null;
            foreach (JSONStorable candidate in BindingCandidates(atom, storableId))
            {
                storable = candidate;
                break;
            }
            List<JSONStorableAction> actions;
            AskForBindings(storable, out actions);

            JSONStorableAction match = null;
            var available = new JSONArray();
            foreach (var a in actions)
            {
                available.Add(new JSONData(a.name ?? ""));
                // ORDINAL, case-sensitive: these names are shown to the caller verbatim by the
                // listing, so an exact match is always achievable, and a loose match could pick a
                // different command than the one the caller read.
                if (match == null && string.Equals(a.name, name, StringComparison.Ordinal))
                    match = a;
            }

            if (match == null)
            {
                content["commands"] = available;
                return Err("not_found",
                    "storable '" + storableId + "' publishes no command '" + name
                    + "'. Names are matched exactly, including case -- omit 'name' to list them.",
                    content);
            }

            // (The audio guard ran in BindingsOp, before this method was called at all -- see the
            // comment there for why it must not sit behind the existence check.)

            // GUARD 2 -- destructive-looking names escalate to `confirm`. A LABEL HEURISTIC, as on
            // ui click: a badly-named destructive command evades it exactly as any string match
            // would. It still catches the common case, and these lists are real -- BrowserAssist's
            // own bindings include VAR management. `_TruthyOr`, never `AsBool`: SimpleJSON reads the
            // string "no" as TRUE (P3-40), which would confirm a delete for a caller who declined.
            if (UiLooksDestructive(name) && !_TruthyOr(args["confirm"], false))
                return Err("confirm_required",
                    "'" + name + "' looks destructive -- resend with confirm: true to "
                    + "proceed (it was NOT invoked)", content);

            // GUARD 2b -- `interactable`, checked for the same reason `ui click` checks it on a
            // widget: a plugin that sets it false has DECLARED this command invalid in the current
            // state, and running its handler anyway is not control, it is a way to reach states the
            // author excluded. It defaults TRUE in VaM, so a plugin that never touches it is
            // unaffected.
            if (!match.interactable)
                return Err("bad_request",
                    "'" + name + "' is not interactable right now -- the plugin has "
                    + "declared it invalid in the current state, and it was NOT invoked.", content);

            // GUARD 3 -- a binding with no delegate behind it. Rare, but a provider that builds its
            // list conditionally can leave one null, and invoking it would be a NullReference the
            // caller would read as a bridge fault.
            if (match.actionCallback == null)
                return Err("provider_error",
                    "'" + name + "' has no callback attached -- the plugin published the "
                    + "name without a handler, so there is nothing to invoke.", content);

            try { match.actionCallback(); }
            catch (Exception e)
            {
                return Err("provider_error",
                    "'" + name + "' threw: " + e.Message, content);
            }

            content["invoked"].AsBool = true;
            content["observable"].AsBool = false;
            content["verifyMeans"] =
                "The command ran without throwing; this op did not observe WHAT it did. A binding "
                + "is a plain delegate with no backing param, so there is nothing to diff -- unlike "
                + "vam_core_ui_click, which can diff its widget's owning storable. Confirm the "
                + "effect yourself: vam_core_capture, vam_core_ui_tree, or a get_param on "
                + "whatever the command was expected to change.";
            return Ok(content);
        }

        /// <summary>
        /// Ask one storable for its bindings. Returns null when it does not answer -- which is the
        /// NORMAL case, since most storables are not actions providers.
        ///
        /// `SendMessageOptions.DontRequireReceiver` is what makes a sweep safe: with RequireReceiver
        /// Unity throws for every object lacking the method, which here would be almost all of them.
        /// </summary>
        static List<object> AskForBindings(JSONStorable storable, out List<JSONStorableAction> actions)
        {
            actions = new List<JSONStorableAction>();
            if (storable == null) return null;
            var raw = new List<object>();
            try
            {
                // THE METHOD NAME IS SPELT OUT HERE ON PURPOSE, not hoisted to a const:
                // source_lint allows SendMessage ONLY when its first argument is a string literal
                // at the call site, so the exact name a reviewer must agree to is always visible in
                // the diff. A const would satisfy the compiler and defeat the gate.
                storable.SendMessage("OnBindingsListRequested", raw,
                                     SendMessageOptions.DontRequireReceiver);
            }
            catch (Exception)
            {
                // A provider whose OnBindingsListRequested throws (BrowserAssist's own is wrapped in
                // a try/catch precisely because that happens) must not take the whole sweep with it.
                // Whatever it managed to add before throwing is still real, so it is kept.
            }
            foreach (object o in raw)
            {
                var a = o as JSONStorableAction;
                if (a != null && !string.IsNullOrEmpty(a.name)) actions.Add(a);
            }
            return raw;
        }
    }
}
