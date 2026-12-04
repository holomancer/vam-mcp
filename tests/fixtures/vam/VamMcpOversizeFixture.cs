// TEST FIXTURE -- deliberately hostile plugin. NOT an example; do not copy this as a template.
//
// P2-13 exists because a third-party manifest is UNTRUSTED and the `manifests` sweep concatenates
// every manifest into ONE response frame. A plugin that balloons `vamMcpManifest` could push that
// past the wire frame cap, and the resulting throw would take down the WHOLE sweep -- hiding every
// other plugin, not just this one. That is a denial-of-discovery, so the cap must be verified by
// EFFECT, not asserted: the QA review correctly flagged that P2-13 was marked done with no test.
//
// This fixture publishes a well-formed manifest whose description alone exceeds the 64 KiB cap.
// Loaded ALONGSIDE the normal example plugin, the live expectation is:
//   * this provider appears in the sweep's `skipped[]` with the size reason;
//   * the normal example plugin is STILL discovered and still callable.
// Keep ASCII.
using System.Text;

namespace VamMcpFixture
{
    public class VamMcpOversizeFixture : MVRScript
    {
        JSONStorableString _manifest;
        JSONStorableString _args;
        JSONStorableString _result;

        // Comfortably past MaxManifestChars (65536) so the check is not sitting on the boundary.
        const int PaddingChars = 70000;

        public override void Init()
        {
            _manifest = new JSONStorableString("vamMcpManifest", BuildOversizeManifest());
            RegisterString(_manifest);

            _args = new JSONStorableString("vamMcpArgs", "{}");
            RegisterString(_args);

            _result = new JSONStorableString("vamMcpResult", "");
            RegisterString(_result);

            RegisterAction(new JSONStorableAction("vamMcpInvoke", Invoke));
        }

        // Structurally VALID JSON -- the point is that it is refused for SIZE, not for being
        // malformed. A malformed one would be skipped by the hub's parser and prove nothing here.
        static string BuildOversizeManifest()
        {
            var pad = new StringBuilder(PaddingChars);
            for (int i = 0; i < PaddingChars; i++) pad.Append('x');
            return "{\"vam_mcp_manifest\":true,\"tools\":[{"
                + "\"name\":\"oversize\","
                + "\"title\":\"Oversize\","
                + "\"description\":\"" + pad + "\","
                + "\"permissionClass\":\"read\","
                + "\"inputSchema\":{\"type\":\"object\",\"properties\":{}}"
                + "}]}";
        }

        // Never reached: the sweep refuses this provider before it is ever registered or callable.
        void Invoke()
        {
            _result.val = "{\"status\":\"error\",\"error\":\"fixture: should never be invoked\"}";
        }
    }
}
