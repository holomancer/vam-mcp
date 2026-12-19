// `ui activate` makes a panel reachable before anything can be read or clicked inside it, and
// `modal` rides on every `ui` reply so a caller never acts blind into something a modal is
// swallowing. Every call in the atom-scope sequence can succeed while the panel stays hidden, so
// that branch is tested BOTH ways here: staged to succeed, and staged to fail, with the failure
// required to come back as a NAMED refusal rather than a false "ok".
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

        /// <summary>A session-scope plugin, hosted the way VaM hosts one -- the atom of type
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
            // Setting the tab alone shows no widgets (activeWidgets: 0), because a session plugin's
            // customUI stays CLOSED until its own "Open Custom UI" is pressed. `storable` is how the
            // caller names WHICH plugin.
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
        public void AnOpenFileBrowserIsREPORTEDAsAModalOnAnActivateReply()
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
            // A tab that switched is not a panel anyone can use: another plugin (BrowserAssist, for
            // one) can occupy the whole TabSessionPlugins panel, so this plugin's widgets stay
            // INACTIVE. `tabShowing` speaks only for the tab, so the reply also reports how many
            // widgets are actually active in this scope, and a caller can see the zero.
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
            // `UiReassertTabCo` keeps re-asserting AFTER the reply is on the wire (0.5 s with no
            // readable tab selector, up to 5 s with one), so two back-to-back `activate` calls run
            // COMPETING loops and the second's ok:true can be false moments later. The reply says
            // so, as ContentOps' scheduled/scheduledMeans does: an effect that outlives its reply
            // has to be disclosed.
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
            // This world has no tab selector to read, so the loop re-asserts blind on every frame
            // for 0.5 s. The tab is already right after a single call and nothing in this stub
            // changes it, so checking its value would pass for a bridge that asserts once.
            // Stub_MainMenuTabCalls is what tells the two apart.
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
            // THE SUCCEEDING BRANCH of the verify-by-effect check: the ancestor chain is (by the
            // stub's own default) activeInHierarchy, so the read-back agrees with what was set.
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
                // Selected through VaM's SelectController, not by flipping the controller's flag:
                // `selected = true` alone leaves the panel unbuilt.
                Assert.Same(atom.mainController, w.Controller.GetSelectedController());
                Assert.Equal("SelectedOptions", SuperController.singleton.Stub_LastActiveUI);
                Assert.True(customUI.gameObject.activeSelf);
            }
        }

        [Fact]
        public void AtomScopeREFUSESRatherThanClaimSuccessWhenThePanelNeverActuallyActivates()
        {
            // THE FAILING BRANCH, and the reason for the verify-by-effect check. Every call in the
            // sequence "succeeds" (nothing throws, nothing returns an error), but an ancestor of the
            // panel stays inactive, so the panel never shows. An "ok" here would report a success
            // nobody could see.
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
            // ITS customUI, not silently settle for the first candidate the walk happens to see:
            // the caller would then read and click in the wrong plugin's panel.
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
        public void AtomScopeWithoutAStorableMeansTheBuiltInPanel()
        {
            // No storable opens the atom's BUILT-IN panels; an atom with none (this stage gives the
            // controller no UITransforms) is refused as not_found, naming why. AtomPanelTests has
            // the working cases.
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
            // not in any MVRPluginManager's plugin list (it is one of VaM's own, not a plugin), so
            // there is no customUI Transform to activate at all -- a DIFFERENT failure than
            // "activated but an ancestor stayed inactive".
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
            // `modal` belongs on EVERY `ui` reply. Attaching it to `activate` alone would leave
            // `tree` blind to an open modal.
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

        // --- `ui click`: validate the ref, then press ----------------------------------------------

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
        /// Shared by the observedChange tests, so they all stage the same owner.</summary>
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
            // The button has an owner, whose params are there to compare, and the handler does not
            // move them, so "none" here means what it says: THE PARAMS WERE COMPARED AND NOTHING
            // MOVED. A button with no owner gives a different answer (the test below).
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
            // "The params were compared and nothing moved" and "there were no params to compare" are
            // DIFFERENT STATES. TryResolveWidgetOwner matches only widgets under a PLUGIN's
            // customUI, so every widget in VaM's own menus is the second kind. A caller who reads
            // "nothing happened" clicks again, double-firing a handler that may not be idempotent.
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
                // The screen is always measurable, so the click IS observable; what it could not
                // compare is an owning plugin's params, and it must say so.
                Assert.Contains("no owning", observed);
                Assert.True(reply["content"]["observable"].AsBool);
                Assert.False(reply["content"]["paramsCompared"].AsBool);
            }
        }

        [Fact]
        public void AClickThatMovesASTRINGParamIsSeenByTheDiffNotReportedAsNone()
        {
            // A plugin button that updates a status string did something. If the snapshot left
            // string params out, the reply would say "none" and the caller's natural response is to
            // click again.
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
            // Colour params belong in the snapshot for the same reason as string params.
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

        // --- destructive labels need `confirm` --------------------------------------------------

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
            // THE WHOLE POINT of parsing `confirm` with `_TruthyOr` rather than `AsBool`:
            // SimpleJSON's `AsBool` reads the strings "0" and "no" as TRUE (see CaptureOps.cs's own
            // note on the IL: `Boolean.TryParse` fails on "no", so it falls back to
            // `!IsNullOrEmpty`, which is true for "no"). A caller passing `confirm: "no"` --
            // meaning exactly what it says -- must NOT have their delete confirmed for them.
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
            // "DELETE SCENE" must be caught exactly like "Delete scene": a case-sensitive
            // comparison would let shouting labels through.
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
        // VaM's own File-tab buttons: each of these throws away the scene, adds to it (Merge Load)
        // or ends the session.
        [InlineData("Quit")]
        [InlineData("Exit")]
        [InlineData("New Scene")]
        [InlineData("New Empty Scene")]
        [InlineData("Load")]
        [InlineData("Merge Load Scene")]
        public void EveryDestructivePatternWordRequiresConfirmation(string label)
        {
            // Labels from across the pattern list, so more than "delete" is exercised. ("Overwrite
            // save" matches "save" as well, so it does not show that "overwrite" matches by itself.)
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

        // Labels that hold a destructive word and are harmless. "Presets" contains "reset"; a
        // "Load ...<ellipsis>" button usually only OPENS a picker, and the load itself happens when
        // a file is picked through ui_file, which needs confirm (UiFileOps: select, and pick on a
        // select-on-click dialog). Each of these proceeds on the first click.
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

        // The "Load ..." exemption assumes the button opens VaM's file browser, whose pick needs
        // confirm. That is checked by EFFECT after the click and reported; when no browser opened
        // -- e.g. the plugin opened its own list, whose rows load with no confirm -- the reply says
        // so instead of letting the caller assume a gated picker is next.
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

        // The exemptions are NARROW. Without the ellipsis a load acts at once; a save behind an
        // ellipsis can still overwrite; any other destructive word keeps the gate even when the
        // label also says "load" or "Presets".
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
            // The flip side: a label matching none of the patterns proceeds on the FIRST click --
            // the gate must not become a blanket confirmation requirement for every click.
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
            // The interactable guard runs before the confirm guard, which is last: a greyed-out
            // "Delete" is refused as NOT INTERACTABLE, not as "needs confirmation", because it
            // cannot be pressed at all regardless of confirm. Running confirm first would report the
            // wrong cause here.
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

        // --- audio output state: the bridge's copy of the hub's label guard -------------------------
        // Output state (mute, unmute, volume, device) changes only through vam_core_audio_output, a
        // tool of its own, so the user's client can gate it. The hub sends blockAudioOutput:true
        // with every vam_core_ui_click, vam_core_ui_set and vam_core_invoke_binding, and the bridge
        // then judges the control itself. A caller that bypasses the hub and sends no flag gets no
        // audio guard, as it gets none of the hub's other rules.

        [Fact]
        public void AClickOnAWidgetLabelledMuteIsRefusedByTheBRIDGEItselfNotJustTheHub()
        {
            // With the flag set, the bridge refuses by its own word list, with no hub in the loop:
            // Act() calls T_UiOp straight. The hub's list is `_UI_AUDIO_STATE_LABEL_PATTERNS` in
            // core_tools.py.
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
            // A destructive label is satisfied by confirm:true; a sound control is not. Output state
            // belongs to vam_core_audio_output, so `confirm` on an ordinary click must never be a
            // way round the tool the user's client gates. Merging the two guards into one
            // confirm-satisfiable check would open that way.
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
        [InlineData("output-device")]   // words split at the hyphen, as in the hub's guard
        [InlineData("Sound Device")]
        public void EveryAudioOutputStatePatternIsCaughtOnAWidgetLabel(string label)
        {
            // One label for each pattern except "mute", which the two tests above cover.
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

        // --- requireAudioOutput: vam_core_audio_output's click and ui modes -----------------------
        // The INVERSE flag: the control must BE sound, judged on its REAL label (already re-checked
        // against the widget), so a decoy argument cannot launder an ordinary click or set through
        // the audio tool.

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
        public void AClickThatPlaysAClipWithoutTheAudioFlagGoesAhead()
        {
            // Playing a clip is an ordinary control: only OUTPUT STATE belongs to
            // vam_core_audio_output. This click sends no blockAudioOutput, so the audio guard does
            // not run here and the label is not judged.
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

        // --- `ui set`: values, with the storable route preferred -----------------------------------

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
            // The flip side of the clamp test. A note's PRESENCE has to mean something, not be
            // routine decoration on every set.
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
            // The stub's seams: `Stub_ChooserParams` is the map `GetStringChooserJSONParam` reads,
            // and `Stub_SetStoreId` sets `storeId`, which is get-only in VaM.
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

        /// <summary>A labelled dropdown backed by a chooser with these choices, on its first.</summary>
        static UIDynamicPopup StageChooserPopup(VamWorld w, string label,
            out JSONStorableStringChooser chooser, params string[] choices)
        {
            var atom = new Atom { uid = "Person", type = "Person" };
            var st = new JSONStorable();
            st.Stub_SetStoreId("plugin#0_Thing");
            chooser = new JSONStorableStringChooser { val = choices[0] };
            st.Stub_ChooserParams[label] = chooser;
            st.Stub_ChooserChoices[label] = new System.Collections.Generic.List<string>(choices);
            atom.Stub_Storables["plugin#0_Thing"] = st;
            w.Controller.Stub_Atoms["Person"] = atom;

            var p = new UIDynamicPopup();
            p.label = label;
            p.popup = new UIPopup { popupValues = choices };
            p.gameObject.Stub_ActiveInHierarchy = true;
            Resources.Stub_Objects.Add(p);
            w.Bridge.T_SetWidgetOwner(p, atom, st);
            return p;
        }

        [Fact]
        public void APopupsChooserIsNotWrittenWithAValueOutsideItsChoices()
        {
            // VaM's chooser would store the string and read it back, so only a check made before the
            // write can tell it from a real choice.
            using (var w = new VamWorld())
            {
                JSONStorableStringChooser chooser;
                UIDynamicPopup p = StageChooserPopup(w, "Mode", out chooser, "Slow", "Fast");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Mode", "value", "Banana"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Contains("Slow, Fast", reply["error"].Value);
                Assert.Equal("Slow", chooser.val);
            }
        }

        [Fact]
        public void ADestructiveLookingCHOICEOfALabelledPopupNeedsConfirm()
        {
            // "Action" says nothing; "Delete all" does, and choosing it is what acts.
            using (var w = new VamWorld())
            {
                JSONStorableStringChooser chooser;
                UIDynamicPopup p = StageChooserPopup(w, "Action", out chooser, "Keep", "Delete all");
                string r = w.Bridge.T_RefOf(p);

                JSONNode refused = Act(w, Args.Of("mode", "set", "ref", r,
                                                  "label", "Action", "value", "Delete all"));
                Assert.Equal("confirm_required", refused["category"].Value);
                Assert.Contains("Delete all", refused["error"].Value);
                Assert.Equal("Keep", chooser.val);

                JSONNode confirmed = Act(w, Args.Of("mode", "set", "ref", r, "label", "Action",
                                                    "value", "Delete all", "confirm", "true"));
                Assert.True(confirmed["ok"].AsBool, confirmed.ToString(""));
                Assert.Equal("Delete all", chooser.val);
            }
        }

        [Fact]
        public void ALabelledPlainPopupsChoiceIsReadAsTheListSHOWSIt()
        {
            // The raw value can be an id while the list shows words: the guard reads both.
            using (var w = new VamWorld())
            {
                var p = new UIPopup { popupValues = new[] { "k", "x" } };
                p.displayPopupValues = new[] { "Keep", "Erase everything" };
                p.labelText = new UnityEngine.UI.Text { text = "Action" };
                p.currentValue = "k";
                p.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(p);
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Action", "value", "x"));

                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.Contains("Erase everything", reply["error"].Value);
                Assert.Equal("k", p.currentValue);
            }
        }

        [Theory]
        [InlineData("Action")]
        [InlineData("")]
        public void AChoiceThatAppearsOnlyWhenTheListIsOpenedIsStillReadAsItIsShown(string label)
        {
            // The raw value "x" says nothing, and until the list is filled nothing else does either.
            using (var w = new VamWorld())
            {
                var popup = new UIPopup { popupValues = new[] { "k" }, currentValue = "k" };
                popup.onOpenPopupHandlers += delegate
                {
                    popup.popupValues = new[] { "k", "x" };
                    popup.displayPopupValues = new[] { "Keep", "Erase everything" };
                };
                var p = new UIDynamicPopup { label = label, popup = popup };
                p.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(p);
                string r = w.Bridge.T_RefOf(p);

                JSONClass args = Args.Of("mode", "set", "ref", r, "label", label, "value", "x");
                if (label == "") args["current"] = "k";
                JSONNode reply = Act(w, args);

                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.Contains("Erase everything", reply["error"].Value);
                Assert.Equal("k", popup.currentValue);
            }
        }

        [Theory]
        [InlineData("Mode")]
        [InlineData("")]
        public void AGreyedOutDropdownsListIsNotFilled(string label)
        {
            // A person cannot open it, so the plugin's open handler does not run for `set` either.
            using (var w = new VamWorld())
            {
                bool opened = false;
                var popup = new UIPopup { popupValues = new[] { "k" }, currentValue = "k" };
                popup.topButton = new UnityEngine.UI.Button { interactable = false };
                popup.onOpenPopupHandlers += delegate { opened = true; };
                var p = new UIDynamicPopup { label = label, popup = popup };
                p.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(p);
                string r = w.Bridge.T_RefOf(p);

                JSONClass args = Args.Of("mode", "set", "ref", r, "label", label, "value", "x");
                if (label == "") args["current"] = "k";

                Assert.Equal("bad_request", Act(w, args)["category"].Value);
                Assert.False(opened);
            }
        }

        [Fact]
        public void AListThatFailsToFillIsNamedInTheRefusal()
        {
            using (var w = new VamWorld())
            {
                var popup = new UIPopup { popupValues = new[] { "k" }, currentValue = "k" };
                popup.onOpenPopupHandlers +=
                    delegate { throw new System.InvalidOperationException("x"); };
                var p = new UIDynamicPopup { label = "Mode", popup = popup };
                p.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(p);
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Mode", "value", "x"));

                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Contains("InvalidOperationException", reply["error"].Value);
                Assert.Equal("k", popup.currentValue);
            }
        }

        [Fact]
        public void ADestructiveLABELStillNeedsConfirmWhateverTheChoice()
        {
            using (var w = new VamWorld())
            {
                JSONStorableStringChooser chooser;
                UIDynamicPopup p = StageChooserPopup(w, "Reset mode", out chooser, "Slow", "Fast");
                string r = w.Bridge.T_RefOf(p);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Reset mode", "value", "Fast"));

                Assert.Equal("confirm_required", reply["category"].Value);
                Assert.Equal("Slow", chooser.val);
            }
        }

        [Fact]
        public void TextTypedIntoALabelledFieldIsNotReadAsAChoice()
        {
            // Only a dropdown's value is an action somebody named; a field's is the caller's own text.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Thing");
                var text = new JSONStorableString { val = "" };
                st.Stub_StringParams["Note"] = text;
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;
                var f = new UIDynamicTextField { text = "Note" };
                f.gameObject.Stub_ActiveInHierarchy = true;
                Resources.Stub_Objects.Add(f);
                w.Bridge.T_SetWidgetOwner(f, atom, st);
                string r = w.Bridge.T_RefOf(f);

                JSONNode reply = Act(w, Args.Of("mode", "set", "ref", r,
                                                "label", "Note", "value", "delete this later"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("delete this later", text.val);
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
            // VaM's chooser stores whatever string it is given (InternalSetVal's IL checks no list),
            // but a plugin's own callback can put the old value back. A plain "ok" here would then
            // report a change that did not happen.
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
            // The REAL UIDynamicTextField has no InputField and no onEndEdit event, so there is
            // nothing to commit through. MVRScript.CreateTextField (IL) wires it the OTHER way: a
            // JSONStorableString drives the display via `dynamicText`. So a text field prefers the
            // storable, as Popup and ColorPicker do.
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
            // Writing UIDynamicTextField.text notifies no storable (IL: set_text is a bare
            // UItext.text = value assignment with no callback), so the owning plugin, if any, never
            // sees the value and ok:true would be a FALSE SUCCESS. Every real text field gets here
            // once its displayed text no longer equals a registered param name: nothing then says
            // which param owns it, so the answer is a refusal that says so, not a guess.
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
            // readback check this would report ok:true/route:"storable" although nothing changed.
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
            // `set` goes through the guard chain it SHARES with `click`: this exercises the
            // recycled-object guard (same shape as click's own test) through the SET path. A `set`
            // that skipped straight to ResolveUiRef without the label re-check would let this
            // through.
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
            // `set` cannot act on a Button at all; the toggle and slider tests below cover types it
            // can.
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
            // `UnityEngine.UI.Toggle` derives from `Selectable` and carries its `interactable`. A
            // greyed-out toggle is one the plugin has declared invalid in this state, so `set` must
            // not flip it.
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
            // A plugin's "Load Preset..." dropdown or toggle acts the moment its value changes --
            // the picker reasoning behind the click-only exemption does not hold.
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
            // `Slider` derives from `Selectable` too, so the same rule holds.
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
            // The destructive-label gate is not click-specific: a slider that resets a pose is
            // exactly as destructive as a button that does, and the same label check has to catch
            // it.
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

        // --- A TEXT FIELD'S REF INVALIDATES ITSELF ------------------------------------------------
        //
        // `UiLabelOf` returns `textField.text` for a UIDynamicTextField (UiOps.cs) -- a text field's
        // LABEL IS ITS CONTENT. So the moment anyone sets the text, including a successful set
        // through this very op, the ref's recorded label stops matching and guard 2 fires. Blaming a
        // virtualised list for that would be a confident, FALSE diagnosis of something the caller
        // did themselves.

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
        public void ANonTextWidgetWhoseLabelChangedIsReportedAsPossiblyRecycled()
        {
            // A Button's label does not change because someone typed in it: either its plugin
            // changed the text or a virtualised list reused the object. The message names both, so
            // the caller knows the ref may point at another row.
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
            // `ui tree`'s `prefer` block reports the param while the field's text still equals the
            // registered name, and `vam_core_set_param` works whatever the field displays. `set`
            // cannot work the param out again once the text has diverged, but the caller may already
            // have it. Calling it unknowable would send them away from a route that works.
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

        // --- a widget with NO label -------------------------------------------------------------
        // Refused: the recycled-widget check, the destructive gate and the audio block all key on
        // the label, so with "" all three would pass anything. "'label' is required" could never be
        // satisfied by a caller who passed exactly what the tree reported, so the refusal names the
        // real cause and the route that works (the owning param, via set_param). The exception is an
        // unlabelled dropdown named by its current value (UiSetUnlabelledPopupTests) or its row
        // (UiRowContextTests).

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
        public void AnEmptyLabelForAWidgetThatDOESHaveOneSaysTheLabelIsRequired()
        {
            // Omitting the label of a labelled widget is the caller's mistake, and the refusal says
            // so; the "no label" message is only for a widget that really has none.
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

        // ---- labels compare with line endings normalised ----
        // Some plugins' labels hold "\r\n" (MacGruber's Benchmark does), and a client may send "\n"
        // for it. On both sides "\r\n" and a lone "\r" become "\n"; otherwise the refusal would
        // blame a recycled object, which is false.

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
