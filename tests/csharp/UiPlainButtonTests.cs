// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-015 (2026-11-11, live): VaM's own chrome -- each plugin's "Open Custom UI...", Reload, Remove,
// Select File, Add Plugin, a panel's Close, the menu tabs, the Play/Edit toggles -- is plain
// UnityEngine.UI.Button, not UIDynamic, so `ui tree` never listed it and nothing could press it.
// These tests hold plain buttons to EVERY guard a UIDynamic button already meets: the recycled-ref
// label check, interactable, modal, destructive confirm and the audio-output block.
using SimpleJSON;
using UnityEngine;
using UnityEngine.UI;
using Xunit;

namespace VamMcp.Tests
{
    public class UiPlainButtonTests
    {
        static JSONNode Ui(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiOp(args, "req-1");
        }

        /// <summary>A plain Unity Button whose caption is a child Text -- how VaM builds its own
        /// buttons. Reachable via Resources.FindObjectsOfTypeAll like everything the tree scans.</summary>
        static Button StagePlain(string label)
        {
            var b = new Button();
            b.Stub_Children.Add(new Text { text = label });
            Resources.Stub_Objects.Add(b);
            return b;
        }

        static JSONNode RowFor(JSONNode tree, string label)
        {
            foreach (JSONNode row in tree["content"]["widgets"].AsArray)
                if (row["label"].Value == label) return row;
            return null;
        }

        [Fact]
        public void TheTreeListsAPlainButtonByItsCaption()
        {
            using (var w = new VamWorld())
            {
                StagePlain("Open Custom UI...");

                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "custom ui"));

