// SPDX-License-Identifier: MIT
// vam-mcp EXAMPLE THIRD-PARTY PLUGIN (P2-05) + the author template (P2-06).
//
// Drop this on any atom as an ordinary MVRScript plugin. It publishes ONE tool ("echo_upper") to an
// AI agent through the vam-mcp hub -- with ZERO changes to the hub or the core plugin. That is the
// whole point of the extensibility spine: a third party ships tools, the hub discovers them.
//
// THE 4-STORABLE ABI (implement exactly these four members; the names are the contract):
//   vamMcpManifest (JSONStorableString) - your manifest JSON. MUST carry "vam_mcp_manifest": true,
//                                         or the hub will not enumerate it at all.
//   vamMcpArgs     (JSONStorableString) - the hub WRITES the call arguments here (JSON object).
//   vamMcpInvoke   (JSONStorableAction) - the hub FIRES this to execute the call.
//   vamMcpResult   (JSONStorableString) - you WRITE the outcome here as
//                                         {"status":"ok"|"error"|"pending", "content":..., "error":...}
//
// WHAT THE HUB DOES TO YOU (know this before you design your tool):
//   * Your declared permissionClass is IGNORED as a downgrade: every third-party tool is FLOORED to
//     `destructive`, so the user's MCP client asks before an agent calls it. You cannot
//     self-classify as `read`.
//   * Your plugin is OFF BY DEFAULT. A human must opt each script in (`vam-mcp trust pending`
//     shows the command). The grant binds the tools you declare (names, text, schemas), not your
//     package version: an update with the same tools keeps it, and one that adds or changes a
//     tool lapses it until they re-approve. That is deliberate.
//   * Your manifest is UNTRUSTED input: it is size-capped, control-chars are stripped, and
//     imperative / cross-tool / safety-sounding text in your descriptions is QUARANTINED (flagged as
//     an injection attempt). Write plain descriptive text.
//   * Your Invoke() runs SYNCHRONOUSLY on VaM's single Unity main thread. If you block or spin,
//     you freeze the ENTIRE GAME -- rendering, physics, every other plugin -- and NOTHING can stop
//     you: the hub's timeout only bounds how long IT waits, it cannot interrupt you. If your work
//     needs multiple frames, write {"status":"pending"} (echoing the callId), declare
//     "requiresPolling": true, and finish later: the hub polls your result field until it changes.
//   * Check your manifest offline with `vam-mcp plugin check manifest.json` before shipping.
//   * The VaM MVRScript sandbox blocks System.Reflection but NOT Process / System.Net. That means
//     the sandbox is NOT what keeps a user safe from you -- the human opt-in is. Behave accordingly.
//
// MIT licence: copy this file, rename the class, change the manifest + Execute(). Keep ASCII.
using System;
using SimpleJSON;

namespace VamMcpExample
{
    public class VamMcpExampleTool : MVRScript
    {
        JSONStorableString _manifest;
        JSONStorableString _args;
        JSONStorableString _result;

        // The manifest an agent sees. `permissionClass` is honest self-declaration -- the hub floors
        // it to `destructive` regardless, so declaring `read` buys you nothing and lying costs trust.
        const string ManifestJson =
            "{\"vam_mcp_manifest\":true,\"abiVersion\":1,\"tools\":[{" +
            "\"name\":\"echo_upper\"," +
            "\"title\":\"Echo upper\"," +
            "\"description\":\"Returns the given text converted to upper case.\"," +
            "\"permissionClass\":\"read\"," +
            "\"inputSchema\":{\"type\":\"object\",\"properties\":{" +
            "\"text\":{\"type\":\"string\",\"description\":\"The text to convert.\"}}," +
            "\"required\":[\"text\"]}" +
            "}]}";

        public override void Init()
        {
            // NOT saved into scenes (audit 06 I4): otherwise every scene the user saves carries your
            // manifest, the last call's arguments and its last result -- and a saved manifest could
            // overwrite a newer version's on scene load. They are live state, not configuration.
            _manifest = new JSONStorableString("vamMcpManifest", ManifestJson);
            _manifest.isStorable = false;
            _manifest.isRestorable = false;
            RegisterString(_manifest);

            _args = new JSONStorableString("vamMcpArgs", "{}");
            _args.isStorable = false;
            _args.isRestorable = false;
            RegisterString(_args);

            _result = new JSONStorableString("vamMcpResult", "");
            _result.isStorable = false;
            _result.isRestorable = false;
            RegisterString(_result);

            RegisterAction(new JSONStorableAction("vamMcpInvoke", Invoke));
        }

        void Invoke()
        {
            // NEVER let an exception escape: the hub reads your result field, and a thrown exception
            // inside VaM's main-thread pump is far more disruptive than a reported error.
            string callId = "";
            try
            {
                JSONNode a = JSON.Parse(_args.val ?? "{}");
                callId = a["callId"].Value ?? "";
                _result.val = WithCallId(Execute(a), callId);
            }
            catch (Exception e)
            {
                _result.val = WithCallId(
                    "{\"status\":\"error\",\"error\":" + Quote(e.Message) + "}", callId);
            }
        }

        // ---- YOUR TOOL GOES HERE -------------------------------------------------------------
        string Execute(JSONNode a)
        {
            string tool = a["tool"].Value;
            if (!string.IsNullOrEmpty(tool) && tool != "echo_upper")
                return "{\"status\":\"error\",\"error\":\"unknown tool\"}";

            string text = a["text"].Value;
            if (string.IsNullOrEmpty(text))
                return "{\"status\":\"error\",\"error\":\"'text' is required\"}";

            return "{\"status\":\"ok\",\"content\":" + Quote(text.ToUpperInvariant()) + "}";
        }

        // ECHO THE CALL ID (P2-14). One provider hosts many tools behind a single args/result pair,
        // so without an id the hub cannot tell YOUR answer from a stale or concurrent one. Echo the
        // `callId` you were given and the hub can trust the result belongs to the call it made. It
        // is REQUIRED: a result without it, or with another call's, is refused.
        static string WithCallId(string json, string callId)
        {
            if (string.IsNullOrEmpty(callId)) return json;
            string trimmed = (json ?? "{}").TrimEnd();
            if (!trimmed.EndsWith("}")) return json;   // not an object; leave it alone
            string head = trimmed.Substring(0, trimmed.Length - 1).TrimEnd();
            string sep = head.EndsWith("{") ? "" : ",";
            return head + sep + "\"callId\":" + Quote(callId) + "}";
        }

        // Minimal JSON string quoting (VaM's SimpleJSON has no public escape helper).
        static string Quote(string s)
        {
            if (s == null) return "\"\"";
            var sb = new System.Text.StringBuilder("\"");
            foreach (char c in s)
            {
                if (c == '"' || c == '\\') sb.Append('\\').Append(c);
                else if (c == '\n') sb.Append("\\n");
                else if (c == '\r') sb.Append("\\r");
                else if (c == '\t') sb.Append("\\t");
                else if (c < ' ') sb.Append("\\u").Append(((int)c).ToString("x4"));
                else sb.Append(c);
            }
            return sb.Append('"').ToString();
        }
    }
}
