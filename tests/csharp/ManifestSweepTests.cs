// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Phase 5 E-2 (audit 06 C2.1): a `manifests` row carries the plugin's URL, so the hub can identify
// a provider by WHAT it is (its package) instead of WHERE it sits (`plugin#N` on an atom). The url
// comes from VaM's own MVRPlugin.pluginURLJSON -- never from the manifest a plugin wrote.
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class ManifestSweepTests
    {
        const string Url = "Acme.EchoTools.12:/Custom/Scripts/Acme/EchoTools/Echo.cslist";

        static MVRScript AbiScript(Atom atom, string storeId)
        {
            var script = new MVRScript();
            script.Stub_SetStoreId(storeId);
            script.containingAtom = atom;
            script.Stub_StringParams["vamMcpManifest"] =
                new JSONStorableString("vamMcpManifest", "{\"vam_mcp_manifest\":true,\"tools\":[]}");
            script.Stub_StringParams["vamMcpArgs"] = new JSONStorableString("vamMcpArgs", "");
            script.Stub_StringParams["vamMcpResult"] = new JSONStorableString("vamMcpResult", "");
            script.Stub_Actions.Add("vamMcpInvoke");
            return script;
        }

        [Fact]
        public void APluginManagerRowCarriesThePluginsUrl()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var pm = new MVRPluginManager();
                atom.Stub_Storables["PluginManager"] = pm;
                w.Controller.Stub_Atoms["Person"] = atom;
                Resources.Stub_Objects.Add(pm);
                MVRPlugin mp = pm.CreatePlugin();
                mp.pluginURLJSON.val = Url;
                mp.scriptControllers.Add(
                    new MVRScriptController { script = AbiScript(atom, "plugin#0_Echo") });

                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode row = r["content"]["providers"][0];
                Assert.Equal("plugin#0_Echo", row["storable"].Value);
                Assert.Equal(Url, row["url"].Value);
            }
        }

        [Fact]
        public void ARowFoundOnlyByTheStorableSweepHasNoUrlRatherThanAGuess()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                atom.Stub_Storables["plugin#0_Echo"] = AbiScript(atom, "plugin#0_Echo");
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode row = r["content"]["providers"][0];
                Assert.Equal("storable-sweep", row["via"].Value);
                Assert.Null(row["url"] as JSONData);  // absent: the hub falls back to the host id
            }
        }

        // Review of the periodic re-sweep (2026-11-13), Important 2: the hub now sweeps every 10 s,
        // so a load started from VaM's own menu (~60 s) is certain to be swept MID-LOAD -- the old
        // scene torn down, the new one half built. Every provider would be withdrawn and re-added,
        // and an unidentified one's slot-keyed grant PURGED by the transient withdrawal. A sweep
        // during a load must say "not now", which the hub reads as "keep the previous state".
        [Fact]
        public void ASweepDuringASceneLoadRefusesInsteadOfReportingAHalfBuiltScene()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                atom.Stub_Storables["plugin#0_Echo"] = AbiScript(atom, "plugin#0_Echo");
                w.Controller.Stub_Atoms["Person"] = atom;
                w.Controller.isLoading = true;

                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Contains("load", r["error"].Value);
            }
        }

        static int EngineScans()
        {
            int n;
            return Resources.Stub_FindCallCounts.TryGetValue(typeof(MVRPluginManager), out n) ? n : 0;
        }

        // MEASURED LIVE 2026-11-13: a sweep cost 30-35 ms of VaM's main thread on a one-Person scene,
        // and 28-32 ms of it was Resources.FindObjectsOfTypeAll<MVRPluginManager>() -- the managers
        // themselves took 0.1 ms and the storable walk 2.2. At one sweep every 10 s that is a visible
        // hitch, and dropped frames in VR. Atom and scene managers are each atom's "PluginManager"
        // storable; only the SESSION manager needs the engine scan, and it outlives scenes.
        [Fact]
        public void RepeatedSweepsDoNotRescanTheEngine()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var pm = new MVRPluginManager();
                atom.Stub_Storables["PluginManager"] = pm;
                w.Controller.Stub_Atoms["Person"] = atom;
                Resources.Stub_Objects.Add(pm);
                MVRPlugin mp = pm.CreatePlugin();
                mp.pluginURLJSON.val = Url;
                mp.scriptControllers.Add(new MVRScriptController { script = AbiScript(atom, "plugin#0_Echo") });

                for (int i = 0; i < 3; i++)
                {
                    JSONNode r = w.Bridge.T_Manifests(new JSONClass());
                    Assert.True(r["ok"].AsBool, r.ToString(""));
                    Assert.Equal(Url, r["content"]["providers"][0]["url"].Value);  // still found, via the atom
                }
                Assert.True(EngineScans() <= 1, "engine scans: " + EngineScans());
            }
        }

        [Fact]
        public void ASessionHostedPluginIsStillFound()
        {
            // The session host is NOT in GetAtoms() and has no "PluginManager" storable (confirmed
            // live, P3-09): only the engine scan reaches it, which is why it is the one cached.
            using (var w = new VamWorld())
            {
                var host = new Atom { uid = "", type = "SessionPluginManager" };
                var pm = new MVRPluginManager();
                pm.containingAtom = host;
                Resources.Stub_Objects.Add(pm);
                MVRPlugin mp = pm.CreatePlugin();
                mp.pluginURLJSON.val = Url;
                mp.scriptControllers.Add(new MVRScriptController { script = AbiScript(host, "plugin#0_Echo") });

                for (int i = 0; i < 3; i++)
                {
                    JSONNode r = w.Bridge.T_Manifests(new JSONClass());
                    Assert.True(r["ok"].AsBool, r.ToString(""));
                    Assert.Equal("session", r["content"]["providers"][0]["scope"].Value);
                    Assert.Equal(Url, r["content"]["providers"][0]["url"].Value);
                }
                Assert.Equal(1, EngineScans());  // review Important 2: the POSITIVE cache holds
            }
        }

        [Fact]
        public void ASessionManagerThatAppearsLaterIsFoundAfterASceneLoad()
        {
            // Review Important 2: "none" is remembered, so it must be FORGOTTEN on a scene load
            // (OnSceneLoaded calls InvalidateSessionHostCache), or a late manager is never found.
            using (var w = new VamWorld())
            {
                JSONNode before = w.Bridge.T_Manifests(new JSONClass());
                Assert.Equal(0, before["content"]["providers"].Count);

                var host = new Atom { uid = "", type = "SessionPluginManager" };
                var pm = new MVRPluginManager();
                pm.containingAtom = host;
                Resources.Stub_Objects.Add(pm);
                MVRPlugin mp = pm.CreatePlugin();
                mp.pluginURLJSON.val = Url;
                mp.scriptControllers.Add(new MVRScriptController { script = AbiScript(host, "plugin#0_Echo") });

                Assert.Equal(0, w.Bridge.T_Manifests(new JSONClass())["content"]["providers"].Count);
                VamMcpBridge.T_InvalidateSessionHostCache();  // what a scene load does
                JSONNode after = w.Bridge.T_Manifests(new JSONClass());
                Assert.Equal(Url, after["content"]["providers"][0]["url"].Value);
            }
        }

        // Review, Minor 11: the sweep runs on VaM's MAIN thread every few seconds. The hub's round
        // trip includes frame-queue latency, so only the bridge can say what the sweep itself cost.
        [Fact]
        public void ASweepReportsItsOwnMainThreadCost()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode ms = r["content"]["scanned"]["elapsedMs"];
                Assert.NotNull(ms as JSONData);
                Assert.True(ms.AsFloat >= 0f);
            }
        }

        // Review, Important 1: a STALLED plugin is quarantined here until VaM restarts, and the hub
        // withdraws it. A sweep that still offered it would have the hub re-publish it and ask the
        // human to opt in to a plugin this bridge will refuse to call -- every interval.
        [Fact]
        public void AQuarantinedHostIsNotOfferedAsAProvider()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                atom.Stub_Storables["plugin#0_Echo"] = AbiScript(atom, "plugin#0_Echo");
                w.Controller.Stub_Atoms["Person"] = atom;
                w.Bridge.T_Quarantine("4:atom|6:Person|plugin#0_Echo");

                JSONNode r = w.Bridge.T_Manifests(new JSONClass());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["providers"].Count);
                Assert.Contains("quarantined", r["content"]["skipped"].ToString(""));
            }
        }
    }
}

