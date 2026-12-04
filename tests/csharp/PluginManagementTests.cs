// P3-09 plugin management at all three scopes.
//
// Wraps VaM's own MVRPluginManager (storable id "PluginManager"): CreatePlugin() then set the
// returned plugin's pluginURLJSON.val -- the exact path VaM's own UI drives -- and
// RemovePluginWithUID to take one away. The three scopes differ ONLY in which atom hosts the
// manager, so scope resolution is one function rather than three code paths.
//
// The stub's `plugins` list is declared PRIVATE with the real name, so these tests drive the same
// reflection helper the manifest sweep uses. Before P3-09 that helper had no offline coverage at
// all: the field was left undeclared, so nothing could test listing or removal.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class PluginManagementTests
    {
        const string Url = "Creator.Pack.1:/Custom/Scripts/Creator/Thing/Thing.cslist";

        static MVRPluginManager StageHost(VamWorld w, string uid, string type)
        {
            var atom = new Atom { uid = uid, type = type };
            var pm = new MVRPluginManager();
            atom.Stub_Storables["PluginManager"] = pm;
            w.Controller.Stub_Atoms[uid] = atom;
            return pm;
        }

        // --- scope resolution ---------------------------------------------------------------------

        [Fact]
        public void ScopeATOMResolvesTheNamedAtomsManager()
        {
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                pm.Stub_ScriptControllersOnCreate = 1;
                StageHost(w, "CoreControl", "CoreControl");

                JSONNode r = w.Bridge.T_ListPluginsOp(Args.Of("scope", "atom", "atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Person", r["content"]["atom"].Value);
            }
        }

        [Fact]
        public void ScopeSCENEResolvesCoreControlWithoutBeingToldTheAtom()
        {
            using (var w = new VamWorld())
            {
                StageHost(w, "Person", "Person");
                StageHost(w, "CoreControl", "CoreControl");

                JSONNode r = w.Bridge.T_ListPluginsOp(Args.Of("scope", "scene"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("CoreControl", r["content"]["atom"].Value);
            }
        }

        [Fact]
        public void ScopeATOMWithoutAnAtomIsRefusedRatherThanDefaultingSomewhere()
        {
            // Silently falling back to CoreControl would load a plugin onto the wrong host.
            using (var w = new VamWorld())
            {
                StageHost(w, "CoreControl", "CoreControl");

                JSONNode r = w.Bridge.T_ListPluginsOp(Args.Of("scope", "atom"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("requires an 'atom'", r["error"].Value);
            }
        }

        [Fact]
        public void AnUnknownScopeIsRefused()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = w.Bridge.T_ListPluginsOp(Args.Of("scope", "global"));
                Assert.False(r["ok"].AsBool);
                Assert.Contains("unknown scope", r["error"].Value);
            }
        }

        [Fact]
        public void ScopeSESSIONIsREFUSEDWhenNoSessionHostExists()
        {
            // Fail-closed: the alternative is guessing which off-scene atom is session
            // infrastructure and silently driving plugins on the wrong one.
            using (var w = new VamWorld())
            {
                StageHost(w, "CoreControl", "CoreControl");

                JSONNode r = w.Bridge.T_ListPluginsOp(Args.Of("scope", "session"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("SessionPluginManager", r["error"].Value);
            }
        }

        [Fact]
        public void ScopeSESSIONResolvesTheMANAGEROBJECTNotAStorableLookup()
        {
            // REGRESSION for the bug the live run found. The session host's atom has an EMPTY uid
            // AND no storable called "PluginManager" -- so the atom/scene route
            // (GetStorableByID("PluginManager")) answers `atom '' has no PluginManager storable`.
            // The scan enumerates MVRPluginManager objects directly, so the manager is already in
            // hand. This case was untestable until Resources.FindObjectsOfTypeAll got a backing
            // registry (P3-08); before that it could only ever be tested by its "found nothing"
            // branch, which is exactly the branch that hid this.
            using (var w = new VamWorld())
            {
                var host = new Atom { uid = "", type = "SessionPluginManager" };
                var pm = new MVRPluginManager();
                pm.containingAtom = host;
                pm.Stub_ScriptControllersOnCreate = 1;
                // Deliberately NOT registered as a storable, and NOT in Stub_Atoms -- exactly the
                // live shape that broke the first implementation.
                UnityEngine.Resources.Stub_Objects.Add(pm);

                JSONNode r = w.Bridge.T_ListPluginsOp(Args.Of("scope", "session"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("", r["content"]["atom"].Value);
            }
        }

        [Fact]
        public void AnAtomWithNoPluginManagerStorableIsRefused()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Cube", type = "Cube" };
                w.Controller.Stub_Atoms["Cube"] = atom;

                JSONNode r = w.Bridge.T_ListPluginsOp(Args.Of("scope", "atom", "atom", "Cube"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("no PluginManager storable", r["error"].Value);
            }
        }

        // --- reload (P8-04) ------------------------------------------------------------------------

        static MVRPlugin Loaded(MVRPluginManager pm, int controllers)
        {
            pm.Stub_ScriptControllersOnCreate = controllers;
            MVRPlugin mp = pm.CreatePlugin();
            mp.pluginURLJSON.val = Url;
            return mp;
        }

        [Fact]
        public void ReloadingCallsVaMsOwnReloadAndReportsNEWControllers()
        {
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                MVRPlugin mp = Loaded(pm, 1);
                MVRScriptController before = mp.scriptControllers[0];
                pm.Stub_Reload = MVRPluginManager.ReloadMode.Replace;

                JSONNode r = w.Bridge.T_ReloadPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "uid", mp.uid), "req-r1");
                Assert.True(VamMcpBridge.T_IsAsyncPending(r));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode sent = w.Bridge.LastReply;

                Assert.True(sent["ok"].AsBool, sent.ToString(""));
                Assert.True(sent["content"]["reloaded"].AsBool);
                Assert.Equal(1, pm.Stub_ReloadCalls);
                // The OBSERVABLE: VaM's own plugin now runs a different controller instance.
                Assert.NotSame(before, pm.Stub_Plugins[0].scriptControllers[0]);
                Assert.Equal(Url, sent["content"]["url"].Value);
            }
        }

        [Fact]
        public void AReloadThatChangesNothingIsNOTReportedAsReloaded()
        {
            // The old controllers are still there: "non-empty" alone would call this a success.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                MVRPlugin mp = Loaded(pm, 1);
                pm.Stub_Reload = MVRPluginManager.ReloadMode.NoOp;

                w.Bridge.T_ReloadPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "uid", mp.uid, "timeout", "0.5"),
                    "req-r2");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode sent = w.Bridge.LastReply;

                Assert.False(sent["ok"].AsBool);
                Assert.False(sent["content"]["reloaded"].AsBool);
            }
        }

        [Fact]
        public void AReloadThatNeverCompilesTimesOut()
        {
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                MVRPlugin mp = Loaded(pm, 1);
                pm.Stub_Reload = MVRPluginManager.ReloadMode.NeverCompiles;

                w.Bridge.T_ReloadPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "uid", mp.uid, "timeout", "0.5"),
                    "req-r3");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode sent = w.Bridge.LastReply;

                Assert.False(sent["ok"].AsBool);
                Assert.False(sent["content"]["reloaded"].AsBool);
                Assert.Equal(0, sent["content"]["scriptControllers"].AsInt);
            }
        }

        [Fact]
        public void AnUnknownUidIsRefusedAndVaMIsNeverCalled()
        {
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                Loaded(pm, 1);

                JSONNode r = w.Bridge.T_ReloadPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "uid", "plugin#9"), "req-r4");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Equal(0, pm.Stub_ReloadCalls);
                Assert.Equal(1, r["content"]["plugins"].Count);
            }
        }

        [Fact]
        public void AReloadOfAPluginWithNOControllersCountsWhenItCompiles()
        {
            // Its last compile failed, so there is nothing "old" to exclude.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                MVRPlugin mp = Loaded(pm, 0);
                pm.Stub_Reload = MVRPluginManager.ReloadMode.Replace;

                w.Bridge.T_ReloadPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "uid", mp.uid), "req-r5");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.True(w.Bridge.LastReply["content"]["reloaded"].AsBool);
            }
        }

        [Fact]
        public void ADefaultReloadThatNeverCompilesRepliesInsideTheHubsDeadline()
        {
            // Review P8-04 #1. With no timeout the hub waits its SLOW tier (30 s); a bridge that
            // also waits 30 s loses the race, and the caller gets a hub TIMEOUT instead of this
            // reply (with its plugins list). The hub needs 20 s of margin (OP_DEADLINE_MARGIN), so
            // the bridge's default wait must end by 30 - 20 = 10 s.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                MVRPlugin mp = Loaded(pm, 1);
                pm.Stub_Reload = MVRPluginManager.ReloadMode.NeverCompiles;

                w.Bridge.T_ReloadPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "uid", mp.uid), "req-r6");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode sent = w.Bridge.LastReply;

                Assert.False(sent["content"]["reloaded"].AsBool);
                Assert.True(sent["content"]["waitedSec"].AsFloat <= 10f,
                    "waited " + sent["content"]["waitedSec"].Value + " s");
            }
        }

        [Fact]
        public void ANaNTimeoutCannotHangTheReload()
        {
            // Review P8-04 #2. Mathf.Min/Max pass NaN through, and "waited >= NaN" is never true.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                MVRPlugin mp = Loaded(pm, 1);
                pm.Stub_Reload = MVRPluginManager.ReloadMode.NoOp;

                w.Bridge.T_ReloadPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "uid", mp.uid, "timeout", "NaN"),
                    "req-r7");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode sent = w.Bridge.LastReply;

                Assert.NotNull(sent);
                Assert.False(sent["content"]["reloaded"].AsBool);
            }
        }

        [Fact]
        public void ADefaultAddThatNeverCompilesRepliesInsideTheHubsDeadline()
        {
            // P8-08 (P8-04 review): add_plugin's default wait was 30 s -- the hub's SLOW tier -- so
            // a script that never compiles reached the caller as a hub TIMEOUT, not this reply.
            // The hub needs 20 s of margin, so the default must end by 30 - 20 = 10 s.
            using (var w = new VamWorld())
            {
                StageHost(w, "Person", "Person");

                w.Bridge.T_AddPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "url", Url), "req-a-default");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode sent = w.Bridge.LastReply;

                Assert.False(sent["ok"].AsBool);
                Assert.True(sent["content"]["waitedSec"].AsFloat <= 10f,
                    "waited " + sent["content"]["waitedSec"].Value + " s");
            }
        }

        [Fact]
        public void ANaNTimeoutOnAddStillWaitsForThePlugin()
        {
            // The same parse, shared: "waited < NaN" is never true, so add_plugin used to give up
            // before its first look and report a compiled plugin as a failure.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                pm.Stub_ScriptControllersOnCreate = 1;

                w.Bridge.T_AddPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "url", Url, "timeout", "NaN"),
                    "req-a-nan");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode sent = w.Bridge.LastReply;

                Assert.True(sent["ok"].AsBool, sent.ToString(""));
            }
        }

        // --- add -----------------------------------------------------------------------------------

        [Fact]
        public void AddingCallsVaMsOwnCreatePluginAndSetsTheUrl()
        {
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                pm.Stub_ScriptControllersOnCreate = 1;   // a script that compiles

                JSONNode r = w.Bridge.T_AddPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "url", Url), "req-1");
                Assert.True(VamMcpBridge.T_IsAsyncPending(r));
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode sent = w.Bridge.LastReply;

                Assert.True(sent["ok"].AsBool, sent.ToString(""));
                Assert.Equal(1, pm.Stub_CreatePluginCalls);
                // The OBSERVABLE is VaM's own object carrying the url, not the op's report.
                Assert.Single(pm.Stub_Plugins);
                Assert.Equal(Url, pm.Stub_Plugins[0].pluginURLJSON.val);
            }
        }

        [Fact]
        public void AddingREPORTSFAILUREWhenNoScriptControllerAppears()
        {
            // The by-effect signal the acceptance clause demands: an entry can exist while the
            // script never compiles, and reporting that as success is the exact defect the clause
            // names ("not by a loaded=true flag").
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                pm.Stub_ScriptControllersOnCreate = 0;   // never compiles

                w.Bridge.T_AddPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "url", Url, "timeout", "0.5"),
                    "req-2");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode sent = w.Bridge.LastReply;

                Assert.False(sent["ok"].AsBool);
                Assert.False(sent["content"]["loaded"].AsBool);
                // The entry is LEFT IN PLACE for inspection rather than silently rolled back.
                Assert.Single(pm.Stub_Plugins);
            }
        }

        [Fact]
        public void AddingWithoutAUrlIsRefusedBeforeAnyEntryIsCreated()
        {
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");

                JSONNode r = w.Bridge.T_AddPluginOp(Args.Of("scope", "atom", "atom", "Person"), "req-3");

                Assert.False(r["ok"].AsBool);
                Assert.Equal(0, pm.Stub_CreatePluginCalls);
                Assert.Empty(pm.Stub_Plugins);
            }
        }

        [Fact]
        public void AFailedCreatePluginIsReportedRatherThanCrashing()
        {
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                pm.Stub_CreatePluginReturnsNull = true;

                w.Bridge.T_AddPluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "url", Url), "req-4");
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode sent = w.Bridge.LastReply;

                Assert.False(sent["ok"].AsBool);
                Assert.Contains("CreatePlugin failed", sent["error"].Value);
            }
        }

        // --- list / remove -------------------------------------------------------------------------

        [Fact]
        public void ListingReportsEachPluginsUidUrlAndWhetherItIsRUNNING()
        {
            // scriptControllers==0 is the difference between "the entry exists" and "the plugin is
            // running", and a caller cannot tell them apart without it.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                pm.Stub_ScriptControllersOnCreate = 2;
                MVRPlugin running = pm.CreatePlugin();
                running.pluginURLJSON.val = Url;
                pm.Stub_ScriptControllersOnCreate = 0;
                pm.CreatePlugin();

                JSONNode rows = w.Bridge.T_ListPluginsOp(
                    Args.Of("scope", "atom", "atom", "Person"))["content"]["plugins"];

                Assert.Equal(2, rows.Count);
                Assert.Equal(Url, rows[0]["url"].Value);
                Assert.Equal(2, rows[0]["scriptControllers"].AsInt);
                Assert.Equal(0, rows[1]["scriptControllers"].AsInt);
            }
        }

        [Fact]
        public void RemovingCallsVaMsOwnRemoveAndVERIFIESTheEntryIsGone()
        {
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                pm.Stub_ScriptControllersOnCreate = 1;
                MVRPlugin mp = pm.CreatePlugin();

                JSONNode r = w.Bridge.T_RemovePluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "uid", mp.uid));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["removed"].AsBool);
                Assert.Empty(pm.Stub_Plugins);   // by effect, not by the report
            }
        }

        [Fact]
        public void RemovingAnUNKNOWNUidIsRefusedRatherThanReportingASuccessfulNoOp()
        {
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                pm.Stub_ScriptControllersOnCreate = 1;
                pm.CreatePlugin();

                JSONNode r = w.Bridge.T_RemovePluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "uid", "plugin#99"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("Nothing removed", r["error"].Value);
                Assert.Single(pm.Stub_Plugins);   // and it really did not remove anything
            }
        }

        [Fact]
        public void ARemovalVaMACCEPTSButDoesNotPerformIsReportedAsAFAILURE()
        {
            // RemovePluginWithUID returns void, so "VaM did not throw" is not evidence. This is the
            // case that makes the re-read load-bearing -- and it was added because a mutation
            // hardcoding removed=true SURVIVED: the stub always really removed, so nothing could
            // tell a verified result from an asserted one.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                pm.Stub_ScriptControllersOnCreate = 1;
                MVRPlugin mp = pm.CreatePlugin();
                pm.Stub_RemoveIsNoOp = true;

                JSONNode r = w.Bridge.T_RemovePluginOp(
                    Args.Of("scope", "atom", "atom", "Person", "uid", mp.uid));

                Assert.False(r["ok"].AsBool);
                Assert.False(r["content"]["removed"].AsBool);
                Assert.Contains("still listed", r["error"].Value);
            }
        }

        // --- P4-29: the storable id, which is the ONLY way to address a plugin's own params ------
        //
        // `invoke_action`/`get_param`/`set_param` take a STORABLE id ("plugin#0_BrowserAssist"),
        // never a plugin uid ("plugin#0"). For an ATOM-scoped plugin a caller can discover that id
        // from `describe_atom`; for a SESSION-scoped one they cannot, because the session host
        // atom's uid is the EMPTY STRING and `describe_atom` resolves by uid. So a live agent could
        // see BrowserAssist listed, be told by `ui tree` exactly which action to call, and still
        // have no way to name the target -- which is what actually happened on the first live run.
        // Reporting it here closes that chain at the op the caller is already holding.

        static MVRPlugin StagePluginWithScript(MVRPluginManager pm, params string[] storeIds)
        {
            MVRPlugin mp = pm.CreatePlugin();
            mp.scriptControllers = new System.Collections.Generic.List<MVRScriptController>();
            foreach (string id in storeIds)
            {
                var script = new MVRScript();
                script.Stub_SetStoreId(id);
                mp.scriptControllers.Add(new MVRScriptController { script = script });
            }
            return mp;
        }

        [Fact]
        public void ListPluginsReportsTheSTORABLEIdNotJustThePluginUid()
        {
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                StagePluginWithScript(pm, "plugin#0_BrowserAssist");

                JSONNode r = w.Bridge.T_ListPluginsOp(Args.Of("scope", "atom", "atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode row = r["content"]["plugins"][0];
                // The uid alone is NOT the answer -- pinning both is what proves the new field
                // carries different information rather than echoing what was already there.
                Assert.Equal("plugin#0", row["uid"].Value);
                Assert.Equal(1, row["storables"].Count);
                Assert.Equal("plugin#0_BrowserAssist", row["storables"][0].Value);
            }
        }

        [Fact]
        public void APluginWithSeveralScriptsReportsEVERYStorableInOrder()
        {
            // A .cslist can register more than one MVRScript (CheesyPluginSuite and FocusOnMe! both
            // do on this rig), and each is a SEPARATE storable with its own params. Reporting only
            // the first would silently hide the rest.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                StagePluginWithScript(pm, "plugin#0_Alpha", "plugin#0_Beta", "plugin#0_Gamma");

                JSONNode r = w.Bridge.T_ListPluginsOp(Args.Of("scope", "atom", "atom", "Person"));

                JSONNode ids = r["content"]["plugins"][0]["storables"];
                Assert.Equal(3, ids.Count);
                Assert.Equal("plugin#0_Alpha", ids[0].Value);
                Assert.Equal("plugin#0_Beta", ids[1].Value);
                Assert.Equal("plugin#0_Gamma", ids[2].Value);
            }
        }

        [Fact]
        public void APluginWhoseScriptNeverCompiledReportsNoStorablesRatherThanAGuess()
        {
            // scriptControllers=0 is VaM's own "this entry exists but is not running" signal. The
            // storable id would be `uid + "_" + className`, and it is TEMPTING to synthesise it --
            // but a synthesised id names a target that does not exist, and `invoke_action` would
            // then fail deep instead of the caller seeing plainly that nothing is loaded.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                pm.Stub_ScriptControllersOnCreate = 0;
                pm.CreatePlugin();

                JSONNode r = w.Bridge.T_ListPluginsOp(Args.Of("scope", "atom", "atom", "Person"));

                JSONNode row = r["content"]["plugins"][0];
                Assert.Equal(0, row["scriptControllers"].AsInt);
                // NOT `Assert.Equal(0, row["storables"].Count)` on its own: SimpleJSON hands back a
                // lazy default node for a MISSING key, whose Count is also 0 -- so that assertion
                // passes just as happily when the field was never emitted, and could not fail. The
                // serialised text is what tells an EMPTY array apart from an ABSENT one.
                string wire = row.ToString("");
                Assert.Contains("\"storables\"", wire);
                Assert.Contains("\"storables\":[]", wire.Replace(" ", ""));
            }
        }

        [Fact]
        public void ANullControllerOrScriptIsSKIPPEDRatherThanThrowingTheWholeListing()
        {
            // A half-initialised controller is real: VaM creates the controller before the script
            // finishes compiling. One bad entry must not cost the caller the OTHER plugins' ids.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = StageHost(w, "Person", "Person");
                MVRPlugin mp = StagePluginWithScript(pm, "plugin#0_Good");
                mp.scriptControllers.Add(null);
                mp.scriptControllers.Add(new MVRScriptController());       // controller, no script

                JSONNode r = w.Bridge.T_ListPluginsOp(Args.Of("scope", "atom", "atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode ids = r["content"]["plugins"][0]["storables"];
                Assert.Equal(1, ids.Count);
                Assert.Equal("plugin#0_Good", ids[0].Value);
            }
        }

        [Fact]
        public void RemovingWithoutAUidIsRefused()
        {
            using (var w = new VamWorld())
            {
                StageHost(w, "Person", "Person");
                JSONNode r = w.Bridge.T_RemovePluginOp(Args.Of("scope", "atom", "atom", "Person"));
                Assert.False(r["ok"].AsBool);
            }
        }
    }
}
