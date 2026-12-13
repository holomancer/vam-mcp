// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The helper's host can be any JSONStorable, not only an MVRScript: a BepInEx plugin publishes its
// tools on a plain JSONStorable component (app-scope plugin tools, spec 6.1).
using System;
using SimpleJSON;
using VamMcpToolkit;

namespace McpToolsSample.Tests
{
    public class VamMcpToolsHostTests
    {
        static VamMcpTools.Result Hello(VamMcpTools.Args a)
        {
            return VamMcpTools.Ok(new JSONClass());
        }

        [Fact]
        public void APlainJSONStorableHostRegistersTheFourStorables()
        {
            SuperController.singleton = new SuperController();
            var host = new JSONStorable();
            var tools = new VamMcpTools(host, "X");
            tools.Tool("hello").Title("Hello").Description("Says hello.").Read().Handler(Hello);
            tools.Register();

            Assert.NotNull(host.GetStringJSONParam("vamMcpManifest"));
            Assert.NotNull(host.GetStringJSONParam("vamMcpArgs"));
            Assert.NotNull(host.GetStringJSONParam("vamMcpResult"));
            Assert.NotNull(host.GetAction("vamMcpInvoke"));
        }

        [Fact]
        public void AKeybindingsCommandOnANonScriptHostThrowsAtRegister()
        {
            SuperController.singleton = new SuperController();
            var host = new JSONStorable();
            var tools = new VamMcpTools(host, "X");
            tools.Tool("hello").Title("Hello").Description("Says hello.").Read().Handler(Hello)
                .KeybindingCommand();

            var e = Assert.Throws<InvalidOperationException>(delegate { tools.Register(); });
            Assert.Contains("Keybindings", e.Message);
            Assert.Contains("MVRScript", e.Message);
        }
    }
}
