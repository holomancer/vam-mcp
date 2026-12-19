// P4-29: the `bindings` op -- plugin commands published through the Keybindings actions-provider
// protocol, which `invoke_action` structurally cannot see.
//
// WHY THIS EXISTS, from a live run rather than a guess. Reading BrowserAssist's source found 42
// named JSONStorableActions ("Open UI", "Next Results Page", ...). Asking the RUNNING game what its
// storable exposes returned 16 -- fifteen of them JSONStorable's inherited SaveToStore/Restore
// defaults, and exactly ONE of BA's own. The 42 are never registered on the storable at all: they
// are minted inside `OnBindingsListRequested(List<object>)` and handed to whoever asks, which is
// how acidbubbles' Keybindings collects commands across the ecosystem (Timeline, Embody, BA and
// UIAssist all publish this way). A storable-only view of a plugin therefore misses nearly
// everything it can do, and no amount of clicking fixes that.
//
// THE MECHANISM IS VaM'S OWN, not ours: providers announce with
// `BroadcastMessage("OnActionsProviderAvailable", this)` and answer `OnBindingsListRequested`. We
// ask the same question the same way -- Unity `SendMessage` with a HARD-CODED method name (a caller
// can never choose it; source_lint enforces that the argument is a literal).
using System.Collections.Generic;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class BindingOpsTests
    {
        /// <summary>A plugin storable that ANSWERS the protocol, filling the list with `commands`
        /// (and optionally metadata strings) exactly as a real provider does.</summary>
        static JSONStorable StageProvider(Atom atom, string storeId, params string[] commands)
        {
            var fired = new List<string>();
            return StageProvider(atom, storeId, fired, commands);
        }

        static JSONStorable StageProvider(Atom atom, string storeId, List<string> fired,
                                          params string[] commands)
        {
            var st = new JSONStorable();
            st.Stub_SetStoreId(storeId);
            st.Stub_MessageHandler = delegate (string method, object arg)
            {
                if (method != "OnBindingsListRequested") return;
                var list = arg as List<object>;
                if (list == null) return;
                foreach (string name in commands)
                {
                    string captured = name;
                    list.Add(new JSONStorableAction
                    {
                        name = captured,
                        actionCallback = delegate { fired.Add(captured); },
                    });
                }
            };
            atom.Stub_Storables[storeId] = st;
            return st;
        }

        /// <summary>A storable that does NOT implement the protocol -- the common case.</summary>
        static JSONStorable StageNonProvider(Atom atom, string storeId)
        {
            var st = new JSONStorable();
            st.Stub_SetStoreId(storeId);
            atom.Stub_Storables[storeId] = st;
            return st;
        }

        static Atom StageAtom(VamWorld w, string uid)
        {
            var atom = new Atom { uid = uid, type = "Person" };
            w.Controller.Stub_Atoms[uid] = atom;
            return atom;
        }

        // --- listing ------------------------------------------------------------------------------

        [Fact]
        public void AProvidersCommandsAreListedEvenThoughTheStorableRegistersNoneOfThem()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                StageProvider(atom, "plugin#0_BrowserAssist", "Open UI", "Close UI");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of("atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode providers = r["content"]["providers"];
                Assert.Equal(1, providers.Count);
                Assert.Equal("plugin#0_BrowserAssist", providers[0]["storable"].Value);
                Assert.Equal(2, providers[0]["commands"].Count);
                Assert.Equal("Open UI", providers[0]["commands"][0].Value);
                Assert.Equal("Close UI", providers[0]["commands"][1].Value);
                // The storable's OWN action registry is empty -- which is the whole point.
                Assert.Empty(atom.GetStorableByID("plugin#0_BrowserAssist").GetActionNames());
            }
        }

        [Fact]
        public void AStorableThatDoesNotAnswerTheProtocolIsProbedAndThenLEFTOUT()
        {
            // Most storables are not providers. Listing them with an empty command list would
            // suggest "this plugin has no commands", when the truth is "this plugin does not speak
            // this protocol" -- and the reply says which, via `probed`.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                JSONStorable quiet = StageNonProvider(atom, "geometry");
                StageProvider(atom, "plugin#0_BrowserAssist", "Open UI");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of("atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["providers"].Count);
                Assert.Equal(2, r["content"]["probed"].AsInt);
                // and it really WAS asked -- otherwise "probed" would be a number we made up
                Assert.Contains(quiet.Stub_MessagesReceived,
                    kv => kv.Key == "OnBindingsListRequested");
            }
        }

        [Fact]
        public void TheSweepAsksWithDontRequireReceiverSoNonProvidersDoNotTHROW()
        {
            // With RequireReceiver, Unity logs an error for every object lacking the method --
            // which on a real atom is nearly all of them. The op's reply is the same either way
            // (the stub throws for RequireReceiver and the op catches exceptions, since a
            // provider's own handler can throw too), so the wrong option would be INVISIBLE in the
            // reply while costing one logged error per storable per sweep inside VaM. This is the
            // only test that reads the options each SendMessage carried, so it is what catches a
            // change to RequireReceiver.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                JSONStorable quiet = StageNonProvider(atom, "geometry");

                w.Bridge.T_BindingsOp(Args.Of("atom", "Person"));

                Assert.Equal(new[] { UnityEngine.SendMessageOptions.DontRequireReceiver },
                             quiet.Stub_MessageOptions.ToArray());
            }
        }

        [Fact]
        public void MetadataStringsAreReportedSEPARATELYSoTheyAreNotMistakenForCommands()
        {
            // Keybindings' convention lets a provider prepend a JSONStorableString (e.g.
            // "Namespace") to the list. Treating that as a command would offer the caller something
            // that cannot be invoked -- there is no delegate behind it.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Timeline");
                st.Stub_MessageHandler = delegate (string method, object arg)
                {
                    var list = arg as List<object>;
                    if (list == null) return;
                    var ns = new JSONStorableString("Namespace", "Timeline");
                    list.Add(ns);
                    list.Add(new JSONStorableAction { name = "Play", actionCallback = delegate { } });
                };
                atom.Stub_Storables["plugin#0_Timeline"] = st;

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of("atom", "Person"));

                JSONNode p = r["content"]["providers"][0];
                Assert.Equal(1, p["commands"].Count);
                Assert.Equal("Play", p["commands"][0].Value);
                Assert.Equal("Namespace", p["metadata"][0]["name"].Value);
                Assert.Equal("Timeline", p["metadata"][0]["value"].Value);
            }
        }

        [Fact]
        public void ListingCanBeNARROWEDToOneStorable()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                StageProvider(atom, "plugin#0_A", "Alpha");
                StageProvider(atom, "plugin#1_B", "Beta");

                JSONNode r = w.Bridge.T_BindingsOp(
                    Args.Of("atom", "Person", "storable", "plugin#1_B"));

                Assert.Equal(1, r["content"]["providers"].Count);
                Assert.Equal("plugin#1_B", r["content"]["providers"][0]["storable"].Value);
                Assert.Equal(1, r["content"]["probed"].AsInt);   // the other one was never asked
            }
        }

        // --- invoking -----------------------------------------------------------------------------

        [Fact]
        public void InvokingRUNSTheDelegateRatherThanMerelyReportingSuccess()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                StageProvider(atom, "plugin#0_BrowserAssist", fired, "Open UI", "Close UI");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_BrowserAssist", "name", "Open UI"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["invoked"].AsBool);
                Assert.Equal(new[] { "Open UI" }, fired.ToArray());
            }
        }

        [Fact]
        public void TheReplySAYSItDidNotObserveTheEffectRatherThanImplyingItDid()
        {
            // A binding is an opaque delegate: there is no storable to diff, so unlike `ui click`
            // this op has NOTHING to report about what changed. Saying so is the difference between
            // an honest report and one a caller reads as "fired and did nothing".
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                StageProvider(atom, "plugin#0_X", "Do The Thing");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_X", "name", "Do The Thing"));

                // NOT `Assert.False(...["observable"].AsBool)` alone: SimpleJSON's default node for
                // a MISSING key is also false, so that assertion passes just as happily when the
                // field was never emitted -- it could not fail. The serialised text is what tells
                // "written false" apart from "absent".
                string wire = r["content"].ToString("").Replace(" ", "");
                Assert.Contains("\"observable\":\"false\"", wire);
                Assert.Contains("did not observe", r["content"]["verifyMeans"].Value);
            }
        }

        [Fact]
        public void InvokingWithoutASTORABLEIsRefusedBecauseCommandNamesCollideAcrossPlugins()
        {
            // "Open UI" is not a rare name. Picking the single match would work right up until a
            // second plugin published the same command, and then it would fire the wrong one --
            // silently, with a successful-looking reply.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                StageProvider(atom, "plugin#0_Only", fired, "Open UI");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of("atom", "Person", "name", "Open UI"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(fired);
            }
        }

        [Fact]
        public void AnUnknownCommandNameIsRefusedWithTheNamesThatDOExist()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                StageProvider(atom, "plugin#0_X", "Open UI", "Close UI");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_X", "name", "Open Ui"));  // wrong case

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Equal(2, r["content"]["commands"].Count);
            }
        }

        [Fact]
        public void ACommandWithNoDelegateBehindItIsRefusedRatherThanThrowing()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Broken");
                st.Stub_MessageHandler = delegate (string method, object arg)
                {
                    var list = arg as List<object>;
                    if (list != null) list.Add(new JSONStorableAction { name = "Ghost" });
                };
                atom.Stub_Storables["plugin#0_Broken"] = st;

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_Broken", "name", "Ghost"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("no callback", r["error"].Value);
            }
        }

        // --- guards -------------------------------------------------------------------------------

        [Fact]
        public void AnAUDIOOutputStateCommandIsRefusedAndNOTFired()
        {
            // D-029: nothing may become audible, un-muted or louder. A binding is an opaque
            // delegate, so unlike a param there is no value to read back and no way to prove a
            // change is a REDUCTION -- which is exactly the case the rule refuses outright.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                StageProvider(atom, "plugin#5_MasterVolume", fired, "Toggle Mute");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#5_MasterVolume", "name", "Toggle Mute",
                    "blockAudioOutput", "true"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Empty(fired);
            }
        }

        [Fact]
        public void D038ByDefaultAnAudioCommandFIRES()
        {
            // Without blockAudioOutput (a caller bypassing the hub) the bridge applies no audio guard;
            // the hub always sends it since D-048.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                StageProvider(atom, "plugin#5_MasterVolume", fired, "Toggle Mute");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#5_MasterVolume", "name", "Toggle Mute"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "Toggle Mute" }, fired.ToArray());
            }
        }

        [Fact]
        public void ConfirmDoesNotSatisfyTheAudioGuardTheWayItSatisfiesTheDestructiveOne()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                StageProvider(atom, "plugin#5_MV", fired, "Master Volume Up");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#5_MV", "name", "Master Volume Up",
                    "confirm", "true", "blockAudioOutput", "true"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Empty(fired);
            }
        }

        [Fact]
        public void ADestructiveLookingCommandNeedsConfirmAndIsNotFiredWithoutIt()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                StageProvider(atom, "plugin#0_X", fired, "Delete Selected VARs");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_X", "name", "Delete Selected VARs"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Empty(fired);
            }
        }

        [Fact]
        public void ALoadEllipsisCommandStillNeedsConfirmBecauseACommandOpensNoPicker()
        {
            // G-021 review: the "Load ...<ellipsis>" exemption is for a BUTTON that opens VaM's
            // file browser. A Keybindings command runs at once -- nothing to pick, nothing gated
            // downstream -- so it keeps the gate.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                StageProvider(atom, "plugin#0_X", fired, "Load Profile...");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_X", "name", "Load Profile..."));

                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Empty(fired);
            }
        }

        [Fact]
        public void ConfirmNoDoesNotCountAsConfirmation()
        {
            // SimpleJSON's AsBool reads "0" and "no" as TRUE (P3-40). A caller who typed
            // confirm: "no" must not have their delete confirmed for them.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                StageProvider(atom, "plugin#0_X", fired, "Delete Everything");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_X", "name", "Delete Everything",
                    "confirm", "no"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("confirm_required", r["category"].Value);
                Assert.Empty(fired);
            }
        }

        [Fact]
        public void WithConfirmTheDestructiveCommandDoesFire()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                StageProvider(atom, "plugin#0_X", fired, "Delete Everything");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_X", "name", "Delete Everything",
                    "confirm", "true"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "Delete Everything" }, fired.ToArray());
            }
        }

        // --- what the FIRST LIVE RUN found (all three were defects, not test gaps) ----------------

        [Fact]
        public void ANamedStorableIsRESOLVEDDirectlyBecauseTheSessionHostEnumeratesNOTHING()
        {
            // MEASURED LIVE: on the session host, GetStorableIDs() returns EMPTY while
            // GetStorableByID(id) returns the real script. The first sweep looped over the
            // enumeration, so listing BrowserAssist's commands reported `probed: 0` -- and the very
            // next call invoked one of those commands successfully. A listing that contradicts the
            // invoke is worse than no listing: it reads as "this plugin publishes nothing".
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_BA");
                st.Stub_MessageHandler = delegate (string method, object arg)
                {
                    var list = arg as List<object>;
                    if (list == null) return;
                    list.Add(new JSONStorableAction
                    {
                        name = "Open UI",
                        actionCallback = delegate { fired.Add("Open UI"); },
                    });
                };
                atom.Stub_UnlistedStorables["plugin#0_BA"] = st;   // resolvable, NOT enumerated

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of("atom", "Person", "storable", "plugin#0_BA"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["providers"].Count);
                Assert.Equal("Open UI", r["content"]["providers"][0]["commands"][0].Value);
                Assert.Equal(1, r["content"]["probed"].AsInt);
            }
        }

        [Fact]
        public void ASweepALSOAsksThePluginManagersScriptsNotJustTheEnumeration()
        {
            // The sweep (no `storable`) has the same problem and cannot be fixed by direct lookup,
            // because there is no id to look up. The plugin manager is where session plugins really
            // live -- it is the route `list_plugins` already walks -- so the candidate set is the
            // UNION of the two, deduplicated.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_BA");
                st.Stub_MessageHandler = delegate (string method, object arg)
                {
                    var list = arg as List<object>;
                    if (list != null)
                        list.Add(new JSONStorableAction
                        {
                            name = "Open UI",
                            actionCallback = delegate { fired.Add("Open UI"); },
                        });
                };
                var script = new MVRScript();
                script.Stub_SetStoreId("plugin#0_BA");
                script.Stub_MessageHandler = st.Stub_MessageHandler;
                var pm = new MVRPluginManager();
                MVRPlugin mp = pm.CreatePlugin();
                mp.scriptControllers = new List<MVRScriptController>
                {
                    new MVRScriptController { script = script },
                };
                atom.Stub_Storables["PluginManager"] = pm;   // enumerated; the SCRIPT is not

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of("atom", "Person"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(1, r["content"]["providers"].Count);
                Assert.Equal("plugin#0_BA", r["content"]["providers"][0]["storable"].Value);
            }
        }

        [Fact]
        public void AStorableInBOTHSourcesIsAskedONCEAndListedONCE()
        {
            // The ordinary ATOM-scope case: a plugin's script is enumerated by GetStorableIDs AND
            // hangs off the PluginManager, so the union sees it twice. Without dedup the provider
            // appears twice in one reply and its commands look duplicated -- and it is messaged
            // twice per call, which for a provider that rebuilds its list is real work. (Added
            // because a mutation deleting the dedup survived every other test here: no fixture put
            // the same storable in both sources.)
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var script = new MVRScript();
                script.Stub_SetStoreId("plugin#0_Both");
                script.Stub_MessageHandler = delegate (string method, object arg)
                {
                    var list = arg as List<object>;
                    if (list != null)
                        list.Add(new JSONStorableAction { name = "Go", actionCallback = delegate { } });
                };
                atom.Stub_Storables["plugin#0_Both"] = script;   // enumerated ...
                var pm = new MVRPluginManager();
                MVRPlugin mp = pm.CreatePlugin();
                mp.scriptControllers = new List<MVRScriptController>
                {
                    new MVRScriptController { script = script },   // ... AND on the manager
                };
                atom.Stub_Storables["PluginManager"] = pm;

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of("atom", "Person"));

                Assert.Equal(1, r["content"]["providers"].Count);
                Assert.Equal(1, r["content"]["providers"][0]["commands"].Count);
                Assert.Single(script.Stub_MessagesReceived);   // asked ONCE, not twice
            }
        }

        [Fact]
        public void AmbiguousTargetingIsABADREQUESTNotANOTFOUND()
        {
            // LIVE: passing atom AND scope produced the right MESSAGE under the wrong CATEGORY --
            // `not_found`, because every ResolveAtom failure was being wrapped as one. The category
            // is the machine-readable half: a caller retrying a `not_found` looks for a different
            // atom, while the actual fix is to drop an argument. (The hub refuses this before the
            // wire, which is why it went unnoticed until a driver called the bridge directly.)
            using (var w = new VamWorld())
            {
                StageAtom(w, "Person");

                JSONNode r = w.Bridge.T_BindingsOp(
                    Args.Of("scope", "session", "atom", "Person", "storable", "x", "name", "y"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("ambiguous", r["error"].Value);
            }
        }

        [Fact]
        public void AGenuinelyMissingAtomIsSTILLANOTFOUND()
        {
            // The other half of the same fix: making ambiguity a bad_request must not turn every
            // failure into one, or the category stops carrying information in the other direction.
            using (var w = new VamWorld())
            {
                JSONNode r = w.Bridge.T_BindingsOp(Args.Of("atom", "Nobody", "storable", "x", "name", "y"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
            }
        }

        [Fact]
        public void TheAudioGuardFiresOnTheNAMEBeforeTheCommandIsEvenLookedUp()
        {
            // LIVE: asking to invoke "Toggle Mute" on a plugin that publishes no such command
            // returned `not_found` -- the existence check ran first, so the audio refusal was
            // reachable only for commands that happen to exist. Harmless in that instance (a
            // missing command does nothing), but it makes the guard's behaviour depend on plugin
            // state, and a refusal that is sometimes a different refusal is not a guarantee.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                StageProvider(atom, "plugin#0_X", "Open UI");   // no audio command published

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_X", "name", "Toggle Mute",
                    "blockAudioOutput", "true"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("permission_denied", r["category"].Value);
            }
        }

        // --- what the REVIEW SEAT found (all real) -------------------------------------------------

        [Fact]
        public void AStorableReachableONLYThroughThePluginManagerIsALSOInvokable()
        {
            // The listing unions two sources; the invoke resolved through only ONE of them. So a
            // script reachable only via the PluginManager -- exactly the case the sweep test above
            // stages -- was LISTED and then not invokable: the reply advertised a target its own
            // sibling call could not find. A listing that names something you cannot then use is
            // worse than not listing it.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                var script = new MVRScript();
                script.Stub_SetStoreId("plugin#0_BA");
                script.Stub_MessageHandler = delegate (string method, object arg)
                {
                    var list = arg as List<object>;
                    if (list != null)
                        list.Add(new JSONStorableAction
                        {
                            name = "Open UI",
                            actionCallback = delegate { fired.Add("Open UI"); },
                        });
                };
                var pm = new MVRPluginManager();
                MVRPlugin mp = pm.CreatePlugin();
                mp.scriptControllers = new List<MVRScriptController>
                {
                    new MVRScriptController { script = script },
                };
                atom.Stub_Storables["PluginManager"] = pm;   // the SCRIPT is not enumerated

                JSONNode listed = w.Bridge.T_BindingsOp(Args.Of("atom", "Person"));
                Assert.Equal("plugin#0_BA", listed["content"]["providers"][0]["storable"].Value);

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_BA", "name", "Open UI"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "Open UI" }, fired.ToArray());
            }
        }

        [Fact]
        public void ANonInteractableCommandIsREFUSEDJustAsANonInteractableWidgetIs()
        {
            // JSONStorableAction really carries `interactable` (Cecil: P Boolean interactable), it
            // defaults TRUE, and its setter propagates to the bound Selectable -- so a plugin
            // setting it false is DECLARING this command invalid in the current state. `ui click`
            // already refuses on exactly that ground ("running its handler anyway is not control,
            // it is a way to reach states the author excluded"); this surface fires the same kind
            // of handler and was ignoring it. The stub omitted the field entirely, so no test could
            // have expressed the case -- stub kinder than reality in the dimension of the gap.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_X");
                st.Stub_MessageHandler = delegate (string method, object arg)
                {
                    var list = arg as List<object>;
                    if (list != null)
                        list.Add(new JSONStorableAction
                        {
                            name = "Go",
                            interactable = false,
                            actionCallback = delegate { fired.Add("Go"); },
                        });
                };
                atom.Stub_Storables["plugin#0_X"] = st;

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_X", "name", "Go"));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("not interactable", r["error"].Value);
                Assert.Empty(fired);
            }
        }

        [Fact]
        public void AnInteractableCommandStillFires()
        {
            // The other half: `interactable` defaults TRUE in VaM, so a plugin that never touches
            // it must not have every command refused. A guard that blocks the default state is not
            // a guard, it is an outage.
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                var fired = new List<string>();
                StageProvider(atom, "plugin#0_X", fired, "Go");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#0_X", "name", "Go"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "Go" }, fired.ToArray());
            }
        }

        [Fact]
        public void TheAudioGuardFiresEvenWhenTheSTORABLEDoesNotExist()
        {
            // The residue of the same ordering defect: the audio guard ran after the STORABLE
            // existence check, so an audio-named command against a mistyped storable came back
            // `not_found`. Nothing could have been invoked either way, but a refusal that is
            // sometimes a different refusal makes the guard's behaviour depend on state that has
            // nothing to do with audio.
            using (var w = new VamWorld())
            {
                StageAtom(w, "Person");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#9_Nope", "name", "Toggle Mute",
                    "blockAudioOutput", "true"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("permission_denied", r["category"].Value);
            }
        }

        [Fact]
        public void AnUnreadySuperControllerIsNEITHERBadRequestNorNotFound()
        {
            // `vam_not_ready` exists as its own category because the right response is to WAIT --
            // not to go hunting for a different atom (not_found) or a different argument
            // (bad_request). The new resolver overload labelled this one not_found, contradicting
            // the contract in its own docstring.
            using (var w = new VamWorld())
            {
                SuperController.singleton = null;   // VaM still starting up

                JSONNode r = w.Bridge.T_BindingsOp(
                    Args.Of("atom", "Person", "storable", "s", "name", "n"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("vam_not_ready", r["category"].Value);
            }
        }

        // --- targeting ----------------------------------------------------------------------------

        [Fact]
        public void AnUnknownStorableIsRefusedWithTheAtomsRealStorableIds()
        {
            using (var w = new VamWorld())
            {
                Atom atom = StageAtom(w, "Person");
                StageProvider(atom, "plugin#0_X", "Open UI");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "atom", "Person", "storable", "plugin#9_Nope", "name", "Open UI"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("plugin#0_X", r["content"]["storables"].ToString(""));
            }
        }

        [Fact]
        public void SessionScopeIsAddressableBecauseTheHostAtomsUidIsEmpty()
        {
            // The reason this op takes `scope` at all: a session plugin's host atom has an EMPTY
            // uid, so there is no uid to pass and GetAtomByUid can never find it. BrowserAssist,
            // UIAssist and every other session plugin live there.
            using (var w = new VamWorld())
            {
                VamMcpBridge.T_InvalidateSessionHostCache();
                // The same staging InvokeActionTests uses: the host is found through a live
                // MVRPluginManager, NOT through GetAtoms() -- the session host is not in the scene
                // atom set at all (proven live 2026-07-25).
                var host = new Atom { uid = "", type = "SessionPluginManager" };
                var pm = new MVRPluginManager { containingAtom = host };
                UnityEngine.Resources.Stub_Objects.Add(pm);
                var fired = new List<string>();
                StageProvider(host, "plugin#0_BrowserAssist", fired, "Open UI");

                JSONNode r = w.Bridge.T_BindingsOp(Args.Of(
                    "scope", "session", "storable", "plugin#0_BrowserAssist", "name", "Open UI"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "Open UI" }, fired.ToArray());
                VamMcpBridge.T_InvalidateSessionHostCache();
            }
        }
    }
}
