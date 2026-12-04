// SPDX-License-Identifier: MIT
// TEST FIXTURE for Task 10 (`ui` op live validation, scripts/ui_live.py). NOT an example -- a small,
// deliberately deterministic UI surface for the `ui tree`/`activate`/`click`/`set`/`file` wire op to
// drive against a REAL, compiled, running VaM plugin panel (Tasks 2-9 built the whole `ui` surface
// against a C# stub; nothing had ever run against the real game before this).
//
// Deliberately contains NOTHING audio-related (no mute/volume/speaker/device control anywhere) --
// the live driver must never be able to touch one, per this project's standing audio-safety rule.
//
// Widgets, and why each one is here:
//   PingAction button -- its label is EXACTLY the name of the JSONStorableAction it also fires, so
//     a caller reading `ui tree` sees an "exact"-confidence `prefer` match, and clicking it produces
//     an observable change (PingCount increments) for `ui click`'s `observedChange` to report.
//   TestToggle / TestSlider -- ordinary widgets so `ui tree` has more than one real, addressable
//     control to enumerate.
//   TestText -- a JSONStorableString-backed text field whose INITIAL text is deliberately set to the
//     param's own registered name ("TestText"). `ui tree`'s label for a text field is its CURRENT
//     TEXT (Task 2's own design: "a text field's identity IS its text, not a separate label"), so
//     this is what lets the very first `ui set` resolve the storable route at all -- and it stops
//     matching the moment the text changes to anything else, which is exactly the mechanism Task 10
//     exists to observe live rather than assume.
//   "Open Scene Browser" button -- calls VaM's OWN `SuperController.LoadSceneDialog()`, opening the
//     real `fileBrowserUI` FileBrowser (verified via IL: navigation setup only, nothing is loaded by
//     opening it) so `ui file` has a real dialog to drive. Never calls `select`.
// Keep ASCII.
using SimpleJSON;

namespace VamMcpUiFixture
{
    public class VamMcpUiFixture : MVRScript
    {
        JSONStorableFloat _pingCount;
        JSONStorableBool _testToggle;
        JSONStorableFloat _testSlider;
        JSONStorableString _testText;

        public override void Init()
        {
            try
            {
                _pingCount = new JSONStorableFloat("PingCount", 0f, 0f, 1000f, false, true);
                RegisterFloat(_pingCount);
                RegisterAction(new JSONStorableAction("PingAction", PingAction));
                var pingButton = CreateButton("PingAction");
                if (pingButton != null) pingButton.button.onClick.AddListener(PingAction);

                _testToggle = new JSONStorableBool("TestToggle", false);
                RegisterBool(_testToggle);
                CreateToggle(_testToggle);

                _testSlider = new JSONStorableFloat("TestSlider", 0.25f, 0f, 1f);
                RegisterFloat(_testSlider);
                CreateSlider(_testSlider);

                // Initial text == the param's own registered name, on purpose -- see header comment.
                _testText = new JSONStorableString("TestText", "TestText");
                RegisterString(_testText);
                CreateTextField(_testText);

                var browseButton = CreateButton("Open Scene Browser");
                if (browseButton != null) browseButton.button.onClick.AddListener(OpenSceneBrowser);

                // Taller than any panel view, so the panel SCROLLS (the live smoke suite's
                // ui_scroll check needs somewhere to go; without it the content fits and
                // ui_scroll reports scrollable=false).
                var tall = CreateSpacer(false);
                if (tall != null) tall.height = 2000f;
            }
            catch (System.Exception e)
            {
                SuperController.LogError("VamMcpUiFixture Init exception: " + e);
            }
        }

        void PingAction()
        {
            _pingCount.val = _pingCount.val + 1f;
        }

        void OpenSceneBrowser()
        {
            // Navigation only -- opens VaM's own load-scene dialog exactly like File > Load in the
            // main menu would. Verified via IL (SuperController::LoadDialog/LoadSceneDialog) that
            // this only sets up shortcuts/file-format and shows the browser; nothing is loaded until
            // a human (or `ui file select`, never called by this fixture) confirms a choice.
            if (SuperController.singleton != null) SuperController.singleton.LoadSceneDialog();
        }
    }
}
