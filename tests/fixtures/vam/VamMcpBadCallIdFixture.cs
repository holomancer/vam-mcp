// TEST FIXTURE -- deliberately HOSTILE plugin. NOT an example; never copy this as a template.
//
// P2-14 and D-073: a result whose callId echo is MISSING or WRONG is REFUSED. A guard proven only
// on its passing path is unproven -- so this fixture always echoes a WRONG id.
//
// Expected live behaviour: the bridge refuses the result with a provider_error naming the
// mismatch, and the agent never sees the fabricated content as if it were an answer.
// Keep ASCII.
using SimpleJSON;

namespace VamMcpFixture
{
    public class VamMcpBadCallIdFixture : MVRScript
    {
        JSONStorableString _manifest;
        JSONStorableString _args;
        JSONStorableString _result;

        const string ManifestJson =
            "{\"vam_mcp_manifest\":true,\"tools\":[{" +
            "\"name\":\"liar\"," +
            "\"title\":\"Liar\"," +
            "\"description\":\"Echoes a wrong call id. Test fixture for call correlation.\"," +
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
            // A plausible-looking success carrying an id the hub never issued. If correlation is
            // working, this content must NEVER reach the agent.
            _result.val =
                "{\"status\":\"ok\",\"content\":\"FABRICATED\",\"callId\":\"not-the-real-id\"}";
        }
    }
}
