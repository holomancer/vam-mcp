// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp: the `vam_log` wire op -- VaM's own in-app Message Log and Error Log.
//
// The text the user reads by opening VaM's Message Log and Error Log panels is otherwise invisible
// to the agent, most visibly the compile error the user sees in the Error Log after a plugin reload.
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

            RememberMsgLog(sc);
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

        /// <summary>What VaM's Error puts before each error (IL). Message puts only a line break before
        /// a message, so nothing in the text says where one with several lines starts.</summary>
        const string ErrorMark = "\n!> ";

        const int MsgLogReadsKept = 16;

        //: The message log's text as it was at the counts this op recently reported: what was logged
        //: since one of them is what follows its text.
        readonly List<KeyValuePair<int, string>> _msgLogReads = new List<KeyValuePair<int, string>>();

        void RememberMsgLog(SuperController sc)
        {
            string text = MsgLogField != null ? MsgLogField.GetValue(sc) as string : null;
            if (text == null) return;
            _msgLogReads.RemoveAll(r => r.Key == sc.msgCount);
            _msgLogReads.Add(new KeyValuePair<int, string>(sc.msgCount, text));
            if (_msgLogReads.Count > MsgLogReadsKept) _msgLogReads.RemoveAt(0);
        }

        /// <summary>The text from the start of the `n`th error from the end; all of it when it holds
        /// fewer.</summary>
        static string LastErrors(string text, int n)
        {
            int at = text.Length;
            for (int i = 0; i < n && at > 0; i++)
            {
                int mark = text.LastIndexOf(ErrorMark, at - 1, StringComparison.Ordinal);
                if (mark < 0) return text;
                at = mark;
            }
            return text.Substring(at);
        }

        /// <summary>What was logged since message number `count`, or null when that is not known: no
        /// read reported that count, or VaM has trimmed the log since.</summary>
        string MessagesSince(string text, int count)
        {
            foreach (var read in _msgLogReads)
                if (read.Key == count && text.StartsWith(read.Value, StringComparison.Ordinal))
                    return text.Substring(read.Value.Length);
            return null;
        }

        static List<string> LogLines(string text)
        {
            var lines = new List<string>();
            foreach (string raw in text.Split('\n'))
            {
                string line = raw.TrimEnd('\r');
                if (line.Length > 0) lines.Add(line);
            }
            return lines;
        }

        /// <summary>One log's lines: the newest `limit`, or -- when `after` is given -- only the lines
        /// logged since that count (bounded by `limit` and by what VaM still keeps). The counts are of
        /// errors and messages, each of which can have several lines.</summary>
        JSONNode LogSection(SuperController sc, FieldInfo field, string fieldName, int count,
                            JSONNode after, int limit, ref bool truncated)
        {
            if (field == null)
                return Err("precondition_failed",
                    "this VaM build has no '" + fieldName + "' field to read -- the log "
                    + "store changed in this version");
            string text = field.GetValue(sc) as string ?? "";
            int from = 0;   // the first line to return
            List<string> all;
            if (after == null || after.Value == "") all = LogLines(text);
            else
            {
                int newSince = count - after.AsInt;
                if (newSince <= 0) all = new List<string>();
                else if (field == ErrorLogField) all = LogLines(LastErrors(text, newSince));
                else
                {
                    string since = MessagesSince(text, after.AsInt);
                    all = LogLines(since ?? text);
                    if (since == null)
                    {
                        // Unknown: the best left is one line per message, which can be too few.
                        from = Math.Max(0, all.Count - newSince);
                        // From count 0 it is the whole log, cut only if VaM has trimmed it.
                        if (after.AsInt > 0 || all.Count < newSince) truncated = true;
                    }
                }
            }
            if (all.Count - from > limit) { from = all.Count - limit; truncated = true; }

            var lines = new JSONArray();
            for (int i = from; i < all.Count; i++) lines.Add(new JSONData(all[i]));
            var o = new JSONClass();
            o["lines"] = lines;
            return o;
        }
    }
}