                JSONNode row = RowFor(tree, "Open Custom UI...");
                Assert.NotNull(row);
                Assert.Equal("Button", row["type"].Value);
                Assert.StartsWith("ui_", row["ref"].Value);
            }
        }

        [Fact]
        public void AButtonThatBelongsToAUIDynamicIsNotListedTwice()
        {
            // A UIDynamicButton's own Button (and a popup's) is already covered by its UIDynamic row.
            using (var w = new VamWorld())
            {
                var owner = new UIDynamicButton { label = "Run" };
                var inner = StagePlain("Run");
                inner.Stub_Parent = owner;

                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "run"));

                Assert.Equal(0, tree["content"]["total"].AsInt);
            }
        }

        [Fact]
        public void AnInactivePlainButtonIsNotListed()
        {
            using (var w = new VamWorld())
            {
                var b = StagePlain("Reload");
                b.gameObject.Stub_ActiveInHierarchy = false;

                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "reload"));

                Assert.Equal(0, tree["content"]["total"].AsInt);
            }
        }

        [Fact]
        public void ClickPressesAPlainButton()
        {
            using (var w = new VamWorld())
            {
                var b = StagePlain("Open Custom UI...");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Ui(w, Args.Of("mode", "click", "ref", r, "label", "Open Custom UI..."));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(1, b.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void APlainButtonWhoseCaptionChangedIsRefusedAsRecycled()
        {
            using (var w = new VamWorld())
            {
                var b = StagePlain("Open Custom UI...");
                string r = w.Bridge.T_RefOf(b);
                ((Text)b.Stub_Children[0]).text = "Remove";

                JSONNode reply = Ui(w, Args.Of("mode", "click", "ref", r, "label", "Open Custom UI..."));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("stale_ref", reply["category"].Value);
                Assert.Equal(0, b.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void ADestructivePlainButtonNeedsConfirm()
        {
            using (var w = new VamWorld())
            {
                var b = StagePlain("Remove");
                string r = w.Bridge.T_RefOf(b);

                JSONNode refused = Ui(w, Args.Of("mode", "click", "ref", r, "label", "Remove"));
                Assert.Equal("confirm_required", refused["category"].Value);
                Assert.Equal(0, b.onClick.Stub_InvokeCount);

                JSONNode done = Ui(w, Args.Of("mode", "click", "ref", r, "label", "Remove", "confirm", "true"));
                Assert.True(done["ok"].AsBool, done.ToString(""));
                Assert.Equal(1, b.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void ANonInteractablePlainButtonIsRefused()
        {
            using (var w = new VamWorld())
            {
                var b = StagePlain("Reload");
                b.interactable = false;
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Ui(w, Args.Of("mode", "click", "ref", r, "label", "Reload"));

                Assert.False(reply["ok"].AsBool);
                Assert.Contains("interactable", reply["error"].Value);
                Assert.Equal(0, b.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void TheAudioBlockAppliesToPlainButtonsWhenTheHubSaysItIsOn()
        {
            using (var w = new VamWorld())
            {
                var b = StagePlain("Mute");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Ui(w, Args.Of("mode", "click", "ref", r, "label", "Mute",
                                               "blockAudioOutput", "true"));

                Assert.Equal("permission_denied", reply["category"].Value);
                Assert.Equal(0, b.onClick.Stub_InvokeCount);
            }
        }

        [Fact]
        public void APanelsCloseButtonResolvesToItsPluginAsOwner()
        {
            // The owner walk goes up the transform chain to a plugin's customUI, so a panel's own
            // Close button is attributed to that plugin like the panel's other widgets.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "", type = "SessionPluginManager" };
                var st = new MVRScript();
                st.Stub_SetStoreId("plugin#14_PM");
                st.containingAtom = atom;
                var customUI = new Transform();
                var pm = new MVRPluginManager();
                pm.Stub_Plugins.Add(new MVRPlugin
                {
                    scriptControllers = new System.Collections.Generic.List<MVRScriptController>
                    {
                        new MVRScriptController { script = st, customUI = customUI },
                    },
                });
                Resources.Stub_Objects.Add(pm);

                var close = StagePlain("Close");
                close.transform.parent = customUI;

                JSONNode tree = Ui(w, Args.Of("mode", "tree", "scope", "session",
                                              "storable", "plugin#14_PM"));

                JSONNode row = RowFor(tree, "Close");
                Assert.NotNull(row);
                Assert.Equal("plugin#14_PM", row["owner"]["storable"].Value);
            }
        }

        // --- context: WHICH plugin an identical-looking row button acts on ------------------------
        // Live 2026-11-12: the session plugin list showed 24 rows, each "Open Custom UI...", with
        // nothing in the tree saying which plugin each opened.

        [Fact]
        public void AnOpenCustomUiButtonCarriesItsPluginAsContext()
        {
            using (var w = new VamWorld())
            {
                var rowUi = new MVRScriptControllerUI
                {
                    label = new Text { text = "plugin#14_Holomancer.PossessionManager.PossessionManager" },
                };
                var open = StagePlain("Open Custom UI...");
                open.Stub_Parent = rowUi;

                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "custom ui"));

                Assert.Equal("plugin#14_Holomancer.PossessionManager.PossessionManager",
                             RowFor(tree, "Open Custom UI...")["context"].Value);
            }
        }

        [Fact]
        public void AReloadButtonCarriesItsPluginUidAsContext()
        {
            using (var w = new VamWorld())
            {
                var pluginUi = new MVRPluginUI { uidText = new Text { text = "plugin#14" } };
                var reload = StagePlain("Reload");
                reload.Stub_Parent = pluginUi;

                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "reload"));

                Assert.Equal("plugin#14", RowFor(tree, "Reload")["context"].Value);
            }
        }

        [Fact]
        public void AClickWhoseContextNoLongerMatchesIsRefusedAsRecycled()
        {
            // Identical labels make the label check alone useless for these rows: a recycled row
            // still says "Open Custom UI...". A caller that passes the context it read gets it checked.
            using (var w = new VamWorld())
            {
                var rowUi = new MVRScriptControllerUI { label = new Text { text = "plugin#3_Other" } };
                var open = StagePlain("Open Custom UI...");
                open.Stub_Parent = rowUi;
                string r = w.Bridge.T_RefOf(open);

                JSONNode reply = Ui(w, Args.Of("mode", "click", "ref", r, "label", "Open Custom UI...",
                                               "context", "plugin#14_PM"));

                Assert.Equal("stale_ref", reply["category"].Value);
                Assert.Equal(0, open.onClick.Stub_InvokeCount);

                JSONNode ok = Ui(w, Args.Of("mode", "click", "ref", r, "label", "Open Custom UI...",
                                            "context", "plugin#3_Other"));
                Assert.True(ok["ok"].AsBool, ok.ToString(""));
            }
        }

        [Fact]
        public void SetOnAPlainButtonIsABadRequest()
        {
            using (var w = new VamWorld())
            {
                var b = StagePlain("Open Custom UI...");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Ui(w, Args.Of("mode", "set", "ref", r, "label", "Open Custom UI...",
                                               "value", "1"));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Equal(0, b.onClick.Stub_InvokeCount);
            }
        }

        // --- the click's observation: what changed ON SCREEN, not only in params ------------------

        [Fact]
        public void AClickThatSwitchesTheScreenReportsWhatAppearedAndDisappeared()
        {
            // Live (Possession Manager, 2026-11-11): a "Cancel" that switched the plugin's screen
            // reported observedChange "none" because only params were compared. A UI change IS an
            // observed change.
            using (var w = new VamWorld())
            {
                var cancel = StagePlain("Cancel");
                var editor = StagePlain("Save profile");
                var list = StagePlain("Create profile");
                list.gameObject.Stub_ActiveInHierarchy = false;
                cancel.onClick.Stub_Handler = delegate
                {
                    editor.gameObject.Stub_ActiveInHierarchy = false;
                    list.gameObject.Stub_ActiveInHierarchy = true;
                };
                string r = w.Bridge.T_RefOf(cancel);

                JSONNode reply = Ui(w, Args.Of("mode", "click", "ref", r, "label", "Cancel"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                JSONNode ui = reply["content"]["uiChange"];
                Assert.Equal(1, ui["appearedCount"].AsInt);
                Assert.Equal(1, ui["disappearedCount"].AsInt);
                Assert.Equal("Create profile", ui["appeared"][0]["label"].Value);
                Assert.Equal("Save profile", ui["disappeared"][0]["label"].Value);
                Assert.NotEqual("none", reply["content"]["observedChange"].Value);
                Assert.Contains("appeared", reply["content"]["observedChange"].Value);
            }
        }

        [Fact]
        public void AClickThatChangesNothingOnScreenOrInParamsSaysNone()
        {
            using (var w = new VamWorld())
            {
                var b = StagePlain("Inert");
                string r = w.Bridge.T_RefOf(b);

                JSONNode reply = Ui(w, Args.Of("mode", "click", "ref", r, "label", "Inert"));

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal(0, reply["content"]["uiChange"]["appearedCount"].AsInt);
                Assert.Equal(0, reply["content"]["uiChange"]["disappearedCount"].AsInt);
                Assert.Contains("none", reply["content"]["observedChange"].Value);
            }
        }

        // ---- UI gaps (c), 2026-11-20: a plain row's place (`hierarchy`) and its atom (`hostAtom`) ----
        // MacGruber's Benchmark and a hidden Hub panel both show a "Back" button; the rows were
        // identical. `hierarchy` = own GameObject name, up to 4 named ancestors, then the root canvas.

        internal static GameObject Go(string name, GameObject parent, bool canvas = false)
        {
            var g = new GameObject();
            g.name = name;
            if (parent != null) parent.transform.Stub_AddChild(g.transform);
            if (canvas) g.Stub_AddComponent(new Canvas());
            return g;
        }

        internal static Button PlainAt(GameObject go, string label)
        {
            var b = StagePlain(label);
            b.Stub_BindGameObject(go);
            go.Stub_AddComponent(b);
            return b;
        }

        static JSONNode RowByRef(JSONNode tree, string r)
        {
            foreach (JSONNode row in tree["content"]["widgets"].AsArray)
                if (row["ref"].Value == r) return row;
            return null;
        }

        [Fact]
        public void TwoBackButtonsAreToldApartByHierarchy()
        {
            using (var w = new VamWorld())
            {
                var canvas = Go("Canvas", null, canvas: true);
                var mine = PlainAt(Go("ButtonBack", Go("Buttons", Go("Messages", canvas))), "Back");
                var hub = PlainAt(Go("Back", Go("Hub", Go("HubCanvas", null, canvas: true))), "Back");

                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "back"));

                Assert.Equal("Canvas/Messages/Buttons/ButtonBack",
                             RowByRef(tree, w.Bridge.T_RefOf(mine))["hierarchy"].Value);
                Assert.Equal("HubCanvas/Hub/Back", RowByRef(tree, w.Bridge.T_RefOf(hub))["hierarchy"].Value);
            }
        }

        [Fact]
        public void TheHierarchyEndsWithTheGameObjectNameNotTheLabel()
        {
            using (var w = new VamWorld())
            {
                var b = PlainAt(Go("ButtonRun", Go("Canvas", null, canvas: true)), "Run Official Benchmark");
                JSONNode row = RowByRef(Ui(w, Args.Of("mode", "tree")), w.Bridge.T_RefOf(b));
                Assert.Equal("Canvas/ButtonRun", row["hierarchy"].Value);
                Assert.Equal("Run Official Benchmark", row["label"].Value);
            }
        }

        [Fact]
        public void SiblingsSharingANameGetTheirIndex()
        {
            using (var w = new VamWorld())
            {
                var grid = Go("Grid", Go("Canvas", null, canvas: true));
                Go("Row(Clone)", grid);
                var b = PlainAt(Go("Row(Clone)", grid), "Pick");
                Go("Row(Clone)", grid);
                Go("Other", grid);
                JSONNode row = RowByRef(Ui(w, Args.Of("mode", "tree")), w.Bridge.T_RefOf(b));
                Assert.Equal("Canvas/Grid/Row(Clone)#1", row["hierarchy"].Value);
            }
        }

        [Fact]
        public void TheDepthIsFourNamedAncestorsPlusTheRootCanvas()
        {
            using (var w = new VamWorld())
            {
                var root = Go("Root", null, canvas: true);
                var nested = Go("Nested", root, canvas: true);   // the ROOT canvas is the topmost
                var f = Go("F", Go("E", Go("", Go("D", Go("C", Go("B", Go("A", nested)))))));
                var b = PlainAt(Go("Leaf", f), "Go");
                JSONNode row = RowByRef(Ui(w, Args.Of("mode", "tree")), w.Bridge.T_RefOf(b));
                // Own name, then four NAMED ancestors (the unnamed one is skipped), then the canvas;
                // the named ancestors left out between them are marked "..." (final review I2).
                Assert.Equal("Root/.../C/D/E/F/Leaf", row["hierarchy"].Value);
            }
        }

        [Fact]
        public void WithNoCanvasTheHierarchyIsTheNamedAncestorsAlone()
        {
            using (var w = new VamWorld())
            {
                var b = PlainAt(Go("Close", Go("Panel", null)), "Close");
                JSONNode row = RowByRef(Ui(w, Args.Of("mode", "tree")), w.Bridge.T_RefOf(b));
                Assert.Equal("Panel/Close", row["hierarchy"].Value);
            }
        }

        [Fact]
        public void HostAtomIsTheParentChainAtom()
        {
            using (var w = new VamWorld())
            {
                var atomGo = Go("Benchmark", null);
                atomGo.Stub_AddComponent(new Atom { uid = "MacGruber Benchmark" });
                var b = PlainAt(Go("ButtonBack", Go("Canvas", atomGo, canvas: true)), "Back");
                var free = PlainAt(Go("Back", Go("MainCanvas", null, canvas: true)), "Back");
                JSONNode tree = Ui(w, Args.Of("mode", "tree"));
                Assert.Equal("MacGruber Benchmark", RowByRef(tree, w.Bridge.T_RefOf(b))["hostAtom"].Value);
                Assert.False(((JSONClass)RowByRef(tree, w.Bridge.T_RefOf(free))).HasKey("hostAtom"));
                // owner keeps its meaning (the plugin owner), so it is not filled from the atom
                Assert.False(((JSONClass)RowByRef(tree, w.Bridge.T_RefOf(b))).HasKey("owner"));
            }
        }

        [Fact]
        public void TheAtomFilterMatchesAPlainRowsHostAtom()
        {
            // Found in validation 2026-11-20: `atom: "BenchmarkCtrl"` returned 0 rows while the
            // plain rows said hostAtom "BenchmarkCtrl" -- the filter only knew plugin owners.
            using (var w = new VamWorld())
            {
                var atomGo = Go("Benchmark", null);
                atomGo.Stub_AddComponent(new Atom { uid = "BenchmarkCtrl" });
                var b = PlainAt(Go("ButtonBack", Go("Canvas", atomGo, canvas: true)), "Back");
                var free = PlainAt(Go("Back", Go("MainCanvas", null, canvas: true)), "Back");

                JSONNode tree = Ui(w, Args.Of("mode", "tree", "atom", "BenchmarkCtrl"));
                Assert.Equal(1, tree["content"]["total"].AsInt);
                Assert.Equal(w.Bridge.T_RefOf(b), tree["content"]["widgets"][0]["ref"].Value);

                // another atom's name still finds nothing; a storable is a plugin owner's, so a
                // plain row (which has none) does not match it
                Assert.Equal(0, Ui(w, Args.Of("mode", "tree", "atom", "Other"))["content"]["total"].AsInt);
                Assert.Equal(0, Ui(w, Args.Of("mode", "tree", "atom", "BenchmarkCtrl",
                    "storable", "plugin#0_X"))["content"]["total"].AsInt);
                // a host atom is an atom: scope 'atom' keeps it, 'scene'/'session' do not
                Assert.Equal(1, Ui(w, Args.Of("mode", "tree", "atom", "BenchmarkCtrl",
                    "scope", "atom"))["content"]["total"].AsInt);
                Assert.Equal(0, Ui(w, Args.Of("mode", "tree", "atom", "BenchmarkCtrl",
                    "scope", "scene"))["content"]["total"].AsInt);
                // a scope alone (no atom) still means plugin owners only
                Assert.Equal(0, Ui(w, Args.Of("mode", "tree", "scope", "atom"))["content"]["total"].AsInt);
            }
        }

        [Fact]
        public void TheHierarchyFilterIsASubstringAndAndsWithTheKeyword()
        {
            using (var w = new VamWorld())
            {
                var messages = Go("Messages", Go("Canvas", null, canvas: true));
                var mine = PlainAt(Go("ButtonBack", messages), "Back");
                PlainAt(Go("ButtonNext", messages), "Next");
                PlainAt(Go("Back", Go("Hub", Go("HubCanvas", null, canvas: true))), "Back");

                JSONNode a = Ui(w, Args.Of("mode", "tree", "hierarchy", "Messages/"));
                Assert.Equal(2, a["content"]["total"].AsInt);
                JSONNode b = Ui(w, Args.Of("mode", "tree", "hierarchy", "Messages/", "keyword", "back"));
                Assert.Equal(1, b["content"]["total"].AsInt);
                Assert.Equal(w.Bridge.T_RefOf(mine), b["content"]["widgets"][0]["ref"].Value);
                Assert.Equal(0, Ui(w, Args.Of("mode", "tree", "hierarchy", "Nowhere"))["content"]["total"].AsInt);
                // Case-insensitive, like 'keyword'.
                Assert.Equal(2, Ui(w, Args.Of("mode", "tree", "hierarchy", "messages/"))["content"]["total"].AsInt);
            }
        }

        [Fact]
        public void AUIDynamicRowCarriesNoHierarchyAndTheFilterLeavesItOut()
        {
            using (var w = new VamWorld())
            {
                var d = new UIDynamicButton { label = "Run" };
                Resources.Stub_Objects.Add(d);
                JSONNode tree = Ui(w, Args.Of("mode", "tree", "keyword", "run"));
                Assert.Equal(1, tree["content"]["total"].AsInt);
                Assert.False(((JSONClass)tree["content"]["widgets"][0]).HasKey("hierarchy"));
                Assert.False(((JSONClass)tree["content"]["widgets"][0]).HasKey("hostAtom"));
                Assert.Equal(0, Ui(w, Args.Of("mode", "tree", "keyword", "run", "hierarchy", "a"))
                    ["content"]["total"].AsInt);
            }
        }

        [Fact]
        public void TheHierarchyFilterFindsADeepPlainButtonOfThePanelItNames()
        {
            // Sweep survivor (final review I2): the filter matches EVERY named ancestor, for plain
            // widgets as for Texts -- a Back button five levels under "Results" is in that panel.
            using (var w = new VamWorld())
            {
                var results = Go("Results", Go("Canvas", null, canvas: true));
                var deep = Go("Row", Go("Grid", Go("Result0", Go("ResultsLeft", results))));
                var b = PlainAt(Go("ButtonBack", deep), "Back");

                JSONNode tree = Ui(w, Args.Of("mode", "tree", "hierarchy", "Results/"));

                Assert.Equal(1, tree["content"]["total"].AsInt);
                Assert.Equal(w.Bridge.T_RefOf(b), tree["content"]["widgets"][0]["ref"].Value);
            }
        }

    }
}
