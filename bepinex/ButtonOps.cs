// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P8-10: press a scene UIButton atom, firing its authored Trigger. The atom's storables expose no
// action for it (live 2026-10-15); the trigger runs from onClick on the button its UIButtonTrigger is
// wired to (IL: UIButtonTrigger.Init -> button.onClick.AddListener(OnButtonClick)). So THAT button is
// pressed -- never one found by searching the atom's hierarchy, which also holds its edit panel
// (Reset, Remove, presets, the trigger's Test buttons) and any child atom's button (review I1-I3).
//
// A trigger can do anything its author wired -- load a scene, play audio, navigate a browser. The hub
// classes this MUTATE, like invoke_action (D-035, user ruling 2026-10-15; it was UNSAFE per SPEC 15).
// Spec: docs/superpowers/specs/2026-10-15-press-button-design.md.
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        JSONNode PressButtonOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string uid = args["atom"].Value;
            if (string.IsNullOrEmpty(uid)) return Err("bad_request", "'atom' is required");
            Atom atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "no atom '" + uid + "'");

            UIButtonTrigger handler = null;
            foreach (string id in atom.GetStorableIDs())
            {
                handler = atom.GetStorableByID(id) as UIButtonTrigger;
                if (handler != null) break;
            }
            var detail = new JSONClass();
            detail["atom"] = uid;
            if (handler == null || handler.button == null)
                return Err("bad_request", "'" + uid + "' is not a UIButton atom (no "
                    + "UIButtonTrigger with a button); nothing was pressed", detail);
            UnityEngine.UI.Button b = handler.button;
            // Unity's own Button.Press checks exactly this pair (IL): active, and interactable
            // including any CanvasGroup. onClick.Invoke checks neither, so the op must.
            if (!b.IsActive())
                return Err("precondition_failed", "the button on '" + uid
                    + "' is not active (is the atom off?); a user could not press it", detail);
            if (!b.IsInteractable())
                return Err("precondition_failed", "the button on '" + uid
                    + "' is not interactable; a user could not press it", detail);

            b.onClick.Invoke();
            detail["pressed"].AsBool = true;
            detail["meansWhat"] = "onClick ran, so the button's authored trigger fired. What the trigger "
                + "DOES is the scene author's: verify its effect by reading what it changes.";
            return Ok(detail);
        }
    }
}