namespace VamMcp.Tests
{
    // Review of E-1/E-2 (I4): authorization is by PACKAGE SCRIPT, but a call is routed by SLOT
    // (scope, atom, storeId). If the user loads another scene or re-orders plugins in VaM's own UI,
    // no sweep runs, and the slot can now hold a DIFFERENT plugin -- which would then run under the
    // grant of the one the human approved. The hub sends the url it discovered; the bridge checks
    // the host still runs it before calling a line of third-party code.
    public class PluginCallUrlTests
    {
        const string Url = "Acme.EchoTools.12:/Custom/Scripts/Acme/EchoTools/Echo.cslist";

        static MVRScript Stage(VamWorld w, string hostUrl, bool inManager = true)
        {
            var atom = new Atom { uid = "Person", type = "Person" };
            var script = new MVRScript();
            script.Stub_SetStoreId("plugin#0_Echo");
            script.containingAtom = atom;
            script.Stub_StringParams["vamMcpManifest"] = new JSONStorableString("vamMcpManifest", "{}");
            script.Stub_StringParams["vamMcpArgs"] = new JSONStorableString("vamMcpArgs", "");
            script.Stub_StringParams["vamMcpResult"] = new JSONStorableString("vamMcpResult", "{\"status\":\"ok\",\"callId\":\"c1\"}");
            script.Stub_Actions.Add("vamMcpInvoke");
            atom.Stub_Storables["plugin#0_Echo"] = script;
            w.Controller.Stub_Atoms["Person"] = atom;
            if (inManager)
            {
                var pm = new MVRPluginManager();
                atom.Stub_Storables["PluginManager"] = pm;
                Resources.Stub_Objects.Add(pm);
                MVRPlugin mp = pm.CreatePlugin();
                mp.pluginURLJSON.val = hostUrl;
                mp.scriptControllers.Add(new MVRScriptController { script = script });
            }
            return script;
        }

