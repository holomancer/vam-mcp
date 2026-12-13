// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// A BepInEx plugin that offers MCP tools through vam-mcp, the way VPB will (app-scope spec 6.1).
// Not shipped: it is the reference the docs point at and the live tracer's test plugin.
//
// The recipe: put a JSONStorable of your OWN class on your plugin's GameObject (BepInEx keeps it
// active), name it with `overrideId` (every BepInEx plugin shares one GameObject, so the default
// storeId -- its name -- would be "BepInEx_Manager"), and build the tools on it with VamMcpTools.cs.
// The storable's class must live in your plugin's DLL: that is how vam-mcp knows whose it is.
using BepInEx;
using SimpleJSON;
using VamMcpToolkit;

namespace Holomancer.AppToolsSample
{
    /// <summary>The host the tools hang on. Its own class, so it is attributed to this DLL.</summary>
    public class AppToolsStorable : JSONStorable { }

    [BepInPlugin("holomancer.vammcp.apptoolssample", "App Tools Sample", "0.1.0")]
    public class AppToolsSample : BaseUnityPlugin
    {
        VamMcpTools _tools;
        int _counter;

        void Start()
        {
            var host = gameObject.AddComponent<AppToolsStorable>();
            host.overrideId = "vamMcp";
            _tools = new VamMcpTools(host, "AppToolsSample");
            _tools.Tool("echo").Title("Echo").Description("Returns the text it is given.").Read()
                .Arg("text", VamMcpTools.ArgType.String, true, "The text to return.")
                .Handler(Echo);
            _tools.Tool("bump").Title("Bump").Description("Adds one to a counter and returns it.")
                .Mutate().Handler(Bump);
            _tools.Register();
        }

        void Update()
        {
            if (_tools != null) _tools.Tick();
        }

        void OnDestroy()
        {
            if (_tools != null) _tools.Dispose();
        }

        static VamMcpTools.Result Echo(VamMcpTools.Args a)
        {
            var c = new JSONClass();
            c["text"] = a.Str("text");
            return VamMcpTools.Ok(c);
        }

        VamMcpTools.Result Bump(VamMcpTools.Args a)
        {
            _counter++;
            var c = new JSONClass();
            c["counter"].AsInt = _counter;
            return VamMcpTools.Ok(c);
        }
    }
}
