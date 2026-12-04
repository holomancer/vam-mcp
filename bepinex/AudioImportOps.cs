// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Task 13 item 2 (pre-launch spec section 10): audio_import -- put a sound file into the scene's
// clip library so the scene can play it.
//
// THE HUB DOES THE FILE WORK. It copies the user's file into Saves/vam_mcp/audio/ (the write scope)
// and only then sends this op with that Saves/ path. So this op never touches the disk: it hands the
// path to VaM's own library and waits for VaM to load it.
//
// VaM'S OWN ROUTE, MINUS ONE SIDE EFFECT. The Scene Audio panel's file button calls
// URLAudioClipManager.QueueFilePath(path), whose IL is: NormalizeMediaPath(path) (which also moves
// the user's file-browser "last media folder", then calls NormalizePath), write the panel's URL
// field, then QueueClip(path, null, false) -- but only when that panel field exists, so it does
// nothing in a session whose Scene Audio panel was never built. This op calls NormalizePath and
// QueueClip directly: the same clip, no dependence on the panel, the user's browser left alone.
//
// TWO FACTS ABOUT QueueClip THIS OP IS SHAPED AROUND (IL, 2026-11-18):
//   1. A clip's uid is its FILE NAME alone (URLToUid strips the folders), and QueueClip returns
//      null, adding nothing, when that uid is already in the library. So a second file called
//      moan.wav would silently become the first one. This op checks first and refuses, naming the
//      clip that is there.
//   2. The load is ASYNCHRONOUS. The clip reports `ready`, or `error` with `errorMsg`. The reply waits
//      for one of them, so "imported" means VaM loaded it.
//
// QueueClip is on source_lint's audio-mutator list; AUDIO_IMPORT_SITES exempts it in THIS file only.
// It adds a clip to the library and plays nothing.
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
        const float AudioImportTimeoutSec = 20f;
        const float AudioImportMaxTimeoutSec = 60f;

        static readonly string[] AudioImportExtensions = { ".wav", ".mp3", ".ogg" };

        /// <summary>The VaM-relative Saves/ sound path, or null with `why` set.</summary>
        static string AudioImportPath(string raw, out string why)
        {
            why = null;
            string path = (raw ?? "").Trim().Replace("\\", "/");
            if (path.Length == 0) { why = "'path' is required"; return null; }
            if (!path.StartsWith("Saves/", StringComparison.OrdinalIgnoreCase))
            {
                why = "audio_import only takes a path under Saves/ (the hub copies the file there), got '"
                    + path + "'";
                return null;
            }
            // VaM builds "file://" + url (no "./") when a url holds ":/", which names a HOST. The hub
            // never sends a colon (the write scope refuses one); refused here too (review of item 2).
            if (path.IndexOf(':') >= 0)
            {
                why = "audio_import refuses ':' in a path: '" + path + "'";
                return null;
            }
            foreach (string seg in path.Split('/'))
            {
                if (seg == "..")
                {
                    why = "audio_import refuses '..' in a path: '" + path + "'";
                    return null;
                }
            }
            string lower = path.ToLowerInvariant();
            bool known = false;
            for (int i = 0; i < AudioImportExtensions.Length; i++)
                if (lower.EndsWith(AudioImportExtensions[i], StringComparison.Ordinal)) known = true;
            if (!known)
            {
                why = "audio_import takes a .wav, .mp3 or .ogg file, got '" + path + "'";
                return null;
            }
            return path;
        }

        static string ClipUidOf(string path)
        {
            int slash = path.LastIndexOf('/');
            return slash >= 0 ? path.Substring(slash + 1) : path;
        }

        static bool SameClipUrl(string a, string b)
        {
            return string.Equals((a ?? "").Replace("\\", "/"), (b ?? "").Replace("\\", "/"),
                StringComparison.OrdinalIgnoreCase);
        }

        JSONNode AudioImportOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string why;
            string path = AudioImportPath(args["path"].Value, out why);
            if (path == null) return Err("bad_request", why);

            URLAudioClipManager library = URLAudioClipManager.singleton;
            if (library == null)
                return Err("indeterminate", "the scene's audio clip library is not ready yet");

            // A NaN or infinite timeout would never compare true and the wait would never end.
            float timeout = AudioImportTimeoutSec;
            if (args["timeout"] != null && args["timeout"].Value != "")
            {
                float asked = args["timeout"].AsFloat;
                if (!float.IsNaN(asked) && !float.IsInfinity(asked))
                    timeout = Mathf.Max(0.5f, Mathf.Min(AudioImportMaxTimeoutSec, asked));
            }

            // VaM stores the url NormalizePath returns, so the same-file test uses that form too.
            string normalized = sc.NormalizePath(path);
            string uid = ClipUidOf(normalized);
            NamedAudioClip existing = library.GetClip(uid);
            URLAudioClip clip;
            bool already;
            if (existing != null)
            {
                var same = existing as URLAudioClip;
                if (same == null || !SameClipUrl(same.url, normalized))
                    return Err("precondition_failed",
                        "the scene's audio library already has a clip named '" + uid + "', from '"
                        + (same != null ? same.url : existing.category) + "'. VaM names clips by "
                        + "file name, so this file would silently become that one; rename the file "
                        + "and import it again");
                // The same file, imported before. VaM never removes a clip that failed, and one may
                // still be loading: it is judged exactly like a new one (review of item 2), never
                // reported ready on its say-so.
                clip = same;
                already = true;
            }
            else
            {
                clip = library.QueueClip(normalized, null, false);
                if (clip == null)
                    return Err("internal",
                        "VaM's QueueClip did not add '" + path + "' to the clip library");
                already = false;
            }

            JSONNode now = AudioImportVerdict(clip, path, already, 0f, false, timeout);
            if (now != null) return now;

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try { started = StartCoroutine(AudioImportCo(reply, clip, path, already, timeout)); }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] audio_import coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "could not wait for the load (plugin host inactive)");
            }
            return AsyncPending;
        }

        /// <summary>The reply for the clip's state now, or null while it is still loading.</summary>
        static JSONNode AudioImportVerdict(URLAudioClip clip, string path, bool already, float waited,
                                           bool timedOut, float timeout)
        {
            string message = clip.errorMsg;
            if (clip.error || !string.IsNullOrEmpty(message))
                return Err("provider_error",
                    "VaM could not load '" + path + "': "
                    + (string.IsNullOrEmpty(message) ? "no reason given" : message));
            if (clip.removed)
                return Err("precondition_failed",
                    "'" + path + "' was removed from the scene's clip library before VaM loaded it "
                    + "(a scene load, or the user); import it again");
            if (clip.ready)
            {
                // `ready` means VaM holds a decoded clip; one with no length holds no audio.
                if (clip.sourceClip == null || !(clip.sourceClip.length > 0f))
                    return Err("provider_error",
                        "VaM loaded '" + path + "' but it holds no audio (length 0)");
                return AudioImportResult(clip, path, already, waited);
            }
            if (timedOut)
                return Err("indeterminate",
                    "'" + path + "' is in the clip library but VaM had not loaded it after "
                    + timeout + "s; read vam_core_audio_info to see whether it finished");
            return null;
        }

        IEnumerator AudioImportCo(AsyncReply reply, URLAudioClip clip, string path, bool already,
                                  float timeout)
        {
            try
            {
                float t0 = Time.realtimeSinceStartup;
                while (true)
                {
                    yield return null;
                    float waited = Time.realtimeSinceStartup - t0;
                    JSONNode verdict = AudioImportVerdict(
                        clip, path, already, waited, waited >= timeout, timeout);
                    if (verdict != null)
                    {
                        reply.Send(verdict);
                        yield break;
                    }
                }
            }
            finally
            {
                reply.Send(Err("internal", "ended without a result"));
            }
        }

        static JSONNode AudioImportResult(URLAudioClip clip, string path, bool already, float waited)
        {
            var c = new JSONClass();
            c["uid"] = clip.uid ?? "";
            c["displayName"] = clip.displayName ?? "";
            c["category"] = clip.category ?? "";
            c["path"] = path;
            c["ready"].AsBool = true;
            c["already"].AsBool = already;
            c["lengthSeconds"].AsFloat = clip.sourceClip != null ? clip.sourceClip.length : 0f;
            c["seconds"].AsFloat = waited;
            c["meansWhat"] = "The clip is in the scene's audio library under 'uid' and VaM decoded it "
                + "('lengthSeconds'). Play it on an atom's audio source with vam_core_invoke_action "
                + "(action PlayNow, value = uid); it is saved with the scene.";
            return Ok(c);
        }
    }
}
