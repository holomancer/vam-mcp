// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-7 + P1-4 (audit 03 rank 4/1; D-039): `command` -- ONE op over a short allow-list of VaM's own
// SuperController/Atom methods, each verified BY EFFECT (they return void). Names, arguments and
// meaning from probe_api + IL (2026-11-12). `select` does not move the user's camera:
// SelectController's `focus` (FocusOnSelectedController) and `openUI` (set_activeUI) are passed false.
// EXCEPTION, by design: `select_target` on a possess-and-align pick does what the click does, and
// VaM's HeadPossess ALIGNS THE RIG -- the user's view moves into that head (VaM's own effect).
using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        internal const string CommandList =
            "select, clear_selection, exit_isolate_edit, rename_atom, set_parent, reset_physics, "
            + "show_hidden_atoms, select_target";

        //: reset_physics bounds. VaM holds physics for N frames then resumes on its own; a few
        //: seconds at 90 fps is the most any settle needs, and a huge N would freeze the scene for
        //: minutes with no way for the caller to see it end.
        const int DefaultResetFrames = 30;
        const int MaxResetFrames = 600;

        JSONNode CommandOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string command = args["command"].Value ?? "";
            switch (command)
            {
                case "select": return CmdSelect(sc, args);
                case "clear_selection":
                    sc.ClearSelection(false);
                    if (sc.GetSelectedController() != null)
                        return Err("readback_mismatch", "command 'clear_selection': something is still selected");
                    return Ok(SelectionNode(sc));
                case "exit_isolate_edit":
                    sc.EndIsolateEditAtom();
                    if (sc.isolatedAtom != null)
                        return Err("readback_mismatch", "command 'exit_isolate_edit': an atom is still isolated");
                    var done = new JSONClass();
                    done["isolatedAtom"] = "";
                    return Ok(done);
                case "rename_atom": return CmdRename(sc, args);
                case "set_parent": return CmdSetParent(sc, args);
                case "reset_physics": return CmdResetPhysics(sc, args);
                case "show_hidden_atoms": return CmdShowHidden(sc, args);
                case "select_target": return CmdSelectTarget(sc, args);
                default:
                    return Err("bad_request", "'" + command + "' is not one of: " + CommandList);
            }
        }

        static JSONClass SelectionNode(SuperController sc)
        {
            var content = new JSONClass();
            var sel = new JSONClass();
            FreeControllerV3 fc = sc.GetSelectedController();
            Atom a = fc != null ? fc.containingAtom : null;
            sel["atom"] = a != null ? (a.uid ?? "") : "";
            sel["controller"] = fc != null ? (fc.name ?? "") : "";
            content["selection"] = sel;
            return content;
        }

        JSONNode CmdSelect(SuperController sc, JSONNode args)
        {
            string uid = args["atom"].Value;
            Atom atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "command 'select': no atom '" + uid + "'");
            string ctrl = args["controller"].Value;
            FreeControllerV3 fc = ResolveController(atom, ctrl);
            if (fc == null)
                return Err("not_found", "command 'select': atom '" + uid + "' has no controller '" + ctrl + "'");
            // focus=false (does NOT call FocusOnSelectedController, which moves the camera) and
            // openUI=false (does not swap VaM's panel). IL-verified argument order.
            sc.SelectController(fc, false, false, false, false);
            if (!ReferenceEquals(sc.GetSelectedController(), fc))
                return Err("readback_mismatch", "command 'select': VaM did not select '" + (fc.name ?? "") + "'");
            return Ok(SelectionNode(sc));
        }

        JSONNode CmdRename(SuperController sc, JSONNode args)
        {
            string uid = args["atom"].Value;
            string name = args["name"].Value;
            if (string.IsNullOrEmpty(name)) return Err("bad_request", "command 'rename_atom': 'name' is required");
            Atom atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "command 'rename_atom': no atom '" + uid + "'");
            sc.RenameAtom(atom, name);
            // VaM runs the name through CreateUID, so it may come back de-duplicated: report what it IS.
            string given = atom.uid ?? "";
            if (!ReferenceEquals(sc.GetAtomByUid(given), atom))
                return Err("readback_mismatch", "command 'rename_atom': '" + uid + "' is not findable under its new name");
            var content = new JSONClass();
            content["renamedFrom"] = uid;
            content["renamedTo"] = given;
            content["adjusted"].AsBool = given != name;
            return Ok(content);
        }

        /// <summary>
        /// P1-7 (b): hold physics for N frames through VaM's ResetSimulation(frames, name, hidden).
        /// IL: every PauseSimulation overload delegates to it, so this IS VaM's pause and its reset
        /// -- the scene resumes on its own when the frames run out. The flag it raises has no
        /// readable accessor, but it is a term of VaM's own freezeAnimation getter, so the effect is
        /// seen there: false before -> true after. Already frozen = the transition is invisible,
        /// and the reply says `verified: false` with why, rather than claiming it.
        /// </summary>
        JSONNode CmdResetPhysics(SuperController sc, JSONNode args)
        {
            int frames = DefaultResetFrames;
            if (args["frames"] != null && args["frames"].Value != "")
            {
                if (!int.TryParse(args["frames"].Value, out frames) || frames < 1 || frames > MaxResetFrames)
                    return Err("bad_request", "command 'reset_physics': 'frames' must be 1-"
                        + MaxResetFrames + " (default " + DefaultResetFrames + ")");
            }
            bool frozenBefore = sc.freezeAnimation;
            sc.ResetSimulation(frames, "vam-mcp reset_physics", false);
            var content = new JSONClass();
            content["frames"].AsInt = frames;
            if (frozenBefore)
            {
                content["verified"].AsBool = false;
                content["note"] = "animation was already frozen, so VaM's freezeAnimation could not "
                    + "show the hold taking effect; the call was made";
                return Ok(content);
            }
            if (!sc.freezeAnimation)
                return Err("readback_mismatch",
                    "command 'reset_physics': VaM's freezeAnimation did not rise -- the hold did not take");
            content["verified"].AsBool = true;
            content["resumes"] = "on its own after " + frames + " frames";
            return Ok(content);
        }

        /// <summary>P1-7 (b): VaM's ToggleShowHiddenAtoms -- called only when the state differs
        /// (a toggle sent to reach a state it is already in would flip it the wrong way), then read
        /// back. `on` is required: a bare toggle's outcome depends on state the caller cannot see.</summary>
        JSONNode CmdShowHidden(SuperController sc, JSONNode args)
        {
            if (args["on"] == null || args["on"].Value == "")
                return Err("bad_request", "command 'show_hidden_atoms': 'on' (true/false) is required");
            bool want = _Truthy(args["on"]);
            if (sc.showHiddenAtoms != want) sc.ToggleShowHiddenAtoms();
            if (sc.showHiddenAtoms != want)
                return Err("readback_mismatch", "command 'show_hidden_atoms': VaM did not change it");
            var content = new JSONClass();
            content["showHiddenAtoms"].AsBool = sc.showHiddenAtoms;
            return Ok(content);
        }

        // G-018. VaM's select-mode state and its click path are PRIVATE (IL, 2026-11-13): the mode in
        // `selectMode`, the spheres in `selectionInstances` (List<SelectTarget>, each named
        // "<atom uid>:<controller name>"), and the click in ProcessSelectDoSelect(List<SelectTarget>).
        // BepInEx code is outside the MVRScript sandbox. Each lookup's literal stays on the SAME line
        // as GetField/GetMethod (source_lint's reflection exemption is line-based).
        const BindingFlags AnyInstance = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public;
        static readonly FieldInfo SelectModeField = typeof(SuperController).GetField("selectMode", AnyInstance);
        static readonly FieldInfo SelectionInstancesField = typeof(SuperController).GetField("selectionInstances", AnyInstance);
        static readonly MethodInfo DoSelectMethod = typeof(SuperController).GetMethod("ProcessSelectDoSelect", AnyInstance);

        //: The enum's name, or null when this VaM build does not have the field.
        internal static string SelectModeName(SuperController sc)
        {
            if (SelectModeField == null || sc == null) return null;
            object v = SelectModeField.GetValue(sc);
            return v == null ? null : v.ToString();
        }

        //: Modes whose spheres are CONTROLLERS (fcMap) and which ProcessSelectDoSelect completes.
        static readonly HashSet<string> ClickableControllerModes =
            new HashSet<string> { "PossessAndAlign", "Unpossess", "Controller" };

        //: Modes VaM completes only when a VR controller GRABS a sphere (ProcessPossess /
        //: ProcessTwoStagePossess, gated on motionControllerLeft/Right); they are not in the click path.
        static readonly HashSet<string> GrabOnlyModes = new HashSet<string> { "Possess", "TwoStagePossess" };

        const int MaxOfferedNames = 20;

        /// <summary>
        /// G-018: answer the select mode VaM is showing, exactly as clicking the sphere on
        /// {atom, controller} does -- VaM's own SelectTarget into VaM's own ProcessSelectDoSelect --
        /// then read the effect back. Wraps VaM's completion rather than replicating it (house rule):
        /// PossessAndAlign's HeadPossess, rig alignment and mode change are all VaM's.
        /// </summary>
        JSONNode CmdSelectTarget(SuperController sc, JSONNode args)
        {
            string mode = SelectModeName(sc);
            if (mode == null || SelectionInstancesField == null || DoSelectMethod == null)
                return Err("precondition_failed", "command 'select_target': this VaM build does not expose its select "
                    + "mode (selectMode / selectionInstances / ProcessSelectDoSelect not found)");
            if (mode == "Off")
                return Err("precondition_failed", "command 'select_target': no select mode is active -- something (a "
                    + "plugin, or VaM's own UI) has to start one first; vam_core_get_state shows selectMode");
            if (GrabOnlyModes.Contains(mode))
                return Err("precondition_failed", "command 'select_target': VaM completes a " + mode + " pick only "
                    + "when a VR controller GRABS the sphere; there is no click path to answer it");
            if (!ClickableControllerModes.Contains(mode))
                return Err("precondition_failed", "command 'select_target': the " + mode + " select mode is not "
                    + "supported (its spheres are not controllers)");

            string uid = args["atom"].Value;
            Atom atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "command 'select_target': no atom '" + uid + "'");
            string ctrl = args["controller"].Value;
            FreeControllerV3 fc = ResolveController(atom, ctrl);
            if (fc == null)
                return Err("not_found", "command 'select_target': atom '" + uid + "' has no controller '" + ctrl + "'");

            // VaM's own key: the CONTROLLER's containingAtom uid (IL, every SelectMode* builder).
            Atom owner = fc.containingAtom != null ? fc.containingAtom : atom;
            string wanted = (owner.uid ?? "") + ":" + (fc.name ?? "");
            SelectTarget target = null;
            var offered = new List<string>();
            int offeredTotal = 0;
            // List<Transform> in VaM (Cecil, 2026-11-13): each the sphere whose GameObject carries
            // the SelectTarget. Reading the entries AS SelectTarget matched nothing, live -- the first
            // cut's stub had declared the wrong element type. `tr == null` also skips a sphere Unity
            // has already destroyed.
            var instances = SelectionInstancesField.GetValue(sc) as IEnumerable;
            if (instances != null)
            {
                foreach (object o in instances)
                {
                    var tr = o as UnityEngine.Transform;
                    if (tr == null) continue;
                    var st = tr.GetComponent<SelectTarget>();
                    if (st == null) continue;
                    if (target == null && st.selectionName == wanted) target = st;
                    offeredTotal++;
                    if (offered.Count < MaxOfferedNames) offered.Add(st.selectionName ?? "");
                }
            }
            if (target == null)
                return Err("not_found", "command 'select_target': VaM is not offering '" + wanted + "' in its "
                    + mode + " pick (" + offeredTotal + " offered): "
                    + (offered.Count == 0 ? "(none)" : string.Join(", ", offered.ToArray())));

            bool possessedBefore = fc.possessed;
            try
            {
                DoSelectMethod.Invoke(sc, new object[] { new List<SelectTarget> { target } });
            }
            catch (TargetInvocationException e)
            {
                var inner = e.InnerException ?? e;
                string whose = mode == "Controller"
                    ? "the callback of the plugin that started this pick"
                    : "VaM's click handler";
                return Err("indeterminate", "command 'select_target': " + whose + " threw (" + inner.Message
                    + "); the pick may still be up -- vam_core_get_state shows selectMode");
            }
            catch (Exception e)
            {
                // A VaM build whose ProcessSelectDoSelect has another signature: nothing ran.
                return Err("precondition_failed", "command 'select_target': could not call VaM's click "
                    + "handler in this build (" + e.GetType().Name + ": " + e.Message + ")");
            }

            var content = new JSONClass();
            content["atom"] = owner.uid ?? "";
            content["controller"] = fc.name ?? "";
            content["modeBefore"] = mode;
            content["modeAfter"] = SelectModeName(sc) ?? "";
            content["possessedBefore"].AsBool = possessedBefore;
            content["possessed"].AsBool = fc.possessed;
            if (mode == "PossessAndAlign" && !fc.possessed)
                return Err("readback_mismatch", "command 'select_target': VaM took the pick but '" + wanted
                    + "' is not possessed");
            if (mode == "Unpossess" && fc.possessed)
                return Err("readback_mismatch", "command 'select_target': VaM took the pick but '" + wanted
                    + "' is still possessed (VaM releases only what it possessed itself; a plugin's "
                    + "possession is the plugin's to release)");
            if (mode == "Controller")
            {
                // The result goes to whatever callback STARTED the pick (a plugin's), which owns it.
                content["verified"].AsBool = false;
                content["note"] = "a Controller pick is delivered to the callback that started it; read "
                    + "its effect from that plugin";
            }
            else content["verified"].AsBool = true;
            return Ok(content);
        }

        JSONNode CmdSetParent(SuperController sc, JSONNode args)
        {
            string uid = args["atom"].Value;
            Atom atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "command 'set_parent': no atom '" + uid + "'");
            string parentUid = args["parent"].Value ?? "";
            Atom parent = null;
            if (parentUid.Length > 0)
            {
                parent = sc.GetAtomByUid(parentUid);
                if (parent == null) return Err("not_found", "command 'set_parent': no atom '" + parentUid + "'");
                if (ReferenceEquals(parent, atom)) return Err("bad_request", "command 'set_parent': an atom cannot parent itself");
            }
            atom.SetParentAtom(parent);
            if (!ReferenceEquals(atom.parentAtom, parent))
                return Err("readback_mismatch", "command 'set_parent': VaM did not apply the parent");
            var content = new JSONClass();
            content["atom"] = uid;
            content["parent"] = parent != null ? (parent.uid ?? "") : "";
            return Ok(content);
        }
    }
}
