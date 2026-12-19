// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
//
// App scope: a BepInEx plugin publishes MCP tools with the same four-storable ABI a scene plugin
// uses, on a JSONStorable of its own that lives outside every atom. The bridge lists it as scope
// "app" with the plugin's GUID in `atom`, and re-finds it at call time by GUID and storeId.
//
// WHO OWNS A STORABLE. Every BepInEx plugin sits on ONE shared "BepInEx_Manager" GameObject
// (verified live), so a storable's GameObject says nothing about whose it is. Its CLASS's
// assembly does: a storable belongs to the plugin whose DLL defines that class. Text a
// plugin writes (a name, a manifest field) never decides ownership.
using System;
using System.Collections.Generic;
using System.Reflection;
using BepInEx;
using BepInEx.Bootstrap;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // The only places the bridge asks which assembly an object or a callback comes from.
        // Seams because the unit tier compiles stubs, bridge and tests into ONE assembly.
        internal static readonly Func<object, Assembly> DefaultAssemblyOfType = o => o.GetType().Assembly;
        internal static Func<object, Assembly> AssemblyOfType = DefaultAssemblyOfType;
        // A DynamicMethod has no DeclaringType: null, which AppCallbackProblem refuses because null
        // is not the storable's assembly.
        internal static readonly Func<Delegate, Assembly> DefaultAssemblyOfDelegate =
            d => d.Method == null || d.Method.DeclaringType == null ? null : d.Method.DeclaringType.Assembly;
        internal static Func<Delegate, Assembly> AssemblyOfDelegate = DefaultAssemblyOfDelegate;

        /// <summary>Each loaded plugin's assembly, mapped to that plugin. An assembly more than one
        /// plugin claims is left out of the map and listed in `ambiguous` instead.</summary>
        internal static Dictionary<Assembly, PluginInfo> AppOwners(IEnumerable<PluginInfo> infos,
            out List<Assembly> ambiguous)
        {
            var owners = new Dictionary<Assembly, PluginInfo>();
            ambiguous = new List<Assembly>();
            foreach (var info in infos)
            {
                if (info == null || info.Instance == null || info.Metadata == null) continue;
                Assembly asm = AssemblyOfType(info.Instance);
                if (ambiguous.Contains(asm)) continue;
                if (owners.ContainsKey(asm))
                {
                    owners.Remove(asm);
                    ambiguous.Add(asm);
                    continue;
                }
                owners[asm] = info;
            }
            return owners;
        }

        /// <summary>One app host the app-host rule accepts.</summary>
        sealed class AppHost
        {
            internal JSONStorable Storable;
            internal PluginInfo Owner;
            internal string Manifest;
        }

        /// <summary>Every app host, found by the app-host rule: a storable outside every atom, on a
        /// plugin GameObject, whose class's assembly belongs to exactly one plugin (the bridge is not
        /// one), carrying a manifest, and the only one of its plugin with its storeId. Hosts rejected as
        /// ambiguous or duplicate go to `skipped` when it is given; one with no owning plugin or no
        /// readable manifest is left out silently. The sweep lists these and a call re-finds its
        /// host here, so both use the same ownership rule.</summary>
        List<AppHost> AppHosts(JSONArray skipped)
        {
            var plugins = new List<PluginInfo>();
            foreach (var info in Chainloader.PluginInfos.Values)
                if (info != null && !ReferenceEquals(info.Instance, this)) plugins.Add(info);
            List<Assembly> ambiguous;
            var owners = AppOwners(plugins, out ambiguous);

            // ONE walk over the distinct GameObjects: every BepInEx plugin shares one.
            var candidates = new List<AppHost>();
            var walked = new List<GameObject>();
            foreach (var info in plugins)
            {
                if (info.Instance == null) continue;
                GameObject go = info.Instance.gameObject;
                if (go == null || walked.Contains(go)) continue;
                walked.Add(go);
                foreach (var st in go.GetComponentsInChildren<JSONStorable>(true))
                {
                    if (st == null || st.containingAtom != null) continue;
                    JSONStorableString m;
                    try { m = st.GetStringJSONParam(ManifestParam); }
                    catch (Exception) { continue; }
                    if (m == null || string.IsNullOrEmpty(m.val)) continue;
                    Assembly asm = AssemblyOfType(st);
                    PluginInfo owner;
                    if (owners.TryGetValue(asm, out owner))
                    {
                        candidates.Add(new AppHost { Storable = st, Owner = owner, Manifest = m.val });
                    }
                    else if (ambiguous.Contains(asm) && skipped != null)
                    {
                        AddSkip(skipped, ClaimantGuids(plugins, asm), "app", st.storeId ?? "",
                            "app: assembly claimed by more than one BepInEx plugin");
                    }
                }
            }

            // Grouping pre-pass: two hosts of one plugin with one storeId are BOTH dropped (never
            // guess which one a call means, never first-wins).
            var counts = new Dictionary<string, int>();
            foreach (var h in candidates)
            {
                string k = HostOf(h);
                int n;
                counts[k] = counts.TryGetValue(k, out n) ? n + 1 : 1;
            }
            var hosts = new List<AppHost>();
            var reported = new HashSet<string>();
            foreach (var h in candidates)
            {
                string k = HostOf(h);
                if (counts[k] == 1) { hosts.Add(h); continue; }
                if (skipped != null && reported.Add(k))
                    AddSkip(skipped, h.Owner.Metadata.GUID, "app", h.Storable.storeId ?? "",
                        "app: duplicate storeId in one plugin");
            }
            return hosts;
        }

        static string HostOf(AppHost h)
        {
            string guid = h.Owner.Metadata.GUID ?? "";
            return guid.Length + ":" + guid + "|" + (h.Storable.storeId ?? "");
        }

        static string ClaimantGuids(List<PluginInfo> plugins, Assembly asm)
        {
            var guids = new List<string>();
            foreach (var info in plugins)
                if (info.Instance != null && info.Metadata != null && AssemblyOfType(info.Instance) == asm)
                    guids.Add(info.Metadata.GUID);
            guids.Sort(StringComparer.Ordinal);
            return string.Join(",", guids.ToArray());
        }

        /// <summary>The manifest sweep's BepInEx pass.</summary>
        void AppPass(JSONArray found, HashSet<string> seen, JSONArray skipped)
        {
            foreach (var h in AppHosts(skipped))
            {
                var plugin = new JSONClass();
                plugin["name"] = h.Owner.Metadata.Name ?? "";
                plugin["version"] = h.Owner.Metadata.Version == null ? "" : h.Owner.Metadata.Version.ToString();
                var extra = new JSONClass();
                extra["plugin"] = plugin;
                AddProviderRow(h.Storable, h.Manifest, "app", h.Owner.Metadata.GUID, "bepinex", null, extra,
                    found, seen, skipped);
            }
        }

        /// <summary>Why an app host's invoke callback may not run, or null when it may. Every entry
        /// of the callback (GetInvocationList, not .Method, which names only the LAST entry of a
        /// combined delegate) must be declared in the assembly that defines the storable, which
        /// the app-host rule already tied to exactly one plugin. A null callback is refused too.</summary>
        static string AppCallbackProblem(JSONStorable st)
        {
            JSONStorableAction action = st.GetAction(InvokeAction);
            if (action == null || action.actionCallback == null)
                return "the plugin's invoke callback is missing, so nothing proves whose code a call "
                    + "would run; the call was not made";
            Assembly own = AssemblyOfType(st);
            foreach (Delegate entry in action.actionCallback.GetInvocationList())
            {
                if (entry == null || AssemblyOfDelegate(entry) != own)
                    return "the plugin's invoke callback runs code from outside the plugin's own DLL "
                        + "(something in VaM replaced it); the call was not made";
            }
            return null;
        }

        /// <summary>The app host a plugin-call names: the storable `storeId` of BepInEx plugin
        /// `guid`, re-found by the sweep's own rule (never a cached reference). Null, with a reason,
        /// when it is gone or the sweep would refuse it.</summary>
        JSONStorable ResolveAppStorable(string guid, string storeId, out string err)
        {
            PluginInfo info;
            if (string.IsNullOrEmpty(guid) || !Chainloader.PluginInfos.TryGetValue(guid, out info)
                || info == null || info.Instance == null || ReferenceEquals(info.Instance, this))
            {
                err = "no BepInEx plugin '" + guid + "' is loaded";
                return null;
            }
            foreach (var h in AppHosts(null))
            {
                if (h.Owner.Metadata.GUID == guid && h.Storable.storeId == storeId)
                {
                    err = null;
                    return h.Storable;
                }
            }
            err = "BepInEx plugin '" + guid + "' has no usable storable '" + storeId
                + "' (gone, not in the plugin's own DLL, a duplicate storeId, or a DLL two plugins share)";
            return null;
        }
    }
}
