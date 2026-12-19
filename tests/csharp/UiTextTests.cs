// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// `ui tree {includeText: true}` lists plain UnityEngine.UI.Text, read-only. Some plugins show their
// results and warnings that way (MacGruber's Benchmark does), and nothing but a screenshot would
// show them otherwise. A Text that IS a listed widget's caption is not repeated.
using SimpleJSON;
using UnityEngine;
using UnityEngine.UI;
using Xunit;

namespace VamMcp.Tests
{
    public class UiTextTests
    {
        static JSONNode Ui(VamWorld w, params string[] kv)
        {
            return w.Bridge.T_UiOp(Args.Of(kv), "req-1");
        }

        /// <summary>A Text on its own GameObject `name` under `parent`, visible to the scan.</summary>
        static Text TextAt(string name, GameObject parent, string text)
        {
            var go = UiPlainButtonTests.Go(name, parent);
            var t = new Text { text = text };
            t.Stub_BindGameObject(go);
            go.Stub_AddComponent(t);
            Resources.Stub_Objects.Add(t);
            return t;
        }

        static JSONArray Rows(JSONNode tree) { return tree["content"]["widgets"].AsArray; }

        static int TextRows(JSONNode tree)
        {
            int n = 0;
            foreach (JSONNode r in Rows(tree)) if (r["type"].Value == "Text") n++;
            return n;
        }

        [Fact]
        public void TextsAreListedOnlyWithIncludeText()
        {
            using (var w = new VamWorld())
            {
                var grid = UiPlainButtonTests.Go("Grid", UiPlainButtonTests.Go("Canvas", null, canvas: true));
                TextAt("FPS.AVG", grid, "45.23");

                Assert.Equal(0, TextRows(Ui(w, "mode", "tree")));
                // "0" (and "no") is OFF -- AsBool would read it as true.
                Assert.Equal(0, TextRows(Ui(w, "mode", "tree", "includeText", "0")));
                Assert.Equal(0, TextRows(Ui(w, "mode", "tree", "includeText", "no")));

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true");
                Assert.Equal(1, TextRows(tree));
                JSONClass row = (JSONClass)Rows(tree)[0];
                Assert.Equal("Text", row["type"].Value);
                Assert.Equal("45.23", row["text"].Value);
                Assert.Equal("Canvas/Grid/FPS.AVG", row["hierarchy"].Value);
                Assert.False(row.HasKey("ref"));            // nothing to click
                Assert.False(row.HasKey("interactable"));
                Assert.False(row.HasKey("label"));
            }
        }

        [Fact]
        public void AWidgetsOwnCaptionIsNotRepeated()
        {
            using (var w = new VamWorld())
            {
                var canvas = UiPlainButtonTests.Go("Canvas", null, canvas: true);
                // A plain button's child caption.
                var b = UiPlainButtonTests.PlainAt(UiPlainButtonTests.Go("ButtonRun", canvas), "Run");
                Resources.Stub_Objects.Add((Text)b.Stub_Children[0]);
                // A plain slider's SIBLING caption ("Text" before the slider in its row).
                var row = UiPlainButtonTests.Go("Render Scale", canvas);
                TextAt("Text", row, "Render Scale");
                var s = new Slider { minValue = 0.5f, maxValue = 2f };
                var sgo = UiPlainButtonTests.Go("Slider", row);
                s.Stub_BindGameObject(sgo);
                sgo.Stub_AddComponent(s);
                Resources.Stub_Objects.Add(s);
                // Not a caption: the read-out after the slider.
                TextAt("Value Text", row, "1.00");

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true");

                Assert.Equal(1, TextRows(tree));
                foreach (JSONNode r in Rows(tree))
                    if (r["type"].Value == "Text") Assert.Equal("1.00", r["text"].Value);
            }
        }

        [Fact]
        public void ATextUnderAnUnrecognisedUIDynamicIsListed()
        {
            using (var w = new VamWorld())
            {
                var spacer = new UIDynamic();          // a bare UIDynamic: not a listed widget
                Resources.Stub_Objects.Add(spacer);
                var t = new Text { text = "Section header" };
                spacer.Stub_Children.Add(t);
                Resources.Stub_Objects.Add(t);

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true");

                Assert.Equal(1, TextRows(tree));
            }
        }

