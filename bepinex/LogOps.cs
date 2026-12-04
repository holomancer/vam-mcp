// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp: the `vam_log` wire op -- VaM's own in-app Message Log and Error Log.
//
// Owner, 2026-11-12: "can MCP read info and error messages? The ones the user can read through the
// menu by opening the respective panels?" It could not (audit 03 rank 5 / plan P1-8), and it hurt most
// on plugin reloads: the compile error the user sees in the Error Log was invisible to the agent.
//
// WHERE THE TEXT LIVES (Assembly-CSharp IL): SuperController.Error(...) and Message(...) append each
// line to the PRIVATE string fields `errorLog` / `msgLog` (trimmed to `maxLength`) -- exactly what the
// two panels display -- and bump the PUBLIC counters errorCount / msgCount. There is no public
// accessor for the text, so it is read through two literal-named field lookups, allowlisted in
// scripts/source_lint.py. READ ONLY: this op never writes either field.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections.Generic;
using System.Reflection;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        const int DefaultVamLogLimit = 50;
        const int MaxVamLogLimit = 500;

        static readonly FieldInfo ErrorLogField = typeof(SuperController)
            .GetField("errorLog", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);
        static readonly FieldInfo MsgLogField = typeof(SuperController)
            .GetField("msgLog", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);

        JSONNode VamLogOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("vam_not_ready", "SuperController not ready");

            string which = args != null ? args["which"].Value : "";
            if (string.IsNullOrEmpty(which)) which = "both";
            if (which != "both" && which != "errors" && which != "messages")
                return Err("bad_request",
                    "'which' must be 'errors', 'messages' or 'both' (was '" + which + "')");

            int limit = DefaultVamLogLimit;
            if (args["limit"] != null && args["limit"].Value != "") limit = args["limit"].AsInt;
            if (limit <= 0) limit = DefaultVamLogLimit;
            if (limit > MaxVamLogLimit) limit = MaxVamLogLimit;

            var content = new JSONClass();
            content["errorCount"].AsInt = sc.errorCount;
            content["messageCount"].AsInt = sc.msgCount;
            bool truncated = false;

            if (which != "messages")
            {
                JSONNode e = LogSection(sc, ErrorLogField, "errorLog", sc.errorCount,
                                        args["afterErrorCount"], limit, ref truncated);
                if (e["error"] != null && e["error"].Value != "") return e;
                content["errors"] = e["lines"];
            }
            if (which != "errors")
            {
                JSONNode m = LogSection(sc, MsgLogField, "msgLog", sc.msgCount,
                                        args["afterMessageCount"], limit, ref truncated);
                if (m["error"] != null && m["error"].Value != "") return m;
                content["messages"] = m["lines"];
            }
            content["truncated"].AsBool = truncated;
            content["means"] =
                "VaM's own Message Log / Error Log text, newest last. The counts are VaM's running "
                + "totals: pass afterErrorCount / afterMessageCount from an earlier read to get only "
                + "what was logged since. VaM trims each log to a maximum length, so very old lines "
                + "can be gone even when the count says they happened.";
            return Ok(content);
        }

        /// <summary>One log's lines: the newest `limit`, or -- when `after` is given -- only the lines
        /// logged since that count (bounded by `limit` and by what VaM still keeps).</summary>
        JSONNode LogSection(SuperController sc, FieldInfo field, string fieldName, int count,
                            JSONNode after, int limit, ref bool truncated)
        {
            if (field == null)
                return Err("precondition_failed",
                    "this VaM build has no '" + fieldName + "' field to read -- the log "
                    + "store changed in this version");
            string text = field.GetValue(sc) as string ?? "";
            var all = new List<string>();
            foreach (var raw in text.Split('\n'))
            {
                string line = raw.TrimEnd('\r');
                if (line.Length > 0) all.Add(line);
            }

            int want = all.Count;
            if (after != null && after.Value != "")
            {
                int newSince = count - after.AsInt;
                want = newSince < 0 ? 0 : Math.Min(newSince, all.Count);
            }
            if (want > limit) { want = limit; truncated = true; }
            else if (after == null || after.Value == "")
            {
                if (all.Count > limit) truncated = true;
            }

            var lines = new JSONArray();
            for (int i = all.Count - want; i < all.Count; i++) lines.Add(new JSONData(all[i]));
            var o = new JSONClass();
            o["lines"] = lines;
            return o;
        }
    }
}
