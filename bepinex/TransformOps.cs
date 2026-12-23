// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Controller transform -- the pose primitive.
//
// Read or move ANY controller on an atom (hand, hip, knee, chest, head, and the `control` root), not
// just the atom origin. A FreeControllerV3's Transform is NOT a JSONStorable param, so
// get_param/set_param cannot reach it at all.
//
//   A DIRECT WRITE DOES NOT NECESSARILY HOLD. A controller whose positionState/rotationState is not
//   free (ParentLink / PhysicsLink / Comply / Lock / Following) is DRIVEN every frame by VaM, which
//   overwrites a poke almost immediately. A synchronous set-then-return would report success for a
//   move that has already been undone -- a success flag describing nothing. So the write is a
//   COROUTINE: set, let VaM's link/physics sync run, then RE-READ and report the drift.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // The states no link, physics or follow target drives. "On" can be placed. "Off" counts here
        // as not driven, but a write to an Off controller (a knee or elbow by default) is ignored:
        // TransformCo says so in its note, and `freeToMove` does not. Everything else is driven by
        // something (a link, physics, a follow target) and will fight a direct write.
        static bool IsFreeState(string s) { return s == "On" || s == "Off"; }

        // How far the controller may end up from the requested point and still count as "held". Chosen
        // to sit above float/physics settling noise but well below any real override, which yanks the
        // controller back to its driver's position -- typically centimetres to metres, not millimetres.
        const float TransformHeldToleranceM = 0.02f;

        // Frames to let VaM's link/physics sync run before re-reading. Two: one is not always
        // enough for a joint rebuild to assert itself.
        const int TransformSettleFrames = 2;

        FreeControllerV3 ResolveController(Atom atom, string ctrl)
        {
            if (atom == null) return null;
            if (string.IsNullOrEmpty(ctrl)) return atom.mainController;
            var all = atom.freeControllers;
            if (all == null) return null;
            // VaM names controllers "headControl", "lHandControl", ... Accept both the bare name and the
            // suffixed one, so an agent can say "lHand" or "lHandControl" and be right either way.
            for (int i = 0; i < all.Length; i++)
            {
                if (all[i] == null) continue;
                if (all[i].name == ctrl || all[i].name == ctrl + "Control") return all[i];
            }
            return null;
        }

        static JSONNode Vec3Node(Vector3 v)
        {
            var o = new JSONClass();
            o["x"].AsFloat = v.x;
            o["y"].AsFloat = v.y;
            o["z"].AsFloat = v.z;
            return o;
        }

        // Parse {x,y,z}. False when the node is absent or has no x, so "not supplied" stays
        // distinguishable from "supplied as zero". y and z are NOT checked: a missing one reads as 0.
        // The hub's schema requires all three, so a partial vector is refused before it gets here.
        static bool TryVec3(JSONNode n, out Vector3 v)
        {
            v = new Vector3();
            if (n == null) return false;
            if (n["x"] == null || n["x"].Value == "") return false;
            v.x = n["x"].AsFloat;
            v.y = n["y"].AsFloat;
            v.z = n["z"].AsFloat;
            return true;
        }

        // Names every controller on an atom, so an agent can DISCOVER what it may move rather than
        // guessing VaM's naming convention and getting item_missing until it stumbles on the right one.
        JSONNode ListControllers(Atom atom)
        {
            var arr = new JSONArray();
            var all = atom.freeControllers;
            if (all != null)
            {
                for (int i = 0; i < all.Length; i++)
                    if (all[i] != null) arr.Add(new JSONData(all[i].name));
            }
            return arr;
        }

        JSONNode TransformOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string atomUid = args["atom"].Value;
            if (string.IsNullOrEmpty(atomUid)) return Err("internal", "requires an 'atom'");
            var atom = sc.GetAtomByUid(atomUid);
            if (atom == null) return Err("item_missing", "no atom '" + atomUid + "'");

            string ctrl = args["controller"].Value;
            var fc = ResolveController(atom, ctrl);
            if (fc == null)
            {
                // An actionable failure: say what IS available rather than only what was wrong.
                var e = Err("item_missing", "no controller '" + ctrl + "' on atom '" + atomUid + "'");
                ((JSONClass)e)["available"] = ListControllers(atom);
                return e;
            }

            Vector3 pos, rot, dpos, drot;
            bool sp = TryVec3(args["position"], out pos);
            bool sr = TryVec3(args["rotation"], out rot);
            bool sdp = TryVec3(args["deltaPosition"], out dpos);
            bool sdr = TryVec3(args["deltaRotation"], out drot);

            // ABSENT and PRESENT-BUT-MALFORMED ARE DIFFERENT QUESTIONS. `TryVec3` reports only "did
            // it parse", so a vector supplied in the WRONG SHAPE would look identical to one that
            // was never supplied -- and when no vector parses, the op falls into its READ branch
            // below and answers ok=true with the current position. A caller would read "success"
            // plus a position and conclude the move happened. `TryVec3` reads x/y/z KEYS, so a
            // LIST is the shape that fails.
            //
            // The hub checks the published schema before it sends a call, so this is the second
            // check: it keeps the op honest for a frame that did not come through that check.
            string badVec = null;
            if (!sp && HasNode(args["position"])) badVec = "position";
            else if (!sr && HasNode(args["rotation"])) badVec = "rotation";
            else if (!sdp && HasNode(args["deltaPosition"])) badVec = "deltaPosition";
            else if (!sdr && HasNode(args["deltaRotation"])) badVec = "deltaRotation";
            if (badVec != null)
                return Err("bad_request",
                    "'" + badVec + "' was supplied but is not a vector. Expected an "
                    + "OBJECT with numeric x, y and z -- e.g. {\"x\":0,\"y\":0,\"z\":-0.05}. A list "
                    + "or a string is not accepted, and is refused rather than ignored: returning "
                    + "success for a move that never happened is worse than failing.");

            // WHICH FRAME IS THE DELTA IN? On a rotated body a world-space delta does not mean what
            // an anatomical instruction means: on a Person at rot (70,180,180) (face-down, 180 yaw)
            // a WORLD +Y "raise the feet" drives the legs BACKWARD over the spine -- a
            // hyperextension no hip can reach -- and the 180 yaw mirrors left/right, so "spread
            // apart" pulls each leg across the other. The result is a pose physics fights every
            // frame.
            //
            // THREE NAMED FRAMES, because the ambiguity IS the problem -- a boolean would only move
            // the guessing. `world` is the DEFAULT.
            //  * world      -- +Y is up in the scene.
            //  * atom       -- the PERSON's own frame (their main controller). This is what an
            //                  anatomical instruction means: "up" is their head, "right" is their
            //                  right, whatever way they are lying.
            //  * controller -- the controller's own frame, for "push it along the way it points".
            string deltaSpace = args["deltaSpace"].Value;
            if (string.IsNullOrEmpty(deltaSpace)) deltaSpace = "world";
            deltaSpace = deltaSpace.ToLowerInvariant();
            if (deltaSpace != "world" && deltaSpace != "atom" && deltaSpace != "controller")
                return Err("bad_request",
                    "deltaSpace must be 'world', 'atom' or 'controller' (got '"
                    + deltaSpace + "').");

            // Resolved HERE, before the coroutine, so a missing atom controller is a precise
            // synchronous error rather than a silent fallback to world inside a yield.
            Transform frame = null;
            if (deltaSpace == "controller") frame = fc.transform;
            else if (deltaSpace == "atom")
            {
                if (atom.mainController == null)
                    return Err("bad_request",
                        "deltaSpace='atom' needs the atom's main controller, and '"
                        + atomUid + "' has none. Use 'controller' or 'world'.");
                frame = atom.mainController.transform;
            }
            if (frame != null)
            {
                // Only the POSITION delta is re-framed. A rotation delta is added to the controller's
                // world Euler angles (TransformCo), whatever deltaSpace says.
                if (sdp) dpos = frame.TransformDirection(dpos);
            }

            // READ: no target supplied. Synchronous -- nothing has to settle.
            if (!sp && !sr && !sdp && !sdr)
            {
                var t = fc.transform;
                var content = new JSONClass();
                content["atom"] = atomUid;
                content["controller"] = fc.name;
                content["position"] = Vec3Node(t.position);
                content["rotation"] = Vec3Node(t.rotation.eulerAngles);
                content["positionState"] = fc.currentPositionState.ToString();
                content["rotationState"] = fc.currentRotationState.ToString();
                // Surfaced on the READ so an agent can find out a move will not hold BEFORE attempting
                // it, rather than by attempting it and reading the drift. Off reads true here
                // although a write to it is ignored: read positionState with it.
                content["freeToMove"].AsBool = IsFreeState(fc.currentPositionState.ToString());
                // Whether VaM has this controller POSSESSED, and what it is LINKED to -- the
                // two that tell "a pose load ended the possession" from "it only cut the link".
                // `linkTo` is the same "atom:rigidbody" form link_controller reads back; "" = none.
                content["possessed"].AsBool = fc.possessed;
                content["linkTo"] = LinkTargetName(fc.linkToRB);
                return Ok(content);
            }

            // A revert's guards, checked BEFORE the coroutine, so a refused revert moves
            // nothing (UndoOps.cs).
            bool undoGuarded = UndoGuarded(args);
            if (undoGuarded)
            {
                JSONNode refusal = UndoTransformRefusal(args, atom, fc);
                if (refusal != null) return refusal;
            }
            bool undoRecord = _Truthy(args["undoRecord"]);

            // WRITE: multi-frame by necessity. See the header -- a synchronous set would report a
            // success that a driven controller has already undone.
            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try
            {
                started = StartCoroutine(TransformCo(reply, atom, fc, sp, pos, sr, rot,
                                                    sdp, dpos, sdr, drot, deltaSpace,
                                                    undoRecord, undoGuarded));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] transform coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        // C#5: no `yield return` inside a try that has a CATCH, so this is try/FINALLY only. Everything
        // fallible is resolved in TransformOp above.
        IEnumerator TransformCo(AsyncReply reply, Atom atom, FreeControllerV3 fc,
                                bool sp, Vector3 pos, bool sr, Vector3 rot,
                                bool sdp, Vector3 dpos, bool sdr, Vector3 drot,
                                string deltaSpace, bool undoRecord, bool undoGuarded)
        {
            try
            {
                var t = fc.transform;
                // Capture the driving states BEFORE the write: they are the explanation for a move that
                // does not hold, and reading them afterwards could show a state VaM changed in reaction.
                string pstate = fc.currentPositionState.ToString();
                string rstate = fc.currentRotationState.ToString();
                Vector3 before = t.position;
                // The ABSOLUTE pose this write replaces (even for a delta), and the epochs it is
                // made under -- taken before the write, as the before-value is.
                Vector3 rotBefore = t.rotation.eulerAngles;
                string sceneEpoch = UndoSceneEpoch();
                string atomEpoch = UndoAtomEpoch(atom);
                // What MOVES is the body part this controller drives, not the target handle --
                // and under a physics freeze only the handle moves. Measured so the reply can say so.
                Rigidbody body = fc.followWhenOffRB;
                Vector3 bodyBefore = body != null ? body.position : Vector3.zero;

                Vector3 targetPos = sp ? pos : t.position;
                if (sdp) targetPos += dpos;
                Vector3 targetEuler = sr ? rot : t.rotation.eulerAngles;
                if (sdr) targetEuler += drot;

                t.position = targetPos;
                t.rotation = Quaternion.Euler(targetEuler);

                for (int i = 0; i < TransformSettleFrames; i++) yield return new WaitForEndOfFrame();

                // VERIFY BY EFFECT. Not "did the assignment throw" but "is the controller still where
                // we put it, after VaM had frames to disagree".
                float drift = Vector3.Distance(t.position, targetPos);
                bool held = drift < TransformHeldToleranceM;
                bool triedToMove = sp || sdp;
                // Read AFTER the settle frames: a freeze that started mid-move still means the body
                // did not follow. IL: true for freezePhysics, the scene's temp freeze and grab-freeze.
                bool frozen = atom.isPhysicsFrozen;

                var content = new JSONClass();
                content["atom"] = atom.uid;
                content["controller"] = fc.name;
                content["requested"] = Vec3Node(targetPos);
                content["achieved"] = Vec3Node(t.position);
                content["rotation"] = Vec3Node(t.rotation.eulerAngles);
                content["driftFromTargetM"].AsFloat = drift;
                content["physicsFrozen"].AsBool = frozen;
                // Under a freeze NO field may claim an effect: `held` would describe a handle while
                // the body sat still (held:true, achievedFraction:1, body unmoved). CHECKED, like
                // `held`: a handle its link or state yanks back was not stored either.
                if (frozen) content["targetStored"].AsBool = held;
                else content["held"].AsBool = held;
                float movedM = Vector3.Distance(before, t.position);
                content["movedFromM"].AsFloat = movedM;
                if (body != null)
                    content["bodyMovedM"].AsFloat = Vector3.Distance(bodyBefore, body.position);

                // HOW MUCH OF THE COMMAND SURVIVED. `held` and drift describe where the controller
                // ENDED UP; this describes how much of what was asked for actually happened, and the
                // two come apart badly on a sprung controller. Measured live: the SAME commanded
                // 0.05m achieved 100% on the root (held=true) and 10% on a controller whose hold
                // spring cancels incremental moves, so a caller could not tell "it moved" from "it
                // barely moved" without this.
                float commandedM = Vector3.Distance(before, targetPos);
                content["commandedM"].AsFloat = commandedM;
                if (commandedM > 1e-4f)
                {
                    float frac = movedM / commandedM;
                    content[frozen ? "targetAchievedFraction" : "achievedFraction"].AsFloat = frac;
                    // Warned rather than merely reported: a number a caller has to compute is a
                    // number a caller will not compute. The threshold is deliberately generous --
                    // this is meant to catch "barely moved at all", not to police physics settling.
                    if (frac < 0.5f && !frozen)
                        content["shortfallWarning"] =
                            "only " + Mathf.RoundToInt(frac * 100f) + "% of the commanded "
                            + commandedM.ToString("F3") + "m was achieved. This controller is "
                            + "resisting an incremental move (a hold spring cancels them, and a "
                            + "physics-driven target also moves as you approach). Drive the ROOT or "
                            + "an animation instead of nudging this controller repeatedly.";
                }
                content["positionState"] = pstate;
                content["rotationState"] = rstate;
                content["deltaSpace"] = deltaSpace;
                if (undoRecord) AddUndoPose(content, before, rotBefore, sceneEpoch, atomEpoch);
                if (undoGuarded) MarkUndoGuarded(content);
                if (deltaSpace != "world" && sdp)
                    // The WORLD vector the local offset became. Without it a caller cannot tell a
                    // reframe that worked from one that silently did nothing.
                    content["deltaPositionWorld"] = Vec3Node(dpos);

                // An ACTIONABLE failure, not merely a described one: tell the caller what to do instead.
                // Without this an agent sees held=false and has no next move except to retry the same
                // call, which will fail identically forever.
                if (frozen && held)
                    content["note"] = "PHYSICS IS FROZEN on '" + atom.uid + "': only the TARGET was "
                        + "stored. The body has not moved (bodyMovedM) and will move toward the target "
                        + "once the atom is unfrozen -- check it then with vam_core_watch mode 'hold' or "
                        + "vam_core_list_body_parts, not from this reply.";
                else if (triedToMove && pstate == "Off")
                    // NAMED SEPARATELY because it is the DEFAULT on knee and elbow controllers: the
                    // write is simply ignored (the reply can still read as if it worked), and the
                    // CAUSE is invisible. This note is given whatever `held` says (a frozen atom whose
                    // target held gets the freeze note instead). "Off" reads like a fault when it is
                    // the shipped configuration of an IK HINT.
                    content["note"] = "positionState=Off -- this controller is an IK HINT, not a "
                        + "free controller, and writes to it are ignored. Knee and elbow "
                        + "controllers are Off BY DEFAULT. Set positionState=On first if you really "
                        + "mean to drive it directly; otherwise pose the parent limb instead.";
                else if (triedToMove && !IsFreeState(pstate) && !held)
                    content["note"] = "positionState=" + pstate + " DROVE the controller back (drift "
                        + drift.ToString("F3") + "m). A direct move does not hold on a linked/locked "
                        + "controller -- move the LINK TARGET instead, or set the state to On first.";
                else if (triedToMove && !IsFreeState(pstate))
                    content["note"] = "positionState=" + pstate + " is not free; the move held this "
                        + "frame but physics or the link may still override it later.";
                else if (!held)
                    content["note"] = "the controller did not stay where it was put (drift "
                        + drift.ToString("F3") + "m) despite a free positionState; something else in "
                        + "the scene is driving it.";
                // A freeze AND a target that did not stick: say both, the cause first-class.
                if (frozen && !held)
                    content["note"] = "PHYSICS IS FROZEN on '" + atom.uid + "' AND the target did "
                        + "not stick, so nothing was stored: " + content["note"].Value;

                reply.Send(Ok(content));
            }
            finally
            {
                reply.Send(Err("internal", "ended without producing a result"));
            }
        }

        // ---- link a controller to a TARGET rigidbody ----------------------------------------------

        // Wraps VaM's own link setters in the order its UI uses them. IL facts this leans on:
        // - SetLinkToAtom(uid) silently ignores a uid GetAtomByUid cannot find -- "" included;
        // - SetLinkToRigidbodyObject(name) is SetLinkToRigidbody(linkToAtomUID + ":" + name), and does
        //   nothing while that private field is unset;
        // - SetLinkToRigidbody(full) = RigidbodyNameToRigidbody(full); a miss leaves linkToRB null
        //   while the state setters still flip -- a link that reads as made and does nothing.
        // So every refusal happens BEFORE the first setter, unlink goes through SetLinkToRigidbody("")
        // (which clears a scene-restored link too), and success is what VaM reads back.
        JSONNode LinkControllerOp(JSONNode args)
        {
            string atomUid = args["atom"].Value;
            var sc = SuperController.singleton;
            Atom atom = sc != null ? sc.GetAtomByUid(atomUid) : null;
            if (atom == null) return Err("not_found", "no atom '" + atomUid + "'");
            FreeControllerV3 fc = ResolveController(atom, args["controller"].Value);
            if (fc == null)
                return Err("not_found", "no controller '" + args["controller"].Value
                    + "' on '" + atomUid + "'");

            // VaM's UI, get_param/set_param and scene save read the registered
            // positionState/rotationState CHOOSERS, not the field SetPositionStateFromString writes.
            // Init registers them only while stateCanBeModified, and VaM's own state setter does
            // nothing when it is false -- so a controller without them is one VaM keeps fixed.
            JSONStorableStringChooser pj = fc.GetStringChooserJSONParam("positionState");
            JSONStorableStringChooser rj = fc.GetStringChooserJSONParam("rotationState");
            if (StateIsFixed(fc))
                return Err("bad_request", "VaM does not let " + fc.name
                    + "'s state change (stateCanBeModified is false), so it cannot be linked");

            // Write only what the mode is about, as VaM's own link UI does. lookat
            // touches rotation only; unlink resets only a LINK state, so an Off knee or a Comply
            // hand stays as it was.
            string curPs = fc.currentPositionState.ToString();
            string curRs = fc.currentRotationState.ToString();
            string mode = args["mode"].Value;
            string ps, rs;
            bool unlink = false;
            switch (mode)
            {
                case "parent": ps = "ParentLink"; rs = "ParentLink"; break;
                case "physics": ps = "PhysicsLink"; rs = "PhysicsLink"; break;
                case "lookat": ps = curPs; rs = "LookAt"; break;
                case "unlink":
                    ps = NeedsTarget(curPs) ? "On" : curPs;
                    rs = NeedsTarget(curRs) ? "On" : curRs;
                    unlink = true;
                    break;
                default:
                    return Err("bad_request", "unknown mode '" + mode
                        + "' (parent | physics | lookat | unlink)");
            }
            if (args["positionState"].Value != "") ps = args["positionState"].Value;
            if (args["rotationState"].Value != "") rs = args["rotationState"].Value;
            if (!KnownState(ps, PositionStateNames))
                return Err("bad_request", "positionState '" + ps + "' is not VaM's; "
                    + "VaM's are " + string.Join(", ", PositionStateNames));
            if (!KnownState(rs, RotationStateNames))
                return Err("bad_request", "rotationState '" + rs + "' is not VaM's; "
                    + "VaM's are " + string.Join(", ", RotationStateNames));

            string to = args["to"].Value;
            if (unlink)
            {
                if (to != "")
                    return Err("bad_request", "unlink takes no 'to'");
                if (NeedsTarget(ps) || NeedsTarget(rs))
                    return Err("bad_request", "unlink cannot set " + ps + "/" + rs
                        + " -- those states need a link target");
                fc.SetLinkToRigidbody("");
                ApplyControllerStates(fc, ps, rs);
                return LinkReadBack(atomUid, fc, pj, rj, null, "", ps, rs);
            }
            // A joint whose states are all non-link drives nothing.
            if (!NeedsTarget(ps) && !NeedsTarget(rs))
                return Err("bad_request", ps + "/" + rs + " would link "
                    + "nothing -- at least one state must be ParentLink, PhysicsLink or LookAt");

            if (to == "")
                return Err("bad_request", "mode '" + mode
                    + "' needs 'to' = 'Atom:rigidbody'");
            int colon = to.IndexOf(':');
            string toAtom = colon < 0 ? to : to.Substring(0, colon);
            string toRb = colon < 0 ? "" : to.Substring(colon + 1);
            if (sc.GetAtomByUid(toAtom) == null)
                return Err("not_found", toAtom == "[CameraRig]"
                    ? "[CameraRig] is not an atom -- VR-tracker coupling needs "
                      + "SelectLinkToRigidbody(Rigidbody), which this tool does not do"
                    : "no target atom '" + toAtom + "'");
            var names = new JSONArray();
            foreach (string n in sc.GetRigidbodyNamesInAtom(toAtom)) names.Add(n);
            var detail = new JSONClass();
            detail["rigidbodies"] = names;
            if (toRb == "")
                return Err("bad_request", "'to' needs a rigidbody: '" + toAtom
                    + ":<rigidbody>', one of content.rigidbodies", detail);
            Rigidbody body = sc.RigidbodyNameToRigidbody(to);
            if (body == null)
                return Err("not_found", "no rigidbody '" + toRb + "' on '" + toAtom
                    + "' (see content.rigidbodies). Nothing was changed.", detail);
            // The body it drives, AND its own kinematic rigidbody -- VaM lists that as
            // linkable (Atom.walkAndGetComponents: an rb whose GameObject carries the controller),
            // and a controller parented to its own child never moves.
            if (body == fc.followWhenOffRB || body.gameObject.GetComponent<FreeControllerV3>() == fc)
                return Err("bad_request", "'" + to + "' is " + fc.name
                    + "'s own body; a controller cannot link to itself");

            fc.SetLinkToAtom(toAtom);
            fc.SetLinkToRigidbodyObject(toRb);
            ApplyControllerStates(fc, ps, rs);
            return LinkReadBack(atomUid, fc, pj, rj, body, toAtom, ps, rs);
        }

        // A controller whose state VaM keeps fixed: its own state setter does nothing while
        // stateCanBeModified is false, and Init registers the state choosers only when it is true.
        // Shared by every op that writes a controller state (link_controller, pose_apply).
        static bool StateIsFixed(FreeControllerV3 fc)
        {
            return !fc.stateCanBeModified
                || fc.GetStringChooserJSONParam("positionState") == null
                || fc.GetStringChooserJSONParam("rotationState") == null;
        }

        // THE way to write a controller state. VaM's string setters ALWAYS
        // sync (a chooser's .val would skip an unchanged value) but write only the field, while
        // VaM's UI, get_param/set_param and scene save read the CHOOSER -- left stale, a saved
        // scene keeps the old state. So each setter is followed by chooser.valNoCallback = what
        // the field now holds: the pair of writes VaM's own chooser path makes. "" = leave as is.
        // Callers check StateIsFixed first.
        static void ApplyControllerStates(FreeControllerV3 fc, string ps, string rs)
        {
            if (ps != "")
            {
                fc.SetPositionStateFromString(ps);
                fc.GetStringChooserJSONParam("positionState").valNoCallback =
                    fc.currentPositionState.ToString();
            }
            if (rs != "")
            {
                fc.SetRotationStateFromString(rs);
                fc.GetStringChooserJSONParam("rotationState").valNoCallback =
                    fc.currentRotationState.ToString();
            }
        }

        /// <summary>A link target as "atom:rigidbody" -- the atom whose linkableRigidbodies
        /// hold it (VaM's own rbMap key) -- or the bare rigidbody name if no atom owns it, or
        /// "" for no link.</summary>
        static string LinkTargetName(Rigidbody rb)
        {
            if (rb == null) return "";
            var sc = SuperController.singleton;
            if (sc != null)
            {
                foreach (Atom a in sc.GetAtoms())
                {
                    if (a == null || a.linkableRigidbodies == null) continue;
                    foreach (Rigidbody r in a.linkableRigidbodies)
                        if (ReferenceEquals(r, rb)) return a.uid + ":" + rb.name;
                }
            }
            return rb.name ?? "";
        }

        static bool NeedsTarget(string state)
        {
            return state == "ParentLink" || state == "PhysicsLink" || state == "LookAt";
        }

        // The reply is built from VaM's objects; the atom and the atom part of `linkTo` are the
        // request's own, already resolved.
        JSONNode LinkReadBack(string atomUid, FreeControllerV3 fc, JSONStorableStringChooser pj,
                              JSONStorableStringChooser rj, Rigidbody wanted, string toAtom,
                              string ps, string rs)
        {
            var content = new JSONClass();
            content["atom"] = atomUid;
            content["controller"] = fc.name;
            string gotPs = fc.currentPositionState.ToString();   // VaM enums: never null
            string gotRs = fc.currentRotationState.ToString();
            content["positionState"] = gotPs;
            content["rotationState"] = gotRs;
            content["linkTo"] = fc.linkToRB == null ? ""
                : (fc.linkToRB == wanted ? toAtom + ":" + fc.linkToRB.name : fc.linkToRB.name);
            if (fc.linkToRB != wanted || gotPs != ps || gotRs != rs
                || pj.val != gotPs || rj.val != gotRs)
                return Err("provider_error", "VaM did not take the link as asked "
                    + "(wanted " + (wanted == null ? "no target" : toAtom + ":" + wanted.name)
                    + ", " + ps + "/" + rs + "); content is what VaM reports", content);
            return Ok(content);
        }
    }
}