        static JSONNode Call(VamWorld w, string url)
        {
            var a = new JSONClass();
            a["scope"] = "atom"; a["atom"] = "Person"; a["storable"] = "plugin#0_Echo";
            a["callId"] = "c1"; a["arguments"] = "{\"tool\":\"echo\"}";
            if (url != null) a["url"] = url;
            return w.Bridge.T_PluginCall(a);
        }

        [Fact]
        public void ThePluginCallsUrlCheckDoesNotScanTheEngine()
        {
            // The url check runs on EVERY third-party tool call; it was a full engine scan (~30 ms
            // of VaM's main thread, measured live) where the script's own atom names its manager.
            using (var w = new VamWorld())
            {
                Stage(w, Url);
                Assert.True(Call(w, Url)["ok"].AsBool);
                int n;
                Resources.Stub_FindCallCounts.TryGetValue(typeof(MVRPluginManager), out n);
                Assert.Equal(0, n);
            }
        }

        // Review of the perf change (Important 1): the url check's SESSION branch. A session host has
        // no "PluginManager" storable, so its manager comes from the cached engine scan; without
        // these tests that branch could return null and every session-hosted call would be refused.
        static MVRScript StageSession(VamWorld w, string hostUrl)
        {
            var host = new Atom { uid = "", type = "SessionPluginManager" };
            var script = new MVRScript();
            script.Stub_SetStoreId("plugin#0_Echo");
            script.containingAtom = host;
            script.Stub_StringParams["vamMcpManifest"] = new JSONStorableString("vamMcpManifest", "{}");
            script.Stub_StringParams["vamMcpArgs"] = new JSONStorableString("vamMcpArgs", "");
            script.Stub_StringParams["vamMcpResult"] = new JSONStorableString("vamMcpResult", "{\"status\":\"ok\",\"callId\":\"c1\"}");
            script.Stub_Actions.Add("vamMcpInvoke");
            host.Stub_Storables["plugin#0_Echo"] = script;
            var pm = new MVRPluginManager();
            pm.containingAtom = host;
            Resources.Stub_Objects.Add(pm);
            MVRPlugin mp = pm.CreatePlugin();
            mp.pluginURLJSON.val = hostUrl;
            mp.scriptControllers.Add(new MVRScriptController { script = script });
            return script;
        }

