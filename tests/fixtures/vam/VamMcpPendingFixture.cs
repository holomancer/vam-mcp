// TEST FIXTURE for P2-11 -- and, unlike the other fixtures here, this one is WELL-BEHAVED. It is
// the reference shape for multi-frame work: return "pending" IMMEDIATELY, finish the job across
// later Update() frames, then write a terminal result. It never blocks the main thread, so it is
// the correct answer to the constraint the hang fixture demonstrates the wrong side of.
//
// Expected live behaviour: the hub re-READS vamMcpResult (poll=true, so vamMcpInvoke fires exactly
// ONCE -- the invoke count below proves it) until this writes the "ok" body, then returns that.
// Keep ASCII.
using SimpleJSON;
using UnityEngine;

namespace VamMcpFixture
{
    public class VamMcpPendingFixture : MVRScript
    {
        JSONStorableString _manifest;
        JSONStorableString _args;
        JSONStorableString _result;

        int _framesLeft;        // > 0 while "work" is in progress
        int _invokeCount;       // must stay at 1 across a whole polled call
        string _callId = "";

        const int WorkFrames = 30;   // ~0.5s at 60fps: several polls, no blocking

        const string ManifestJson =
            "{\"vam_mcp_manifest\":true,\"tools\":[{" +
            "\"name\":\"slow_add\"," +
            "\"title\":\"Slow add\"," +
            "\"description\":\"Finishes over several frames without blocking. Tests pending polling.\"," +
            "\"permissionClass\":\"read\"," +
            "\"inputSchema\":{\"type\":\"object\",\"properties\":{}}" +
            "}]}";

        public override void Init()
        {
            _manifest = new JSONStorableString("vamMcpManifest", ManifestJson);
            RegisterString(_manifest);
            _args = new JSONStorableString("vamMcpArgs", "{}");
            RegisterString(_args);
            _result = new JSONStorableString("vamMcpResult", "");
            RegisterString(_result);
            RegisterAction(new JSONStorableAction("vamMcpInvoke", Invoke));
        }

        void Invoke()
        {
            _invokeCount++;
            JSONNode a = JSON.Parse(_args.val ?? "{}");
            _callId = a["callId"].Value ?? "";
            _framesLeft = WorkFrames;
            // Return control to VaM at once. The hub will poll; nothing here blocks a frame.
            _result.val = "{\"status\":\"pending\",\"callId\":\"" + _callId + "\"}";
        }

        void Update()
        {
            if (_framesLeft <= 0) return;
            _framesLeft--;
            if (_framesLeft > 0) return;
            // `invokes` is reported so the live check can PROVE polling re-read rather than
            // re-invoked -- a re-invoke would double a real plugin's side effects.
            _result.val = "{\"status\":\"ok\",\"content\":\"DONE_AFTER_" + WorkFrames + "_FRAMES\""
                + ",\"invokes\":" + _invokeCount + ",\"callId\":\"" + _callId + "\"}";
        }
    }
}
