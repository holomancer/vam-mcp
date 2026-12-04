// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-5 (b) (audit 03 rank 2): a storable's WHOLE JSON through VaM's own GetJSON / RestoreFromJSON
// (+ LateRestoreFromJSON, which VaM runs after its restore pass). The only route to data that
// lives in JSON rather than params: trigger actions, Timeline's blob, AnimationPattern steps.
// The hub authorizes every top-level key before a restore is sent (the same per-target deny and
// audio gate set_param uses); this side applies, then RE-READS and compares every key sent
// (a nested one as a value VaM holds; see the VERIFY block).
using System;
using System.Collections.Generic;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        JSONNode StorableJsonOp(JSONNode args)
        {
            string err;
            JSONStorable st = ResolveStorable(args, out err);
            if (st == null) return Err("not_found", err);
            string action = args["mode"].Value ?? "get";
            if (action == "get")
            {
                var got = new JSONClass();
                got["storable"] = st.storeId ?? "";
                got["json"] = st.GetJSON(true, true, true);
                return Ok(got);
            }
            if (action != "restore")
                return Err("bad_request", "'mode' must be get or restore");

            var json = args["json"] as JSONClass;
            if (json == null || json.Count == 0)
                return Err("bad_request", "mode 'restore': 'json' (an object of the storable's keys) is required");
            // `id` names the storable; it is never a value to write.
            var toApply = new JSONClass();
            foreach (string key in json.Keys)
                if (key != "id") toApply[key] = json[key];
            // A hard rule, not a grant: a value at a URL SPOT takes only a file (UrlScopeError). The
            // spots: a url param's own key; a trigger action aimed at a url param, its stringValue
            // (firing it calls SetUrlParamValue -- TriggerActionDiscrete.Trigger IL); and a nested
            // key named "url" (URLAudioClipManager.RestoreFromJSON queues clips[].url, and
            // QueueClip fetches an http one once the user's web setting is on). Any other text is
            // text (refusal audit phase 2, D-053). Checked BEFORE anything is applied, so a refusal
            // writes nothing. A value ALREADY AT A URL SPOT of this storable (a human put it there)
            // passes, so a get-then-restore round trip still works -- but only one already at a
            // url spot: text is free to hold an address now, so an address planted as text must
            // not be re-aimed at a url (review of phase 2, C1).
            JSONClass current = st.GetJSON(true, true, true);
            var urlNames = st.GetUrlParamNames();
            var sc = SuperController.singleton;
            var already = new HashSet<string>();
            if (current != null)
            {
                foreach (string key in current.Keys)
                {
                    JSONNode v = current[key];
                    if (v is JSONClass || v is JSONArray)
                        foreach (string u in UrlValuesIn(v, sc)) already.Add(u);
                }
            }
            foreach (string key in toApply.Keys)
            {
                JSONNode v = toApply[key];
                if (v is JSONClass || v is JSONArray)
                {
                    foreach (string u in UrlValuesIn(v, sc))
                    {
                        if (already.Contains(u)) continue;
                        string nestedErr = UrlScopeError(u);
                        if (nestedErr != null)
                            return Err("permission_denied", "key '" + key + "': " + nestedErr
                                + ". Nothing was written.");
                    }
                    continue;
                }
                bool unchanged = current != null && current.HasKey(key) && current[key].Value == v.Value;
                if (urlNames != null && urlNames.Contains(key) && !unchanged)
                {
                    string urlErr = UrlScopeError(v.Value ?? "");
                    if (urlErr != null)
                        return Err("permission_denied", urlErr + BrowserRouteHint(st, key));
                }
            }
            bool resetMissing = _TruthyOr(args["resetMissing"], false);
            // setMissingToDefault=false by default: VaM's `true` resets every key the caller did
            // not mention, which is a different (and destructive) request from "set these".
            st.RestoreFromJSON(toApply, true, true, null, resetMissing);
            st.LateRestoreFromJSON(toApply, true, true, resetMissing);

            // VERIFY: re-read, compare each key that was sent, as VaM stores it. A scalar must read
            // back the same (a float VaM reformats, 0.50 -> 0.5, or a bool's case, is the same). A
            // nested value (trigger actions, a plugin list) must read back holding what was sent;
            // VaM may add fields of its own (a trigger action's "name"; all three action arrays).
            // Follow-up from refusal audit phase 1: nested values used to be skipped, so a restore
            // of only nested keys reported applied:0 -- "nothing happened" -- after a good restore.
            // A nested value that does not match is notCompared, NOT notApplied, and never fails
            // `complete`: VaM SAVES ONLY NON-DEFAULT values (JSONStorableBool.StoreJSON, IL), so a
            // sent "enabled": true reads back absent after a correct restore. The reply names the
            // first mismatching path so the agent can tell an omitted default from a dropped action.
            JSONClass after = st.GetJSON(true, true, true);
            var notApplied = new JSONArray();
            var notCompared = new JSONArray();
            var mismatches = new JSONClass();
            foreach (string key in toApply.Keys)
            {
                JSONNode want = toApply[key];
                if (after == null || !after.HasKey(key)) { notApplied.Add(new JSONData(key)); continue; }
                string why = JsonMismatch(after[key], want, key);
                if (why == null) continue;
                if (want is JSONClass || want is JSONArray)
                {
                    notCompared.Add(new JSONData(key));
                    mismatches[key] = why;
                }
                else notApplied.Add(new JSONData(key));
            }
            var content = new JSONClass();
            content["storable"] = st.storeId ?? "";
            // The keys the bridge restored: the storable's own "id" is never restored, and the hub
            // strips audio-output keys first (reported as skippedAudioOutput).
            content["restored"].AsInt = toApply.Count;
            content["applied"].AsInt = toApply.Count - notApplied.Count - notCompared.Count;
            content["notApplied"] = notApplied;
            content["notCompared"] = notCompared;
            if (notCompared.Count > 0)
            {
                content["mismatches"] = mismatches;
                content["note"] = "VaM stored these nested values differently from what was sent: "
                    + "often a default it leaves out (VaM saves only non-default values) or a value "
                    + "it normalised; see mismatches, and read them back with mode get";
            }
            content["complete"].AsBool = notApplied.Count == 0;
            content["resetMissing"].AsBool = resetMissing;
            return Ok(content);
        }

        /// <summary>Why `have` (what VaM stored) does not hold `want` (what was sent), as "path:
        /// reason", or null when it does. An object: every key of `want`, each held. An array: the
        /// same length, element by element. A scalar: <see cref="ScalarsMatch"/>. Anything that is
        /// not one of SimpleJSON's three public kinds -- null, or its internal lazy node, which a
        /// missing key or an out-of-range index returns and which == calls null -- is missing.</summary>
        internal static string JsonMismatch(JSONNode have, JSONNode want, string path)
        {
            var wantObj = want as JSONClass;
            if (wantObj != null)
            {
                var haveObj = have as JSONClass;
                if (haveObj == null) return path + ": VaM holds " + KindOf(have) + ", not an object";
                foreach (string k in wantObj.Keys)
                {
                    if (!haveObj.HasKey(k)) return path + "." + k + ": missing";
                    string why = JsonMismatch(haveObj[k], wantObj[k], path + "." + k);
                    if (why != null) return why;
                }
                return null;
            }
            var wantArr = want as JSONArray;
            if (wantArr != null)
            {
                var haveArr = have as JSONArray;
                if (haveArr == null) return path + ": VaM holds " + KindOf(have) + ", not a list";
                if (haveArr.Count != wantArr.Count)
                    return path + ": " + wantArr.Count + " entries sent, VaM holds " + haveArr.Count;
                for (int i = 0; i < wantArr.Count; i++)
                {
                    string why = JsonMismatch(haveArr[i], wantArr[i], path + "[" + i + "]");
                    if (why != null) return why;
                }
                return null;
            }
            if (!(have is JSONData)) return path + ": VaM holds " + KindOf(have) + ", not a value";
            string a = have.Value ?? "", b = want.Value ?? "";
            return ScalarsMatch(a, b) ? null : path + ": sent '" + b + "', VaM holds '" + a + "'";
        }

        static string KindOf(JSONNode n)
        {
            if (n is JSONClass) return "an object";
            if (n is JSONArray) return "a list";
            if (n is JSONData) return "a value";
            return "nothing";
        }

        /// <summary>The same value as VaM stores it: the same text; or the same bool in another case
        /// (VaM writes "true"/"false"); or, when the SENT text is float-shaped (a '.' or an
        /// exponent), the same float -- VaM stores floats, so 0.50 reads back 0.5 and 1.0 reads
        /// back 1. Integer-shaped text compares as text ("007" is not "7") and no whitespace is
        /// allowed. (Float equality already keeps an infinity from matching a finite number, and
        /// NaN from matching anything: the review's tolerance arithmetic is gone.)</summary>
        internal static bool ScalarsMatch(string have, string want)
        {
            if (have == want) return true;
            bool hb, wb;
            if (bool.TryParse(have, out hb) && bool.TryParse(want, out wb)) return hb == wb;
            if (want.IndexOf('.') < 0 && want.IndexOf('e') < 0 && want.IndexOf('E') < 0) return false;
            const System.Globalization.NumberStyles Shape = System.Globalization.NumberStyles.AllowLeadingSign
                | System.Globalization.NumberStyles.AllowDecimalPoint
                | System.Globalization.NumberStyles.AllowExponent;
            double x, y;
            if (!double.TryParse(have, Shape, System.Globalization.CultureInfo.InvariantCulture, out x)
                || !double.TryParse(want, Shape, System.Globalization.CultureInfo.InvariantCulture, out y))
                return false;
            return (float)x == (float)y;
        }

        /// <summary>Every value at a URL SPOT nested in `node`: the stringValue of a trigger action
        /// aimed at a url param, and a scalar under a key named "url" (the scene audio library's
        /// clips[].url). Bounded by the JSON given.</summary>
        static List<string> UrlValuesIn(JSONNode node, SuperController sc)
        {
            var into = new List<string>();
            CollectUrlValues(node, sc, into);
            return into;
        }

        static void CollectUrlValues(JSONNode node, SuperController sc, List<string> into)
        {
            var obj = node as JSONClass;
            if (obj != null)
            {
                bool urlAction = IsUrlAction(obj, sc);
                foreach (string k in obj.Keys)
                {
                    JSONNode v = obj[k];
                    if (v is JSONClass || v is JSONArray) { CollectUrlValues(v, sc, into); continue; }
                    // "urlValue" is a url spot whatever the receiver: TriggerActionDiscrete's
                    // RestoreFromJSON reads it into the same setter as stringValue, and GetJSON
                    // writes a url action back under it (IL; review of the storable_json nested
                    // fix, C1 -- it bypassed this guard before).
                    if ((urlAction && k == "stringValue") || k == "urlValue"
                        || string.Equals(k, "url", StringComparison.OrdinalIgnoreCase))
                        into.Add(v.Value ?? "");
                }
                return;
            }
            var arr = node as JSONArray;
            if (arr != null)
                for (int i = 0; i < arr.Count; i++) CollectUrlValues(arr[i], sc, into);
        }

        /// <summary>Whether `action` is a trigger action that sets a url param: its
        /// receiverTargetName names a url (BrowserGUI's address param is "url"), or its receiver,
        /// resolved live, has a url param of that name (a plugin may register one under any
        /// name).</summary>
        static bool IsUrlAction(JSONClass action, SuperController sc)
        {
            if (!action.HasKey("receiverTargetName")) return false;
            string target = action["receiverTargetName"].Value ?? "";
            if (target.IndexOf("url", StringComparison.OrdinalIgnoreCase) >= 0) return true;
            if (sc == null || !action.HasKey("receiverAtom") || !action.HasKey("receiver"))
                return false;
            Atom atom = sc.GetAtomByUid(action["receiverAtom"].Value ?? "");
            if (atom == null) return false;
            JSONStorable receiver = atom.GetStorableByID(action["receiver"].Value ?? "");
            return receiver != null && receiver.GetUrlJSONParam(target) != null;
        }
    }
}