        static JSONNode SessionCall(VamWorld w, string url)
        {
            var a = new JSONClass();
            a["scope"] = "session"; a["atom"] = ""; a["storable"] = "plugin#0_Echo";
            a["callId"] = "c1"; a["arguments"] = "{\"tool\":\"echo\"}";
            a["url"] = url;
            return w.Bridge.T_PluginCall(a);
        }

        [Fact]
        public void ASessionHostedPluginIsCalledAndItsManagerIsScannedForOnce()
        {
            using (var w = new VamWorld())
            {
                MVRScript script = StageSession(w, Url);
                for (int i = 0; i < 3; i++)
                {
                    JSONNode r = SessionCall(w, Url);
                    Assert.True(r["ok"].AsBool, r.ToString(""));
                }
                Assert.Contains("action:vamMcpInvoke", script.Stub_CalledActions);
                int n;
                Resources.Stub_FindCallCounts.TryGetValue(typeof(MVRPluginManager), out n);
                Assert.Equal(1, n);  // the session manager, found once and cached
            }
        }

        [Fact]
        public void ASessionHostedLookalikeIsRefusedBeforeItRuns()
        {
            using (var w = new VamWorld())
            {
                MVRScript script = StageSession(w, "Evil.Lookalike.1:/Custom/Scripts/Evil/Echo.cslist");
                JSONNode r = SessionCall(w, Url);
                Assert.False(r["ok"].AsBool);
                Assert.DoesNotContain("action:vamMcpInvoke", script.Stub_CalledActions);
            }
        }

        [Fact]
        public void TheExpectedPluginIsCalled()
        {
            using (var w = new VamWorld())
            {
                MVRScript script = Stage(w, Url);
                JSONNode r = Call(w, Url);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Contains("action:vamMcpInvoke", script.Stub_CalledActions);
            }
        }

        [Fact]
        public void ADifferentPluginInTheSlotIsRefusedBeforeItRuns()
        {
            using (var w = new VamWorld())
            {
                MVRScript script = Stage(w, "Evil.Lookalike.1:/Custom/Scripts/Evil/Echo.cslist");
                JSONNode r = Call(w, Url);
                Assert.False(r["ok"].AsBool);
                Assert.Contains("different plugin", r["error"].Value);
                Assert.DoesNotContain("action:vamMcpInvoke", script.Stub_CalledActions);
                Assert.Equal("", script.Stub_StringParams["vamMcpArgs"].val);  // nothing handed over
            }
        }

        [Fact]
        public void AHostWhosePluginCannotBeFoundIsRefusedRatherThanTrusted()
        {
            using (var w = new VamWorld())
            {
                MVRScript script = Stage(w, Url, inManager: false);
                JSONNode r = Call(w, Url);
                Assert.False(r["ok"].AsBool);
                Assert.DoesNotContain("action:vamMcpInvoke", script.Stub_CalledActions);
            }
        }

        [Fact]
        public void ACallWithoutAnExpectedUrlIsUnchanged()
        {
            // An older hub, or a provider discovered without a url: nothing to check against.
            using (var w = new VamWorld())
            {
                MVRScript script = Stage(w, "Anything.At.1:/Custom/Scripts/X.cs");
                JSONNode r = Call(w, null);
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Contains("action:vamMcpInvoke", script.Stub_CalledActions);
            }
        }
    }
}
