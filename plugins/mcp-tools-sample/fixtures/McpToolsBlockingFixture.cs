// SPDX-License-Identifier: MIT
// TEST FIXTURE -- deliberately HOSTILE. NEVER packaged; never copy it as a template.
//
// The library version of tests/fixtures/vam/VamMcpHangFixture.cs: a plugin built with
// VamMcpTools.cs whose one tool busy-spins VaM's main thread for HangSeconds. The live batch of
// pre-launch Task 12 uses it to show the bridge's stall watchdog (P2-10) detects, attributes and
// QUARANTINES a library-built plugin exactly as it does a hand-written one.
// WHAT RUNNING IT DOES: VaM freezes solid for HangSeconds. That is the phenomenon under test.
// Keep ASCII.
using System.Diagnostics;
using VamMcpToolkit;

namespace Holomancer.MCPToolsSample.Fixtures
{
    public class McpToolsBlockingFixture : MVRScript
    {
        // Comfortably past the bridge's default stallMs (10000), as in VamMcpHangFixture.
        public const int HangSeconds = 20;

        VamMcpTools _tools;

        public override void Init()
        {
            _tools = new VamMcpTools(this, "McpToolsBlockingFixture");
            _tools.Tool("block_main_thread").Title("Block the main thread")
                .Description("Test fixture: keeps VaM busy for twenty seconds.")
                .Handler(delegate (VamMcpTools.Args a)
                {
                    var watch = Stopwatch.StartNew();
                    while (watch.ElapsedMilliseconds < HangSeconds * 1000L) { }
                    return VamMcpTools.Ok(null);
                });
            _tools.Register();
        }

        void OnDestroy()
        {
            if (_tools != null) _tools.Dispose();
        }
    }
}