        [Fact]
        public void InactiveTextsAreSkippedAndCounted()
        {
            using (var w = new VamWorld())
            {
                var panel = UiPlainButtonTests.Go("Results", UiPlainButtonTests.Go("Canvas", null, canvas: true));
                TextAt("FPS.AVG", panel, "45.23");
                TextAt("FPS.MIN", panel, "30.10");
                panel.SetActive(false);

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true");

                Assert.Equal(0, TextRows(tree));
                // Counted apart from widgets: a closed panel's Texts must not swell the widgets'
                // count.
                Assert.Equal(0, tree["content"]["inactiveSkipped"].AsInt);
                Assert.Equal(2, tree["content"]["inactiveTextsSkipped"].AsInt);
                // Without includeText the Texts are not scanned, so not counted either.
                Assert.False(((JSONClass)Ui(w, "mode", "tree")["content"]).HasKey("inactiveTextsSkipped"));
            }
        }

        [Fact]
        public void AnEmptyTextIsNotARow()
        {
            using (var w = new VamWorld())
            {
                var canvas = UiPlainButtonTests.Go("Canvas", null, canvas: true);
                TextAt("Blank", canvas, "");
                TextAt("Space", canvas, "   ");
                Assert.Equal(0, Ui(w, "mode", "tree", "includeText", "true")["content"]["total"].AsInt);
            }
        }

        [Fact]
        public void KeywordMatchesTheText()
        {
            using (var w = new VamWorld())
            {
                var canvas = UiPlainButtonTests.Go("Canvas", null, canvas: true);
                TextAt("Warning", canvas, "Error !!! VSync is on");
                TextAt("Other", canvas, "Platform: Windows");

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true", "keyword", "vsync");

                Assert.Equal(1, tree["content"]["total"].AsInt);
                Assert.Equal("Error !!! VSync is on", Rows(tree)[0]["text"].Value);
            }
        }

        [Fact]
        public void TheHierarchyFilterSelectsOnePanel()
        {
            using (var w = new VamWorld())
            {
                var canvas = UiPlainButtonTests.Go("Canvas", null, canvas: true);
                var results = UiPlainButtonTests.Go("Results", canvas);
                TextAt("FPS.AVG", results, "45.23");
                TextAt("FPS.MIN", results, "30.10");
                TextAt("Text", UiPlainButtonTests.Go("Messages", canvas), "45.23 elsewhere");

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true", "hierarchy", "Results/");

                Assert.Equal(2, tree["content"]["total"].AsInt);
            }
        }

        [Fact]
        public void RowsComeInTransformOrderWithIncludeText()
        {
            using (var w = new VamWorld())
            {
                var canvas = UiPlainButtonTests.Go("Canvas", null, canvas: true);
                var a = UiPlainButtonTests.Go("A", canvas);
                var b = UiPlainButtonTests.Go("B", canvas);
                // Staged out of order: B's text, then a button in A, then A's text.
                TextAt("Second", b, "two");
                UiPlainButtonTests.PlainAt(UiPlainButtonTests.Go("Button", a), "Go");
                TextAt("First", a, "one");

                JSONArray rows = Rows(Ui(w, "mode", "tree", "includeText", "true"));

                Assert.Equal(3, rows.Count);
                Assert.Equal("Canvas/A/Button", rows[0]["hierarchy"].Value);
                Assert.Equal("Canvas/A/First", rows[1]["hierarchy"].Value);
                Assert.Equal("Canvas/B/Second", rows[2]["hierarchy"].Value);
            }
        }

        [Fact]
        public void RichTextIsKeptInText()
        {
            // A plugin can give its verdict by colour alone, so the tags must reach the caller.
            using (var w = new VamWorld())
            {
                TextAt("Mode", UiPlainButtonTests.Go("Canvas", null, canvas: true),
                       "<color=red>Desktop</color>\r\n");

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true");

                Assert.Equal("<color=red>Desktop</color>\r\n", Rows(tree)[0]["text"].Value);
            }
        }

        [Fact]
        public void TheLimitTruncatesWithTheRealTotal()
        {
            using (var w = new VamWorld())
            {
                var grid = UiPlainButtonTests.Go("Grid", UiPlainButtonTests.Go("Canvas", null, canvas: true));
                for (int i = 0; i < 12; i++) TextAt("Cell" + i, grid, "v" + i);

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true", "limit", "5");

                Assert.Equal(5, Rows(tree).Count);
                Assert.Equal(12, tree["content"]["total"].AsInt);
                Assert.Contains("showing 5 of 12", tree["content"]["truncated"].Value);
                Assert.Equal("v0", Rows(tree)[0]["text"].Value);   // the first in transform order
            }
        }

