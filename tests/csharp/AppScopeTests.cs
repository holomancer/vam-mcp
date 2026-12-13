// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// App-scope plugin tools (spec docs/superpowers/specs/2026-12-11-app-plugin-tools-design.md): a
// BepInEx plugin publishes the four-storable ABI on a JSONStorable of its own, outside every atom.
// The bridge lists it with scope "app" and the plugin's GUID in `atom`, and calls it there.
using System;
using BepInEx;
using BepInEx.Bootstrap;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class AppScopeTests
    {
        public class FakePlugin : BaseUnityPlugin { }

        internal const string Guid = "holomancer.vammcp.apptoolssample";

        /// <summary>A plugin on `go` (BepInEx puts every plugin on one shared GameObject).</summary>
        internal static FakePlugin StagePlugin(GameObject go, string guid, string name, string version)
        {
            var plugin = new FakePlugin();
            plugin.Stub_BindGameObject(go);
            go.Stub_AddComponent(plugin);
            var info = new PluginInfo
            {
                Metadata = new BepInPlugin(guid, name, version),
                Instance = plugin,
                Location = "C:/VaM/BepInEx/plugins/" + name + ".dll",
            };
            plugin.Info = info;
            Chainloader.PluginInfos[guid] = info;
            return plugin;
        }

        /// <summary>A JSONStorable with the four ABI storables, named through overrideId.</summary>
        internal static JSONStorable StageAbi(GameObject go, string storeId, string result)
        {
            var st = new JSONStorable();
            st.Stub_BindGameObject(go);
            go.Stub_AddComponent(st);
            st.overrideId = storeId;
            st.Stub_StringParams["vamMcpManifest"] = new JSONStorableString("vamMcpManifest", "{}");
            st.Stub_StringParams["vamMcpArgs"] = new JSONStorableString("vamMcpArgs", "");
            st.Stub_StringParams["vamMcpResult"] = new JSONStorableString("vamMcpResult", result);
            // Registered with a callback, as VamMcpTools does: the call checks whose code it is.
            st.RegisterAction(new JSONStorableAction("vamMcpInvoke", () => { }));
            return st;
        }

        internal static JSONClass AppCall(string guid, string storeId)
        {
            var a = new JSONClass();
            a["scope"] = "app";
            a["atom"] = guid;
            a["storable"] = storeId;
            a["arguments"] = "{\"tool\":\"echo\"}";
            a["callId"] = "c1";
            return a;
        }

        [Fact]
        public void AnAppStorableIsListedWithItsGuidInAtom()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                StageAbi(go, "vamMcp", "");

                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                JSONNode rows = r["content"]["providers"];
                Assert.Equal(1, rows.Count);
                Assert.Equal("app", rows[0]["scope"].Value);
                Assert.Equal(Guid, rows[0]["atom"].Value);
                Assert.Equal("vamMcp", rows[0]["storable"].Value);
                Assert.Equal("App Tools Sample", rows[0]["plugin"]["name"].Value);
                Assert.Equal("1.2.3", rows[0]["plugin"]["version"].Value);
                Assert.True(rows[0]["callable"].AsBool);
                Assert.True(r["content"]["scanned"]["appMs"] != null);
            }
        }

        [Fact]
        public void AnAppCallRoundTrips()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                var st = StageAbi(go, "vamMcp", "{\"status\":\"ok\",\"callId\":\"c1\",\"content\":{\"x\":1}}");

                JSONNode r = w.Bridge.T_PluginCall(AppCall(Guid, "vamMcp"));

                Assert.True(r["ok"].AsBool, r.ToString());
                Assert.Contains("action:vamMcpInvoke", st.Stub_CalledActions);
                Assert.Equal("{\"tool\":\"echo\"}", st.Stub_StringParams["vamMcpArgs"].val);
            }
        }

        // --- Task 3: ownership, duplicates and lifecycle --------------------------------------------
        // The unit tier compiles stubs, bridge and tests into ONE assembly, so "which DLL defines
        // this class" is staged through the AssemblyOfType seam: each object below is mapped to a
        // distinct real assembly; anything unmapped keeps the default (the test assembly).

        static readonly System.Reflection.Assembly AsmA = typeof(Uri).Assembly;
        static readonly System.Reflection.Assembly AsmB = typeof(FactAttribute).Assembly;

        static System.Collections.Generic.Dictionary<object, System.Reflection.Assembly> MapAssemblies()
        {
            var map = new System.Collections.Generic.Dictionary<object, System.Reflection.Assembly>();
            VamMcpBridge.AssemblyOfType = o =>
            {
                System.Reflection.Assembly a;
                return map.TryGetValue(o, out a) ? a : VamMcpBridge.DefaultAssemblyOfType(o);
            };
            return map;
        }

        static JSONNode AppRows(JSONNode sweep)
        {
            var rows = new JSONArray();
            JSONNode all = sweep["content"]["providers"];
            for (int i = 0; i < all.Count; i++) if (all[i]["scope"].Value == "app") rows.Add(all[i]);
            return rows;
        }

        [Fact]
        public void AnAssemblyTwoPluginsClaimIsSkippedAsAmbiguous()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                StagePlugin(go, "other.plugin", "Other", "1.0.0");   // same DLL as the first
                StageAbi(go, "vamMcp", "{\"status\":\"ok\",\"callId\":\"c1\",\"content\":{}}");

                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                Assert.Equal(0, AppRows(r).Count);
                Assert.Contains("app: assembly claimed by more than one BepInEx plugin",
                    r["content"]["skipped"].ToString(""));
                Assert.False(w.Bridge.T_PluginCall(AppCall(Guid, "vamMcp"))["ok"].AsBool);
            }
        }

        [Fact]
        public void AStorableFromAnotherAssemblyIsNotAttributed()
        {
            using (var w = new VamWorld())
            {
                var map = MapAssemblies();
                var go = new GameObject();
                map[StagePlugin(go, Guid, "App Tools Sample", "1.2.3")] = AsmA;
                StageAbi(go, "vamMcp", "");   // a forgery: its class is not in the plugin's DLL

                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                Assert.Equal(0, AppRows(r).Count);
            }
        }

        [Fact]
        public void AnAtomHostedStorableIsNotAnAppRow()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                var st = StageAbi(go, "vamMcp", "");
                st.containingAtom = new Atom { uid = "Person", type = "Person" };

                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                Assert.Equal(0, AppRows(r).Count);
            }
        }

        [Fact]
        public void AStorableWithoutTheManifestIsIgnored()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                var st = StageAbi(go, "vamMcp", "");
                st.Stub_StringParams.Remove("vamMcpManifest");

                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                Assert.Equal(0, AppRows(r).Count);
                Assert.Equal(0, r["content"]["skipped"].Count);
            }
        }

        [Fact]
        public void TwoStorablesWithOneStoreIdInOnePluginAreBothDropped()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                StageAbi(go, "vamMcp", "{\"status\":\"ok\",\"callId\":\"c1\",\"content\":{}}");
                StageAbi(go, "vamMcp", "{\"status\":\"ok\",\"callId\":\"c1\",\"content\":{}}");

                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                Assert.Equal(0, AppRows(r).Count);
                Assert.Contains("app: duplicate storeId in one plugin", r["content"]["skipped"].ToString(""));
                Assert.False(w.Bridge.T_PluginCall(AppCall(Guid, "vamMcp"))["ok"].AsBool);
            }
        }

        [Fact]
        public void TheSameStoreIdInTwoPluginsGivesTwoRows()
        {
            using (var w = new VamWorld())
            {
                var map = MapAssemblies();
                var go = new GameObject();
                map[StagePlugin(go, Guid, "App Tools Sample", "1.2.3")] = AsmA;
                map[StagePlugin(go, "other.plugin", "Other", "1.0.0")] = AsmB;
                var stA = StageAbi(go, "vamMcp", "{\"status\":\"ok\",\"callId\":\"c1\",\"content\":{}}");
                var stB = StageAbi(go, "vamMcp", "{\"status\":\"ok\",\"callId\":\"c1\",\"content\":{}}");
                map[stA] = AsmA;
                map[stB] = AsmB;
                // Each plugin's invoke callback is its own DLL's code (the Task 4 callback check).
                JSONStorableAction.ActionCallback cbA = () => { }, cbB = () => { stB.overrideId = "vamMcp"; };
                stA.GetAction("vamMcpInvoke").actionCallback = cbA;
                stB.GetAction("vamMcpInvoke").actionCallback = cbB;
                VamMcpBridge.AssemblyOfDelegate = d => d.Method == cbA.Method ? AsmA
                    : d.Method == cbB.Method ? AsmB : VamMcpBridge.DefaultAssemblyOfDelegate(d);

                JSONNode rows = AppRows(w.Bridge.T_Manifests(new JSONClass()));
                Assert.Equal(2, rows.Count);
                Assert.NotEqual(rows[0]["atom"].Value, rows[1]["atom"].Value);

                // A stall quarantines ONE host key; the other plugin's same-named host stays callable.
                w.Bridge.T_Quarantine("3:app|" + Guid.Length + ":" + Guid + "|vamMcp");
                JSONNode after = AppRows(w.Bridge.T_Manifests(new JSONClass()));
                Assert.Equal(1, after.Count);
                Assert.Equal("other.plugin", after[0]["atom"].Value);
                Assert.True(w.Bridge.T_PluginCall(AppCall("other.plugin", "vamMcp"))["ok"].AsBool);
                Assert.False(w.Bridge.T_PluginCall(AppCall(Guid, "vamMcp"))["ok"].AsBool);
            }
        }

        [Fact]
        public void TheBridgeItselfIsExcluded()
        {
            using (var w = new VamWorld())
            {
                var map = MapAssemblies();
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                w.Bridge.Stub_BindGameObject(go);
                go.Stub_AddComponent(w.Bridge);
                Chainloader.PluginInfos["vam.mcp.bridge"] = new PluginInfo
                {
                    Metadata = new BepInPlugin("vam.mcp.bridge", "VaM MCP", "1.0.1"),
                    Instance = w.Bridge,
                };
                map[w.Bridge] = AsmB;
                map[StageAbi(go, "vamMcp", "")] = AsmB;   // a storable of the bridge's own DLL

                JSONNode rows = AppRows(w.Bridge.T_Manifests(new JSONClass()));

                Assert.Equal(0, rows.Count);
            }
        }

        [Fact]
        public void ANullInstanceIsSkipped()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                Chainloader.PluginInfos["broken.plugin"] = new PluginInfo
                {
                    Metadata = new BepInPlugin("broken.plugin", "Broken", "1.0.0"),
                    Instance = null,
                };
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                StageAbi(go, "vamMcp", "");

                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, AppRows(r).Count);
                Assert.False(w.Bridge.T_PluginCall(AppCall("broken.plugin", "vamMcp"))["ok"].AsBool);
            }
        }

        [Fact]
        public void AnInactiveGameObjectIsStillFound()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                var plugin = StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                var child = new GameObject();
                child.SetActive(false);
                var st = StageAbi(child, "vamMcp", "");
                plugin.Stub_Children.Add(st);

                JSONNode rows = AppRows(w.Bridge.T_Manifests(new JSONClass()));

                Assert.Equal(1, rows.Count);
            }
        }

        [Fact]
        public void ThePluginGoneBetweenSweepAndCallIsItemMissing()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                StageAbi(go, "vamMcp", "{\"status\":\"ok\",\"callId\":\"c1\",\"content\":{}}");
                Assert.Equal(1, AppRows(w.Bridge.T_Manifests(new JSONClass())).Count);

                Chainloader.PluginInfos.Remove(Guid);
                JSONNode r = w.Bridge.T_PluginCall(AppCall(Guid, "vamMcp"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("item_missing", r["category"].Value);
            }
        }

        // --- Task 4: the callback check (spec 6.3) ------------------------------------------------

        const string OkResult = "{\"status\":\"ok\",\"callId\":\"c1\",\"content\":{}}";

        static void ForeignDelegates(JSONStorableAction.ActionCallback foreign)
        {
            VamMcpBridge.AssemblyOfDelegate = d =>
                d.Method == foreign.Method ? AsmA : VamMcpBridge.DefaultAssemblyOfDelegate(d);
        }

        [Fact]
        public void ASwappedCallbackIsRefused()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                var st = StageAbi(go, "vamMcp", OkResult);
                bool foreignRan = false;
                JSONStorableAction.ActionCallback foreign = () => { foreignRan = true; };
                ForeignDelegates(foreign);
                st.GetAction("vamMcpInvoke").actionCallback = foreign;

                JSONNode r = w.Bridge.T_PluginCall(AppCall(Guid, "vamMcp"));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("callback", r["error"].Value);
                Assert.False(foreignRan);
            }
        }

        [Fact]
        public void ACallbackWithNoDeclaringTypeIsRefusedWithItsReason()
        {
            // Final review minor: a DynamicMethod has no DeclaringType, so reading its assembly
            // threw and the refusal lost its reason. It must be the ordinary callback refusal.
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                var st = StageAbi(go, "vamMcp", OkResult);
                var dm = new System.Reflection.Emit.DynamicMethod("foreign", null, Type.EmptyTypes);
                dm.GetILGenerator().Emit(System.Reflection.Emit.OpCodes.Ret);
                st.GetAction("vamMcpInvoke").actionCallback = (JSONStorableAction.ActionCallback)
                    dm.CreateDelegate(typeof(JSONStorableAction.ActionCallback));

                JSONNode r = w.Bridge.T_PluginCall(AppCall(Guid, "vamMcp"));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("outside the plugin's own DLL", r["error"].Value);
            }
        }

        [Fact]
        public void ACombinedCallbackWithAForeignEntryIsRefused()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                var st = StageAbi(go, "vamMcp", OkResult);
                bool foreignRan = false, originalRan = false;
                JSONStorableAction.ActionCallback foreign = () => { foreignRan = true; };
                JSONStorableAction.ActionCallback original = () => { originalRan = true; };
                ForeignDelegates(foreign);
                // The original LAST: `.Method` alone names only the last entry and would pass.
                st.GetAction("vamMcpInvoke").actionCallback = foreign + original;

                JSONNode r = w.Bridge.T_PluginCall(AppCall(Guid, "vamMcp"));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Contains("callback", r["error"].Value);
                Assert.False(foreignRan);
                Assert.False(originalRan);
            }
        }

        [Fact]
        public void ANullCallbackIsRefused()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                var st = StageAbi(go, "vamMcp", OkResult);
                st.GetAction("vamMcpInvoke").actionCallback = null;

                JSONNode r = w.Bridge.T_PluginCall(AppCall(Guid, "vamMcp"));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Contains("callback", r["error"].Value);
                Assert.DoesNotContain("action:vamMcpInvoke", st.Stub_CalledActions);
            }
        }

        [Fact]
        public void CoreOpsCannotReachAnAppHost()
        {
            using (var w = new VamWorld())
            {
                var go = new GameObject();
                StagePlugin(go, Guid, "App Tools Sample", "1.2.3");
                var st = StageAbi(go, "vamMcp", "");

                var get = new JSONClass();
                get["atom"] = Guid; get["storable"] = "vamMcp"; get["param"] = "vamMcpArgs";
                var set = new JSONClass();
                set["atom"] = Guid; set["storable"] = "vamMcp"; set["param"] = "vamMcpArgs";
                set["value"] = "tampered";
                var act = new JSONClass();
                act["atom"] = Guid; act["storable"] = "vamMcp"; act["action"] = "vamMcpInvoke";

                foreach (var op in new[] { Op("get_param", get), Op("set_param", set), Op("invoke_action", act) })
                {
                    JSONNode r = w.Bridge.T_Dispatch(op, "r1");
                    Assert.False(r["ok"].AsBool, r.ToString(""));
                    // A core op resolves atoms by uid only; a GUID is no atom (not_found or
                    // item_missing, whichever lookup refuses first).
                    Assert.Contains(r["category"].Value, new[] { "not_found", "item_missing" });
                }
                Assert.Equal("", st.Stub_StringParams["vamMcpArgs"].val);
                Assert.DoesNotContain("action:vamMcpInvoke", st.Stub_CalledActions);
            }
        }

        static JSONClass Op(string tool, JSONClass args)
        {
            var o = new JSONClass();
            o["tool"] = tool;
            o["arguments"] = args;
            return o;
        }
    }
}
