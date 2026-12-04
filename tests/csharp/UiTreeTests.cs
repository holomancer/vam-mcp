// The UI tree is how an agent discovers what it can touch. Every field here exists because
// acting on a widget blind is how UI automation quietly does the wrong thing.
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class UiTreeTests
    {
        // `internal static`, not `private`: Task 5's UiActTests calls UiTreeTests.StageButton(...)
        // from a different test class. A private copy there would duplicate this exactly, and a
        // second copy of a staging helper is precisely the kind of drift a reviewer flags.
        internal static UIDynamicButton StageButton(VamWorld w, string label, bool active = true,
                                           bool interactable = true)
        {
            var b = new UIDynamicButton();
            b.label = label;
            b.button = new UnityEngine.UI.Button();
            b.button.interactable = interactable;
            b.gameObject.Stub_ActiveInHierarchy = active;
            Resources.Stub_Objects.Add(b);
            return b;
        }

        static JSONNode Tree(VamWorld w, JSONClass args)
        {
            if (args == null) args = new JSONClass();
            args["mode"] = "tree";
            return w.Bridge.T_UiOp(args, "req-1")["content"];
        }

        [Fact]
        public void AnACTIVEButtonIsListedWithItsLabelAndARef()
        {
            using (var w = new VamWorld())
            {
                StageButton(w, "Create profile");

                JSONNode c = Tree(w, null);

                Assert.Equal(1, c["widgets"].Count);
                Assert.Equal("Create profile", c["widgets"][0]["label"].Value);
                Assert.Equal("UIDynamicButton", c["widgets"][0]["type"].Value);
                Assert.StartsWith("ui_", c["widgets"][0]["ref"].Value);
                // SimpleJSON returns a default node (AsBool == false) for a MISSING key, so
                // ANonInteractableWidgetIsLISTEDButMarkedSo's `Assert.False(...interactable...)`
                // cannot tell "correctly false" from "field dropped entirely" -- it would pass
                // either way. This positive assertion is what actually proves the field is written:
                // it only passes if `interactable` is really present and true for an enabled button.
                Assert.True(c["widgets"][0]["interactable"].AsBool);
            }
        }

        [Fact]
        public void AnINACTIVEWidgetIsNotOfferedAsSomethingYouCanPress()
        {
            // Resources.FindObjectsOfTypeAll returns prefabs and hidden panels too. Listing them
            // would offer refs that can never be clicked, and the caller could not tell which.
            using (var w = new VamWorld())
            {
                StageButton(w, "Visible");
                StageButton(w, "Hidden", active: false);

                JSONNode c = Tree(w, null);

                Assert.Equal(1, c["widgets"].Count);
                Assert.Equal("Visible", c["widgets"][0]["label"].Value);
                // A zero must be explainable, so the count of skipped-inactive is reported.
                Assert.Equal(1, c["inactiveSkipped"].AsInt);
            }
        }

        [Fact]
        public void ANonInteractableWidgetIsLISTEDButMarkedSo()
        {
            // It is still worth reporting -- knowing a control exists but is greyed out is
            // information. Hiding it would look identical to the control not existing.
            using (var w = new VamWorld())
            {
                StageButton(w, "Save", interactable: false);

                JSONNode c = Tree(w, null);

                Assert.Equal(1, c["widgets"].Count);
                Assert.False(c["widgets"][0]["interactable"].AsBool);
            }
        }

        [Fact]
        public void AGreyedOutToggleIsReportedGreyedOutNotFabricatedAsInteractable()
        {
            // FINAL REVIEW I1. `UiInteractable` judged only UIDynamicButton and returned an
            // unconditional `true` for every other type, so a greyed-out toggle was reported
            // `interactable: true` -- not an omission but a FABRICATED reading, on the field a
            // caller uses to decide what is worth acting on. Real UnityEngine.UI.Toggle derives
            // from Selectable and has the flag (probe_api.ps1 -Type UnityEngine.UI.Selectable
            // -Filter interactable -Asm UnityEngine.UI); the stub simply did not declare it, and
            // stub_freshness puts UnityEngine out of scope so nothing caught the omission.
            using (var w = new VamWorld())
            {
                var t = new UIDynamicToggle();
                t.label = "Enable ragdoll";
                t.toggle = new UnityEngine.UI.Toggle();
                t.toggle.interactable = false;
                Resources.Stub_Objects.Add(t);

                JSONNode c = Tree(w, null);

                Assert.Equal(1, c["widgets"].Count);
                Assert.False(c["widgets"][0]["interactable"].AsBool);
            }
        }

        [Fact]
        public void AnEnabledToggleIsStillReportedInteractableSoTheFlagIsNotJustAlwaysFalse()
        {
            // The other half: SimpleJSON returns a default node (AsBool == false) for a MISSING
            // key, so the test above alone cannot tell "correctly false" from "the branch always
            // returns false". This one only passes if the toggle branch really reads the flag.
            using (var w = new VamWorld())
            {
                var t = new UIDynamicToggle();
                t.label = "Enable ragdoll";
                t.toggle = new UnityEngine.UI.Toggle();
                t.toggle.interactable = true;
                Resources.Stub_Objects.Add(t);

                JSONNode c = Tree(w, null);

                Assert.True(c["widgets"][0]["interactable"].AsBool);
            }
        }

        [Fact]
        public void TruncationReportsTheREALTotalNotJustWhatItReturned()
        {
            // A silently truncated list reads as a complete answer. That exact shape has already
            // produced a false negative in this project.
            using (var w = new VamWorld())
            {
                for (int i = 0; i < 10; i++) StageButton(w, "Button " + i);

                var a = new JSONClass();
                a["limit"] = "3";
                JSONNode c = Tree(w, a);

                Assert.Equal(3, c["widgets"].Count);
                Assert.Equal(10, c["total"].AsInt);
                Assert.Contains("10", c["truncated"].Value);
            }
        }

        [Fact]
        public void AFilterNarrowsByLabelAndStillReportsTheRealTotal()
        {
            using (var w = new VamWorld())
            {
                StageButton(w, "Load scene");
                StageButton(w, "Save scene");
                StageButton(w, "Delete");

                var a = new JSONClass();
                a["keyword"] = "scene";
                JSONNode c = Tree(w, a);

                Assert.Equal(2, c["widgets"].Count);
                Assert.Equal(2, c["total"].AsInt);
            }
        }

        // --- Task 3: `prefer` -- name the model route when one exists -----------------------------

        [Fact]
        public void AButtonWhoseLabelMATCHESAnActionNamesThatActionAsThePreferredRoute()
        {
            // The whole point of the layering: calling the action is deterministic and verifiable,
            // clicking the widget is not. The tree is where the agent LEARNS the action exists --
            // you know you want "Create profile", not that it maps to action createProfile.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Thing");
                st.Stub_Actions.Add("Create profile");
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;

                var b = StageButton(w, "Create profile");
                w.Bridge.T_SetWidgetOwner(b, atom, st);   // stands in for customUI ancestry

                JSONNode c = Tree(w, null);

                Assert.Equal("plugin#0_Thing", c["widgets"][0]["prefer"]["storable"].Value);
                Assert.Equal("Create profile", c["widgets"][0]["prefer"]["action"].Value);
                Assert.Equal("exact", c["widgets"][0]["prefer"]["confidence"].Value);
            }
        }

        [Fact]
        public void AButtonWithNoMatchingActionSaysSoRatherThanGuessing()
        {
            // An inferred mapping presented as fact is how a confident call to the WRONG function
            // happens. "none" is a useful answer; a plausible wrong action name is not.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Thing");
                st.Stub_Actions.Add("Something else");
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;

                var b = StageButton(w, "Create profile");
                w.Bridge.T_SetWidgetOwner(b, atom, st);

                JSONNode c = Tree(w, null);

                Assert.Equal("none", c["widgets"][0]["prefer"]["confidence"].Value);
                Assert.Equal("", c["widgets"][0]["prefer"]["action"].Value);
            }
        }

        [Fact]
        public void AButtonWhoseLabelPARTIALLYMatchesAnActionIsReportedFuzzy()
        {
            // "Load Scene" is not equal to "Load Scene Now", so this cannot land in the exact
            // branch -- it proves the SEPARATE contains/contained-in fuzzy path actually fires,
            // rather than the exact check silently also catching partial matches.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Thing");
                st.Stub_Actions.Add("Load Scene Now");
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;

                var b = StageButton(w, "Load Scene");
                w.Bridge.T_SetWidgetOwner(b, atom, st);

                JSONNode c = Tree(w, null);

                Assert.Equal("fuzzy", c["widgets"][0]["prefer"]["confidence"].Value);
                Assert.Equal("Load Scene Now", c["widgets"][0]["prefer"]["action"].Value);
            }
        }

        /// <summary>Stages one owned button whose owner registers exactly `actionName`, and returns
        /// the reported `prefer` block. FINAL REVIEW I3 added the three cases below and they differ
        /// only in two strings.</summary>
        static JSONNode PreferFor(VamWorld w, string label, string actionName)
        {
            var atom = new Atom { uid = "Person", type = "Person" };
            var st = new JSONStorable();
            st.Stub_SetStoreId("plugin#0_Thing");
            st.Stub_Actions.Add(actionName);
            atom.Stub_Storables["plugin#0_Thing"] = st;
            w.Controller.Stub_Atoms["Person"] = atom;

            var b = StageButton(w, label);
            w.Bridge.T_SetWidgetOwner(b, atom, st);
            return Tree(w, null)["widgets"][0]["prefer"];
        }

        [Fact]
        public void TheLabelSetDoesNOTFuzzyMatchTheActionReset()
        {
            // FINAL REVIEW I3. The old matcher took ANY containment in either direction, with no
            // minimum length and no boundary -- so a button labelled "Set" matched an action named
            // "Reset", and the tool description told the agent `prefer` names a better route. An
            // agent taking that route calls invoke_action("Reset"). "set" IS inside "reset" as
            // text, but not as a WORD, so the boundary check is what has to reject it.
            using (var w = new VamWorld())
            {
                JSONNode prefer = PreferFor(w, "Set", "Reset");

                Assert.Equal("none", prefer["confidence"].Value);
                Assert.Equal("", prefer["action"].Value);
            }
        }

        [Fact]
        public void AVeryShortLabelDoesNOTFuzzyMatchEveryActionContainingIt()
        {
            // The length half of I3: "X" used to match "Export" (and "Mix", and "Next"...). Below
            // the minimum, containment is noise rather than evidence.
            using (var w = new VamWorld())
            {
                JSONNode prefer = PreferFor(w, "X", "Export");

                Assert.Equal("none", prefer["confidence"].Value);
            }
        }

        [Fact]
        public void AWordBoundaryFuzzyMatchIsStillReportedSoTheTighteningIsNotABlanketOff()
        {
            // THE MUTANT THIS EXISTS TO KILL: "delete the fuzzy branch entirely". The two tests
            // above pass against that mutant too -- both expect "none". This one does not: a real
            // multi-word containment on a boundary must still be reported (as a HINT, per the tool
            // description -- never as a route to take on faith).
            using (var w = new VamWorld())
            {
                JSONNode prefer = PreferFor(w, "Reset", "Reset pose");

                Assert.Equal("fuzzy", prefer["confidence"].Value);
                Assert.Equal("Reset pose", prefer["action"].Value);
            }
        }

        [Fact]
        public void ACamelCaseTransitionCountsAsAWordBoundaryTooNotJustASpaceOrPunctuation()
        {
            // P4-27 item 6. camelCase is the DOMINANT MVRScript action-naming style ("ResetPose",
            // not "Reset pose") -- the sibling test right above already proves a SPACE-separated
            // boundary works; this proves the same recall for the naming style that actually
            // dominates the real vocabulary. Before the fix, both strings were lowered before the
            // boundary check ran, so the case transition that marks "Reset" | "Pose" was erased and
            // this graded `none` for the same (wrong) reason "Set"/"Reset" correctly does.
            using (var w = new VamWorld())
            {
                JSONNode prefer = PreferFor(w, "Reset", "ResetPose");

                Assert.Equal("fuzzy", prefer["confidence"].Value);
                Assert.Equal("ResetPose", prefer["action"].Value);
            }
        }

        [Fact]
        public void TheCamelCaseBoundaryWorksFromTheOtherDirectionTooLabelContainsTheShorterAction()
        {
            // The flip side: the ACTION is the short one and the WIDGET LABEL is the camelCase
            // compound -- FindFuzzyNameMatch tries both FuzzyContains(a,b) and FuzzyContains(b,a), and
            // this exercises the direction the test above does not.
            using (var w = new VamWorld())
            {
                JSONNode prefer = PreferFor(w, "ResetPose", "Pose");

                Assert.Equal("fuzzy", prefer["confidence"].Value);
                Assert.Equal("Pose", prefer["action"].Value);
            }
        }

        [Fact]
        public void TheCamelCaseFixDoesNOTReopenTheSetSlashResetFalsePositive()
        {
            // THE REGRESSION GUARD: item 6's fix must ADD a boundary condition, not loosen the
            // existing one. "Set" inside "Reset" has NO case transition at either edge ('r'->'e'->
            // 's'->'e'->'t', all lowercase in the action's real spelling) and is still below the
            // length floor besides -- if the camelCase addition were implemented as "any adjacent
            // case difference counts", a stray capital could resurrect exactly the false positive
            // I3 was written to kill.
            using (var w = new VamWorld())
            {
                JSONNode prefer = PreferFor(w, "Set", "Reset");

                Assert.Equal("none", prefer["confidence"].Value);
                Assert.Equal("", prefer["action"].Value);
            }
        }

        [Fact]
        public void TheCamelCaseFixDoesNOTReopenTheVeryShortLabelFalsePositive()
        {
            // The other I3 regression guard, same reasoning: "X" is still below
            // MinFuzzyMatchLength regardless of any case transition near it.
            using (var w = new VamWorld())
            {
                JSONNode prefer = PreferFor(w, "X", "Export");

                Assert.Equal("none", prefer["confidence"].Value);
            }
        }

        [Fact]
        public void AButtonWhoseLabelMatchesAPARAMNotAnActionIsReportedUnderParam()
        {
            // A name that is registered as a param but NOT an action is a weaker signal than an
            // action match (it is not directly, deterministically callable via CallAction), so it
            // is reported under a DIFFERENT key -- `param`, not `action` -- rather than blurring the
            // two together.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Thing");
                st.Stub_AllParamAndActionNames.Add("Opacity");
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;

                var b = StageButton(w, "Opacity");
                w.Bridge.T_SetWidgetOwner(b, atom, st);

                JSONNode c = Tree(w, null);

                Assert.Equal("exact", c["widgets"][0]["prefer"]["confidence"].Value);
                Assert.Equal("Opacity", c["widgets"][0]["prefer"]["param"].Value);
                Assert.Equal("", c["widgets"][0]["prefer"]["action"].Value);
            }
        }

        [Fact]
        public void AWidgetsOwnerIsResolvedByWalkingUpToARealCustomUIAncestor()
        {
            // NO T_SetWidgetOwner here -- this is the one test that proves the actual resolution
            // logic (widget.transform -> ... -> a controller's customUI), not a pre-set answer.
            // Three plugins at the three different SCOPES (atom/scene/session) are staged side by
            // side, each behind its OWN customUI, so a walk that just grabbed "the first controller
            // it finds" would misattribute later buttons to the first plugin's action AND get their
            // scope wrong -- and a fourth, unparented button (with a label that WOULD match plugin
            // A) proves a label match alone is not enough without a real owner: it must come back
            // "none", not borrow A's.
            using (var w = new VamWorld())
            {
                var atomPerson = new Atom { uid = "Person", type = "Person" };
                w.Controller.Stub_Atoms["Person"] = atomPerson;

                var atomCore = new Atom { uid = "CoreControl", type = "CoreControl" };
                w.Controller.Stub_Atoms["CoreControl"] = atomCore;

                // The session host's atom has an EMPTY uid and is deliberately NOT registered in
                // Stub_Atoms -- the same real shape PluginManagementTests.cs's
                // ScopeSESSIONResolvesTheMANAGEROBJECTNotAStorableLookup models.
                var atomSession = new Atom { uid = "", type = "SessionPluginManager" };

                var stA = new MVRScript();
                stA.Stub_SetStoreId("plugin#0_Thing");
                stA.containingAtom = atomPerson;
                stA.Stub_Actions.Add("Create profile");
                atomPerson.Stub_Storables["plugin#0_Thing"] = stA;

                var stB = new MVRScript();
                stB.Stub_SetStoreId("plugin#1_Other");
                stB.containingAtom = atomCore;
                stB.Stub_Actions.Add("Delete");
                atomCore.Stub_Storables["plugin#1_Other"] = stB;

                var stC = new MVRScript();
                stC.Stub_SetStoreId("plugin#2_Session");
                stC.containingAtom = atomSession;
                stC.Stub_Actions.Add("Gaze");

                var customUIA = new Transform();
                var ctlA = new MVRScriptController { script = stA, customUI = customUIA };
                var customUIB = new Transform();
                var ctlB = new MVRScriptController { script = stB, customUI = customUIB };
                var customUIC = new Transform();
                var ctlC = new MVRScriptController { script = stC, customUI = customUIC };

                var pm = new MVRPluginManager();
                pm.Stub_Plugins.Add(new MVRPlugin
                {
                    scriptControllers = new List<MVRScriptController> { ctlA, ctlB, ctlC },
                });
                Resources.Stub_Objects.Add(pm);

                var buttonA = StageButton(w, "Create profile");
                var midA = new Transform();
                midA.parent = customUIA;            // TWO levels: the walk must actually climb
                buttonA.transform.parent = midA;

                var buttonB = StageButton(w, "Delete");
                buttonB.transform.parent = customUIB;   // one level

                var buttonC = StageButton(w, "Gaze");
                buttonC.transform.parent = customUIC;

                var buttonD = StageButton(w, "Create profile");   // no ancestry at all

                JSONNode c = Tree(w, null);

                Assert.Equal(4, c["widgets"].Count);

                Assert.Equal("Person", c["widgets"][0]["owner"]["atom"].Value);
                Assert.Equal("atom", c["widgets"][0]["owner"]["scope"].Value);
                Assert.Equal("plugin#0_Thing", c["widgets"][0]["owner"]["storable"].Value);
                Assert.Equal("Create profile", c["widgets"][0]["prefer"]["action"].Value);
                Assert.Equal("exact", c["widgets"][0]["prefer"]["confidence"].Value);

                Assert.Equal("CoreControl", c["widgets"][1]["owner"]["atom"].Value);
                Assert.Equal("scene", c["widgets"][1]["owner"]["scope"].Value);
                Assert.Equal("plugin#1_Other", c["widgets"][1]["owner"]["storable"].Value);
                Assert.Equal("Delete", c["widgets"][1]["prefer"]["action"].Value);
                Assert.Equal("exact", c["widgets"][1]["prefer"]["confidence"].Value);

                Assert.Equal("", c["widgets"][2]["owner"]["atom"].Value);
                Assert.Equal("session", c["widgets"][2]["owner"]["scope"].Value);
                Assert.Equal("plugin#2_Session", c["widgets"][2]["owner"]["storable"].Value);
                Assert.Equal("Gaze", c["widgets"][2]["prefer"]["action"].Value);
                Assert.Equal("exact", c["widgets"][2]["prefer"]["confidence"].Value);

                Assert.Equal("", c["widgets"][3]["owner"]["storable"].Value);
                Assert.Equal("none", c["widgets"][3]["prefer"]["confidence"].Value);
                Assert.Equal("", c["widgets"][3]["prefer"]["action"].Value);
            }
        }

        [Fact]
        public void AControllersScriptWithNoContainingAtomIsSkippedNotCrashed()
        {
            // Mirrors Consider()'s own "prefab copy" reject (manifest sweep): FindObjectsOfTypeAll
            // can return prefab templates whose script was never wired to a real atom. Treating
            // that as a resolved owner would hand ScopeOfAtom a null atom; skipping it instead is
            // the same defensive rule the manifest sweep already applies to the same shape.
            using (var w = new VamWorld())
            {
                var stPrefab = new MVRScript();   // containingAtom left null on purpose
                stPrefab.Stub_SetStoreId("plugin#0_Thing");
                stPrefab.Stub_Actions.Add("Create profile");

                var customUI = new Transform();
                var ctl = new MVRScriptController { script = stPrefab, customUI = customUI };
                var pm = new MVRPluginManager();
                pm.Stub_Plugins.Add(new MVRPlugin
                {
                    scriptControllers = new List<MVRScriptController> { ctl },
                });
                Resources.Stub_Objects.Add(pm);

                var b = StageButton(w, "Create profile");
                b.transform.parent = customUI;

                JSONNode c = Tree(w, null);

                Assert.Equal("", c["widgets"][0]["owner"]["storable"].Value);
                Assert.Equal("none", c["widgets"][0]["prefer"]["confidence"].Value);
            }
        }

        [Fact]
        public void OwnerResolutionScansThePluginManagerGraphONCEPerTreeCallNotPerRow()
        {
            // Fix round 1 (Task 3 review, Important): TryResolveWidgetOwner used to re-run
            // Resources.FindObjectsOfTypeAll<MVRPluginManager>() (plus the nested PluginsOf/
            // scriptControllers walk) for EVERY row -- up to `limit` times per `ui tree` call, on
            // the exact API this file's own header comment flags as expensive on a busy VaM. The
            // plugin-manager graph is static for the duration of one call, so it must be collected
            // ONCE regardless of how many widgets are on screen. Five widgets is enough to tell "once
            // per call" (1) apart from "once per row" (5) without relying on a specific count that
            // would also pass by coincidence.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                w.Controller.Stub_Atoms["Person"] = atom;

                var st = new MVRScript();
                st.Stub_SetStoreId("plugin#0_Thing");
                st.containingAtom = atom;
                var customUI = new Transform();
                var ctl = new MVRScriptController { script = st, customUI = customUI };
                var pm = new MVRPluginManager();
                pm.Stub_Plugins.Add(new MVRPlugin
                {
                    scriptControllers = new List<MVRScriptController> { ctl },
                });
                Resources.Stub_Objects.Add(pm);

                for (int i = 0; i < 5; i++) StageButton(w, "Button " + i);

                Tree(w, null);

                Assert.Equal(1, Resources.Stub_FindCallCount<MVRPluginManager>());
            }
        }

        // --- P4-27 item 1: owner scoping (scope/atom/storable) -------------------------------------
        //
        // These stage a REAL customUI ancestry (a Transform hierarchy under a controller registered
        // on an MVRPluginManager) rather than the T_SetWidgetOwner shortcut the `prefer` tests above
        // use: T_SetWidgetOwner answers TryResolveWidgetOwner straight from an override dictionary,
        // bypassing the candidate list entirely -- so a test staged that way would pass regardless
        // of whether FilterOwnerCandidates narrowed anything, and would prove nothing about this
        // task. AWidgetsOwnerIsResolvedByWalkingUpToARealCustomUIAncestor already established the
        // real-ancestry pattern these reuse.

        static Atom StageAtom(VamWorld w, string uid, string type = "Person")
        {
            var atom = new Atom { uid = uid, type = type };
            if (!string.IsNullOrEmpty(uid)) w.Controller.Stub_Atoms[uid] = atom;
            return atom;
        }

        /// <summary>Registers one plugin (a real MVRScriptController with its own customUI root) on
        /// `pm`, owned by `atom` under `storeId`. Returns the customUI Transform a staged widget must
        /// be parented under to be resolved as this plugin's.</summary>
        static Transform StagePluginOn(Atom atom, string storeId, MVRPluginManager pm)
        {
            var st = new MVRScript();
            st.Stub_SetStoreId(storeId);
            st.containingAtom = atom;
            var customUI = new Transform();
            var ctl = new MVRScriptController { script = st, customUI = customUI };
            pm.Stub_Plugins.Add(new MVRPlugin
            {
                scriptControllers = new List<MVRScriptController> { ctl },
            });
            return customUI;
        }

        [Fact]
        public void ScopingToOneStorableIdReturnsOnlyThatStorablesWidgets()
        {
            // Required coverage #1: scoping to one plugin returns only its widgets.
            using (var w = new VamWorld())
            {
                var pm = new MVRPluginManager();
                Resources.Stub_Objects.Add(pm);
                var atom = StageAtom(w, "Person");
                Transform uiA = StagePluginOn(atom, "plugin#0_Thing", pm);
                Transform uiB = StagePluginOn(atom, "plugin#1_Other", pm);

                var buttonA = StageButton(w, "Create profile");
                buttonA.transform.parent = uiA;
                var buttonB = StageButton(w, "Delete");
                buttonB.transform.parent = uiB;

                var a = new JSONClass();
                a["storable"] = "plugin#0_Thing";
                JSONNode c = Tree(w, a);

                Assert.Equal(1, c["widgets"].Count);
                Assert.Equal("Create profile", c["widgets"][0]["label"].Value);
                Assert.Equal(1, c["total"].AsInt);
            }
        }

        [Fact]
        public void ScopingToOneSCOPEReturnsOnlyThatScopesWidgets()
        {
            // Required coverage #2: scoping to a scope (session/scene/atom) returns only that
            // scope's widgets. Stages one plugin at each of the three real scopes side by side.
            using (var w = new VamWorld())
            {
                var pm = new MVRPluginManager();
                Resources.Stub_Objects.Add(pm);

                var atomPerson = StageAtom(w, "Person");
                var atomCore = StageAtom(w, "CoreControl", "CoreControl");
                // Session host: empty uid, deliberately NOT in Stub_Atoms -- same real shape the
                // existing ancestry test (AWidgetsOwnerIsResolvedByWalkingUpToARealCustomUIAncestor)
                // already models.
                var atomSession = new Atom { uid = "", type = "SessionPluginManager" };

                Transform uiAtom = StagePluginOn(atomPerson, "plugin#0_Thing", pm);
                Transform uiScene = StagePluginOn(atomCore, "plugin#1_Other", pm);
                Transform uiSession = StagePluginOn(atomSession, "plugin#2_Session", pm);

                var bAtom = StageButton(w, "AtomBtn");
                bAtom.transform.parent = uiAtom;
                var bScene = StageButton(w, "SceneBtn");
                bScene.transform.parent = uiScene;
                var bSession = StageButton(w, "SessionBtn");
                bSession.transform.parent = uiSession;

                var a = new JSONClass();
                a["scope"] = "scene";
                JSONNode c = Tree(w, a);

                Assert.Equal(1, c["widgets"].Count);
                Assert.Equal("SceneBtn", c["widgets"][0]["label"].Value);
                Assert.Equal("scene", c["widgets"][0]["owner"]["scope"].Value);
                Assert.Equal(1, c["total"].AsInt);
            }
        }

        [Fact]
        public void OwnerScopingComposesWithLabelFilterBOTHMustMatch()
        {
            // Required coverage #3: owner scoping composes with `filter` -- a widget must satisfy
            // BOTH to be included, not either. `bWrongOwner` matches the LABEL filter alone, and
            // `bWrongLabel` matches the OWNER filter alone -- if either constraint were silently
            // dropped (or the two were OR'd instead of AND'd), one of them would leak into the
            // result and this would see 2, not 1.
            using (var w = new VamWorld())
            {
                var pm = new MVRPluginManager();
                Resources.Stub_Objects.Add(pm);
                var atom = StageAtom(w, "Person");
                Transform uiA = StagePluginOn(atom, "plugin#0_Thing", pm);
                Transform uiB = StagePluginOn(atom, "plugin#1_Other", pm);

                var bMatch = StageButton(w, "Create profile");
                bMatch.transform.parent = uiA;
                var bWrongOwner = StageButton(w, "Create account");   // right label, wrong owner
                bWrongOwner.transform.parent = uiB;
                var bWrongLabel = StageButton(w, "Delete profile");   // right owner, wrong label
                bWrongLabel.transform.parent = uiA;

                var a = new JSONClass();
                a["storable"] = "plugin#0_Thing";
                a["keyword"] = "create";
                JSONNode c = Tree(w, a);

                Assert.Equal(1, c["widgets"].Count);
                Assert.Equal("Create profile", c["widgets"][0]["label"].Value);
                Assert.Equal(1, c["total"].AsInt);
            }
        }

        [Fact]
        public void TotalReflectsTheOwnerNarrowedSetAndTruncationStillReportsIt()
        {
            // Required coverage #4: 'total' is the real count of the NARROWED set (not everything
            // on screen), and truncation still reports that real narrowed total in-band. Two atoms
            // deliberately reuse the SAME storeId ("plugin#0_Thing") so scoping by 'atom' alone -- not
            // 'storable' -- is what has to do the separating.
            using (var w = new VamWorld())
            {
                var pm = new MVRPluginManager();
                Resources.Stub_Objects.Add(pm);
                var atomA = StageAtom(w, "PersonA");
                var atomB = StageAtom(w, "PersonB");
                Transform uiA = StagePluginOn(atomA, "plugin#0_Thing", pm);
                Transform uiB = StagePluginOn(atomB, "plugin#0_Thing", pm);

                for (int i = 0; i < 5; i++)
                {
                    var b = StageButton(w, "A" + i);
                    b.transform.parent = uiA;
                }
                for (int i = 0; i < 3; i++)
                {
                    var b = StageButton(w, "B" + i);
                    b.transform.parent = uiB;
                }

                var a = new JSONClass();
                a["atom"] = "PersonA";
                a["limit"] = "2";
                JSONNode c = Tree(w, a);

                Assert.Equal(2, c["widgets"].Count);
                Assert.Equal(5, c["total"].AsInt);
                Assert.Contains("5", c["truncated"].Value);
            }
        }

        [Fact]
        public void OwnerlessWidgetsAreStillListedWhenNoOwnerArgumentIsGiven()
        {
            // Required coverage #5, and the regression guard for the "ownerless widgets are
            // dropped" mutant: operating VaM's own UI (requirement #2 of the four the whole `ui` op
            // exists for) depends on this NEVER changing when no scope/atom/storable is passed.
            using (var w = new VamWorld())
            {
                var pm = new MVRPluginManager();
                Resources.Stub_Objects.Add(pm);
                var atom = StageAtom(w, "Person");
                Transform ui = StagePluginOn(atom, "plugin#0_Thing", pm);

                var owned = StageButton(w, "Create profile");
                owned.transform.parent = ui;
                StageButton(w, "OK");   // VaM's own menu button -- no ancestry, no owner at all

                JSONNode c = Tree(w, null);

                Assert.Equal(2, c["widgets"].Count);
                Assert.Equal(2, c["total"].AsInt);
            }
        }

        [Fact]
        public void OwnerlessWidgetsAreEXCLUDEDOnceAnOwnerFilterIsActive()
        {
            // The other half of #5: the moment ANY owner field is given, an ownerless widget can no
            // longer match it, so it drops out along with every other non-matching owner -- this is
            // "scoped to this owner" working as intended, not a second rule.
            using (var w = new VamWorld())
            {
                var pm = new MVRPluginManager();
                Resources.Stub_Objects.Add(pm);
                var atom = StageAtom(w, "Person");
                Transform ui = StagePluginOn(atom, "plugin#0_Thing", pm);

                var owned = StageButton(w, "Create profile");
                owned.transform.parent = ui;
                StageButton(w, "OK");   // ownerless

                var a = new JSONClass();
                a["storable"] = "plugin#0_Thing";
                JSONNode c = Tree(w, a);

                Assert.Equal(1, c["widgets"].Count);
                Assert.Equal("Create profile", c["widgets"][0]["label"].Value);
            }
        }

        [Fact]
        public void AnOwnerThatMatchesNOTHINGProducesAnEXPLAINABLEZeroNotABareEmptyList()
        {
            // Required coverage #6. An unmatchable owner (an atom uid nothing currently owns) must
            // NOT read the same as an empty list with no explanation -- it must say a zero here does
            // not mean the owner does not exist.
            using (var w = new VamWorld())
            {
                StageButton(w, "Whatever");   // something is on screen, just not matching

                var a = new JSONClass();
                a["atom"] = "NoSuchAtom";
                JSONNode c = Tree(w, a);

                Assert.Equal(0, c["widgets"].Count);
                Assert.Equal(0, c["total"].AsInt);
                Assert.Contains("does not exist", c["ownerFilterMeans"].Value.ToLowerInvariant());
                Assert.Equal("NoSuchAtom", c["ownerFilter"]["atom"].Value);
            }
        }

        [Fact]
        public void CombiningScopeAtomAndStorableNarrowsRatherThanConflicting()
        {
            // The design brief's own phrase, made concrete: all three given together must ADD UP to
            // ONE plugin's widgets, and changing any single field to something that does not match
            // drops the result to zero -- proving they really AND rather than OR.
            using (var w = new VamWorld())
            {
                var pm = new MVRPluginManager();
                Resources.Stub_Objects.Add(pm);
                var atom = StageAtom(w, "Person");
                Transform ui = StagePluginOn(atom, "plugin#0_Thing", pm);
                var b = StageButton(w, "Create profile");
                b.transform.parent = ui;

                var allMatch = new JSONClass();
                allMatch["scope"] = "atom";
                allMatch["atom"] = "Person";
                allMatch["storable"] = "plugin#0_Thing";
                Assert.Equal(1, Tree(w, allMatch)["widgets"].Count);

                var wrongScope = new JSONClass();
                wrongScope["scope"] = "scene";
                wrongScope["atom"] = "Person";
                wrongScope["storable"] = "plugin#0_Thing";
                Assert.Equal(0, Tree(w, wrongScope)["widgets"].Count);
            }
        }

        [Fact]
        public void AnInvalidScopeValueIsRefusedAsABadRequestNotSilentlyIgnored()
        {
            // The mutant this exists to kill alongside "owner filter is ignored": if the validation
            // branch is deleted, a typo'd scope would silently match nothing (or worse, everything)
            // instead of telling the caller their argument is wrong -- mirrors ui activate's own
            // validation of the same argument.
            using (var w = new VamWorld())
            {
                var a = new JSONClass();
                a["mode"] = "tree";
                a["scope"] = "bogus";
                JSONNode reply = w.Bridge.T_UiOp(a, "req-1");

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
            }
        }
    }
}