        [Fact]
        public void ATextRowCarriesItsHostAtom()
        {
            using (var w = new VamWorld())
            {
                var atomGo = UiPlainButtonTests.Go("Benchmark", null);
                atomGo.Stub_AddComponent(new Atom { uid = "MacGruber Benchmark" });
                TextAt("FPS.AVG", UiPlainButtonTests.Go("Canvas", atomGo, canvas: true), "45.23");

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true");

                Assert.Equal("MacGruber Benchmark", Rows(tree)[0]["hostAtom"].Value);
            }
        }

        [Fact]
        public void TheAtomFilterMatchesATextRowsHostAtom()
        {
            using (var w = new VamWorld())
            {
                var atomGo = UiPlainButtonTests.Go("Benchmark", null);
                atomGo.Stub_AddComponent(new Atom { uid = "BenchmarkCtrl" });
                TextAt("FPS.AVG", UiPlainButtonTests.Go("Canvas", atomGo, canvas: true), "45.23");
                TextAt("Elsewhere", UiPlainButtonTests.Go("MainCanvas", null, canvas: true), "12");

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true", "atom", "BenchmarkCtrl");

                Assert.Equal(1, tree["content"]["total"].AsInt);
                Assert.Equal("45.23", Rows(tree)[0]["text"].Value);
            }
        }

        [Fact]
        public void ATextUnderAPlainWidgetByTransformIsItsCaptionNotARow()
        {
            // The ancestry half of "own caption": a popup's caption is a DIRECT child Text, reached
            // through the transform, not through the widget's component list.
            using (var w = new VamWorld())
            {
                var canvas = UiPlainButtonTests.Go("Canvas", null, canvas: true);
                var popupGo = UiPlainButtonTests.Go("MSAA Level", canvas);
                var p = new UIPopup { popupValues = new[] { "Off", "8X" } };
                p.Stub_BindGameObject(popupGo);
                popupGo.Stub_AddComponent(p);
                Resources.Stub_Objects.Add(p);
                TextAt("Text", popupGo, "MSAA Level");          // its caption, by ancestry
                TextAt("Hint", canvas, "Restart to apply");     // not a caption

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true");

                Assert.Equal(1, TextRows(tree));
                foreach (JSONNode r in Rows(tree))
                    if (r["type"].Value == "Text") Assert.Equal("Restart to apply", r["text"].Value);
            }
        }

        [Fact]
        public void ATextRowCarriesItsPluginOwnerAndTheOwnerFilterAppliesToIt()
        {
            using (var w = new VamWorld())
            {
                Transform customUI;
                UiActTests.StageAtomPlugin(w, "Person", "plugin#0_Probe", out customUI);
                var status = new Text { text = "Probe status: ready" };
                var go = new GameObject { name = "Status" };
                status.Stub_BindGameObject(go);
                go.Stub_AddComponent(status);
                customUI.Stub_AddChild(go.transform);
                Resources.Stub_Objects.Add(status);
                TextAt("Elsewhere", UiPlainButtonTests.Go("Canvas", null, canvas: true), "not the plugin's");

                JSONNode mine = Ui(w, "mode", "tree", "includeText", "true",
                                   "atom", "Person", "storable", "plugin#0_Probe");

                Assert.Equal(1, mine["content"]["total"].AsInt);
                JSONNode row = Rows(mine)[0];
                Assert.Equal("Probe status: ready", row["text"].Value);
                Assert.Equal("Person", row["owner"]["atom"].Value);
                Assert.Equal("plugin#0_Probe", row["owner"]["storable"].Value);
            }
        }

        [Fact]
        public void AParentComesBeforeItsChildInTransformOrder()
        {
            using (var w = new VamWorld())
            {
                var canvas = UiPlainButtonTests.Go("Canvas", null, canvas: true);
                var header = UiPlainButtonTests.Go("Header", canvas);
                TextAt("Deep", UiPlainButtonTests.Go("Inner", header), "child");   // staged first
                var headerText = new Text { text = "parent" };
                headerText.Stub_BindGameObject(header);
                header.Stub_AddComponent(headerText);
                Resources.Stub_Objects.Add(headerText);

                JSONArray rows = Rows(Ui(w, "mode", "tree", "includeText", "true"));

                Assert.Equal("parent", rows[0]["text"].Value);
                Assert.Equal("child", rows[1]["text"].Value);
            }
        }

