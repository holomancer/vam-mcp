// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp G-037 item 7: when VaM's physics is PAUSED (autoSimulation off), say what holds it and
// how to get it running. Found live 2026-11-27 on VaM's empty startup scene: unfreeze and play_mode
// both left the scene frozen, and a Person's bodies never followed their controllers.
//
// THE MECHANISM, from Assembly-CSharp IL (2026-11-27), not from the symptom:
//   * SuperController._autoSimulation starts TRUE (ctor). It goes false ONLY through
//     PauseAutoSimulation(AsyncFlag), which adds the flag to a private waitResumeAutoSimulationFlags
//     list; CheckResumeAutoSimulation (every Update) turns it back on once a held flag is RAISED.
//   * Holders: ActivateWorldUI ("World UI Active"), the pauseAutoSimulation setting, a package
//     plugin's confirm prompt (FileManager.CreateUserConfirmFlag), an atom's grab-freeze or
//     physics reset.
//   * DeactivateWorldUI raises the world-UI flag, and LoadCo -- every scene load, NewScene
//     included -- calls DeactivateWorldUI. So on the startup scene, with VaM's world UI still up,
//     a scene load is what restarts physics.
// Only worldUIActivated and pauseAutoSimulation are publicly readable; the list is private, so the
// rest is "internal" and said to be. Nothing here loads a scene: a load REPLACES the scene and is a
// two-call op the caller chooses.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // CloseHub and the scene browser's own picks call DeactivateWorldUI (IL), so CLOSING the
        // world UI is the first route; a load is the route only on VaM's startup screen, where
        // nothing else closes it (review I8: a load replaces the user's scene).
        const string PhysicsLoadRoute =
            "Close VaM's world UI (the Hub or scene browser) if one is open: closing it restarts "
            + "physics. On VaM's startup screen, with no scene loaded, load one instead: "
            + "vam_core_load_scene {new: true} for an empty scene, or yours (two calls: the preview "
            + "returns a commit_token, then vam_core_load_scene_commit); a load replaces the open "
            + "scene. Unfreeze and Play mode cannot clear this holder.";

        /// <summary>`{by, fix[, also]}` while autoSimulation is off, else null (no field at all).
        /// The world UI is named first because its routes (close it, or load on the startup screen)
        /// are ones an agent can take; a
        /// second readable holder is named in `also` so it is not hidden behind the first.</summary>
        static JSONClass PhysicsPausedNode(SuperController sc)
        {
            if (sc == null || sc.autoSimulation) return null;
            bool worldUi = sc.worldUIActivated;
            bool setting = sc.pauseAutoSimulation;
            var n = new JSONClass();
            if (worldUi)
            {
                n["by"] = "worldUi";
                n["fix"] = PhysicsLoadRoute;
                if (setting)
                    n["also"] = "VaM's own pause-physics setting (pauseAutoSimulation) is on too; "
                        + "turn it off in VaM's UI once the world UI closes.";
            }
            else if (setting)
            {
                n["by"] = "pauseSetting";
                n["fix"] = "VaM's own pause-physics setting (pauseAutoSimulation) is on: turn it off "
                    + "in VaM's UI. Unfreeze and Play mode cannot clear it.";
            }
            else
            {
                n["by"] = "internal";
                n["fix"] = "something VaM holds internally pauses physics: a package plugin's confirm "
                    + "prompt waiting for an answer (answer it in VaM), an atom held with "
                    + "freeze-physics-on-grab (release it), or an atom resetting its physics (it "
                    + "ends by itself).";
            }
            return n;
        }
    }
}
