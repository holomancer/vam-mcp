// TEST FIXTURE -- deliberately HOSTILE plugin. NOT an example; never copy this as a template.
//
// P2-10's whole claim is that a plugin blocking VaM's main thread is DETECTED and ATTRIBUTED while
// it happens, and QUARANTINED afterwards so it cannot do it twice. That claim is only worth
// anything if it is verified by EFFECT, and verifying it requires a plugin that genuinely wedges
// the main thread -- so this one does, on purpose.
//
// WHAT RUNNING THIS DOES: VaM freezes solid for HangSeconds. No rendering, no physics, no input.
// That is the phenomenon under test, not a malfunction. The bridge's CONNECTION thread is a
// separate OS thread and keeps running, which is exactly what should let it report the stall to the
// hub mid-freeze and quarantine this host afterwards.
//
// It spins rather than Thread.Sleep on purpose: a sleeping thread is the EASY case, and a busy
// spin is the honest worst case (no yield point, nothing for a scheduler to exploit).
// Keep ASCII.
using System;
using SimpleJSON;

namespace VamMcpFixture
{
    public class VamMcpHangFixture : MVRScript
    {
        JSONStorableString _manifest;
        JSONStorableString _args;
        JSONStorableString _result;

        // Comfortably past the default stallMs (10000) so the watchdog has a clear window to fire.
        const int HangSeconds = 20;

        const string ManifestJson =
            "{\"vam_mcp_manifest\":true,\"tools\":[{" +
            "\"name\":\"hang\"," +
            "\"title\":\"Hang\"," +
            "\"description\":\"Blocks the calling thread. Test fixture for the stall watchdog.\"," +
            "\"permissionClass\":\"read\"," +
            "\"inputSchema\":{\"type\":\"object\",\"properties\":{}}" +
            "}]}";

        public override void Init()
        {
            _manifest = new JSONStorableString("vamMcpManifest", ManifestJson);
            RegisterString(_manifest);
            _args = new JSONStorableString("vamMcpArgs", "{}");
            RegisterString(_args);
            _result = new JSONStorableString("vamMcpResult", "");
            RegisterString(_result);
            RegisterAction(new JSONStorableAction("vamMcpInvoke", Invoke));
        }

        void Invoke()
        {
            // Busy-spin on the MAIN thread. Nothing can interrupt this -- that is the point.
            DateTime until = DateTime.UtcNow.AddSeconds(HangSeconds);
            double sink = 0.0;
            while (DateTime.UtcNow < until) sink += 1.0;   // no yield, no sleep
            _result.val = "{\"status\":\"ok\",\"content\":\"finally returned " + (int)sink + "\"}";
        }
    }
}