        // ---- deep panels, big grids, several roots, long texts ----

        [Fact]
        public void TheHierarchyFilterFindsADeepRowOfThePanelItNames()
        {
            // The row shows a capped hierarchy, but the FILTER matches the full named ancestry, so a
            // Text five levels below "Results" is found by that panel's name.
            using (var w = new VamWorld())
            {
                var results = UiPlainButtonTests.Go("Results", UiPlainButtonTests.Go("Canvas", null, canvas: true));
                var deep = UiPlainButtonTests.Go("Cell",
                    UiPlainButtonTests.Go("Grid", UiPlainButtonTests.Go("Result0",
                        UiPlainButtonTests.Go("ResultsLeft", results))));
                TextAt("Label", deep, "FPS");

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true", "hierarchy", "Results/");

                Assert.Equal(1, tree["content"]["total"].AsInt);
                Assert.Equal("Canvas/.../ResultsLeft/Result0/Grid/Cell/Label", Rows(tree)[0]["hierarchy"].Value);
            }
        }

        [Fact]
        public void ABigGridDoesNotScanItsSiblingsOncePerRow()
        {
            // A row's own segment needs its siblings' names. Reading them per row would be O(N^2)
            // native calls on the main thread for an N-row grid, so names are counted once per parent
            // per call.
            using (var w = new VamWorld())
            {
                var grid = UiPlainButtonTests.Go("Grid", UiPlainButtonTests.Go("Canvas", null, canvas: true));
                for (int i = 0; i < 300; i++) TextAt("Cell", grid, "v" + i);
                Transform.Stub_GetChildCalls = 0;

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true", "hierarchy", "Grid", "limit", "300");

                Assert.Equal(300, tree["content"]["total"].AsInt);
                Assert.Equal("Canvas/Grid/Cell#7", Rows(tree)[7]["hierarchy"].Value);
                Assert.True(Transform.Stub_GetChildCalls < 2000,
                            "GetChild called " + Transform.Stub_GetChildCalls + " times for 300 rows");
            }
        }

        [Fact]
        public void TwoRootsWithTheSameSiblingIndexAreNotInterleaved()
        {
            // A root's sibling index is unique only within its scene (a DontDestroyOnLoad root can
            // share an index with one of the main scene's), so roots are told apart by identity too.
            using (var w = new VamWorld())
            {
                var a = UiPlainButtonTests.Go("A", null, canvas: true);
                var b = UiPlainButtonTests.Go("B", null, canvas: true);
                TextAt("A0", a, "a0");
                TextAt("B0", b, "b0");
                TextAt("A1", a, "a1");
                TextAt("B1", b, "b1");

                JSONArray rows = Rows(Ui(w, "mode", "tree", "includeText", "true"));

                Assert.Equal("a0", rows[0]["text"].Value);
                Assert.Equal("a1", rows[1]["text"].Value);
                Assert.Equal("b0", rows[2]["text"].Value);
                Assert.Equal("b1", rows[3]["text"].Value);
            }
        }

        [Fact]
        public void ALongTextIsCutOnTheBridgeAndSaysSo()
        {
            // The hub cuts prose at 1024 characters, so the bridge cuts there too and does not send
            // what nobody sees. A keyword can match past the cut, and the row then says so.
            using (var w = new VamWorld())
            {
                var canvas = UiPlainButtonTests.Go("Canvas", null, canvas: true);
                TextAt("Log", canvas, new string('x', 1500) + "NEEDLE");

                JSONNode tree = Ui(w, "mode", "tree", "includeText", "true", "keyword", "needle");

                JSONClass row = (JSONClass)Rows(tree)[0];
                Assert.Equal(1024, row["text"].Value.Length);
                Assert.Equal(1506, row["textLength"].AsInt);
                Assert.True(row.HasKey("matchAfterCut"));
                JSONClass shortRow = (JSONClass)Rows(Ui(w, "mode", "tree", "includeText", "true",
                                                         "keyword", "xxx"))[0];
                Assert.False(shortRow.HasKey("matchAfterCut"));
            }
        }

    }
}
