// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp P3-14: atom lifecycle -- add / enable / hide.
//
// The gap this closes: `remove_atom` shipped without `add_atom`, an asymmetry that left P3-10
// (lighting), P3-05 (look presets) and P3-08 (outcome tools) all depending on a capability that did
// not exist anywhere in the repo, named only in a paragraph inside P1-17.
//
// WRAPS VaM'S OWN AddAtomByType, which RETURNS AN IEnumerator -- it is VaM's own coroutine, and the
// only correct thing to do is run it and wait. Reimplementing atom construction would mean
// re-deriving prefab instantiation, uid registration and scene attachment, which is exactly the
// never-reimplement rule's worst case.
//
// AND THE ATOM IS NOT THERE WHEN THAT COROUTINE RETURNS. Ported from the sibling: after the inner
// coroutine completes, VaM still needs frames before GetAtomByUid resolves. So the op polls to a
// deadline and reports the atom it can actually SEE -- never a uid it merely asked for.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // How long to wait for a newly-added atom to appear. Generous: a Person is heavy and a slow
        // machine or a loaded scene takes real time. Expiring means "it never arrived", which is a
        // reportable failure -- not a reason to claim success on the uid we requested.
        const float AtomAppearTimeoutSec = 20f;
        // B3 (live 2026-11-16): after add_atom places the controller, the atom's BODY travels from
        // VaM's spawn point over the next physics steps (a Cube's 'object' rigidbody was 0.66 m short
        // at the first read, there ~0.3 s later). set_parent attaches a child under the parent's
        // `childAtomContainer` (or its own transform when it has none; IL of Atom.set_parentAtom),
        // so a child parented in that window rides the travel. A positioned add waits, capped,
        // until THAT point moves slower than BodyStillSpeed (metres per SIMULATED second) for
        // BodyStillFrames physics-stepping frames running. Simulated time, because a paused or
        // slowed simulation must not read as still (the lesson PoseOps.SettleCo already records):
        // a frame with no physics step neither counts nor resets the run.
        // The settle cap plus the appear cap must stay well under the hub's SLOW deadline (30 s in
        // errors.py): a hub timeout on add_atom leaves the atom made, and a retry would add another.
        const float BodySettleTimeoutSec = 3f;
        const float BodyStillSpeed = 0.02f;
        const int BodyStillFrames = 5;

        // Cap on the type list returned with a bad-type error. Enough to be useful, bounded so a
        // failure cannot blow the response budget.
        const int MaxAtomTypesListed = 60;

        JSONNode AtomTypeList()
        {
            var arr = new JSONArray();
            var sc = SuperController.singleton;
            if (sc == null) return arr;
            int n = 0;
            var banks = new Atom[][] { sc.atomPrefabs, sc.indirectAtomPrefabs };
            for (int b = 0; b < banks.Length; b++)
            {
                var bank = banks[b];
                if (bank == null) continue;
                for (int i = 0; i < bank.Length && n < MaxAtomTypesListed; i++)
                {
                    if (bank[i] == null || string.IsNullOrEmpty(bank[i].type)) continue;
                    arr.Add(new JSONData(bank[i].type));
                    n++;
                }
            }
            return arr;
        }

        // A uid VaM is not already using. VaM will not create a second atom under an existing uid, so
        // without this an "add" silently resolves to the atom that was already there -- which would
        // report success while having created nothing.
        string UniqueAtomUid(string desired)
        {
            var sc = SuperController.singleton;
            string uid = desired;
            int k = 2;
            while (sc.GetAtomByUid(uid) != null)
            {
                uid = desired + "#" + k;
                k++;
                if (k > 999) break;   // pathological; let the add fail loudly rather than spin
            }
            return uid;
        }

        JSONNode AddAtomOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string type = args["type"].Value;
            if (string.IsNullOrEmpty(type)) return Err("internal", "requires a 'type'");

            string desired = args["id"].Value;
            if (string.IsNullOrEmpty(desired)) desired = type;
            string uid = UniqueAtomUid(desired);

            Vector3 pos;
            bool hasPos = TryVec3(args["position"], out pos);

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try { started = StartCoroutine(AddAtomCo(reply, type, desired, uid, hasPos, pos)); }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] add_atom coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        // What set_parent attaches a child to (IL of Atom.set_parentAtom): the atom's
        // childAtomContainer, or the atom's own transform when it has none.
        static Transform AttachPoint(Atom atom)
        {
            return atom.childAtomContainer != null ? atom.childAtomContainer : atom.transform;
        }

        // C#5: try/FINALLY only around the yields; the fallible setup is done in AddAtomOp.
        IEnumerator AddAtomCo(AsyncReply reply, string type, string desired, string uid,
                              bool hasPos, Vector3 pos)
        {
            try
            {
                var sc = SuperController.singleton;
                IEnumerator inner = null;
                string startErr = null;
                // VaM throws here for an unknown type on some builds and silently no-ops on others,
                // so BOTH paths have to be handled: catch, and then also verify by effect below.
                try { inner = sc.AddAtomByType(type, uid, false, false, false); }
                catch (Exception ex) { startErr = ex.Message; }

                if (inner != null) yield return StartCoroutine(inner);

                // The atom is NOT necessarily present when the inner coroutine returns. Poll.
                Atom atom = null;
                float t0 = Time.realtimeSinceStartup;
                while (Time.realtimeSinceStartup - t0 < AtomAppearTimeoutSec)
                {
                    atom = sc.GetAtomByUid(uid);
                    if (atom != null) break;
                    yield return new WaitForEndOfFrame();
                }

                if (atom == null)
                {
                    // Actionable: the overwhelmingly likely cause is a bad type, so say so and list
                    // what IS available rather than leaving an agent to guess type strings blind.
                    var e = Err("item_missing",
                        "atom '" + uid + "' of type '" + type + "' never appeared"
                        + (startErr != null ? " (" + startErr + ")" : "")
                        + ". The type is probably not valid -- see availableTypes.");
                    ((JSONClass)e)["availableTypes"] = AtomTypeList();
                    ((JSONClass)e)["timeoutSec"].AsFloat = AtomAppearTimeoutSec;
                    reply.Send(e);
                    yield break;
                }

                var content = new JSONClass();
                content["created"] = uid;
                content["requestedId"] = desired;
                // Surfaced because it is NOT always what was asked for: VaM cannot host two atoms on
                // one uid, so a collision is resolved by suffixing. An agent that assumed its
                // requested id would address the new atom would then be talking to the OLD one.
                content["idWasAdjusted"].AsBool = uid != desired;
                content["type"] = atom.type;
                content["on"].AsBool = atom.on;
                content["hidden"].AsBool = atom.hidden;

                if (hasPos)
                {
                    if (atom.mainController != null)
                    {
                        try
                        {
                            atom.mainController.transform.position = pos;
                            content["positioned"].AsBool = true;
                            content["position"] = Vec3Node(atom.mainController.transform.position);
                        }
                        catch (Exception ex)
                        {
                            content["positioned"].AsBool = false;
                            content["positionError"] = ex.Message;
                        }
                        {
                            // Waited OUTSIDE the try: no yield inside a try that has a catch.
                            // (Also after a failed placement: waiting is harmless there.)
                            // Without it, anything parented to the new atom straight away rides
                            // its body's travel from the spawn point (B3).
                            float s0 = Time.realtimeSinceStartup;
                            Transform point = AttachPoint(atom);
                            bool settled = point == null;
                            bool paused = false;
                            bool gone = false;
                            if (!settled)
                            {
                                // No free first sample: the first end-of-frame wait after a resume
                                // completes in the SAME frame, so simulated time has not advanced and
                                // that sample is skipped like a paused one below.
                                Vector3 last = point.position;
                                float lastSim = Time.time;
                                int still = 0;
                                while (Time.realtimeSinceStartup - s0 < BodySettleTimeoutSec)
                                {
                                    yield return new WaitForEndOfFrame();
                                    // Removed meanwhile (final review 2026-11-18): say so now,
                                    // rather than sample a dead (or pooled) point until the cap.
                                    if (point == null
                                        || !ReferenceEquals(sc.GetAtomByUid(atom.uid), atom))
                                    {
                                        gone = true;
                                        break;
                                    }
                                    float sim = Time.time;
                                    paused = !sc.autoSimulation || sim <= lastSim;
                                    if (paused) continue;  // no physics step: neither still nor moving
                                    Vector3 now = point.position;
                                    float speed = (now - last).magnitude / (sim - lastSim);
                                    last = now;
                                    lastSim = sim;
                                    still = speed < BodyStillSpeed ? still + 1 : 0;
                                    if (still >= BodyStillFrames)
                                    {
                                        settled = true;
                                        break;
                                    }
                                }
                            }
                            content["settled"].AsBool = settled;
                            content["settleSec"].AsFloat = Time.realtimeSinceStartup - s0;
                            if (gone)
                                content["settleNote"] = "the atom was removed while its body was "
                                    + "settling";
                            else if (!settled)
                                content["settleNote"] = paused
                                    ? "physics is paused, so the atom's body has not moved yet: it "
                                      + "will travel to its place when physics resumes, and anything "
                                      + "attached to it now (set_parent, a link) will move with it"
                                    : "the atom's body was still moving after "
                                      + BodySettleTimeoutSec + " s: something attached to it now "
                                      + "(set_parent, a link) may move with it";
                        }
                    }
                    else
                    {
                        // Said out loud rather than silently ignored: some atom types have no main
                        // controller, and a caller who asked for a position deserves to know it did
                        // not happen.
                        content["positioned"].AsBool = false;
                        content["positionError"] = "atom type '" + atom.type
                            + "' has no mainController, so it cannot be positioned this way";
                    }
                }
                reply.Send(Ok(content));
            }
            finally
            {
                reply.Send(Err("internal", "ended without producing a result"));
            }
        }

        // WHAT `hidden` ACTUALLY DOES -- measured live 2026-07-26 and then grounded in IL, because the
        // measurement contradicted the obvious reading of the name. Hiding a Cube left it fully in
        // frame (2.7% of pixels still differing from a baseline whose noise floor was 0.0004%). The
        // IL says why: Atom.set_hidden -> SyncHidden -> SuperController.SyncHiddenAtoms, which only
        // rebuilds hiddenAtomUIDs / visibleAtomUIDs / sortedAtomUIDs -- UID LISTS behind VaM's atom
        // SELECTOR. It is not a renderer toggle at all.
        //   `hidden` = does it appear in VaM's atom list.
        //   `on`     = does it exist in the scene, and therefore whether it draws.
        // An agent wanting something to disappear must use `on`, and the tool description says so.
        //
        // Enable/disable and hide/show. Synchronous: these are plain property writes with no
        // construction behind them -- but still READ BACK, because a setter that silently refuses is
        // indistinguishable from one that worked if you only check that it did not throw.
        JSONNode AtomStateOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string uid = args["atom"].Value;
            if (string.IsNullOrEmpty(uid)) return Err("internal", "requires an 'atom'");
            var atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("item_missing", "no atom '" + uid + "'");

            bool wantOn = args["on"] != null && args["on"].Value != "";
            bool wantHidden = args["hidden"] != null && args["hidden"].Value != "";

            if (wantOn)
            {
                try { atom.SetOn(_Truthy(args["on"])); }
                catch (Exception e) { return Err("internal", "SetOn failed: " + e.Message); }
            }
            if (wantHidden)
            {
                try { atom.hidden = _Truthy(args["hidden"]); }
                catch (Exception e) { return Err("internal", "set hidden failed: " + e.Message); }
            }

            var content = new JSONClass();
            content["atom"] = uid;
            content["on"].AsBool = atom.on;          // read back, not echoed
            content["hidden"].AsBool = atom.hidden;
            if (wantOn && atom.on != _Truthy(args["on"]))
                content["note"] = "'on' did not take: VaM reports " + (atom.on ? "true" : "false")
                    + ". Something in the scene is holding this atom's state.";
            if (wantHidden && atom.hidden != _Truthy(args["hidden"]))
                content["note"] = "'hidden' did not take: VaM reports "
                    + (atom.hidden ? "true" : "false") + ".";
            return Ok(content);
        }

        // ---- P3-33: freeze VaM's animation so a capture is deterministic ----------------------
        //
        // A golden diff needs two captures of an untouched scene to be the SAME. Measured
        // 2026-07-28 they are not: the unchanged-scene diff on a live Person is 0.0286 against a
        // 0.02 tolerance, and a per-pixel breakdown put 100% of that difference on SUBJECT pixels
        // (background mean |diff| 0.0028) -- she breathes, blinks, and her hair sims. No tolerance
        // constant fixes a moving subject.
        //
        // `SuperController.SetFreezeAnimation` is VaM's OWN lever (the Freeze Motion/Sound toggle),
        // so this wraps it rather than trying to still a Person controller by controller. The
        // property is READ BACK because the setter returns void: a refusal and a success are
        // otherwise indistinguishable. Omitting `on` makes this a pure QUERY, so a caller can learn
        // the current state without changing it -- which is what lets a driver restore it.
        JSONNode FreezeOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            bool wantSet = args["on"] != null && args["on"].Value != "";
            bool requested = _Truthy(args["on"]);
            if (wantSet)
            {
                try { sc.SetFreezeAnimation(requested); }
                catch (Exception e) { return Err("internal", "SetFreezeAnimation failed: " + e.Message); }
            }

            // P3-35. `freezeAnimation` is an AGGREGATE, not the flag this op sets. From the real IL:
            //   get_freezeAnimation => _freezeAnimation || _isLoading || _resetSimulation
            //                          || !_autoSimulation
            // Reading it back and reporting "'on' did not take" was WRONG for three runs: the setter
            // had worked, and one of the other three conditions was holding the aggregate on. All
            // three are public properties, so the op can name the actual holder instead of guessing.
            // NOT ALL FOUR ARE READABLE. `_resetSimulation` also holds the aggregate, but
            // `SuperController.resetSimulation` has an INACCESSIBLE getter -- caught by the
            // real-assembly compile tier, which the stub tier had happily accepted because
            // stub_freshness verifies that a member EXISTS, not that we may read it. So this list is
            // the holders we can actually observe, and `holdersComplete` says it is not exhaustive.
            var holders = new JSONClass();
            holders["isLoading"].AsBool = sc.isLoading;
            holders["autoSimulationOff"].AsBool = !sc.autoSimulation;
            // G-037 item 7: what holds autoSimulation off, where VaM lets it be read.
            holders["worldUiActive"].AsBool = sc.worldUIActivated;
            holders["pauseAutoSimulation"].AsBool = sc.pauseAutoSimulation;
            bool held = sc.isLoading || !sc.autoSimulation;

            var content = new JSONClass();
            content["frozen"].AsBool = sc.freezeAnimation;   // the AGGREGATE: is animation frozen
            content["queried"].AsBool = !wantSet;
            content["holders"] = holders;
            // When a holder is set, the aggregate says nothing about this op's own flag -- so say
            // that, rather than letting a caller read `frozen` as a verdict on its own request.
            content["flagMasked"].AsBool = held;
            // An unobservable holder (`resetSimulation`) can still be masking, so a caller must not
            // read an empty `holders` as proof that nothing is.
            content["holdersComplete"].AsBool = false;
            JSONClass paused = PhysicsPausedNode(sc);
            if (paused != null) content["physicsPaused"] = paused;
            if (wantSet && sc.freezeAnimation != requested)
            {
                content["note"] = held
                    ? "the freeze flag was set to " + (requested ? "true" : "false")
                      + ", but animation is still reported frozen because: "
                      + (sc.isLoading ? "isLoading " : "")
                      + (!sc.autoSimulation ? "autoSimulation is off" : "")
                    : "'on' did not take and no OBSERVABLE holder explains it: VaM reports "
                      + (sc.freezeAnimation ? "true" : "false")
                      + ". `resetSimulation` also holds the freeze aggregate but its getter is not "
                      + "publicly readable, so it may be the cause.";
            }
            return Ok(content);
        }

        // ---- P3-05: apply a PRESET via VaM's own PresetManagerControl --------------------------
        //
        // THE FIRST IMPLEMENTATION USED THE WRONG API AND SILENTLY DID NOTHING. `Atom.
        // LoadAppearancePreset(string)` looked ideal -- public, compile-time bound, takes only a
        // path -- but its IL parses the file, takes ["atoms"][0], and restores ONLY if
        // atoms[0]["type"] equals the atom's type. A modern .vap has no "atoms" array at all
        // ({"setUnlistedParamsToDefault","storables":[...]}), so it falls straight through: no
        // exception, no LogError, nothing in the log. It is the LEGACY .vac-era loader, and its
        // Dialog twin browses Saves/<type>/appearance to prove it. Live run 2026-07-29: applied=true,
        // Person unchanged. Six green C# tests missed it because a stub can see the CALL but not
        // VaM's semantics.
        //
        // THE REAL API is the one VaM's own file browser uses. Each PresetManagerControl registers
        // `LoadPresetWithPath` as a JSONStorableActionPresetFilePath (RegisterPresetFilePathAction),
        // taking the .vap path as its argument. That the underlying METHOD is non-public does not
        // matter: the ACTION is public, discoverable by name, and typed. So this is a wrap of VaM's
        // own call with NO reflection -- the caller still chooses a FILE and a named storable, never
        // a method, which is the Tier-0 property that mattered.
        //
        // NEVER the *Dialog() twins: they open a MODAL that never completes over a synchronous
        // bridge call AND survives a scene reload, so the only way out is restarting VaM.
        //
        // KINDS ARE STORABLES NOW, NOT LOADER METHODS. The old vocabulary (appearance/physical/full)
        // came from Atom's three legacy loaders and does not survive the change: there is no
        // "PhysicalPresets" storable -- physical was a FLAG (includePhysical) on the legacy path.
        //
        // EVERY ID BELOW WAS ENUMERATED FROM A LIVE PERSON on 2026-07-29, not guessed. The first
        // draft of this map DID guess, from VaM's naming convention plus three ids seen in saved
        // scenes, and it got one wrong: the plugin store is `PluginPresets`, not the
        // `PluginManagerPresets` that appears in scene JSON (a different storable). Discovery
        // reported all sixteen the Person actually had, including plugin-contributed ones like
        // `HeatUpSkirtSimPreset` -- which is why `storable` accepts an arbitrary id and why omitting
        // `path` lists them: no fixed map can cover storables a third-party plugin adds.
        static string PresetStorableForKind(string kind)
        {
            switch (kind)
            {
                // All live-confirmed on a Person (2026-07-29).
                case "appearance": return "AppearancePresets";
                case "general":
                case "full": return "Preset";
                case "plugin": return "PluginPresets";
                case "pose": return "PosePresets";
                case "clothing": return "ClothingPresets";
                case "hair": return "HairPresets";
                case "skin": return "SkinPresets";
                case "morph": return "MorphPresets";
                case "animation": return "AnimationPresets";
                case "breastphysics": return "FemaleBreastPhysicsPresets";
                case "glutephysics": return "FemaleGlutePhysicsPresets";
                default: return null;
            }
        }

        /// <summary>Refusal audit (owner, 2026-11-18; inventory #11): a file-path action runs
        /// with its path checked like a url param -- a file inside the VaM install or a package
        /// address, never a web address or a file elsewhere. It used to be refused outright, which
        /// left a plugin's own file action ("load animation from file") with no route at all:
        /// apply_preset and load_scene call only VaM's LoadPresetWithPath and LoadSceneWithPath.
        /// The callback returns void, so `invoked` says VaM took the call, not what it did.</summary>
        JSONNode InvokeFilePathAction(JSONNode args, JSONStorable storable, string action,
                                      string kind, JSONClass content)
        {
            string path = args["value"] != null ? args["value"].Value : "";
            if (string.IsNullOrEmpty(path))
                return Err("bad_request",
                    "'" + action + "' takes a file path: pass it as 'value' (a file "
                    + "in the VaM install, e.g. Saves/..., or a package address).", content);
            // VaM's OWN scene loader (not a plugin's action) replaces the scene. Through here it would
            // skip load_scene's preview, its undo checkpoint and its missing-file check -- unsaved
            // work lost with no copy -- so it points at load_scene, which does the same thing with
            // that protection (review of phase 1; D-053: the refusal names the route).
            string storableId = args["storable"] != null ? args["storable"].Value : "";
            bool vamOwn = !storableId.StartsWith("plugin#", StringComparison.Ordinal);
            if (kind == "sceneFilePath" && vamOwn
                && (action == "LoadScene" || action == "MergeLoadScene"))
                return Err("bad_request",
                    "VaM's own '" + action + "' replaces the open scene; use "
                    + "vam_core_load_scene" + (action == "MergeLoadScene" ? " with merge:true" : "")
                    + ", which previews it and checkpoints the open scene first so it can be "
                    + "undone. Nothing was invoked.", content);
            string scopeError = UrlScopeError(path, true);
            if (scopeError != null)
                return Err("bad_request", scopeError + ". Nothing was invoked.",
                    content);
            try
            {
                if (kind == "sceneFilePath")
                {
                    var scene = storable.GetSceneFilePathAction(action);
                    if (scene == null || scene.actionCallback == null)
                        return Err("provider_error", "'" + action
                            + "' has no callback bound; VaM did not finish wiring it.", content);
                    scene.actionCallback(path);
                }
                else
                {
                    var preset = storable.GetPresetFilePathAction(action);
                    if (preset == null || preset.actionCallback == null)
                        return Err("provider_error", "'" + action
                            + "' has no callback bound; VaM did not finish wiring it.", content);
                    preset.actionCallback(path);
                }
            }
            catch (Exception e)
            {
                return Err("provider_error",
                    "VaM threw calling '" + action + "': " + e.Message, content);
            }
            content["invoked"].AsBool = true;
            content["path"] = path;
            return Ok(content);
        }

        // ---- P3-15: invoke a NATIVE action on a storable ----------------------------------------
        //
        // VaM HAS FIVE ACTION REGISTRIES, NOT ONE. P1-17's design note said "JSONStorable.IsAction /
        // CallAction", which covers exactly one of them; probing the type before building (the
        // lesson P3-05 paid for) found `RegisterAction`, `RegisterStringChooserAction`,
        // `RegisterAudioClipAction`, `RegisterSceneFilePathAction` and `RegisterPresetFilePathAction`,
        // each with its own Is*/Get*Names/Call pair. A tool built on the first alone would have
        // reported "no such action" for names that plainly exist in VaM's own UI.
        //
        // AUDIO CLIP actions PLAY SOUND, and since P1-13 (a) they are invoked -- see
        // InvokeAudioClipAction for why that is now within the rules (D-029/D-038) and how the
        // operator's block still refuses them by registry KIND.
        //
        // FILE-PATH actions (scene and preset) take a PATH, a content read. They run with the path
        // checked like a url param (InvokeFilePathAction): inside the VaM install or a package
        // address. They used to be refused, which left a plugin's own file actions with no route
        // (refusal audit, 2026-11-18).
        //
        // AMBIGUITY IS REFUSED. A storable may register the same NAME in more than one registry, and
        // there is no defensible way to pick; guessing would mean a caller asking for one thing and
        // silently getting another.
        /// <summary>
        /// P1-13 (a): play a clip through one of VaM's AUDIO-CLIP actions (an AudioSource's PlayNow,
        /// PlayNext, ... or a plugin's own).
        ///
        /// WITHIN THE RULES, WHICH CHANGED. This used to be refused at every level under "no audio
        /// may ever be audible". D-029 replaced that rule (it is about OUTPUT STATE; playing at the
        /// level the user chose is allowed), and D-048 routes output state to its own tool, so
        /// playing a clip is an ordinary control with no operator switch (the D-038 refusal by
        /// registry KIND is gone).
        ///
        /// VaM's OWN CALL: JSONStorable has no CallAudioClipAction (probe), so it is
        /// GetAudioClipAction(name).actionCallback(clip) -- the ONE reviewed call site source_lint
        /// allows (audio_info stays read-only by the same lint). The clip is resolved by uid from
        /// the scene's library (URLAudioClipManager) or VaM's built-in one
        /// (EmbeddedAudioClipManager); a uid in both is ambiguous and refused, not guessed.
        ///
        /// WHAT `invoked` DOES NOT PROMISE: the callback returns void, so this says VaM accepted the
        /// clip, not that sound came out. audio_info reports what a source is playing.
        /// </summary>
        JSONNode InvokeAudioClipAction(JSONNode args, JSONStorable storable, string action,
            JSONClass content)
        {
            string clipId = args["value"].Value;
            if (string.IsNullOrEmpty(clipId))
                return Err("bad_request",
                    "'" + action + "' plays a clip -- pass its uid as 'value'. "
                    + "vam_core_audio_info lists the scene's clips and VaM's built-in ones.", content);

            NamedAudioClip fromScene = URLAudioClipManager.singleton != null
                ? URLAudioClipManager.singleton.GetClip(clipId) : null;
            NamedAudioClip builtIn = EmbeddedAudioClipManager.singleton != null
                ? EmbeddedAudioClipManager.singleton.GetClip(clipId) : null;
            if (fromScene != null && builtIn != null)
                return Err("bad_request",
                    "clip '" + clipId + "' is in both the scene's library and VaM's "
                    + "built-in one, so which to play is ambiguous. Refusing rather than guessing.",
                    content);
            NamedAudioClip clip = fromScene ?? builtIn;
            if (clip == null)
                return Err("not_found",
                    "no clip '" + clipId + "' in the scene's library or VaM's built-in "
                    + "one. vam_core_audio_info lists them.", content);

            JSONStorableActionAudioClip act = storable.GetAudioClipAction(action);
            if (act == null || act.actionCallback == null)
                return Err("provider_error",
                    "'" + action + "' has no callback bound; VaM did not finish wiring "
                    + "this storable.", content);
            try
            {
                act.actionCallback(clip);
            }
            catch (Exception e)
            {
                return Err("provider_error", "VaM threw while playing: " + e.Message,
                           content);
            }
            content["kind"] = "audioClip";
            content["clip"] = clip.uid ?? clipId;
            content["clipSource"] = fromScene != null ? "scene" : "embedded";
            content["invoked"].AsBool = true;
            content["invokedMeans"] =
                "VaM accepted the clip; the call returns nothing, so this is not proof sound came out. "
                + "vam_core_audio_info reports what each source is playing.";
            return Ok(content);
        }

        static void CollectActionKinds(JSONStorable st, string name, JSONArray into)
        {
            if (st.IsAction(name)) into.Add(new JSONData("action"));
            if (st.IsStringChooserAction(name)) into.Add(new JSONData("stringChooser"));
            if (st.IsAudioClipAction(name)) into.Add(new JSONData("audioClip"));
            if (st.IsSceneFilePathAction(name)) into.Add(new JSONData("sceneFilePath"));
            if (st.IsPresetFilePathAction(name)) into.Add(new JSONData("presetFilePath"));
        }

        // Host resolution is `ResolveAtom` (VamMcpBridge.cs) -- the SAME scope-aware resolver
        // get_param/set_param/describe_atom already use (P1-26), reused rather than re-derived. The
        // old direct `sc.GetAtomByUid(uid)` here could never reach a SESSION- or SCENE-scope plugin's
        // host: a session plugin's manager atom has an EMPTY uid, so no uid string can ever name it,
        // which meant `ui tree` could report `prefer.action` for a session plugin's button and this op
        // had no way to take that route. `scope` closes that gap.
        JSONNode InvokeActionOp(JSONNode args)
        {
            string aerr;
            var atom = ResolveAtom(args, out aerr);
            if (atom == null) return Err("not_found", aerr);
            string storableId = args["storable"].Value;
            if (string.IsNullOrEmpty(storableId))
                return Err("bad_request", "'storable' is required");

            var storable = atom.GetStorableByID(storableId);
            if (storable == null)
            {
                var e = new JSONClass();
                e["atom"] = atom.uid;
                e["storable"] = storableId;
                e["storables"] = StringsToArray(atom.GetStorableIDs());
                return Err("not_found",
                    "atom '" + atom.uid + "' has no storable '" + storableId
                    + "'.", e);
            }

            var content = new JSONClass();
            content["atom"] = atom.uid;
            content["storable"] = storableId;

            // DISCOVERY MODE. Omitting `action` lists what this storable can do, per registry, so a
            // caller never has to guess a name -- and so the refused registries are VISIBLE rather
            // than silently absent.
            string action = args["action"].Value;
            if (string.IsNullOrEmpty(action))
            {
                content["actions"] = StringsToArray(storable.GetActionNames());
                content["stringChooserActions"] =
                    StringsToArray(storable.GetStringChooserActionNames());
                content["audioClipActions"] = StringsToArray(storable.GetAudioClipActionNames());
                content["sceneFilePathActions"] =
                    StringsToArray(storable.GetSceneFilePathActionNames());
                content["presetFilePathActions"] =
                    StringsToArray(storable.GetPresetFilePathActionNames());
                content["discoveryMeans"] =
                    "'actions' take no argument; 'stringChooserActions' take 'value'. audioClip "
                    + "actions take 'value' = a clip uid (vam_core_audio_info lists the scene's and "
                    + "VaM's built-in clips) and PLAY it. sceneFilePath and presetFilePath actions "
                    + "take 'value' = a file in the VaM install or a package address.";
                return Ok(content);
            }

            content["action"] = action;
            var kinds = new JSONArray();
            CollectActionKinds(storable, action, kinds);
            content["kinds"] = kinds;

            if (kinds.Count == 0)
            {
                content["actions"] = StringsToArray(storable.GetActionNames());
                content["stringChooserActions"] =
                    StringsToArray(storable.GetStringChooserActionNames());
                return Err("not_found",
                    "storable '" + storableId + "' has no action '" + action
                    + "'. Omit 'action' to list every action it does have.", content);
            }
            if (kinds.Count > 1)
                return Err("bad_request",
                    "'" + action + "' is registered in MORE THAN ONE action registry "
                    + "on '" + storableId + "', so which one to call is ambiguous. Refusing rather "
                    + "than guessing.", content);

            string kind = kinds[0].Value;
            if (kind == "audioClip") return InvokeAudioClipAction(args, storable, action, content);
            if (kind == "sceneFilePath" || kind == "presetFilePath")
                return InvokeFilePathAction(args, storable, action, kind, content);

            // A value supplied to a no-arg action, or omitted from one that needs it, is a caller
            // error either way -- and silently ignoring the extra value is how a caller comes to
            // believe it was applied.
            JSONNode valueNode = args["value"];
            bool hasValue = valueNode != null && !string.IsNullOrEmpty(valueNode.Value);
            if (kind == "action")
            {
                if (hasValue)
                    return Err("bad_request",
                        "'" + action + "' takes NO argument, but 'value' was given.",
                        content);
                try { storable.CallAction(action); }
                catch (Exception e)
                {
                    return Err("provider_error",
                        "VaM threw calling '" + action + "': " + e.Message, content);
                }
            }
            else if (kind == "stringChooser")
            {
                if (!hasValue)
                    return Err("bad_request",
                        "'" + action + "' is a string-chooser action and requires "
                        + "'value'.", content);
                content["value"] = valueNode.Value;
                try { storable.CallStringChooserAction(action, valueNode.Value); }
                catch (Exception e)
                {
                    return Err("provider_error",
                        "VaM threw calling '" + action + "': " + e.Message, content);
                }
            }
            else
            {
                // Unreachable today -- every kind CollectActionKinds can produce is handled above.
                // It exists because the alternative was an `else` that assumed stringChooser: if a
                // refusal above were ever removed, an AUDIO action would have fallen into that
                // branch and been played through the wrong registry. A new VaM registry should
                // land here and be refused, not guessed at.
                return Err("bad_request",
                    "'" + action + "' has an action kind this op does not handle ("
                    + kind + "). Refusing rather than guessing which registry to call.", content);
            }

            // The Call* methods all return void, so this reports that the action RAN, never what it
            // achieved. Same honesty rule as apply_preset and wear_item: the caller verifies the
            // EFFECT with a read, and the tool says which read to do.
            content["invoked"].AsBool = true;
            content["invokedMeans"] =
                "VaM ran the action. It returns void, so this is NOT evidence of what it did -- "
                + "verify the EFFECT (read the param it changes, or look for the file it writes).";
            return Ok(content);
        }

        static JSONArray StringsToArray(List<string> values)
        {
            var arr = new JSONArray();
            if (values == null) return arr;
            for (int i = 0; i < values.Count; i++) arr.Add(new JSONData(values[i]));
            return arr;
        }

        /// <summary>Every storable on the atom that can actually load a preset from a path. This is
        /// the ground truth for the kind map above, and it is what an error reports instead of
        /// leaving a caller to guess.</summary>
        static JSONArray PresetStorables(Atom atom)
        {
            var found = new JSONArray();
            var ids = atom.GetStorableIDs();
            if (ids == null) return found;
            for (int i = 0; i < ids.Count; i++)
            {
                var st = atom.GetStorableByID(ids[i]);
                if (st != null && st.IsPresetFilePathAction("LoadPresetWithPath"))
                    found.Add(new JSONData(ids[i]));
            }
            return found;
        }

        /// <summary>
        /// Does this preset carry ROOT PLACEMENT -- i.e. will applying it MOVE the atom?
        /// </summary>
        /// <remarks>
        /// A CONTRADICTION SETTLED BY MEASUREMENT, not by argument. One project's notes said VaM
        /// PosePresets exclude the root and pose in place; a live session watched a Person JUMP to
        /// the pose's authored world location. Both were reporting honestly, because it is a
        /// property of the individual .vap rather than of the mechanism:
        /// `PresetManager.StoreStorablesInList` skips any storable whose `exclude` flag is set, so
        /// what a preset contains is decided WHEN IT IS SAVED and written into the file.
        ///
        /// MEASURED over this install's corpus: of 3,139 packaged pose presets, 205 (6.5%) carry a
        /// `control` storable with a transform -- and all 5 loose poses saved on the rig do. So
        /// "poses do not move the atom" is true 93.5% of the time and will surprise you the rest.
        ///
        /// The file answers the question BEFORE the apply, which turns "did my Person just
        /// teleport?" into something the reply predicts. Best-effort: unreadable or unparseable
        /// means UNKNOWN, never a confident "no".
        /// </remarks>
        /// <summary>
        /// Is this node actually PRESENT, as opposed to SimpleJSON's lazy-creator placeholder?
        /// </summary>
        /// <remarks>
        /// `node["missing"]` never returns null -- it returns a lazy creator, so a null check passes
        /// for a key that is not there. And a transform in a .vap is an OBJECT
        /// (`{"x":..,"y":..,"z":..}`), whose `.Value` is EMPTY -- so testing `.Value != ""` misses
        /// every real root transform, which is the opposite of what the check is for. A test caught
        /// exactly that. Presence is: a scalar with text, or a container with children.
        /// </remarks>
        static bool HasNode(JSONNode n)
        {
            return n != null && (n.Value != "" || n.Count > 0);
        }

        static void ReportRootPlacement(JSONClass content, string path)
        {
            string raw;
            try { raw = MVR.FileManagement.FileManager.ReadAllText(path); }
            catch (Exception) { content["carriesRootPlacement"] = "unknown"; return; }
            if (string.IsNullOrEmpty(raw)) { content["carriesRootPlacement"] = "unknown"; return; }

            JSONClass node;
            try { node = JSON.Parse(raw) as JSONClass; }
            catch (Exception) { content["carriesRootPlacement"] = "unknown"; return; }
            if (node == null) { content["carriesRootPlacement"] = "unknown"; return; }

            bool carries = false;
            JSONArray stors = node["storables"].AsArray;
            if (stors != null)
            {
                for (int i = 0; i < stors.Count; i++)
                {
                    JSONNode st = stors[i];
                    if (st == null || st["id"].Value != "control") continue;
                    // The ROOT STORABLE ALONE IS NOT ENOUGH -- it is the transform on it that moves
                    // the atom. Checking only for the id would call every preset a mover.
                    if (HasNode(st["position"]) || HasNode(st["rotation"])
                        || HasNode(st["localPosition"]) || HasNode(st["localRotation"]))
                    {
                        carries = true;
                        break;
                    }
                }
            }
            content["carriesRootPlacement"].AsBool = carries;
            if (carries)
                content["rootPlacementWarning"] =
                    "This preset carries ROOT PLACEMENT: applying it MOVES the atom to the location "
                    + "it was authored at. Read the transform first if you need to put it back. "
                    + "(Measured: only ~6.5% of installed pose presets do this, so it is the "
                    + "surprising case rather than the normal one.)";
        }

        /// <summary>
        /// P1-13 (c): `scope:"session"` targets VaM's own SESSION-plugin preset manager,
        /// <c>SuperController.sessionPresetManagerControl</c>. It lives on the session host atom, whose
        /// uid is EMPTY, so no `atom` value can ever reach it through GetAtomByUid -- this field is
        /// the only handle, and it is the same PresetManagerControl class a Person's
        /// AppearancePresets is, so apply/save drive it through the paths they already use.
        ///
        /// Returns false when no scope was given (the caller resolves `atom` as before). Returns true
        /// with either the manager or an error. Contradictions are REFUSED, not resolved one way: an
        /// `atom` beside the scope (P1-26's rule), and a `kind`/`storable`, which name Person
        /// storables that do not exist here -- silently ignoring them would load somewhere other
        /// than where the caller asked.
        /// </summary>
        static bool TryResolveSessionPresetTarget(SuperController sc, JSONNode args, string op,
            out JSONStorable manager, out JSONNode err)
        {
            manager = null;
            err = null;
            string scope = args["scope"].Value;
            if (string.IsNullOrEmpty(scope)) return false;
            if (scope != "session")
            {
                err = Err("bad_request", "unknown scope '" + scope + "'. The only scope is "
                    + "'session' (session-plugin presets); name any other atom with 'atom'.");
                return true;
            }
            if (!string.IsNullOrEmpty(args["atom"].Value))
            {
                err = Err("bad_request", "scope 'session' and 'atom' contradict each other "
                    + "-- give one or the other.");
                return true;
            }
            if (!string.IsNullOrEmpty(args["kind"].Value) || !string.IsNullOrEmpty(args["storable"].Value))
            {
                err = Err("bad_request", "scope 'session' has exactly one session preset "
                    + "manager -- drop 'kind'/'storable', which name a Person's storables.");
                return true;
            }
            manager = sc.sessionPresetManagerControl;
            if (manager == null)
                err = Err("indeterminate", "VaM's session preset manager is not ready yet.");
            return true;
        }

        JSONNode ApplyPresetOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            JSONStorable sessionManager;
            JSONNode scopeErr;
            bool session = TryResolveSessionPresetTarget(sc, args, "apply_preset",
                                                         out sessionManager, out scopeErr);
            if (scopeErr != null) return scopeErr;

            string uid = "";
            Atom atom = null;
            if (!session)
            {
                uid = args["atom"].Value;
                if (string.IsNullOrEmpty(uid))
                    return Err("bad_request", "'atom' is required (or scope 'session')");
                atom = sc.GetAtomByUid(uid);
                if (atom == null) return Err("not_found", "atom not found: " + uid);
            }

            // DISCOVERY MODE. Omitting `path` asks what this atom can load rather than loading
            // anything -- a read, and the honest answer to "which kinds does this atom support".
            string path = args["path"].Value;
            if (string.IsNullOrEmpty(path))
            {
                var probe = new JSONClass();
                if (session)
                {
                    probe["scope"] = "session";
                    var only = new JSONArray();
                    only.Add(new JSONData(sessionManager.storeId ?? ""));
                    probe["presetStorables"] = only;
                    probe["discoveryMeans"] =
                        "VaM's one session-plugin preset manager. Pass 'path' (a session plugin "
                        + "preset .vap) to load it.";
                    return Ok(probe);
                }
                probe["atom"] = uid;
                probe["presetStorables"] = PresetStorables(atom);
                probe["discoveryMeans"] =
                    "Storables on this atom that expose VaM's LoadPresetWithPath action. Pass one as "
                    + "'storable', or a 'kind' that maps to one, together with 'path' to load.";
                return Ok(probe);
            }

            // Default to appearance: the overwhelmingly common case, and the least destructive --
            // the general `Preset` replaces physics and controller state as well as the look.
            string kind = args["kind"].Value;
            if (string.IsNullOrEmpty(kind)) kind = session ? "session" : "appearance";
            kind = kind.ToLowerInvariant();

            // An explicit storable WINS over the kind map, so a caller is never blocked by a
            // convention this code guessed wrong.
            string storableId = session ? (sessionManager.storeId ?? "") : args["storable"].Value;
            if (string.IsNullOrEmpty(storableId)) storableId = PresetStorableForKind(kind);
            if (!session && string.IsNullOrEmpty(storableId))
            {
                var e = new JSONClass();
                e["atom"] = uid;
                e["kind"] = kind;
                e["presetStorables"] = PresetStorables(atom);
                return Err("bad_request",
                    "unknown kind '" + kind + "'. Pass 'storable' explicitly, or use "
                    + "one of appearance/general/full/plugin/pose/clothing/hair/skin/morph. "
                    + "'presetStorables' lists what this atom actually has.", e);
            }

            var content = new JSONClass();
            if (session) content["scope"] = "session";
            else content["atom"] = uid;
            content["path"] = path;
            content["kind"] = kind;
            content["storable"] = storableId;

            var storable = session ? sessionManager : atom.GetStorableByID(storableId);
            if (storable == null)
            {
                content["presetStorables"] = PresetStorables(atom);
                return Err("not_found",
                    "atom '" + uid + "' has no storable '" + storableId
                    + "'. See 'presetStorables' for the ones that can load a preset.", content);
            }

            // MERGE vs REPLACE is VaM's own distinction and it is the caller's to make: a merge
            // overlays the preset onto the current state instead of replacing it.
            // P3-40. The most consequential of the five: merge-vs-replace decides whether a preset
            // OVERLAYS the Person or replaces them, and AsBool read "0"/"no" as TRUE -- so a caller
            // asking for a replace could have got a merge.
            bool merge = _TruthyOr(args["merge"], false);
            string actionName = merge ? "MergeLoadPresetWithPath" : "LoadPresetWithPath";
            content["action"] = actionName;

            if (!storable.IsPresetFilePathAction(actionName))
            {
                content["presetFilePathActions"] = StringsToArray(storable.GetPresetFilePathActionNames());
                if (atom != null) content["presetStorables"] = PresetStorables(atom);
                return Err("bad_request",
                    "storable '" + storableId + "' has no '" + actionName
                    + "' action, so it cannot load a preset from a path.", content);
            }
            var action = storable.GetPresetFilePathAction(actionName);
            if (action == null || action.actionCallback == null)
                return Err("provider_error",
                    "'" + actionName + "' on '" + storableId
                    + "' has no callback bound; VaM did not finish wiring this storable.", content);

            try
            {
                action.actionCallback(path);
            }
            catch (Exception e)
            {
                return Err("provider_error", "VaM refused the preset: " + e.Message, content);
            }

            // WHAT THIS DOES AND DOES NOT PROMISE. The callback returns void, so a successful call
            // is NOT evidence the preset rendered -- the same trap wear_item fell into twice, and
            // the one the legacy loader hid behind for a whole iteration. The honest report says
            // the call was accepted and names the observable that settles it.
            // Reported AFTER the apply but read from the FILE, so it describes what the caller just
            // did rather than a guess about what VaM decided.
            ReportRootPlacement(content, path);
            content["applied"].AsBool = true;
            content["appliedMeans"] =
                "VaM accepted the preset path; it does NOT confirm the preset rendered. A preset "
                + "loads over several frames -- verify with a screenshot, and LIGHT THE SCENE "
                + "first: an unlit Person renders as a black silhouette that looks like a failed "
                + "load but is not.";
            return Ok(content);
        }

        // ---- P3-42: save_look -- STORE a preset (the other half of apply_preset) ------------------
        //
        // `apply_preset` loads; nothing stored. A look an agent assembled -- morphs, skin, clothing,
        // hair -- lived only until the scene changed.
        //
        // THE MODAL TRAP, CONFIRMED IN IL RATHER THAN INHERITED AS FOLKLORE. The sibling warned that
        // "StorePresetWithScreenshot" opens a modal that never completes over a synchronous invoke.
        // Reading Assembly-CSharp settles exactly WHY and what to call instead:
        //   PresetManagerControl.StorePreset()              -> pm.StorePreset(true, FALSE)
        //   PresetManagerControl.StorePresetWithScreenshot() -> pm.StorePreset(true, TRUE)
        // and inside PresetManager.StorePreset(bool, bool) the SECOND argument is the only thing
        // guarding a call to SuperController.DoSaveScreenshot -- VaM's "aim head and press select"
        // modal. So the two entry points differ by one boolean, and only one of them is safe here.
        //
        // WHAT WE ACTUALLY DRIVE is the registered JSONStorableString "StorePresetWithName". Setting
        // it runs VaM's own SyncStorePresetWithName, which sets the preset name and then calls the
        // MODAL-FREE StorePreset(). One assignment does name-then-store through VaM's own code --
        // no name/store race of our own invention, and no reimplementation of preset serialisation.
        //
        // THE CALLER NEVER NAMES A DIRECTORY, and that is a security property rather than a
        // convenience. VaM itself tells us where presets for this atom + kind live: the storable's
        // "loadPresetWithPathUrl" JSONStorableUrl is constructed with `pm.GetStoreFolderPath(true)`
        // as its suggestedPath and `pm.storeName + "_"` as its fileRemovePrefix (both public, both
        // read straight off VaM). So the whole path is VaM's except the leaf NAME, which is
        // sanitised. A tool that took a path would need its own scope apparatus and would let a
        // caller drop a .vap anywhere; this one cannot express that.
        const string StoreByNameParam = "StorePresetWithName";

        // THE URL PARAM THAT IS ACTUALLY REGISTERED, and getting this wrong cost a live run.
        //
        // PresetManagerControl.Init CONSTRUCTS two JSONStorableUrls that both carry
        // `pm.GetStoreFolderPath(true)` as their suggestedPath: `loadPresetWithPathUrl` and
        // `presetBrowsePath`. The first is handed to a JSONStorableActionPresetFilePath and is
        // NEVER passed to `JSONStorable.RegisterUrl` -- so `GetUrlJSONParam` cannot see it, and
        // save_look refused every real Person with "not a preset manager". Only `presetBrowsePath`
        // is registered (`RegisterUrl`, IL-confirmed), and the live game agrees: a real
        // AppearancePresets storable reports exactly ONE url param, this one.
        //
        // CONSTRUCTED IS NOT REGISTERED. The IL read was right about the VALUE and wrong about the
        // REACHABILITY, and only running it against VaM could tell those apart.
        const string PresetPathUrlParam = "presetBrowsePath";

        // G-040 finding 6: the preset panel's include toggles (PresetManagerControl.Init, IL).
        const string IncludePhysicalParam = "includePhysical";
        const string IncludeAppearanceParam = "includeAppearance";

        static void ReportIncludeFlags(JSONStorable storable, JSONClass content)
        {
            JSONStorableBool app = storable.GetBoolJSONParam(IncludeAppearanceParam);
            JSONStorableBool phys = storable.GetBoolJSONParam(IncludePhysicalParam);
            if (app != null) content["includeAppearance"].AsBool = app.val;
            if (phys != null) content["includePhysical"].AsBool = phys.val;
        }

        // The provenance key. NAMESPACED so it cannot collide with anything VaM or a creator writes.
        const string ProvenanceKey = "vam_mcp";

        /// <summary>Reject a preset name that is anything but a leaf. The caller supplies only this,
        /// so it is the one place a path could be smuggled in.</summary>
        static bool IsSafePresetName(string name)
        {
            if (string.IsNullOrEmpty(name) || name.Length > 64) return false;
            if (name.IndexOf("..", StringComparison.Ordinal) >= 0) return false;
            for (int i = 0; i < name.Length; i++)
            {
                char ch = name[i];
                if (char.IsLetterOrDigit(ch) || ch == '-' || ch == '_' || ch == ' ') continue;
                return false;
            }
            return name.Trim().Length > 0;
        }

        const string ReplacedDir = "Saves/vam_mcp/replaced";

        // Undo overwrite_look's move aside: the old .vap and thumbnail go back, never over a file
        // that is now there (File.Move refuses an existing destination).
        // True when the old .vap is back in its place (or there was none to move).
        static bool PutLookBack(string full, string asideVap, string thumbFull, string asideThumb)
        {
            bool back = asideVap == null;
            try
            {
                if (asideVap != null && File.Exists(asideVap) && !File.Exists(full))
                {
                    File.Move(asideVap, full);
                    back = true;
                }
            }
            catch (Exception) { }
            try
            {
                if (asideThumb != null && thumbFull != null && File.Exists(asideThumb)
                    && !File.Exists(thumbFull))
                    File.Move(asideThumb, thumbFull);
            }
            catch (Exception) { }
            return back;
        }

        // What a failed overwrite says about the old preset: put back, or where it is kept.
        static string OldLookWhere(string asideVap, bool back, JSONClass content)
        {
            if (asideVap == null) return "";
            return back ? " The old preset was put back."
                        : " The old preset could not be put back (a file is in its place) and is "
                          + "kept at " + content["movedAside"].Value + ".";
        }

        // overwrite=true is the `overwrite_look` op, which the hub publishes ONLY through its
        // two-call flow (refusal audit phase 6b, #63): the old .vap and thumbnail are moved to
        // Saves/vam_mcp/replaced/<time>/<their path>, never deleted, and put back on failure.
        JSONNode SaveLookOp(JSONNode args, string requestId, bool overwrite = false)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            // P1-13 (c): scope 'session' stores a SESSION-plugin preset through VaM's own session
            // preset manager -- same modal-free store, same VaM-chosen folder.
            JSONStorable sessionManager;
            JSONNode scopeErr;
            bool session = TryResolveSessionPresetTarget(sc, args, "save_look",
                                                         out sessionManager, out scopeErr);
            if (scopeErr != null) return scopeErr;

            string uid = "";
            Atom atom = null;
            if (!session)
            {
                uid = args["atom"].Value;
                if (string.IsNullOrEmpty(uid))
                    return Err("bad_request", "'atom' is required (or scope 'session')");
                atom = sc.GetAtomByUid(uid);
                if (atom == null) return Err("not_found", "atom not found: " + uid);
            }

            string name = args["name"].Value;
            if (!IsSafePresetName(name))
                return Err("bad_request",
                    "'name' must be 1-64 characters of letters, digits, space, - or _ . "
                    + "It is a preset NAME, not a path -- VaM chooses the directory.");

            // Same kind map as apply_preset, and the same default: appearance is the look.
            string kind = args["kind"].Value;
            if (string.IsNullOrEmpty(kind)) kind = session ? "session" : "appearance";
            kind = kind.ToLowerInvariant();
            string storableId = session ? (sessionManager.storeId ?? "") : args["storable"].Value;
            if (!session && string.IsNullOrEmpty(storableId)) storableId = PresetStorableForKind(kind);
            if (!session && string.IsNullOrEmpty(storableId))
            {
                var e = new JSONClass();
                e["atom"] = uid;
                e["kind"] = kind;
                e["presetStorables"] = PresetStorables(atom);
                return Err("bad_request",
                    "unknown kind '" + kind + "'. Pass 'storable' explicitly, or use one "
                    + "of appearance/general/full/plugin/pose/clothing/hair/skin/morph.", e);
            }

            var content = new JSONClass();
            if (session) content["scope"] = "session";
            else content["atom"] = uid;
            content["kind"] = kind;
            content["storable"] = storableId;
            content["name"] = name;

            var storable = session ? sessionManager : atom.GetStorableByID(storableId);
            if (storable == null)
            {
                content["presetStorables"] = PresetStorables(atom);
                return Err("not_found",
                    "atom '" + uid + "' has no storable '" + storableId
                    + "'. See 'presetStorables' for the ones that manage presets.", content);
            }

            // Where VaM would put it. Read from VaM, never computed here.
            var url = storable.GetUrlJSONParam(PresetPathUrlParam);
            if (url == null || string.IsNullOrEmpty(url.suggestedPath))
            {
                // REPORT WHAT IS ACTUALLY THERE. The first version of this refusal named only the
                // param it wanted, so the live failure said "not a preset manager" about a storable
                // that plainly was one -- and diagnosing it needed a separate probe run. The url
                // params VaM really registered turn that into a one-look answer.
                content["urlParams"] = StringsToArray(storable.GetUrlParamNames());
                return Err("bad_request",
                    "storable '" + storableId + "' exposes no '" + PresetPathUrlParam
                    + "' folder, so this op cannot tell where VaM would put the preset. Refusing "
                    + "rather than guessing a directory to write into. 'urlParams' lists what it "
                    + "does expose.", content);
            }
            string prefix = url.fileRemovePrefix ?? "";
            string relDir = url.suggestedPath.Replace('\\', '/').TrimEnd('/');
            string rel = relDir + "/" + prefix + name + ".vap";
            content["preset"] = rel;

            string full = ResolveUnderVamRoot(rel);
            if (full == null)
                return Err("internal",
                    "VaM's own preset folder resolved outside the install root ("
                    + rel + "); refusing to write.", content);

            // NO OVERWRITE, for the same reason save_scene has none: a look the user built is not
            // ours to replace, and there is no undo. Checked BEFORE the store, so a refusal cannot
            // have already clobbered the file.
            // Checked BEFORE any old preset is moved aside (review of phase 6b, I4).
            var byName = storable.GetStringJSONParam(StoreByNameParam);
            if (byName == null)
                return Err("bad_request",
                    "storable '" + storableId + "' has no '" + StoreByNameParam
                    + "' param. That is VaM's modal-free store; refusing rather than falling back to "
                    + "StorePresetWithScreenshot, which opens a modal that never completes over a "
                    + "bridge call and survives a scene reload.", content);

            // G-040 finding 6 (vamctl live-save-look --physical): VaM's own toggle on the preset
            // panel. IL: PresetManagerControl.Init registers `includePhysical` as a JSONStorableBool,
            // isStorable/isRestorable false -- the user's UI state, so it is put back after the store.
            // Checked here, before anything is moved aside; set just before the store.
            JSONStorableBool physFlag = null;
            bool physWant = false;
            if (Given(args, "includePhysical"))
            {
                if (session || kind != "appearance")
                    return Err("bad_request", "'includePhysical' shapes an APPEARANCE "
                        + "preset (kind appearance, the default); drop it for kind '" + kind + "'",
                        content);
                physFlag = storable.GetBoolJSONParam(IncludePhysicalParam);
                if (physFlag == null)
                    return Err("bad_request", "storable '" + storableId + "' has no '"
                        + IncludePhysicalParam + "' toggle to set; drop includePhysical", content);
                physWant = _Truthy(args["includePhysical"]);
            }

            string oldThumbFull = ResolveUnderVamRoot(ChangeExtensionTo(rel, ".jpg"));
            string asideVap = null, asideThumb = null;
            if (File.Exists(full))
            {
                if (!overwrite)
                    return Err("precondition_failed",
                        "a preset named '" + name + "' already exists at " + rel
                        + " and this op does NOT overwrite. Choose another name, or replace it "
                        + "with vam_core_overwrite_look (two-call; the old preset is kept under "
                        + "Saves/vam_mcp/replaced/).", content);
                string asideRel = ReplacedDir + "/"
                    + DateTime.UtcNow.ToString("yyyyMMdd_HHmmss_fff",
                        System.Globalization.CultureInfo.InvariantCulture) + "/" + rel;
                asideVap = ResolveUnderSaves(asideRel);
                if (asideVap == null)
                    return Err("internal", "the aside folder resolved outside "
                        + "Saves; nothing was changed.", content);
                try
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(asideVap));
                    File.Move(full, asideVap);
                    if (oldThumbFull != null && File.Exists(oldThumbFull))
                    {
                        asideThumb = ChangeExtensionTo(asideVap, ".jpg");
                        File.Move(oldThumbFull, asideThumb);
                    }
                }
                catch (Exception e)
                {
                    PutLookBack(full, asideVap, oldThumbFull, asideThumb);
                    try { Directory.Delete(Path.GetDirectoryName(asideVap), false); }
                    catch (Exception) { }
                    return Err("provider_error", "could not move the old preset "
                        + "aside (" + e.Message + "); nothing was changed.", content);
                }
                content["movedAside"] = asideRel;
            }

            bool physBefore = physFlag != null && physFlag.val;
            if (physFlag != null)
            {
                physFlag.val = physWant;
                // L-09: read back before storing -- a toggle VaM did not take would store a preset
                // other than the one asked for.
                if (physFlag.val != physWant)
                {
                    physFlag.val = physBefore;
                    bool back = PutLookBack(full, asideVap, oldThumbFull, asideThumb);
                    return Err("readback_mismatch", "VaM did not take includePhysical="
                        + (physWant ? "true" : "false") + "; nothing was stored."
                        + OldLookWhere(asideVap, back, content), content);
                }
            }
            // What VaM stores with: the panel's two include toggles as they are at the store.
            if (!session && kind == "appearance") ReportIncludeFlags(storable, content);
            try
            {
                // Setting .val fires VaM's SetStringCallback -> SyncStorePresetWithName -> the
                // modal-free StorePreset(). This IS the store.
                byName.val = name;
            }
            catch (Exception e)
            {
                bool back = PutLookBack(full, asideVap, oldThumbFull, asideThumb);
                return Err("provider_error", "VaM threw while storing: " + e.Message
                           + OldLookWhere(asideVap, back, content), content);
            }
            finally
            {
                if (physFlag != null) physFlag.val = physBefore;   // the user's toggle, back
            }

            // VERIFY BY EFFECT. PresetManager.StorePreset returns a bool that never reaches us --
            // PresetManagerControl swallows it into a UI status line -- so the ONLY honest evidence
            // the preset exists is the file. A store that silently failed (VaM logs "Failed to store
            // preset") would otherwise be reported as a success.
            if (!File.Exists(full))
            {
                bool back = PutLookBack(full, asideVap, oldThumbFull, asideThumb);
                return Err("provider_error",
                    "VaM did not write " + rel + ". The preset was NOT saved -- check "
                    + "VaM's log for 'Failed to store preset' or 'Not all preset parameters set'."
                    + OldLookWhere(asideVap, back, content),
                    content);
            }

            content["bytes"].AsInt = SafeFileLength(full);
            content["provenance"] =
                WriteProvenance(full, session ? "(session)" : uid, name) ? "written" : "unavailable";
            content["provenanceResidual"] =
                "Provenance is a namespaced '" + ProvenanceKey + "' key VaM ignores. RE-SAVING this "
                + "preset from inside VaM DROPS it -- it survives only while this file is the one we "
                + "wrote.";

            // ---- the thumbnail ------------------------------------------------------------------
            //
            // THIS USED TO BE THE CALLER'S JOB, AND A LIVE RUN PROVED THAT CANNOT WORK. The first
            // version returned `thumbnailPath` and told the agent to call `screenshot` with it. But
            // presets live under Custom/Atom/Person/Appearance/ and the screenshot op confines its
            // path to Saves/ -- so the hand-off failed with "screenshot path escapes Saves/" every
            // time. The only ways out were to widen a write scope so a caller-named path could
            // reach Custom/ (weakening a boundary to make this feature look finished) or to write
            // it here. It is written here.
            //
            // THAT IS SAFE PRECISELY BECAUSE THE CALLER CANNOT NAME THE PATH. The directory comes
            // from VaM's own suggestedPath and the leaf is a sanitised preset name, so this writes
            // exactly one file beside the .vap it just created -- the same reasoning that lets the
            // .vap itself be written there.
            //
            // FRAMING REMAINS THE AGENT'S JOB, which was the sound half of the original argument:
            // this captures the CURRENT view rather than composing one, so an agent that wants the
            // crown-headroom, hip-centred, upper-thigh framing the sibling measured sets the camera
            // up first and then calls save_look. Baking one fixed framing in here would duplicate
            // the camera ops and produce a worse picture.
            string thumbRel = ChangeExtensionTo(rel, ".jpg");
            content["thumbnailPath"] = thumbRel;
            if (!_TruthyOr(args["thumbnail"], true))
            {
                content["thumbnail"] = "skipped";
                return Ok(content);
            }
            string thumbFull = ResolveUnderVamRoot(thumbRel);
            if (thumbFull == null)
            {
                content["thumbnail"] = "skipped";
                content["thumbnailError"] = "the thumbnail path resolved outside the install root";
                return Ok(content);
            }

            // 512 square at q90: VaM's own measured preset-thumbnail format, and `Preset_<name>.jpg`
            // beside `Preset_<name>.vap` is the exact pair its browser looks for.
            var extra = new List<KeyValuePair<string, JSONNode>>();
            extra.Add(new KeyValuePair<string, JSONNode>("preset", new JSONData(rel)));
            extra.Add(new KeyValuePair<string, JSONNode>("thumbnailPath", new JSONData(thumbRel)));
            extra.Add(new KeyValuePair<string, JSONNode>("atom", new JSONData(uid)));
            extra.Add(new KeyValuePair<string, JSONNode>("name", new JSONData(name)));
            extra.Add(new KeyValuePair<string, JSONNode>("provenance", content["provenance"]));
            extra.Add(new KeyValuePair<string, JSONNode>(
                "provenanceResidual", content["provenanceResidual"]));
            if (asideVap != null)
                extra.Add(new KeyValuePair<string, JSONNode>("movedAside", content["movedAside"]));
            // G-040 review I1: what VaM stored with, on this reply too.
            foreach (string k in new[] { IncludeAppearanceParam, IncludePhysicalParam })
                if (Given(content, k)) extra.Add(new KeyValuePair<string, JSONNode>(k, content[k]));

            // THE PRESET IS ALREADY SAFE ON DISK. If the capture cannot even be started, that is
            // reported as a thumbnail-less SUCCESS rather than as a failed save -- turning a stored
            // look into an error because its picture failed would be the wrong trade.
            JSONNode started = BeginCapture(requestId, thumbRel, thumbFull, ThumbnailSettleFrames,
                                            false, 1f, 90, true, 512, extra);
            if (started == AsyncPending) return AsyncPending;
            content["thumbnail"] = "failed";
            content["thumbnailError"] = started != null ? started["error"].Value : "capture refused";
            return Ok(content);
        }

        //: Frames to let cloth and hair settle before the thumbnail. Small: save_look is called on a
        //: Person the agent just posed, not one mid-animation, and a long settle would hold the
        //: single capture lane for no gain.
        const int ThumbnailSettleFrames = 4;

        static string ChangeExtensionTo(string rel, string ext)
        {
            int dot = rel.LastIndexOf('.');
            return dot <= 0 ? rel + ext : rel.Substring(0, dot) + ext;
        }

        static int SafeFileLength(string full)
        {
            try { return (int)new FileInfo(full).Length; }
            catch (Exception) { return 0; }
        }

        /// <summary>
        /// Stamp where this preset came from into the .vap VaM just wrote.
        /// </summary>
        /// <remarks>
        /// A preset EXTRACTED from a live scene has no package membership, so nothing in the file
        /// records what it was made from. VaM tolerates and ignores unknown top-level keys (live-
        /// proven in the sibling), so a namespaced block is the cheapest place to keep it.
        ///
        /// BEST EFFORT BY DESIGN, and it returns false rather than throwing: the preset is already
        /// safely on disk at this point, and losing a provenance stamp must never turn a successful
        /// save into a failure. It also never writes a file it could not first parse -- a half-
        /// understood .vap is left exactly as VaM wrote it.
        /// </remarks>
        bool WriteProvenance(string full, string atomUid, string presetName)
        {
            try
            {
                var node = JSON.Parse(File.ReadAllText(full)) as JSONClass;
                if (node == null) return false;
                var prov = new JSONClass();
                prov["tool"] = "vam-mcp";
                prov["savedUtc"] = DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ");
                prov["sourceAtom"] = atomUid;
                prov["presetName"] = presetName;
                var sc = SuperController.singleton;
                string scene = sc != null ? (sc.LoadedSceneName ?? "") : "";
                if (!string.IsNullOrEmpty(scene)) prov["sourceScene"] = scene;
                node[ProvenanceKey] = prov;
                var sb = new System.Text.StringBuilder();
                node.ToString("", sb);
                File.WriteAllText(full, sb.ToString());
                return true;
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] save_look: provenance not written: " + e.Message);
                return false;
            }
        }

    }
}
