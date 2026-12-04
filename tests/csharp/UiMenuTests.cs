// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-6 (b) (audit 03 rank 3; found live 2026-11-12): ui_activate could open only the two plugin
// tabs, and NOTHING closed the main menu it opened -- ui_close closes plugin panels only, an
// unpaired op. Now `scope: "menu"` opens ANY main-menu tab VaM has (validated with VaM's own
// UITabSelector.HasTab BEFORE anything changes), and `ui_close scope: "menu"` puts back the UI
// that was up before the menu opened, verified by reading activeUI.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class UiMenuTests
    {
        static JSONNode Ui(VamWorld w, JSONClass args)
        {
            return w.Bridge.T_UiOp(args, "req-1");
        }

        static void WithTabs(VamWorld w)
        {
            w.Controller.mainMenuTabSelector = new UITabSelector();
            w.Controller.SetActiveUI("SelectedOptions");
        }

        [Fact]
        public void AnyRealTabOpens()
        {
            using (var w = new VamWorld())
            {
                WithTabs(w);
                JSONNode r = Ui(w, Args.Of("mode", "activate", "scope", "menu", "tab", "TabUserPrefs"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("MainMenu", w.Controller.activeUI);
                Assert.Equal("TabUserPrefs", w.Controller.mainMenuTabSelector.activeTabName);
                Assert.Equal("SelectedOptions", r["content"]["previousUI"].Value);
            }
        }

        [Fact]
        public void AnUnknownTabIsRefusedBeforeAnythingChanges()
        {
            using (var w = new VamWorld())
            {
                WithTabs(w);
                JSONNode r = Ui(w, Args.Of("mode", "activate", "scope", "menu", "tab", "TabNope"));
                Assert.Equal("not_found", r["category"].Value);
                Assert.Equal("SelectedOptions", w.Controller.activeUI);
            }
        }

        [Fact]
        public void MenuScopeNeedsATab()
        {
            using (var w = new VamWorld())
            {
                WithTabs(w);
                JSONNode r = Ui(w, Args.Of("mode", "activate", "scope", "menu"));
                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void CloseMenuPutsBackWhatWasUpBefore()
        {
            using (var w = new VamWorld())
            {
                WithTabs(w);
                Ui(w, Args.Of("mode", "activate", "scope", "menu", "tab", "TabUserPrefs"));
                JSONNode r = Ui(w, Args.Of("mode", "close", "scope", "menu"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["closedMenu"].AsBool);
                Assert.Equal("SelectedOptions", w.Controller.activeUI);
            }
        }

        [Fact]
        public void CloseMenuWhenItIsNotOpenSaysSoAndChangesNothing()
        {
            using (var w = new VamWorld())
            {
                WithTabs(w);
                JSONNode r = Ui(w, Args.Of("mode", "close", "scope", "menu"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(r["content"]["closedMenu"].AsBool);
                Assert.Equal("SelectedOptions", w.Controller.activeUI);
            }
        }
    }
}
