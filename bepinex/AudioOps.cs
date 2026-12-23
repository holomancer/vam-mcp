// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// audio_info -- READ audio state. Audio OUTPUT state (mute, unmute, volume, device) changes only
// through vam_core_audio_output, which the user's MCP client gates; this op only inspects.
//
// Inspecting audio was never a risk, and playing a clip is an ordinary control
// (vam_core_invoke_action), so reading audio state is the plain companion to it.
//
// READ-ONLY BY CONSTRUCTION, PROVED THREE WAYS rather than asserted once:
//   1. STRUCTURALLY -- `scripts/source_lint.py` bans VaM's audio MUTATORS across the whole plugin
//      (PlayNow/PlayNext/QueueClip/TestClip/... and assignment to an audio mute/volume), except two
//      reviewed call sites in other files (invoke_action's clip call, audio_import's QueueClip).
//      A future edit that uses one of those in this file fails CI. Bare Stop()/Pause() are not on
//      the list; proof 2 covers them.
//   2. BY EFFECT -- the stub's AudioSourceControl / AudioSource / NamedAudioClip record EVERY
//      mutation, and a test asserts the record is empty after this op runs. Without the recording
//      setters a read-only op and one that plays a clip would look identical offline.
//   3. BY DECLARATION -- the hub publishes it PermissionClass.READ with `writes=False`, so it
//      carries no WriteTarget and cannot enter the mutation gates at all.
//
// DISCOVERY IS VaM'S OWN. `Atom.audioSourceControls` is a public property returning the atom's
// AudioSourceControl[]; SuperController.GetAudioSourceControlNamesInAtom reads exactly that (its IL
// goes straight through the property), so the name/lookup pair is a detour and this is the route.
// Nothing here walks storables guessing which ones make sound.
//
// WHAT IS DELIBERATELY NOT REPORTED: a VaM-level MASTER volume. A literal search of Assembly-CSharp
// for "Master Volume" / "MasterVolume" finds nothing, and `UserPreferences` declares no public
// audio member -- so master volume and mute live at the OS/DEVICE level (the user's own mute and
// disabled devices), outside VaM's API and outside this op. Noted here rather than left as an
// unexplained omission.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections.Generic;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // Bounded so a scene with a large clip library cannot blow the response budget. The report
        // says when it truncated rather than silently returning a prefix.
        const int MaxClipsReported = 200;

        // Params on a PLUGIN storable that count as audio configuration. A KEYWORD HEURISTIC, and
        // named as one: there is no registry of "audio plugins" in VaM, and hardcoding VAMMoan
        // would rot the moment someone uses a different moan plugin -- which is most of them. The
        // list is deliberately about SOUND rather than about one plugin's vocabulary.
        static readonly string[] AudioParamHints = {
            "audio", "voice", "moan", "breath", "volume", "sound", "clip", "pitch", "mute",
        };

        static bool LooksLikeAudioParam(string name)
        {
            if (string.IsNullOrEmpty(name)) return false;
            string lower = name.ToLowerInvariant();
            for (int i = 0; i < AudioParamHints.Length; i++)
                if (lower.IndexOf(AudioParamHints[i], StringComparison.Ordinal) >= 0) return true;
            return false;
        }

        static JSONNode ClipNode(NamedAudioClip clip)
        {
            if (clip == null) return null;
            var c = new JSONClass();
            c["uid"] = clip.uid ?? "";
            c["displayName"] = clip.displayName ?? "";
            c["category"] = clip.category ?? "";
            return c;
        }

        /// <summary>One atom's audio sources, read straight off VaM's own array.</summary>
        JSONArray AudioSources(Atom atom)
        {
            var arr = new JSONArray();
            AudioSourceControl[] controls = atom.audioSourceControls;
            if (controls == null) return arr;
            for (int i = 0; i < controls.Length; i++)
            {
                AudioSourceControl ctl = controls[i];
                if (ctl == null) continue;
                var n = new JSONClass();
                n["name"] = ctl.name ?? "";
                n["volume"] = FloatNode(ctl.volume);
                n["pitch"] = FloatNode(ctl.pitch);
                n["loop"].AsBool = ctl.loop;
                JSONNode playing = ClipNode(ctl.playingClip);
                if (playing != null) n["playingClip"] = playing;
                // The UNITY source underneath carries the two values that decide whether anything
                // is AUDIBLE right now -- mute and isPlaying -- which the VaM wrapper does not
                // expose. Guarded: a control can exist before its source is wired.
                UnityEngine.AudioSource src = ctl.audioSource;
                if (src != null)
                {
                    n["muted"].AsBool = src.mute;
                    n["playing"].AsBool = src.isPlaying;
                    n["sourceVolume"] = FloatNode(src.volume);
                    if (src.clip != null)
                    {
                        n["clipName"] = src.clip.name ?? "";
                        // Where playback is, and how long the clip is. Unity GETTERS (not
                        // params: "unknown param" while playing), so a caller can see a clip
                        // advance by reading twice. Absent without a clip: no reading is not a
                        // reading of 0.
                        n["time"] = FloatNode(src.time);
                        n["clipLength"] = FloatNode(src.clip.length);
                    }
                }
                else
                {
                    n["audioSourceWired"].AsBool = false;
                }
                arr.Add(n);
            }
            return arr;
        }

        /// <summary>
        /// Plugin storables on the atom that carry audio CONFIGURATION -- the VAMMoan-class case.
        /// </summary>
        /// <remarks>
        /// Generic on purpose. A plugin's audio settings are ordinary JSONStorable params, so what
        /// is reported is the params whose NAMES look like sound plus any audio-clip ACTIONS the
        /// storable registers. The action names are LISTED, never invoked: an audio-clip action
        /// plays sound, and playing is `invoke_action`'s job, not this read's.
        /// </remarks>
        static JSONArray AudioPlugins(Atom atom)
        {
            var arr = new JSONArray();
            List<string> ids = atom.GetStorableIDs();
            if (ids == null) return arr;
            for (int i = 0; i < ids.Count; i++)
            {
                string id = ids[i];
                if (id == null || id.IndexOf("plugin#", StringComparison.Ordinal) != 0) continue;
                JSONStorable st = atom.GetStorableByID(id);
                if (st == null) continue;

                var floats = new JSONClass();
                var bools = new JSONClass();
                var strings = new JSONClass();
                CollectAudioParams(st, floats, bools, strings);
                JSONArray clipActions = StringsToArray(st.GetAudioClipActionNames());

                if (floats.Count == 0 && bools.Count == 0 && strings.Count == 0
                    && clipActions.Count == 0) continue;

                var n = new JSONClass();
                n["storable"] = id;
                if (floats.Count > 0) n["floats"] = floats;
                if (bools.Count > 0) n["bools"] = bools;
                if (strings.Count > 0) n["strings"] = strings;
                if (clipActions.Count > 0) n["audioClipActions"] = clipActions;
                arr.Add(n);
            }
            return arr;
        }

        static void CollectAudioParams(JSONStorable st, JSONClass floats, JSONClass bools,
                                       JSONClass strings)
        {
            // Read through the typed JSON params rather than the GetXParamValue convenience calls:
            // those are two more claims about VaM's API for no gain, and these are already the
            // accessors the rest of the plugin uses.
            List<string> names = st.GetFloatParamNames();
            if (names != null)
                for (int i = 0; i < names.Count; i++)
                {
                    if (!LooksLikeAudioParam(names[i])) continue;
                    JSONStorableFloat f = st.GetFloatJSONParam(names[i]);
                    if (f != null) floats[names[i]] = FloatNode(f.val);
                }
            names = st.GetBoolParamNames();
            if (names != null)
                for (int i = 0; i < names.Count; i++)
                {
                    if (!LooksLikeAudioParam(names[i])) continue;
                    JSONStorableBool b = st.GetBoolJSONParam(names[i]);
                    if (b != null) bools[names[i]].AsBool = b.val;
                }
            names = st.GetStringChooserParamNames();
            if (names != null)
                for (int i = 0; i < names.Count; i++)
                    if (LooksLikeAudioParam(names[i]))
                        strings[names[i]] = st.GetStringChooserParamValue(names[i]) ?? "";
        }

        /// <summary>The scene-wide clip library, from VaM's own registry singleton.</summary>
        static JSONNode SceneClips(out bool truncated)
        {
            return ClipLibrary(URLAudioClipManager.singleton, null, out truncated);
        }

        /// <summary>VaM's BUILT-IN clip library (EmbeddedAudioClipManager) -- the clips
        /// that ship with the game. invoke_action's audio branch resolves uids from both libraries
        /// and points callers here, so both have to be reachable. SUMMARISED by default, measured
        /// live: 332 clips in 11 categories cost ~20 KB per call, so the default is the categories
        /// and the real total, and `clipCategory` lists one category's uids.</summary>
        static JSONNode BuiltInClips(string category, out bool truncated)
        {
            var mgr = EmbeddedAudioClipManager.singleton;
            if (!string.IsNullOrEmpty(category)) return ClipLibrary(mgr, category, out truncated);
            JSONNode summary = ClipLibrary(mgr, "", out truncated);
            if (summary["available"].AsBool)
                summary["listWith"] = "pass clipCategory (one of 'categories') to list its uids";
            return summary;
        }

        /// <summary>One library, capped and read-only. `onlyCategory` null = list every clip; ""
        /// = list none (counts only); a name = list that category's clips. clipCount is always
        /// the whole library's total, so a filtered or summarised reply never reads as "few".</summary>
        static JSONNode ClipLibrary(AudioClipManager mgr, string onlyCategory, out bool truncated)
        {
            truncated = false;
            var result = new JSONClass();
            var arr = new JSONArray();
            if (mgr == null)
            {
                result["available"].AsBool = false;
                result["clips"] = arr;
                return result;
            }
            result["available"].AsBool = true;
            var cats = new JSONArray();
            List<string> categories = mgr.GetCategories();
            int total = 0;
            if (categories != null)
            {
                for (int i = 0; i < categories.Count; i++)
                {
                    cats.Add(new JSONData(categories[i] ?? ""));
                    List<NamedAudioClip> clips = mgr.GetCategoryClips(categories[i]);
                    if (clips == null) continue;
                    bool listThis = onlyCategory == null || onlyCategory == (categories[i] ?? "");
                    for (int j = 0; j < clips.Count; j++)
                    {
                        total++;
                        if (!listThis) continue;
                        if (arr.Count >= MaxClipsReported) { truncated = true; continue; }
                        JSONNode c = ClipNode(clips[j]);
                        if (c != null) arr.Add(c);
                    }
                }
            }
            result["categories"] = cats;
            result["clipCount"].AsInt = total;
            result["clips"] = arr;
            return result;
        }

        JSONNode AudioInfoOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string uid = args == null ? null : args["atom"].Value;
            if (string.IsNullOrEmpty(uid))
                return Err("bad_request", "'atom' is required");
            var atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "atom not found: " + uid);

            var content = new JSONClass();
            content["atom"] = uid;
            content["sources"] = AudioSources(atom);
            content["plugins"] = AudioPlugins(atom);

            // Default TRUE: the clip library is what an agent needs to wire a trigger, so the
            // report alone is enough to do it. Opt out for a lean reply.
            bool includeClips = args["includeClips"] == null || args["includeClips"].Value == ""
                ? true
                : _Truthy(args["includeClips"]);
            if (includeClips)
            {
                bool truncated;
                JSONNode clips = SceneClips(out truncated);
                content["sceneClips"] = clips;
                if (truncated)
                    content["sceneClipsTruncated"] =
                        "More than " + MaxClipsReported + " clips exist; 'clipCount' is the real "
                        + "total and 'clips' is a prefix.";
                bool builtInTruncated;
                content["builtInClips"] = BuiltInClips(args["clipCategory"].Value, out builtInTruncated);
                if (builtInTruncated)
                    content["builtInClipsTruncated"] =
                        "More than " + MaxClipsReported + " built-in clips exist; 'clipCount' is "
                        + "the real total and 'clips' is a prefix.";
            }

            content["readOnly"].AsBool = true;
            content["readOnlyMeans"] =
                "NOTHING was played, stopped, muted, unmuted or re-volumed. This op has no write "
                + "path: it calls none of VaM's audio mutators (a lint gate checks this file), and the "
                + "hub publishes it as a READ with no write target.";
            content["pluginsMeans"] =
                "Plugin storables whose param NAMES look like sound (a keyword heuristic, not a "
                + "registry -- VaM has none), plus any audio-clip ACTIONS they register. Those "
                + "action names are listed, never invoked.";
            return Ok(content);
        }
    }
}
