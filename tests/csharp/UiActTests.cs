// `ui activate` makes a panel reachable before anything can be read or clicked inside it, and
// `modal` rides on every `ui` reply so a caller never acts blind into something a modal is
// swallowing. Task 1's spike found a candidate sequence for atom scope but could not verify, from
// IL alone, whether a plugin's own panel is actually wired into the atom's revealed UITransforms[]
// array -- so that branch is proven BOTH ways here: staged to succeed, and staged to fail, with the
// failure required to come back as a NAMED refusal rather than a false "ok".
using System.Collections;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class UiActTests
    {
        static JSONNode Act(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiOp(args, "req-1");
        }

        /// <summary>Wires an atom's plugin storable to a real customUI Transform, the same shape
        /// UiTreeTests' owner-resolution tests use -- a Person atom, an MVRScript storable with the
        /// given storeId, wrapped in an MVRScriptController/MVRPlugin/MVRPluginManager reachable via
        /// Resources.FindObjectsOfTypeAll, exactly as `ui tree`'s owner walk (reused here by
        /// UiActivateAtom) expects to find it.</summary>
        internal static Atom StageAtomPlugin(VamWorld w, string atomUid, string storeId, out Transform customUI)
        {
            var atom = new Atom { uid = atomUid, type = "Person" };
            atom.mainController = new FreeControllerV3 { name = "control" };
            w.Controller.Stub_Atoms[atomUid] = atom;

            var st = new MVRScript();
            st.Stub_SetStoreId(storeId);
            st.containingAtom = atom;
            atom.Stub_Storables[storeId] = st;

            customUI = new Transform();
            var ctl = new MVRScriptController { script = st, customUI = customUI };
            var pm = new MVRPluginManager();
            pm.Stub_Plugins.Add(new MVRPlugin
            {
                scriptControllers = new List<MVRScriptController> { ctl },
            });
            Resources.Stub_Objects.Add(pm);

            return atom;
        }

        /// <summary>G-013: a session-scope plugin, hosted the way VaM hosts one -- the atom of type
        /// SessionPluginManager, whose uid is EMPTY (so no uid route could ever reach it). The panel
        /// starts CLOSED, exactly as it is on screen before anyone presses "Open Custom UI".</summary>
        static Transform StageSessionPlugin(VamWorld w, string storeId, bool startOpen = false)
        {
            Transform customUI;
            Atom host = StageAtomPlugin(w, "", storeId, out customUI);
            host.type = "SessionPluginManager";
            customUI.gameObject.SetActive(startOpen);
            return customUI;
        }

        [Fact]
        public void SessionScopeWithAStorableOPENSThatPluginsOwnPanelNotJustTheTab()
        {
            // G-013 (a), the live failure: activate {scope:session} set the tab and returned
            // activeWidgets: 0, because a session plugin's customUI stays CLOSED until its own
            // "Open Custom UI" is pressed. `storable` is how the caller names WHICH plugin.
            using (var w = new VamWorld())
            {
                Transform panel = StageSessionPlugin(w, "plugin#14_Holomancer.PossessionManager.PossessionManager");

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session",
                    "storable", "plugin#14_Holomancer.PossessionManager.PossessionManager"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(panel.gameObject.activeSelf, "the plugin's own panel was not opened");
                Assert.Equal("TabSessionPlugins", SuperController.singleton.Stub_LastMainMenuTab);
                Assert.Equal("plugin#14_Holomancer.PossessionManager.PossessionManager",
                             r["content"]["storable"].Value);
                Assert.True(r["content"]["panelActive"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void SessionScopeOpensTheREQUESTEDPluginNotAnotherInTheSameScope()
        {
            using (var w = new VamWorld())
            {
                Transform first = StageSessionPlugin(w, "plugin#0_First");
                Transform second = StageSessionPlugin(w, "plugin#1_Second");

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session",
                                            "storable", "plugin#1_Second"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(second.gameObject.activeSelf);
                Assert.False(first.gameObject.activeSelf);
            }
        }

        [Fact]
        public void SessionScopeDoesNotOpenAnAtomPluginThatHappensToShareTheStorableId()
        {
            // Storable ids are per-ATOM ("plugin#0_X" exists on every atom that loads X first), so
            // matching on the id alone would open a Person's copy from a session-scope request.
            using (var w = new VamWorld())
            {
                Transform onPerson;
                StageAtomPlugin(w, "Person", "plugin#0_Shared", out onPerson);
                onPerson.gameObject.SetActive(false);

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session",
                                            "storable", "plugin#0_Shared"));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("not_found", r["category"].Value);
                Assert.False(onPerson.gameObject.activeSelf);
            }
        }

        [Fact]
        public void SceneScopeWithAStorableOpensASceneHostedPlugin()
        {
            using (var w = new VamWorld())
            {
                Transform panel;
                StageAtomPlugin(w, "CoreControl", "plugin#0_ScenePlug", out panel);
                panel.gameObject.SetActive(false);

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "scene",
                                            "storable", "plugin#0_ScenePlug"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(panel.gameObject.activeSelf);
                Assert.Equal("TabScenePlugins", SuperController.singleton.Stub_LastMainMenuTab);
            }
        }

        [Fact]
        public void SessionScopeWithAnUnknownStorableIsNotFoundAndNamesWhatIsThere()
        {
            using (var w = new VamWorld())
            {
                StageSessionPlugin(w, "plugin#3_Present");

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session",
                                            "storable", "plugin#9_Absent"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("plugin#3_Present", r["error"].Value);
            }
        }

        [Fact]
        public void SessionScopeREFUSESWhenThePanelStillIsNotShowingAfterBeingOpened()
        {
            // Same verify-by-effect rule atom scope already follows: every call can return and the
            // panel can still be invisible (an inactive ancestor). That is a refusal, never ok.
            using (var w = new VamWorld())
            {
                Transform panel = StageSessionPlugin(w, "plugin#0_Hidden");
                panel.gameObject.Stub_ActiveInHierarchy = false;

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session",
                                            "storable", "plugin#0_Hidden"));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        [Fact]
        public void ActivatingASessionPluginPanelSelectsTheMainMenuAndItsTab()
        {
            // Wraps VaM's own navigation rather than poking the tab selector: SetActiveUI then
            // SetMainMenuTab are the calls VaM itself uses.
            using (var w = new VamWorld())
            {
                var a = Args.Of("mode", "activate", "scope", "session");

                JSONNode r = Act(w, a);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("MainMenu", SuperController.singleton.Stub_LastActiveUI);
                Assert.Equal("TabSessionPlugins", SuperController.singleton.Stub_LastMainMenuTab);
            }
        }

        [Fact]
        public void ActivationREPORTSWhatWasOpenBeforeSoTheCallerCanGoBack()
        {
            // It deliberately does NOT auto-restore -- navigating was the request -- but leaving
            // someone unable to find their way back would be rude.
            using (var w = new VamWorld())
            {
                SuperController.singleton.Stub_SetActiveUIValue("SelectedOptions");

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session"));

                Assert.Equal("SelectedOptions", r["content"]["previousUI"].Value);
            }
        }

        [Fact]
        public void AnOpenFileBrowserIsREPORTEDAsAModalOnEveryReply()
        {
            // A modal swallows input meant for anything else. Silent swallowing is how UI
            // automation appears to work while doing nothing at all.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_ShowFileBrowser(true);

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session"));

                Assert.True(r["content"]["modal"]["fileBrowserOpen"].AsBool);
            }
        }

        [Fact]
        public void SessionActivateREPORTSZeroWidgetsWhenTheTabCallReturnedButNothingCameUp()
        {
            // FINAL REVIEW I2. Atom scope reads `activeInHierarchy` back and refuses honestly;
            // session/scene called SetActiveUI/SetMainMenuTab and returned Ok with NO readback at
            // all. THE LIVE RUN ALREADY FALSIFIED THAT: on that profile BrowserAssist occupies the
            // whole TabSessionPlugins panel, so a freshly-added session plugin's widgets stayed
            // INACTIVE while activate returned ok:true. There is no readable "this tab is showing"
            // state to check, so the reply reports the one thing that IS observable -- how many
            // widgets are actually active in this scope -- and a caller can see the zero.
            using (var w = new VamWorld())
            {
                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(0, r["content"]["activeWidgets"].AsInt);
                Assert.NotEqual("", r["content"]["activeWidgetsMeans"].Value);
            }
        }

        [Fact]
        public void SessionActivateCOUNTSTheWidgetsThatDidComeUpSoZeroIsNotHardcoded()
        {
            // The other half: a count that is always zero would pass the test above while telling a
            // caller nothing. A session-scope plugin (ScopeOfAtom keys "session" off the
            // SessionPluginManager atom TYPE) with one active widget must be counted -- and an
            // ATOM-scope widget staged alongside it must NOT be, or the number would just be "every
            // widget on screen" wearing a scope's name.
            using (var w = new VamWorld())
            {
                Transform sessionUI;
                StageAtomPlugin(w, "SessionAtom", "plugin#0_Session", out sessionUI);
                w.Controller.Stub_Atoms["SessionAtom"].type = "SessionPluginManager";
                var inSession = UiTreeTests.StageButton(w, "Session button");
                w.Bridge.T_SetWidgetOwner(inSession, w.Controller.Stub_Atoms["SessionAtom"],
                                          w.Controller.Stub_Atoms["SessionAtom"]
                                              .Stub_Storables["plugin#0_Session"]);

                Transform personUI;
                StageAtomPlugin(w, "Person", "plugin#0_OnAPerson", out personUI);
                var onAtom = UiTreeTests.StageButton(w, "Atom button");
                w.Bridge.T_SetWidgetOwner(onAtom, w.Controller.Stub_Atoms["Person"],
                                          w.Controller.Stub_Atoms["Person"]
                                              .Stub_Storables["plugin#0_OnAPerson"]);

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session"));

                Assert.Equal(1, r["content"]["activeWidgets"].AsInt);
            }
        }

        [Fact]
        public void ActivateDISCLOSESThatItsTabReassertKeepsRunningAfterTheReply()
        {
            // FINAL REVIEW I2, second half. `UiReassertTabCo` keeps re-asserting for ~0.5s AFTER
            // the reply is on the wire, with no caller-visible signal -- so two back-to-back
            // `activate` calls run COMPETING loops and the second's ok:true can be false half a
            // second later. Disclosed in-band, following ContentOps' scheduled/scheduledMeans
            // idiom: an effect that outlives its reply has to say so.
            using (var w = new VamWorld())
            {
                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session"));

                Assert.True(r["content"]["reassertPendingSec"].AsFloat > 0f);
                string means = r["content"]["reassertPendingMeans"].Value;
                Assert.Contains("second vam_core_ui_panel mode 'open'", means);
            }
        }

        [Fact]
        public void SceneScopeSelectsTheSceneTabSymmetricallyWithSession()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "scene"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("TabScenePlugins", SuperController.singleton.Stub_LastMainMenuTab);
                Assert.Equal("TabScenePlugins", r["content"]["tab"].Value);
            }
        }

        [Fact]
        public void AnUnknownScopeIsRefusedAsABadRequest()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "nonsense"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void TheReassertLoopKeepsReassertingTheTabAcrossSeveralFramesNotJustOnce()
        {
            // THE MUTATION THIS EXISTS TO KILL: "assert the tab only once (no re-assert loop)". A
            // test that checked only the FIRST frame would pass against that mutant too -- the tab
            // is already right after a single call, and nothing else in this stub would change it
            // out from under a single-shot implementation, so checking the value alone after many
            // frames proves nothing. Stub_MainMenuTabCalls is the one thing that tells "asserted
            // once" and "kept re-asserting for ~0.5s" apart.
            using (var w = new VamWorld())
            {
                Act(w, Args.Of("mode", "activate", "scope", "session"));
                int callsAfterTheSynchronousReply = SuperController.singleton.Stub_MainMenuTabCalls;

                IEnumerator reassert = Assert.Single(w.Bridge.Stub_StartedCoroutines);
                // ~0.5s of re-assertion at the stub's 1/60s-per-frame clock is ~30 frames; drive
                // well past that so the loop's own exit condition is what stops it, not the runner.
                int frames = Coro.RunToCompletion(reassert, 200);

                Assert.True(frames > 10,
                    "the re-assert loop exited almost immediately (" + frames
                    + " frames) -- it should keep re-asserting for about half a second");
                Assert.True(SuperController.singleton.Stub_MainMenuTabCalls > callsAfterTheSynchronousReply + 1,
                    "SetMainMenuTab was called only " + SuperController.singleton.Stub_MainMenuTabCalls
                    + " time(s) total -- the coroutine should have re-asserted it many times over "
                    + frames + " frames, not merely repeated the single synchronous call");
                Assert.Equal("TabSessionPlugins", SuperController.singleton.Stub_LastMainMenuTab);
            }
        }

        [Fact]
        public void AtomScopeSucceedsWhenThePluginPanelActuallyActivates()
        {
            // THE SUCCEEDING BRANCH of Task 1's verify-by-effect capability check: the ancestor
            // chain is (by the stub's own default) activeInHierarchy, so the candidate sequence's
            // read-back agrees with what it just set.
            using (var w = new VamWorld())
            {
                Transform customUI;
                Atom atom = StageAtomPlugin(w, "Person", "plugin#0_Thing", out customUI);
                AtomPluginPanelTests.GivePluginsPanel(w, atom, customUI);

                JSONNode r = AtomPanelTests.ActAndWait(w, Args.Of("mode", "activate", "scope", "atom",
                                            "atom", "Person", "storable", "plugin#0_Thing"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("atom", r["content"]["scope"].Value);
                Assert.Equal("Person", r["content"]["atom"].Value);
                Assert.Equal("plugin#0_Thing", r["content"]["storable"].Value);
                // G-021: selected through VaM's SelectController (`selected = true` alone left
                // the panel unbuilt live), not by flipping the controller's flag.
                Assert.Same(atom.mainController, w.Controller.GetSelectedController());
                Assert.Equal("SelectedOptions", SuperController.singleton.Stub_LastActiveUI);
                Assert.True(customUI.gameObject.activeSelf);
            }
        }

        [Fact]
        public void AtomScopeREFUSESRatherThanClaimSuccessWhenThePanelNeverActuallyActivates()
        {
            // THE FAILING BRANCH -- the whole point of building this behind a verify-by-effect
            // check. Every call in the candidate sequence "succeeds" (nothing throws, nothing
            // returns an error), but the panel's ancestor chain never lights up in reality --
            // modelling exactly the gap Task 1's spike flagged as unverifiable from IL alone:
            // MVRPluginManager.UITransform might not be a member of the atom's UITransforms[]. A
            // false "ok" here would be reporting a success nobody could see.
            using (var w = new VamWorld())
            {
                Transform customUI;
                Atom atom = StageAtomPlugin(w, "Person", "plugin#0_Thing", out customUI);
                AtomPluginPanelTests.GivePluginsPanel(w, atom, customUI);
                customUI.gameObject.Stub_ActiveInHierarchy = false;

                JSONNode r = AtomPanelTests.ActAndWait(w, Args.Of("mode", "activate", "scope", "atom",
                                            "atom", "Person", "storable", "plugin#0_Thing"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Contains("did not activate", r["error"].Value);
                // Still SetActive(true) on the panel itself -- the refusal is about the ANCESTOR
                // chain the stub says stays inactive, not about this op skipping its own call.
                Assert.True(customUI.gameObject.activeSelf);
            }
        }

        [Fact]
        public void AtomScopeActivatesTheREQUESTEDPluginNotJustAnyPluginOnTheSameAtom()
        {
            // Two plugins on the SAME atom, side by side, one staged INACTIVE the way a real
            // "wrong panel" mistake would look. Requesting the SECOND one's storable must activate
            // ITS customUI, not silently settle for the first candidate the walk happens to see --
            // that would be the exact "click on Delete Alice, land on Delete Bob" shape the design
            // spec calls out for refs, one layer down at the resolution this op reuses.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                atom.mainController = new FreeControllerV3 { name = "control" };
                w.Controller.Stub_Atoms["Person"] = atom;

                var stA = new MVRScript();
                stA.Stub_SetStoreId("plugin#0_First");
                stA.containingAtom = atom;
                atom.Stub_Storables["plugin#0_First"] = stA;
                var customUIA = new Transform();
                // Starts OFF (a REAL SetActive(false), not just the activeInHierarchy stub flag) so
                // "A was left alone" is a genuine signal afterwards -- if the resolver picks A by
                // mistake, this op's own SetActive(true) call flips it, and that flip is what the
                // assertion below catches.
                customUIA.gameObject.SetActive(false);
                var ctlA = new MVRScriptController { script = stA, customUI = customUIA };

                var stB = new MVRScript();
                stB.Stub_SetStoreId("plugin#1_Second");
                stB.containingAtom = atom;
                atom.Stub_Storables["plugin#1_Second"] = stB;
                var customUIB = new Transform();   // default active -- the CORRECT target
                var ctlB = new MVRScriptController { script = stB, customUI = customUIB };

                var pm = new MVRPluginManager();
                pm.Stub_Plugins.Add(new MVRPlugin
                {
                    scriptControllers = new List<MVRScriptController> { ctlA, ctlB },
                });
                Resources.Stub_Objects.Add(pm);
                AtomPluginPanelTests.GivePluginsPanel(w, atom, customUIA, customUIB);

                JSONNode r = AtomPanelTests.ActAndWait(w, Args.Of("mode", "activate", "scope", "atom",
                                            "atom", "Person", "storable", "plugin#1_Second"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("plugin#1_Second", r["content"]["storable"].Value);
                Assert.True(customUIB.gameObject.activeSelf);
                Assert.False(customUIA.gameObject.activeSelf);
            }
        }

        [Fact]
        public void AtomScopeWithoutAnAtomArgumentIsABadRequest()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "atom",
                                            "storable", "plugin#0_Thing"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void AtomScopeWithAnUnknownAtomIsNotFound()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "atom",
                                            "atom", "Nobody", "storable", "plugin#0_Thing"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
            }
        }

        [Fact]
        public void AtomScopeWithoutAStorableNowMeansTheBuiltInPanel()
        {
            // REPLACED, not deleted (P1-6 d). This used to pin "no storable = bad_request", because
            // only a plugin's own panel was reachable. No storable now opens the atom's BUILT-IN
            // panels; an atom with none (this stage gives the controller no UITransforms) is
            // refused as not_found, naming why. AtomPanelTests has the working cases.
            using (var w = new VamWorld())
            {
                w.Controller.gameMode = SuperController.GameMode.Edit;   // panels show in Edit only
                Transform customUI;
                StageAtomPlugin(w, "Person", "plugin#0_Thing", out customUI);

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "atom", "atom", "Person"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Contains("built-in panel", r["error"].Value);
            }
        }

        [Fact]
        public void AtomScopeWithAnUnknownStorableIsNotFound()
        {
            using (var w = new VamWorld())
            {
                Transform customUI;
                StageAtomPlugin(w, "Person", "plugin#0_Thing", out customUI);

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "atom",
                                            "atom", "Person", "storable", "plugin#9_Nope"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
            }
        }

        [Fact]
        public void AtomScopeWhoseStorableHasNoWiredCustomUIIsNotFound()
        {
            // Distinct from the unknown-storable case above: the storable resolves fine, but it is
            // not reachable through any MVRPluginManager's plugin list (not a plugin, or the script
            // has not finished compiling), so there is no customUI Transform to activate at all --
            // a DIFFERENT failure than "activated but the ancestor chain never lit up".
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                atom.mainController = new FreeControllerV3 { name = "control" };
                w.Controller.Stub_Atoms["Person"] = atom;
                var plain = new JSONStorable();
                plain.Stub_SetStoreId("geometry");
                atom.Stub_Storables["geometry"] = plain;

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "atom",
                                            "atom", "Person", "storable", "geometry"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
            }
        }

        [Fact]
        public void AtomScopeWithNoMainControllerIsAPreconditionFailure()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };   // mainController left null
                w.Controller.Stub_Atoms["Person"] = atom;
                var st = new MVRScript();
                st.Stub_SetStoreId("plugin#0_Thing");
                st.containingAtom = atom;
                atom.Stub_Storables["plugin#0_Thing"] = st;

                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "atom",
                                            "atom", "Person", "storable", "plugin#0_Thing"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
            }
        }

        [Fact]
        public void TheModalBlockRidesOnATreeReplyTooNotJustActivate()
        {
            // The design spec is explicit that `modal` belongs on EVERY `ui` reply. A regression
            // that scoped the attach to `activate` alone would leave `tree` blind to an open modal.
            using (var w = new VamWorld())
            {
                w.Controller.Stub_ShowFileBrowser(true);

                JSONNode r = Act(w, Args.Of("mode", "tree"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["modal"]["fileBrowserOpen"].AsBool);
            }
        }

        [Fact]
        public void TheModalBlockRidesOnAnUnknownModeErrorToo()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Act(w, Args.Of("mode", "not-a-real-mode"));

                Assert.False(r["ok"].AsBool);
                // A missing "modal" (or a missing "activeUI" inside it) reads back as "" via
                // JSONLazyCreator -- "None" (the stub's default activeUI) only appears here if the
                // block was really attached, even to an error reply.
                Assert.Equal("None", r["content"]["modal"]["activeUI"].Value);
            }
        }

        [Fact]
        public void ModalActiveUIReflectsWhatActivateJustSetNotStaleState()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Act(w, Args.Of("mode", "activate", "scope", "session"));

                Assert.Equal("MainMenu", r["content"]["modal"]["activeUI"].Value);
            }
        }

        // --- Task 5: `ui click` -- validate the ref, then press ------------------------------------

        [Fact]
        public void ClickingAValidRefINVOKESTheHandler()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Do the thing");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Do the thing"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void ARECYCLEDObjectIsREFUSEDEvenThoughItsRefStillResolves()
        {
            // THE SAFETY CORE. VaM pools UI objects: a virtualised list reuses one GameObject to show
            // a different row. The instance id still resolves perfectly while meaning something else,
            // so an id-only ref would click "Delete Bob" believing it was "Delete Alice" -- with
            // every check green. The recorded label is what makes that impossible.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Delete Alice");
                string r = w.Bridge.T_RefOf(b);

                b.label = "Delete Bob";           // the list scrolled; same object, different meaning

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Delete Alice"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("stale_ref", reply["category"].Value);
                Assert.Contains("a virtualised list reused this object", reply["error"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void ANonInteractableButtonIsREFUSEDAlthoughInvokeWouldHaveFired()
        {
            // Unity's onClick.Invoke() fires regardless of `interactable` -- the stub does too, on
            // purpose. A greyed-out control is one the plugin has declared invalid right now; running
            // its handler anyway is not control, it is a way to reach states the author excluded.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Save", interactable: false);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Save"));

                Assert.False(reply["ok"].AsBool);
                Assert.Contains("interactable", reply["error"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void AClickIsBLOCKEDWhileAnUnrelatedModalIsOpen()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Do the thing");
                string r = w.Bridge.T_RefOf(b);
                w.Controller.Stub_ShowFileBrowser(true);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Do the thing"));

                Assert.False(reply["ok"].AsBool);
                Assert.Contains("modal", reply["error"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        /// <summary>An atom + plugin storable a widget can be OWNED by, without the customUI
        /// ancestry wiring StageAtomPlugin needs -- the owner is attached with T_SetWidgetOwner.
        /// Extracted (FINAL REVIEW C2) because the observedChange tests now need the same owned
        /// staging three more times, and a fourth hand-rolled copy is how they drift apart.</summary>
        static MVRScript StageOwnedStorable(VamWorld w, out Atom atom)
        {
            atom = new Atom { uid = "Person", type = "Person" };
            var st = new MVRScript();
            st.Stub_SetStoreId("plugin#0_Thing");
            atom.Stub_Storables["plugin#0_Thing"] = st;
            w.Controller.Stub_Atoms["Person"] = atom;
            return st;
        }

        [Fact]
        public void AClickThatChangedNothingObservableSaysSoRatherThanReportingPlainSuccess()
        {
            // FINAL REVIEW C2(a) REWROTE THIS TEST. It used to stage an UNOWNED button and assert
            // "none" -- testing the NO-INSTRUMENT path while claiming to test the NO-EFFECT one, and
            // codifying the very conflation the finding is about. The owner is now real and carries
            // real params across every kind the diff reads; the handler simply does not move them,
            // so "none" here means what it says: WE DIFFED, AND NOTHING MOVED.
            using (var w = new VamWorld())
            {
                Atom atom;
                MVRScript st = StageOwnedStorable(w, out atom);
                st.Stub_FloatParams["Opacity"] = new JSONStorableFloat();
                st.Stub_StringParams["Status"] = new JSONStorableString();
                st.Stub_ColorParams["Tint"] = new JSONStorableColor();

                var b = UiTreeTests.StageButton(w, "Inert");
                w.Bridge.T_SetWidgetOwner(b, atom, st);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Inert"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.button.onClick.Stub_InvokeCount);   // it really did fire
                Assert.Equal("none", reply["content"]["observedChange"].Value);
                Assert.True(reply["content"]["observable"].AsBool);
                // Both instruments ran and both found nothing: params AND what is on screen.
                Assert.True(reply["content"]["paramsCompared"].AsBool);
                Assert.Equal(0, reply["content"]["uiChange"]["appearedCount"].AsInt);
                Assert.Equal(0, reply["content"]["uiChange"]["disappearedCount"].AsInt);
            }
        }

        [Fact]
        public void AClickWithNoOwningStorableSaysItCouldNotOBSERVENotThatNothingCHANGED()
        {
            // FINAL REVIEW C2(a). "We diffed and nothing moved" and "we had no instrument to diff
            // with" are DIFFERENT STATES. This reply used to hard-code "none" for the second one --
            // and TryResolveWidgetOwner only matches widgets under a PLUGIN's customUI, so EVERY
            // widget in VaM's own menus (requirement #2 of the four this surface exists for) landed
            // here and always read `ok: true, observedChange: "none"`. A caller reading "nothing
            // happened" clicks again, double-firing a handler that may not be idempotent.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Some VaM menu button");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r,
                                                "label", "Some VaM menu button"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.button.onClick.Stub_InvokeCount);
                string observed = reply["content"]["observedChange"].Value;
                Assert.NotEqual("none", observed);
                // The screen is always measurable now (G-015 follow-up), so the click IS observable;
                // what it could not compare is an owning plugin's params, and it must say so.
                Assert.Contains("no owning", observed);
                Assert.True(reply["content"]["observable"].AsBool);
                Assert.False(reply["content"]["paramsCompared"].AsBool);
            }
        }

        [Fact]
        public void AClickThatMovesASTRINGParamIsSeenByTheDiffNotReportedAsNone()
        {
            // FINAL REVIEW C2(b). The snapshot read float/bool/chooser/url ONLY, because a comment
            // asserted `GetStringParamNames`/`GetColorParamNames` do not exist on JSONStorable.
            // THEY DO -- probe_api.ps1 prints both -- and this repo's own stub declared them and
            // returned null, so the false claim was self-confirming offline. A plugin button that
            // updates a status string reported "none"; the caller's natural response is to click
            // again.
            using (var w = new VamWorld())
            {
                Atom atom;
                MVRScript st = StageOwnedStorable(w, out atom);
                var status = new JSONStorableString();
                status.val = "idle";
                st.Stub_StringParams["Status"] = status;

                var b = UiTreeTests.StageButton(w, "Run");
                w.Bridge.T_SetWidgetOwner(b, atom, st);
                b.button.onClick.Stub_Handler = delegate { status.val = "running"; };
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Run"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                string observed = reply["content"]["observedChange"].Value;
                Assert.Contains("Status", observed);
                Assert.Contains("running", observed);
            }
        }

        [Fact]
        public void AClickThatMovesACOLOURParamIsSeenByTheDiffNotReportedAsNone()
        {
            // The colour half of C2(b) -- same false comment, same self-confirming null stub.
            using (var w = new VamWorld())
            {
                Atom atom;
                MVRScript st = StageOwnedStorable(w, out atom);
                var tint = new JSONStorableColor();
                tint.val = new HSVColor { H = 0f, S = 0f, V = 0f };
                st.Stub_ColorParams["Tint"] = tint;

                var b = UiTreeTests.StageButton(w, "Go red");
                w.Bridge.T_SetWidgetOwner(b, atom, st);
                b.button.onClick.Stub_Handler =
                    delegate { tint.val = new HSVColor { H = 0f, S = 1f, V = 1f }; };
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Go red"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Contains("Tint", reply["content"]["observedChange"].Value);
            }
        }

        [Fact]
        public void AClickThatDOESChangeAnOwnedParamReportsTheDiffNotJustNone()
        {
            // The flip side of the "none" test above: when the owner IS known and the handler DID
            // move one of its params, the reply must say what moved rather than collapsing every
            // outcome into the same "none" a broken diff (or a hardcoded one) could also produce.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new MVRScript();
                st.Stub_SetStoreId("plugin#0_Thing");
                var enabled = new JSONStorableFloat();
                st.Stub_FloatParams["Opacity"] = enabled;
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;

                var b = UiTreeTests.StageButton(w, "Toggle opacity");
                w.Bridge.T_SetWidgetOwner(b, atom, st);
                // The handler simulates the plugin's own effect: pressing the button moves ITS OWN
                // param. Stub_Handler is the seam ButtonClickedEvent.Invoke() calls (VamApiStub.cs).
                b.button.onClick.Stub_Handler = delegate { enabled.val = 1f; };
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Toggle opacity"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                string observed = reply["content"]["observedChange"].Value;
                Assert.NotEqual("none", observed);
                Assert.Contains("Opacity", observed);
            }
        }

        [Fact]
        public void AClickWithNoRefIsABadRequest()
        {
            using (var w = new VamWorld())
            {
                JSONNode reply = Act(w, Args.Of("mode", "click", "label", "Do the thing"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
            }
        }

        [Fact]
        public void AClickWithNoLabelIsABadRequest()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Do the thing");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void AClickWithARefThatNoLongerResolvesAtAllIsRefusedAsStaleRef()
        {
            // Distinct from the recycled-object case: here the object itself is gone from the active
            // scan entirely (panel closed/rebuilt), not merely repurposed -- so there is no current
            // label to compare against, and the refusal names the ref, not a label mismatch.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Do the thing");
                string r = w.Bridge.T_RefOf(b);
                b.gameObject.Stub_ActiveInHierarchy = false;   // the panel that held it went away

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Do the thing"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("stale_ref", reply["category"].Value);
                Assert.Contains("rebuilt", reply["error"].Value);
            }
        }

        [Fact]
        public void ClickingANonButtonWidgetIsABadRequestNotACrash()
        {
            // `ui click` only presses buttons -- a toggle/slider/popup ref reaching here must be
            // refused by name, not NRE on a null UIDynamicButton.button.
            using (var w = new VamWorld())
            {
                var toggle = new UIDynamicToggle { label = "Auto Leg Bend" };
                toggle.toggle = new UnityEngine.UI.Toggle();
                Resources.Stub_Objects.Add(toggle);
                string r = w.Bridge.T_RefOf(toggle);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Auto Leg Bend"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
            }
        }

        // --- Task 6: destructive-label escalation ---------------------------------------------

        [Fact]
        public void AButtonLabelledDELETERequiresConfirmationBeforeItFires()
        {
            // A label heuristic is a TRIPWIRE, not a guarantee -- a badly-named destructive button
            // evades it. It still catches the overwhelmingly common case, where destructive
            // controls say so.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Delete scene");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Delete scene"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.Contains("Delete scene", reply["error"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void TheSameClickProceedsWhenConfirmIsPassed()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Delete scene");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r,
                                                "label", "Delete scene", "confirm", "true"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void AConfirmValueOfNoDoesNotCountAsConfirmedBecauseAsBoolWouldLieAboutIt()
        {
            // THE WHOLE POINT of parsing `confirm` with `_TruthyOr` rather than `AsBool`
            // (P3-40): SimpleJSON's `AsBool` reads the strings "0" and "no" as TRUE (see
            // CaptureOps.cs's own note on the IL: `Boolean.TryParse` fails on "no", so it falls
            // back to `!IsNullOrEmpty`, which is true for "no"). A caller passing `confirm: "no"`
            // -- meaning exactly what it says -- must NOT have their delete confirmed for them.
            // If this ever regresses to `AsBool`, this is the test that catches it: the handler
            // must still not have fired.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Delete scene");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r,
                                                "label", "Delete scene", "confirm", "no"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void TheDestructiveMatchIsCaseInsensitive()
        {
            // "DELETE SCENE" must be caught exactly like "Delete scene" -- a mutant that swapped
            // the lowered comparison for an ordinal one would let shouting labels through.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "DELETE SCENE");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "DELETE SCENE"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Theory]
        [InlineData("Delete profile")]
        [InlineData("Remove clothing")]
        [InlineData("Overwrite save")]
        [InlineData("Save scene")]
        [InlineData("Reset pose")]
        [InlineData("Clear all")]
        [InlineData("Erase preset")]
        // G-015 made VaM's own File-tab buttons pressable (seen live 2026-11-12): each of these
        // throws away the scene or the session, and none matched the list above.
        [InlineData("Quit")]
        [InlineData("Exit")]
        [InlineData("New Scene")]
        [InlineData("New Empty Scene")]
        [InlineData("Load")]
        [InlineData("Merge Load Scene")]
        public void EveryDestructivePatternWordRequiresConfirmation(string label)
        {
            // One test per word in the brief's list (delete/remove/overwrite/save/reset/clear/
            // erase). Proves the FULL list is wired in, not just whichever single word an earlier
            // test happened to use -- a mutant that emptied the pattern list down to one entry
            // would still pass a test that only ever tried "Delete scene".
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, label);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", label,
                    "blockAudioOutput", "true"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        // G-021 "also seen" (2026-11-13): the word list caught two harmless buttons. "Manage
        // Presets..." matched "reset" INSIDE "Presets"; "Load Profile..." matched "load", but a
        // "Load ...<ellipsis>" button only OPENS a picker -- the load itself happens when a file is
        // picked through ui_file, which always needs confirm (UiFileOps: select, and pick on a
        // select-on-click dialog). Each of these now proceeds on the first click.
        [Theory]
        [InlineData("Manage Presets...")]
        [InlineData("Presets")]
        [InlineData("PRESET")]
        [InlineData("Load Profile...")]
        [InlineData("Load Profile\u2026")]
        [InlineData("Load Profile...  ")]
        [InlineData("Merge Load Scene...")]
        public void AHarmlessPresetsOrPickerOpeningLoadLabelNeedsNoConfirmation(string label)
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, label);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", label));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.button.onClick.Stub_InvokeCount);
            }
        }

        // G-021 review: the exemption assumes the button opens VaM's file browser (whose pick
        // needs confirm). That is checked by EFFECT after the click and reported; when no browser
        // opened -- e.g. the plugin opened its own list, whose rows load with no confirm -- the
        // reply says so instead of letting the caller assume a gated picker is next.
        [Fact]
        public void AnUnconfirmedLoadEllipsisClickReportsTheFileBrowserItOpened()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Load Profile...");
                b.button.onClick.Stub_Handler =
                    () => w.Controller.Stub_ShowBrowser("mediaFileBrowserUI", true);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Load Profile..."));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("true", reply["content"]["pickerOpened"].Value);
                Assert.Equal("", reply["content"]["warning"].Value);
            }
        }

        [Fact]
        public void AnUnconfirmedLoadEllipsisClickThatOpenedNoFileBrowserWarns()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Load Profile...");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Load Profile..."));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("false", reply["content"]["pickerOpened"].Value);
                Assert.Contains("no further confirm", reply["content"]["warning"].Value);
            }
        }

        [Fact]
        public void AConfirmedOrNonLoadClickCarriesNoPickerReport()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Load Profile...");
                string r = w.Bridge.T_RefOf(b);

                JSONNode confirmed = Act(w, Args.Of("mode", "click", "ref", r,
                                                    "label", "Load Profile...", "confirm", "true"));

                Assert.True(confirmed["ok"].AsBool, confirmed.ToString(""));
                Assert.Equal("", confirmed["content"]["pickerOpened"].Value);
            }
        }

        // The other side of the same fix: the exemptions are NARROW. Without the ellipsis a load
        // acts at once; a save behind an ellipsis can still overwrite; any other destructive word
        // keeps the gate even when it also says "load" or sits next to "Presets".
        [Theory]
        [InlineData("Load Profile")]
        [InlineData("Load Profile.")]
        [InlineData("Save Profile As...")]
        [InlineData("Delete Preset...")]
        [InlineData("Reset Presets")]
        [InlineData("Presets: reset all")]
        [InlineData("Load and Clear...")]
        [InlineData("Reload...")]
        [InlineData("Load or Reload...")]
        public void TheNarrowExemptionsLeaveEveryOtherDestructiveLabelGated(string label)
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, label);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", label));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void ANonDestructiveLabelNeedsNoConfirmationAtAll()
        {
            // The flip side: a label matching none of the patterns proceeds on the FIRST click,
            // exactly like every pre-Task-6 `ui click` test -- the gate must not become a blanket
            // confirmation requirement for every click.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Do the thing");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Do the thing"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void ANonInteractableDestructiveButtonIsRefusedForThatReasonNotConfirmRequired()
        {
            // Ordering proof: the interactable guard (guard 5, existing since Task 5) must still
            // win over the new confirm guard (placed last, guard 7) -- a greyed-out "Delete" is
            // refused as NOT INTERACTABLE, not as "needs confirmation", because it cannot be
            // pressed at all regardless of confirm. A guard reordering that let confirm run first
            // would report the wrong cause here.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Delete scene", interactable: false);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Delete scene"));

                Assert.False(reply["ok"].AsBool);
                Assert.Contains("interactable", reply["error"].Value);
                Assert.NotEqual("confirm_required", reply["category"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        // --- P4-27 item 3: audio-output-state parity with the hub ----------------------------------

        [Fact]
        public void AClickOnAWidgetLabelledMuteIsRefusedByTheBRIDGEItselfNotJustTheHub()
        {
            // THE GAP THIS CLOSES: the audio guard used to live ONLY hub-side
            // (`_UI_AUDIO_STATE_LABEL_PATTERNS` in core_tools.py). scripts/ui_live.py talks to this
            // bridge DIRECTLY and would have skipped it entirely -- this proves the bridge now
            // refuses on its own, with no hub in the loop at all (Act() calls T_UiOp straight).
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Mute");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Mute",
                    "blockAudioOutput", "true"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void ConfirmTrueDoesNOTSatisfyTheAudioGuardUnlikeTheDestructiveOne()
        {
            // D-029 is a HARD block, not an escalation -- unlike a destructive label (satisfied by
            // confirm:true), nothing turns this off. If a future edit merged the two guards into one
            // confirm-satisfiable check, this is the test that would catch it.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Unmute speaker");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r,
                                                "label", "Unmute speaker", "confirm", "true",
                    "blockAudioOutput", "true"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Theory]
        [InlineData("Volume")]
        [InlineData("SPEAKER")]
        [InlineData("Audio Device")]
        [InlineData("Audio Output")]
        [InlineData("output-device")]   // hyphen must fold to a space, same as the hub's guard
        [InlineData("Sound Device")]
        public void EveryAudioOutputStatePatternIsCaughtOnAWidgetLabel(string label)
        {
            // One test per pattern in the hub-pinned list -- proves the FULL list is wired in
            // bridge-side, not just whichever single word an earlier test happened to use.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, label);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", label,
                    "blockAudioOutput", "true"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        // --- the flag: D-048 routes audio output state to vam_core_audio_output ------------------
        // The hub sends blockAudioOutput:true with EVERY guarded click/set/binding. Absent (a caller
        // bypassing the hub) = the bridge applies no audio guard, as it bypasses every hub rule.

        // --- requireAudioOutput: vam_core_audio_output's click and ui modes (refusal audit 4b) ---
        // The INVERSE flag: the control must BE sound, judged on its REAL label (already re-checked
        // against the widget), so a decoy argument cannot launder an ordinary click or set through
        // the audio tool (review of phase 4b, I1).

        [Fact]
        public void AGuardedClickOnASoundButtonIsRefusedWithTheReasonAndThePointer()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Mute All");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Mute All",
                    "blockAudioOutput", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Contains("vam_core_audio_output, so the user's client can gate it: "
                    + "use its mode 'click'", reply["error"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void TheAudioClickModePressesARealSoundButton()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Mute All");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Mute All",
                    "requireAudioOutput", "true"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void TheAudioClickModeRefusesAButtonThatIsNotSoundWhateverElseIsSent()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Delete All");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Delete All",
                    "row", "volume", "confirm", "true", "requireAudioOutput", "true"));

                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Contains("vam_core_ui_click", reply["error"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void TheAudioUiModeRefusesASliderThatIsNotSound()
        {
            using (var w = new VamWorld())
            {
                var s = new UIDynamicSlider();
                s.label = "Breast Volume";
                s.slider = new UnityEngine.UI.Slider();
                s.slider.minValue = 0f; s.slider.maxValue = 1f;
                Resources.Stub_Objects.Add(s);
                string r = w.Bridge.T_RefOf(s);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r, "label", "Breast Volume",
                    "value", "0.5", "requireAudioOutput", "true"));

                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Contains("vam_core_ui_set", reply["error"].Value);
                Assert.Equal(0f, s.slider.value);
            }
        }

        [Fact]
        public void ByDefaultAClickOnAMuteButtonFIRES()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Mute");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Mute"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Theory]
        [InlineData("false")]
        [InlineData("0")]
        [InlineData("no")]
        public void AFalsyBlockFlagIsNotABlock(string flag)
        {
            // Read with _TruthyOr, never AsBool: SimpleJSON's AsBool reads "0"/"no" as TRUE.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Volume up");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Volume up",
                                                "blockAudioOutput", flag));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void ByDefaultSettingAVolumeSliderWRITES()
        {
            using (var w = new VamWorld())
            {
                var s = new UIDynamicSlider();
                s.label = "Volume";
                s.slider = new UnityEngine.UI.Slider();
                s.slider.minValue = 0f; s.slider.maxValue = 1f;
                Resources.Stub_Objects.Add(s);
                string r = w.Bridge.T_RefOf(s);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Volume", "value", "0.5"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(0.5f, s.slider.value);
            }
        }

        [Fact]
        public void PlayingAClipIsDeliberatelyNOTCaughtByTheAudioGuard()
        {
            // D-029 blocks OUTPUT-STATE changes, not "makes any sound" -- firing a clip at the level
            // the user already chose needs no arm. A mutant that widened the match to the bare word
            // "audio" would ban this and this test would catch it.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Play Ambient Audio");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Play Ambient Audio"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void SettingASliderLabelledVolumeIsRefusedTooNotJustClick()
        {
            // `ui set` shares ValidateUiActionTarget with `ui click`, so the guard must fire on both
            // dispatch paths, not just the one every other test in this section exercises.
            using (var w = new VamWorld())
            {
                var s = new UIDynamicSlider();
                s.label = "Volume";
                s.slider = new UnityEngine.UI.Slider();
                s.slider.minValue = 0f; s.slider.maxValue = 1f;
                Resources.Stub_Objects.Add(s);
                string r = w.Bridge.T_RefOf(s);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Volume", "value", "0.5",
                    "blockAudioOutput", "true"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal(0f, s.slider.value);   // the write never ran
            }
        }

        // --- Task 7: `ui set` -- values, with the storable route preferred -------------------------

        [Fact]
        public void SettingASliderCLAMPSToRangeAndSAYSSo()
        {
            // A silently clamped value is a wrong reading handed back as a fact.
            using (var w = new VamWorld())
            {
                var s = new UIDynamicSlider();
                s.label = "Intensity";
                s.slider = new UnityEngine.UI.Slider();
                s.slider.minValue = 0f; s.slider.maxValue = 1f;
                s.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(s);
                string r = w.Bridge.T_RefOf(s);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Intensity", "value", "5"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1f, s.slider.value);
                Assert.Contains("clamped", reply["content"]["note"].Value);
                Assert.Equal("widget", reply["content"]["route"].Value);
            }
        }

        [Fact]
        public void ASliderValueAlreadyInRangeIsSetExactlyWithNoClampNote()
        {
            // The flip side of the clamp test: kills a mutant that always attaches a note (a note's
            // PRESENCE has to mean something, not be routine decoration on every set) as well as one
            // that clamps unconditionally instead of only at the edges.
            using (var w = new VamWorld())
            {
                var s = new UIDynamicSlider();
                s.label = "Intensity";
                s.slider = new UnityEngine.UI.Slider();
                s.slider.minValue = 0f; s.slider.maxValue = 1f;
                Resources.Stub_Objects.Add(s);
                string r = w.Bridge.T_RefOf(s);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Intensity", "value", "0.4"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(0.4f, s.slider.value);
                Assert.Equal("", reply["content"]["note"].Value);
            }
        }

        [Fact]
        public void APopupBackedByAChooserGoesThroughTheSTORABLEAndReportsThatRoute()
        {
            // The storable route is exact; driving the popup widget is fiddly. Wrapping VaM's own
            // setter beats reimplementing its UI behaviour -- and the reply says which was used, so a
            // reader never has to guess how the value got there.
            //
            // CONTROLLER RULING (verified against the real assemblies, probe_api.ps1 -Type
            // JSONStorable -Filter StringChooser): the brief's `Stub_StringChoosers` does not exist.
            // Task 3 deliberately made `storeId` get-only again to mirror the real API, so this uses
            // the stub's real seams -- `Stub_ChooserParams` (the map `GetStringChooserJSONParam`
            // actually reads) and `Stub_SetStoreId` (the test affordance for the get-only property).
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Thing");
                var chooser = new JSONStorableStringChooser();
                st.Stub_ChooserParams["Mode"] = chooser;
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;

                var p = new UIDynamicPopup();
                p.label = "Mode";
                p.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(p);
                w.Bridge.T_SetWidgetOwner(p, atom, st);
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Mode", "value", "Fast"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("Fast", chooser.val);
                Assert.Equal("storable", reply["content"]["route"].Value);
            }
        }

        [Fact]
        public void APopupWithNoBackingChooserGoesThroughTheWidgetAndReportsThatRoute()
        {
            // THE OTHER DIRECTION of the honesty requirement: `route` has to be falsifiable both
            // ways, or a hard-coded "storable" (or "widget") string would pass whichever single-
            // direction test happened to exist. No owner is staged at all here, so there is nothing
            // for a chooser lookup to find, and the widget's own real control -- UIPopup.currentValue
            // -- is what has to move.
            using (var w = new VamWorld())
            {
                var p = new UIDynamicPopup();
                p.label = "Mode";
                p.popup = new UIPopup { popupValues = new[] { "Slow", "Fast" } };
                p.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(p);
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Mode", "value", "Fast"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("Fast", p.popup.currentValue);
                Assert.Equal("widget", reply["content"]["route"].Value);
            }
        }

        [Fact]
        public void APopupsChooserThatIgnoresTheValueReportsReadbackMismatchNotAFalseSuccess()
        {
            // A chooser SILENTLY IGNORES a value outside its list, same hazard `set_param`'s chooser
            // branch already guards -- a plain "ok" here would be exactly the false-success shape
            // this whole project keeps getting burned by.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Thing");
                var chooser = new JSONStorableStringChooser { val = "Slow" };
                chooser.Stub_Transform = delegate(string incoming, string current) { return current; };
                st.Stub_ChooserParams["Mode"] = chooser;
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;

                var p = new UIDynamicPopup();
                p.label = "Mode";
                Resources.Stub_Objects.Add(p);
                w.Bridge.T_SetWidgetOwner(p, atom, st);
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Mode", "value", "Fast"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("readback_mismatch", reply["category"].Value);
                Assert.Equal("Slow", chooser.val);
            }
        }

        [Fact]
        public void AColourPickerBackedByAColourParamGoesThroughTheSTORABLEAndReportsThatRoute()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Thing");
                var color = new JSONStorableColor();
                st.Stub_ColorParams["Tint"] = color;
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;

                var cp = new UIDynamicColorPicker();
                cp.label = "Tint";
                Resources.Stub_Objects.Add(cp);
                w.Bridge.T_SetWidgetOwner(cp, atom, st);
                string r = w.Bridge.T_RefOf(cp);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Tint", "value", "#FF0000"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("storable", reply["content"]["route"].Value);
                // Pure red: hue 0, full saturation and value.
                Assert.Equal(0f, color.val.H, 2);
                Assert.Equal(1f, color.val.S, 2);
                Assert.Equal(1f, color.val.V, 2);
            }
        }

        [Fact]
        public void AColourPickerWithNoBackingColourParamGoesThroughTheWidgetAndReportsThatRoute()
        {
            using (var w = new VamWorld())
            {
                var cp = new UIDynamicColorPicker();
                cp.label = "Tint";
                cp.colorPicker = new HSVColorPicker();
                Resources.Stub_Objects.Add(cp);
                string r = w.Bridge.T_RefOf(cp);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Tint", "value", "#FF0000"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("widget", reply["content"]["route"].Value);
                Assert.Equal(0f, cp.colorPicker.currentHSVColor.H, 2);
                Assert.Equal(1f, cp.colorPicker.currentHSVColor.S, 2);
                Assert.Equal(1f, cp.colorPicker.currentHSVColor.V, 2);
            }
        }

        [Fact]
        public void ATextFieldBackedByAStringParamGoesThroughTheSTORABLEAndReportsThatRoute()
        {
            // TEXT FIELDS DEVIATE FROM THE LITERAL BRIEF ("set .text then fire onEndEdit"): probing
            // the REAL UIDynamicTextField (public AND private members) found no InputField reference
            // and no onEndEdit-shaped event anywhere on the type. IL for MVRScript.CreateTextField
            // shows the real wiring runs the OTHER way -- a JSONStorableString drives the display via
            // `dynamicText`, not the reverse -- so this reuses Popup/ColorPicker's storable-preferred
            // shape instead of inventing a commit event that does not exist on this type. Flagged for
            // Task 10's live driver per the brief's own instruction not to present this as settled.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Thing");
                var str = new JSONStorableString();
                st.Stub_StringParams["Notes"] = str;
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;

                var tf = new UIDynamicTextField();
                tf.text = "Notes";
                Resources.Stub_Objects.Add(tf);
                w.Bridge.T_SetWidgetOwner(tf, atom, st);
                string r = w.Bridge.T_RefOf(tf);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Notes", "value", "hello"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("hello", str.val);
                Assert.Equal("storable", reply["content"]["route"].Value);
            }
        }

        [Fact]
        public void ATextFieldWithNoBackingStringParamTakesTheWidgetRouteButIsRefusedNotFalselyOk()
        {
            // TASK 10 FIX ROUND 1 (live validation, 2026-08-21): the OLD behaviour here was a FALSE
            // SUCCESS -- ok:true on a write the owning plugin (if any) never observes, because a
            // widget-route write to UIDynamicTextField.text never notifies any storable (IL-confirmed:
            // set_text is a bare UItext.text = value assignment with no callback, and Task 10's live
            // run confirmed the owning JSONStorableString was left unchanged after exactly this write).
            // This is the SAME "diverged label" case that happens on EVERY real text field after its
            // first edit -- once the field's displayed text no longer equals a registered param name,
            // there is no reliable way to identify which storable (if any) is "supposed to" own it, so
            // the honest answer is a refusal naming that, not a guess dressed up as success.
            using (var w = new VamWorld())
            {
                var tf = new UIDynamicTextField();
                tf.text = "Notes";
                Resources.Stub_Objects.Add(tf);
                string r = w.Bridge.T_RefOf(tf);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Notes", "value", "hello"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("readback_mismatch", reply["category"].Value);
                // The widget's OWN display still updates -- and is still reported, honestly,
                // alongside the refusal. The refusal is about NOTIFICATION, not whether the widget
                // itself accepted the write.
                Assert.Equal("hello", tf.text);
                Assert.Equal("widget", reply["content"]["route"].Value);
            }
        }

        [Fact]
        public void ATextFieldsSTORABLEThatIgnoresTheValueReportsReadbackMismatchNotAFalseSuccess()
        {
            // The flip side of the readback check landing on the STORABLE branch: the param exists
            // and is found by exact label match, but silently ignores the write (mirrors Popup's
            // APopupsChooserThatIgnoresTheValueReportsReadbackMismatchNotAFalseSuccess). Without the
            // readback check this task added, this would report ok:true/route:"storable" despite
            // nothing actually changing.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Thing");
                var str = new JSONStorableString();
                str.Stub_Transform = (incoming, current) => current;   // silently ignores every write
                st.Stub_StringParams["Notes"] = str;
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;

                var tf = new UIDynamicTextField();
                tf.text = "Notes";
                Resources.Stub_Objects.Add(tf);
                w.Bridge.T_SetWidgetOwner(tf, atom, st);
                string r = w.Bridge.T_RefOf(tf);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Notes", "value", "hello"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("readback_mismatch", reply["category"].Value);
            }
        }

        [Fact]
        public void SettingAToggleFlipsItsUnityControlDirectly()
        {
            using (var w = new VamWorld())
            {
                var t = new UIDynamicToggle();
                t.label = "Auto Leg Bend";
                t.toggle = new UnityEngine.UI.Toggle();
                Resources.Stub_Objects.Add(t);
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Auto Leg Bend", "value", "true"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.True(t.toggle.isOn);
                Assert.Equal("widget", reply["content"]["route"].Value);
            }
        }

        [Fact]
        public void SetReusesTheSameGuardChainClickDoesARecycledObjectIsRefusedTooNotJustForClick()
        {
            // Proves `set` goes through Task 5's SHARED guard chain rather than a second copy: this
            // exercises the recycled-object guard (same shape as click's own test) through the SET
            // path specifically. A `set` that skipped straight to ResolveUiRef without the label
            // re-check would let this through.
            using (var w = new VamWorld())
            {
                var s = new UIDynamicSlider();
                s.label = "Intensity";
                s.slider = new UnityEngine.UI.Slider();
                s.slider.minValue = 0f; s.slider.maxValue = 1f;
                Resources.Stub_Objects.Add(s);
                string r = w.Bridge.T_RefOf(s);

                s.label = "Something else";   // the list scrolled; same object, different meaning

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Intensity", "value", "0.4"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("stale_ref", reply["category"].Value);
                Assert.Contains("a virtualised list reused this object", reply["error"].Value);
                Assert.Equal(0f, s.slider.value);   // untouched -- refused before the write
            }
        }

        [Fact]
        public void SetIsBlockedWhileAnUnrelatedModalIsOpenJustLikeClick()
        {
            using (var w = new VamWorld())
            {
                var s = new UIDynamicSlider();
                s.label = "Intensity";
                s.slider = new UnityEngine.UI.Slider();
                s.slider.minValue = 0f; s.slider.maxValue = 1f;
                Resources.Stub_Objects.Add(s);
                string r = w.Bridge.T_RefOf(s);
                w.Controller.Stub_ShowFileBrowser(true);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Intensity", "value", "0.4"));

                Assert.False(reply["ok"].AsBool);
                Assert.Contains("modal", reply["error"].Value);
                Assert.Equal(0f, s.slider.value);
            }
        }

        [Fact]
        public void SetOnANonInteractableWidgetIsRefusedByTheSharedGuardBeforeTypeDispatchRuns()
        {
            // Routes a BUTTON through `set` to exercise the SHARED interactable guard rather than
            // the click-only button-cast branch: if `set` skipped straight to its own type dispatch,
            // this would instead fail as "does not know how to set" -- a DIFFERENT, wrong reason.
            //
            // FINAL REVIEW I1 kept this test but REMOVED its old claim that Button is "the one
            // widget type whose interactable this project models". It no longer is, and that was
            // exactly the problem: `set` dispatches on Toggle/Slider/TextField/Popup/ColorPicker and
            // NEVER on Button, so a test that only ever routed a Button through here proved the
            // guard fired for a type `set` cannot act on. The two tests immediately below cover the
            // types it CAN.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Locked", interactable: false);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Locked", "value", "true"));

                Assert.False(reply["ok"].AsBool);
                Assert.Contains("interactable", reply["error"].Value);
            }
        }

        [Fact]
        public void AGreyedOutTOGGLEIsREFUSEDBySetRatherThanFlippedAnyway()
        {
            // FINAL REVIEW I1 -- THE FINDING'S CENTRAL CASE. `UiInteractable` judged only
            // UIDynamicButton and returned an unconditional `true` for everything else, so guard 3
            // never refused ANYTHING `ui set` can act on. Real `UnityEngine.UI.Toggle` derives from
            // `Selectable` and carries its `interactable` (probe_api.ps1 -Type
            // UnityEngine.UI.Selectable -Filter interactable -Asm UnityEngine.UI); the stub declared
            // no such member, and stub_freshness puts UnityEngine out of scope, so nothing caught
            // it. A greyed-out toggle is one the plugin has declared invalid in this state.
            using (var w = new VamWorld())
            {
                var t = new UIDynamicToggle();
                t.label = "Enable ragdoll";
                t.toggle = new UnityEngine.UI.Toggle();
                t.toggle.interactable = false;
                t.toggle.isOn = false;
                Resources.Stub_Objects.Add(t);
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Enable ragdoll", "value", "true"));

                Assert.False(reply["ok"].AsBool);
                Assert.Contains("interactable", reply["error"].Value);
                Assert.False(t.toggle.isOn);   // untouched -- refused before the write
            }
        }

        [Fact]
        public void ASetOnALoadEllipsisLabelStillNeedsConfirmBecauseAValueChangeOpensNoPicker()
        {
            // G-021 review: a plugin's "Load Preset..." dropdown or toggle acts the moment its
            // value changes -- the picker reasoning behind the click-only exemption does not hold.
            using (var w = new VamWorld())
            {
                var t = new UIDynamicToggle();
                t.label = "Load Preset...";
                t.toggle = new UnityEngine.UI.Toggle();
                t.toggle.isOn = false;
                Resources.Stub_Objects.Add(t);
                string r = w.Bridge.T_RefOf(t);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Load Preset...", "value", "true"));

                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.False(t.toggle.isOn);
            }
        }

        [Fact]
        public void AGreyedOutSLIDERIsREFUSEDBySetRatherThanMovedAnyway()
        {
            // The slider half of I1: `Slider` derives from `Selectable` too, same probe.
            using (var w = new VamWorld())
            {
                var s = new UIDynamicSlider();
                s.label = "Intensity";
                s.slider = new UnityEngine.UI.Slider();
                s.slider.minValue = 0f; s.slider.maxValue = 1f; s.slider.value = 0.25f;
                s.slider.interactable = false;
                Resources.Stub_Objects.Add(s);
                string r = w.Bridge.T_RefOf(s);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Intensity", "value", "0.9"));

                Assert.False(reply["ok"].AsBool);
                Assert.Contains("interactable", reply["error"].Value);
                Assert.Equal(0.25f, s.slider.value);
            }
        }

        [Fact]
        public void SettingAWidgetTypeThisOpDoesNotKnowHowToSetIsABadRequest()
        {
            // A Button IS interactable here, so it clears the shared guard chain and reaches set's
            // own type dispatch -- which has no branch for UIDynamicButton (that is what `click` is
            // for), so the fall-through refusal is what has to fire, not a crash.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Do the thing");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Do the thing", "value", "true"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
            }
        }

        [Fact]
        public void ASliderLabelledResetPoseIsAsDestructiveAsAButtonByTheSameNameAndNeedsConfirmation()
        {
            // The destructive-label gate (Task 6) is not click-specific: a slider that resets a pose
            // is exactly as destructive as a button that does, and the same label heuristic has to
            // catch it.
            using (var w = new VamWorld())
            {
                var s = new UIDynamicSlider();
                s.label = "Reset pose";
                s.slider = new UnityEngine.UI.Slider();
                s.slider.minValue = 0f; s.slider.maxValue = 1f; s.slider.value = 0.5f;
                Resources.Stub_Objects.Add(s);
                string r = w.Bridge.T_RefOf(s);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Reset pose", "value", "0"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.Equal(0.5f, s.slider.value);   // untouched -- refused before the write
            }
        }

        [Fact]
        public void TheSameDestructiveSetProceedsWhenConfirmIsPassed()
        {
            using (var w = new VamWorld())
            {
                var s = new UIDynamicSlider();
                s.label = "Reset pose";
                s.slider = new UnityEngine.UI.Slider();
                s.slider.minValue = 0f; s.slider.maxValue = 1f; s.slider.value = 0.5f;
                Resources.Stub_Objects.Add(s);
                string r = w.Bridge.T_RefOf(s);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Reset pose", "value", "0", "confirm", "true"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(0f, s.slider.value);
            }
        }

        // --- A TEXT FIELD'S REF INVALIDATES ITSELF, and the old message blamed the wrong cause ----
        //
        // `UiLabelOf` returns `textField.text` for a UIDynamicTextField (UiOps.cs) -- a text field's
        // LABEL IS ITS CONTENT. So the moment anyone sets the text, including a successful set
        // through this very op, the ref's recorded label stops matching and guard 2 fires.
        //
        // Guard 2 used to explain that as "the object was recycled by a virtualised list (same
        // GameObject, now a different row)". For a text field that is a confident, FALSE diagnosis
        // of something the caller did themselves. Ten task reviews and a whole-branch review missed
        // it because every recycling test stages recycling BY HAND rather than by editing a field
        // and trying again -- the caller's real workflow was never the fixture.

        [Fact]
        public void ATextFieldsOwnEditInvalidatesItsRefAndTheRefusalSaysSoRatherThanBlamingRecycling()
        {
            using (var w = new VamWorld())
            {
                var tf = new UIDynamicTextField();
                tf.text = "Notes";
                Resources.Stub_Objects.Add(tf);
                string r = w.Bridge.T_RefOf(tf);

                tf.text = "hello";          // exactly what a successful `set` leaves behind

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Notes", "value", "again"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("stale_ref", reply["category"].Value);
                // It must name the real mechanism...
                Assert.Contains("label IS its content", reply["error"].Value);
                // ...and must NOT assert a recycling that did not happen.
                Assert.DoesNotContain("virtualised list", reply["error"].Value);
            }
        }

        [Fact]
        public void ANonTextWidgetWhoseLabelChangedIsSTILLReportedAsRecycled()
        {
            // The regression guard for the fix above: a Button's label does not change because
            // someone typed in it, so a relabelled Button really is the pooled-object case, and
            // that message must survive. Weakening it to a vague "the label changed" for every
            // widget type would trade one wrong explanation for a useless one.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Delete Alice");
                string r = w.Bridge.T_RefOf(b);

                b.label = "Delete Bob";

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Delete Alice"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("stale_ref", reply["category"].Value);
                Assert.Contains("a virtualised list reused this object", reply["error"].Value);
            }
        }

        [Fact]
        public void TheTextFieldRefusalPOINTSAtTheModelRouteInsteadOfCallingItUnknowable()
        {
            // The old wording said this project "has no reliable way to identify which storable
            // param backs a text field once its displayed text has diverged". That overstated it:
            // `ui tree`'s `prefer` block ALREADY reports the param, at the moment the field's text
            // still equals the registered name, and `vam_core_set_param` works forever afterwards
            // regardless of what the field displays. The op cannot RE-DERIVE it; the caller was
            // told it up front. Saying "unknowable" sends someone away from a route that works.
            using (var w = new VamWorld())
            {
                var tf = new UIDynamicTextField();
                tf.text = "Notes";
                Resources.Stub_Objects.Add(tf);
                string r = w.Bridge.T_RefOf(tf);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Notes", "value", "hello"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Contains("set_param", reply["error"].Value);
                Assert.Contains("prefer", reply["error"].Value);
            }
        }

        // --- G-013 (b): a widget with NO label ------------------------------------------------
        // Ruling: still refused. Every guard on click/set keys on the label -- the recycled-widget
        // check, the destructive gate and the audio block -- so with "" all three pass anything.
        // What changes is the refusal: it used to say "'label' is required" to a caller who had
        // passed exactly what the tree reported, which can never be satisfied. Now it names the
        // real cause and the route that does work (the owning param, via set_param).

        [Fact]
        public void SetOnAnUNLABELLEDWidgetIsRefusedWithTheReasonAndTheParamRouteNotLabelRequired()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "", type = "SessionPluginManager" };
                var st = new MVRScript();
                st.Stub_SetStoreId("plugin#14_PM");
                st.containingAtom = atom;
                var chooser = new JSONStorableStringChooser();
                chooser.val = "None";
                st.Stub_ChooserParams["atom0"] = chooser;

                var p = new UIDynamicPopup();
                p.label = "";
                p.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(p);
                w.Bridge.T_SetWidgetOwner(p, atom, st);
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r, "label", "",
                                                "value", "Person"));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("bad_request", reply["category"].Value);
                string e = reply["error"].Value;
                Assert.Contains("no label", e);
                Assert.Contains("vam_core_set_param", e);
                Assert.Contains("plugin#14_PM", e);
                Assert.Contains("session", e);
                Assert.Equal("None", chooser.val);
            }
        }

        [Fact]
        public void ClickOnAnUNLABELLEDButtonIsRefusedNamingTheMissingLabel()
        {
            using (var w = new VamWorld())
            {
                var b = new UIDynamicButton();
                b.label = "";
                b.button = new UnityEngine.UI.Button();
                b.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(b);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", ""));

                Assert.False(reply["ok"].AsBool, reply.ToString(""));
                Assert.Contains("no label", reply["error"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void AnEmptyLabelForAWidgetThatDOESHaveOneStillSaysTheLabelIsRequired()
        {
            // The new message is only for a widget that really has no label; omitting the label
            // for a labelled one is still the caller's mistake, named as before.
            using (var w = new VamWorld())
            {
                var b = new UIDynamicButton();
                b.label = "Save";
                b.button = new UnityEngine.UI.Button();
                b.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(b);
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", ""));

                Assert.False(reply["ok"].AsBool);
                Assert.Contains("'label' is required", reply["error"].Value);
            }
        }

        // ---- UI gaps (a), 2026-11-20: labels compare with line endings normalised ----
        // MacGruber's Benchmark labels hold "\r\n"; a client sending "\n" was refused and told the
        // object was recycled, which was false. Both sides: "\r\n" and a lone "\r" become "\n".

        [Fact]
        public void ACrlfLabelClicksWithAnLfLabel()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Run Official\r\nBenchmark");
                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", w.Bridge.T_RefOf(b),
                                                "label", "Run Official\nBenchmark"));
                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void ALoneCrAndAnLfCallerLabelMatchEitherWay()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Run\rNow");
                Assert.True(Act(w, Args.Of("mode", "click", "ref", w.Bridge.T_RefOf(b),
                                           "label", "Run\nNow"))["ok"].AsBool);
                var c = UiTreeTests.StageButton(w, "Stop\nNow");
                Assert.True(Act(w, Args.Of("mode", "click", "ref", w.Bridge.T_RefOf(c),
                                           "label", "Stop\r\nNow"))["ok"].AsBool);
            }
        }

        [Fact]
        public void ACrlfLabelSetsWithAnLfLabel()
        {
            using (var w = new VamWorld())
            {
                var s = new UIDynamicSlider();
                s.label = "Target\r\nFramerate";
                s.slider = new UnityEngine.UI.Slider();
                s.slider.minValue = 0f; s.slider.maxValue = 1f;
                Resources.Stub_Objects.Add(s);
                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", w.Bridge.T_RefOf(s),
                                                "label", "Target\nFramerate", "value", "0.4"));
                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(0.4f, s.slider.value, 3);
            }
        }

        [Fact]
        public void ARealLabelChangeSaysLabelDiffersWithBothTexts()
        {
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "Delete Alice");
                string r = w.Bridge.T_RefOf(b);
                b.label = "Delete Bob";
                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", r, "label", "Delete Alice"));
                Assert.Equal("stale_ref", reply["category"].Value);
                string e = reply["error"].Value;
                Assert.Contains("label differs: recorded 'Delete Alice', now 'Delete Bob'", e);
                Assert.Contains("the widget's text changed, or a virtualised list reused this object", e);
                Assert.Contains("re-read the tree", e);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void RichTextStaysPartOfTheLabel()
        {
            // Stripping tags could merge two distinct buttons; a tag-only difference is a difference.
            using (var w = new VamWorld())
            {
                var b = UiTreeTests.StageButton(w, "<b>Run</b>\r\nNow");
                JSONNode reply = Act(w, Args.Of("mode", "click", "ref", w.Bridge.T_RefOf(b),
                                                "label", "Run\nNow"));
                Assert.Equal("stale_ref", reply["category"].Value);
                Assert.Equal(0, b.button.onClick.Stub_InvokeCount);
            }
        }

    }
}
