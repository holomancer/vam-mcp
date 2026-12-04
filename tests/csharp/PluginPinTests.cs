// G-037 item 3 (bridge half): a LIVE plugin add pins '.latest' to the version VaM would load.
// VaM's .cslist branch never resolves '.latest' for the .cs files inside it (CS2001 on vanilla VaM;
// VPB 0.32.688 rescues it per file, so "it works" was VPB). The pin is VaM's own resolution, the one a
// scene load uses (FileManager.NormalizeID: the group's newest ENABLED version), and it is REPORTED.
using MVR.FileManagement;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class PluginPinTests
    {
        const string Latest = "Creator.Thing.latest:/Custom/Scripts/Creator/Thing/Thing.cslist";
        const string Pinned = "Creator.Thing.3:/Custom/Scripts/Creator/Thing/Thing.cslist";

        static MVRPluginManager Host(VamWorld w)
        {
            var atom = new Atom { uid = "Person", type = "Person" };
            var pm = new MVRPluginManager();
            atom.Stub_Storables["PluginManager"] = pm;
            w.Controller.Stub_Atoms["Person"] = atom;
            return pm;
        }

        static JSONNode Add(VamWorld w, string url, string timeout = null)
        {
            JSONClass a = Args.Of("scope", "atom", "atom", "Person", "url", url);
            if (timeout != null) a["timeout"] = timeout;
            w.Bridge.T_AddPluginOp(a, "req-1");
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            return w.Bridge.LastReply;
        }

        [Fact]
        public void AddPluginPinsALatestUrlToTheInstalledVersion()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install("Creator.Thing.2", "C:/A/Creator.Thing.2.var", true, 3);
                FileManager.Stub_Install("Creator.Thing.3", "C:/A/Creator.Thing.3.var", true, 3);
                MVRPluginManager pm = Host(w);
                pm.Stub_ScriptControllersOnCreate = 1;

                JSONNode r = Add(w, Latest);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(Pinned, pm.Stub_Plugins[0].pluginURLJSON.val);   // what VaM loaded
                Assert.Equal(Pinned, r["content"]["url"].Value);
                Assert.Equal(Latest, r["content"]["pinnedFrom"].Value);
            }
        }

        [Fact]
        public void TheNewestDISABLEDVersionIsNotWhatItPinsTo()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install("Creator.Thing.2", "C:/A/Creator.Thing.2.var", true, 3);
                FileManager.Stub_Install("Creator.Thing.3", "C:/A/Creator.Thing.3.var", false, 3);
                MVRPluginManager pm = Host(w);
                pm.Stub_ScriptControllersOnCreate = 1;

                Add(w, Latest);

                Assert.Equal("Creator.Thing.2:/Custom/Scripts/Creator/Thing/Thing.cslist",
                             pm.Stub_Plugins[0].pluginURLJSON.val);
            }
        }

        [Fact]
        public void AnUnresolvableLatestUrlLoadsAsAskedWithAWarning()
        {
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = Host(w);
                pm.Stub_ScriptControllersOnCreate = 1;

                JSONNode r = Add(w, Latest);

                Assert.Equal(Latest, pm.Stub_Plugins[0].pluginURLJSON.val);
                Assert.Contains(".cslist", r["content"]["pinWarning"].Value);
                Assert.Equal("", r["content"]["pinnedFrom"].Value);
            }
        }

        [Fact]
        public void AConcreteUrlIsLeftExactlyAsAsked()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install("Creator.Thing.3", "C:/A/Creator.Thing.3.var", true, 3);
                MVRPluginManager pm = Host(w);
                pm.Stub_ScriptControllersOnCreate = 1;
                string two = "Creator.Thing.2:/Custom/Scripts/Creator/Thing/Thing.cslist";

                JSONNode r = Add(w, two);

                Assert.Equal(two, pm.Stub_Plugins[0].pluginURLJSON.val);
                Assert.Equal("", r["content"]["pinnedFrom"].Value);
                Assert.Equal("", r["content"]["pinWarning"].Value);
            }
        }

        [Fact]
        public void AddPluginReportsTheRealStorableIds()
        {
            // P-03: a config aimed at a guessed 'plugin#0_<Class>' silently did not apply once (the
            // real id was plugin#0_ClockwiseSilver.Kiss). The reply names the minted ids.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = Host(w);
                pm.Stub_ScriptControllersOnCreate = 1;
                pm.Stub_ScriptStoreIdOnCreate = "plugin#0_ClockwiseSilver.Kiss";

                JSONNode r = Add(w, "Creator.Thing.3:/Custom/Scripts/Kiss.cs");

                Assert.Equal("plugin#0_ClockwiseSilver.Kiss", r["content"]["storables"][0].Value);
            }
        }

        [Fact]
        public void AnAddThatNeverCompilesNamesTheConfirmPrompt()
        {
            // P-05: VaM can be waiting for the user to confirm a package's plugin; the timeout says so.
            using (var w = new VamWorld())
            {
                MVRPluginManager pm = Host(w);
                pm.Stub_ScriptControllersOnCreate = 0;

                JSONNode r = Add(w, "Creator.Thing.3:/Custom/Scripts/Kiss.cs", "0.5");

                Assert.False(r["ok"].AsBool);
                Assert.Contains("confirm", r["error"].Value);
            }
        }
    }
}
