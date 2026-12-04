// SPDX-License-Identifier: MIT
// TEST FIXTURE for the live smoke suite's plugins family (scripts/live_smoke.py). NOT an example.
// Valid C# as committed (scripts/build_plugin.py --check compiles it). The harness copies it into
// Custom/Scripts/vam_mcp_smoke/, rewriting ONLY the line declaring the Build constant with a build
// number, and deletes the folder when it is done.
//
// What each part is for:
//   smokeBuild<N> -- a float param whose NAME carries the build number. After the harness rewrites
//     the file with a new number and reloads, the new name appearing (and the old one going) proves
//     VaM recompiled from disk. A VALUE could not prove it as directly: it would also change if the
//     same compiled script merely re-ran Init.
//   smokeCount -- a float the published command bumps, so invoke_binding has an observable effect.
//   OnBindingsListRequested -- acidbubbles' Keybindings actions-provider protocol: hands out a
//     namespace entry (as real providers do) and one command, "vam_mcp smoke bump", which only that
//     protocol can see (it is not registered). The plugin never announces itself
//     (OnActionsProviderAvailable), so a user's Keybindings plugin never caches the command.
//   smokeLogText + smokeLog / smokeLogError -- the vam_log check sets a unique line and has the
//     plugin write it to VaM's Message Log / Error Log (SuperController.LogMessage / LogError), so
//     vam_log has a line it can be judged on, which VaM's log file shows too.
// No reflection anywhere (VaM's plugin sandbox refuses it). Nothing audio-related. Keep ASCII.
using System.Collections.Generic;

namespace VamMcpSmoke
{
    public class VamMcpSmokePlugin : MVRScript
    {
        const int Build = 0;

        JSONStorableFloat _build;
        JSONStorableFloat _count;
        JSONStorableString _logText;

        public override void Init()
        {
            _build = new JSONStorableFloat("smokeBuild" + Build, Build, 0f, 100000f, false);
            RegisterFloat(_build);
            _count = new JSONStorableFloat("smokeCount", 0f, 0f, 100000f, false);
            RegisterFloat(_count);
            _logText = new JSONStorableString("smokeLogText", "");
            RegisterString(_logText);
            RegisterAction(new JSONStorableAction("smokeLog", LogLine));
            RegisterAction(new JSONStorableAction("smokeLogError", LogErrorLine));
        }

        void LogLine()
        {
            // (text, logToFile: true, splash: false): still in Unity's log file, no splash.
            SuperController.LogMessage(_logText.val, true, false);
        }

        void LogErrorLine()
        {
            // (text, logToFile: true, showHUD: false): the one-argument form opens VaM's main
            // HUD when the user's "open main HUD on error" preference is on.
            SuperController.LogError(_logText.val, true, false);
        }

        public void OnBindingsListRequested(List<object> bindings)
        {
            bindings.Add(new Dictionary<string, string> { { "Namespace", "vam_mcp_smoke" } });
            bindings.Add(new JSONStorableAction("vam_mcp smoke bump", Bump));
        }

        void Bump()
        {
            _count.val = _count.val + 1f;
        }
    }
}
