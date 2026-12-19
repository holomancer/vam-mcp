// The `bindings` op: plugin commands published through the Keybindings actions-provider protocol,
// which `invoke_action` structurally cannot see.
//
// A plugin that follows the protocol builds its named JSONStorableActions ("Open UI", "Next Results
// Page", ...) inside `OnBindingsListRequested(List<object>)` and hands them to whoever asks. It
// need not register them on its storable, so a view built only on registered actions misses them.
//
// The op asks the question a consumer of the protocol asks, the same way: Unity `SendMessage` with
// a HARD-CODED method name (a caller can never choose it; source_lint enforces that the argument is
// a literal).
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
        public void TheSweepAsksWithDontRequireReceiverSoNonProvidersLogNoError()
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
            // Audio output state (mute, volume, a device) changes only through
            // vam_core_audio_output, so that the user's client can gate that one tool. The hub
            // therefore sends blockAudioOutput with every vam_core_invoke_binding call, and the
            // bridge refuses a command whose name reads as one of those. A binding is an opaque
            // delegate with no value to read back, so no such command can be shown to be harmless.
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
        public void WithoutBlockAudioOutputAnAudioCommandFIRES()
        {
            // The guard is the hub's to ask for. It leaves the flag out only for
            // vam_core_audio_output, the one tool for output state, which the user's client can
            // gate.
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
            // The "Load ...<ellipsis>" exemption is for a BUTTON, which by convention opens a file
            // picker. A Keybindings command runs at once, with nothing gated downstream, so it
            // keeps the gate.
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
            // SimpleJSON's AsBool reads "0" and "no" as TRUE. A caller who typed confirm: "no" must
            // not have their delete confirmed for them.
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

        // --- which storables are asked, and the category of each refusal -------------------------

        [Fact]
        public void ANamedStorableIsRESOLVEDDirectlyBecauseTheSessionHostEnumeratesNOTHING()
        {
            // On the session host, GetStorableIDs() returns EMPTY while GetStorableByID(id) returns
            // the real script. A listing that looped over the enumeration would report `probed: 0`
            // for a plugin whose commands can be invoked: it would read as "this plugin publishes
            // nothing".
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
            // The sweep (no `storable`) cannot use a direct lookup, because there is no id to look
            // up. Session plugins hang off the plugin manager (the route `list_plugins` walks), so
            // the candidate set is the UNION of the two, deduplicated.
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
            // would appear twice in one reply, its commands would look duplicated, and it would be
            // messaged twice per call, which for a provider that rebuilds its list is real work.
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
            // The category comes from the resolver. It is the machine-readable half of a refusal: a
            // caller retrying a `not_found` looks for a different atom, while the fix here is to
            // drop an argument. (The hub refuses atom with scope before the wire, so this reaches
            // the bridge only from a caller that bypasses the hub.)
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
        public void AGenuinelyMissingAtomIsANOTFOUND()
        {
            // The other half: ambiguity is a bad_request, but not every resolver failure is, or the
            // category would carry no information in the other direction.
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
            // Behind the existence check, the audio refusal would be reached only for commands that
            // happen to exist. A missing command does nothing, so that would be harmless, but the
            // guard's answer would depend on plugin state, and a refusal that is sometimes a
            // different refusal is not a guarantee.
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

        // --- the invoke agrees with the listing, and refuses what it should ----------------------

        [Fact]
        public void AStorableReachableONLYThroughThePluginManagerIsALSOInvokable()
        {
            // The invoke resolves through the same two sources the listing unions. Through only one
            // of them, a script reachable only via the PluginManager (the case the sweep test above
            // stages) would be LISTED and then not invokable, which is worse than not listing it.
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
            // JSONStorableAction carries `interactable` (Cecil: P Boolean interactable). It
            // defaults TRUE and its setter propagates to the bound Selectable, so a plugin setting
            // it false is DECLARING this command invalid in the current state. `ui click` refuses
            // on the same ground: running the handler anyway is a way to reach states the author
            // excluded.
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
            // The same order, one step earlier: the audio guard also runs before the STORABLE
            // lookup, so an audio-named command against a mistyped storable is refused as audio and
            // not as `not_found`.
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
            // `vam_not_ready` is its own category because the right response is to WAIT, not to
            // look for a different atom (not_found) or a different argument (bad_request).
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
            // uid, so there is no uid to pass and GetAtomByUid can never find it.
            using (var w = new VamWorld())
            {
                VamMcpBridge.T_InvalidateSessionHostCache();
                // The same staging InvokeActionTests uses: the host is found through a live
                // MVRPluginManager, NOT through GetAtoms() -- the session host is not in the scene
                // atom set at all.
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
