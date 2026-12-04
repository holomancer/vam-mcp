// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The "MCP Tools Sample" reference plugin (pre-launch Task 12), driven through its ABI storables the
// way the vam-mcp bridge drives it.
using System;
using System.Collections.Generic;
using System.IO;
using Holomancer.MCPToolsSample;
using SimpleJSON;
using UnityEngine;

namespace McpToolsSample.Tests
{
    public class McpToolsSampleTests
    {
        static MCPToolsSample Sample(out SuperController sc)
        {
            sc = new SuperController();
            SuperController.singleton = sc;
            var plugin = new MCPToolsSample();
            plugin.Init();
            return plugin;
        }

        static JSONNode Call(MCPToolsSample plugin, string args)
        {
            plugin.GetStringJSONParam("vamMcpArgs").val = args;
            plugin.CallAction("vamMcpInvoke");
            return JSON.Parse(plugin.GetStringJSONParam("vamMcpResult").val);
        }

        static Atom AddAtom(SuperController sc, string uid, string type)
        {
            var atom = new Atom { uid = uid, type = type };
            atom.mainController = new FreeControllerV3();
            sc.Stub_Atoms[uid] = atom;
            return atom;
        }

        [Fact]
        public void count_atoms_counts_in_total_and_by_type()
        {
            SuperController sc;
            var plugin = Sample(out sc);
            AddAtom(sc, "Person", "Person");
            AddAtom(sc, "Cube", "Cube");
            AddAtom(sc, "Cube#2", "Cube");
            var r = Call(plugin, "{\"tool\":\"count_atoms\",\"callId\":\"a\"}");
            Assert.Equal("ok", r["status"].Value);
            Assert.Equal("3", r["content"]["count"].Value);
            Assert.Equal("2", r["content"]["byType"]["Cube"].Value);
            Assert.Equal("1", r["content"]["byType"]["Person"].Value);
        }

        [Fact]
        public void nudge_atom_moves_the_main_control_by_the_offset()
        {
            SuperController sc;
            var plugin = Sample(out sc);
            var cube = AddAtom(sc, "Cube", "Cube");
            cube.mainController.transform.position = new Vector3(1f, 2f, 3f);
            var r = Call(plugin, "{\"tool\":\"nudge_atom\",\"callId\":\"a\",\"atom\":\"Cube\",\"dy\":\"0.5\"}");
            Assert.Equal("ok", r["status"].Value);
            Vector3 p = cube.mainController.transform.position;
            Assert.Equal(1f, p.x, 4);
            Assert.Equal(2.5f, p.y, 4);
            Assert.Equal(3f, p.z, 4);
            Assert.Equal("2.5", r["content"]["position"]["y"].Value);
        }

        [Fact]
        public void nudge_atom_refuses_an_unknown_atom_and_a_big_move()
        {
            SuperController sc;
            var plugin = Sample(out sc);
            AddAtom(sc, "Cube", "Cube");
            var missing = Call(plugin, "{\"tool\":\"nudge_atom\",\"callId\":\"a\",\"atom\":\"Bob\"}");
            Assert.Equal("error", missing["status"].Value);
            Assert.Contains("Bob", missing["error"].Value);
            var big = Call(plugin, "{\"tool\":\"nudge_atom\",\"callId\":\"a\",\"atom\":\"Cube\",\"dx\":\"5\"}");
            Assert.Equal("error", big["status"].Value);
        }

        [Fact]
        public void set_note_writes_the_plugins_own_note_param_and_reset_note_clears_it()
        {
            SuperController sc;
            var plugin = Sample(out sc);
            var r = Call(plugin, "{\"tool\":\"set_note\",\"callId\":\"a\",\"text\":\"hello\"}");
            Assert.Equal("ok", r["status"].Value);
            Assert.Equal("hello", plugin.GetStringJSONParam("note").val);
            var bindings = new List<object>();
            plugin.OnBindingsListRequested(bindings);
            JSONStorableAction reset = null;
            foreach (var b in bindings)
                if (b is JSONStorableAction && ((JSONStorableAction)b).name == "reset_note")
                    reset = (JSONStorableAction)b;
            Assert.NotNull(reset);
            reset.actionCallback();
            Assert.Equal("", plugin.GetStringJSONParam("note").val);
        }

        [Fact]
        public void wait_frames_is_pending_until_its_frames_have_passed()
        {
            SuperController sc;
            var plugin = Sample(out sc);
            var r = Call(plugin, "{\"tool\":\"wait_frames\",\"callId\":\"w\",\"frames\":\"3\"}");
            Assert.Equal("pending", r["status"].Value);
            var update = typeof(MCPToolsSample).GetMethod(
                "Update", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance);
            update.Invoke(plugin, null);
            update.Invoke(plugin, null);
            Assert.Equal("pending", JSON.Parse(plugin.GetStringJSONParam("vamMcpResult").val)["status"].Value);
            update.Invoke(plugin, null);
            var done = JSON.Parse(plugin.GetStringJSONParam("vamMcpResult").val);
            Assert.Equal("ok", done["status"].Value);
            Assert.Equal("3", done["content"]["frames"].Value);
            Assert.Equal("w", done["callId"].Value);
        }

        [Theory]
        [InlineData("0")]
        [InlineData("241")]
        public void wait_frames_refuses_a_count_out_of_range(string frames)
        {
            SuperController sc;
            var plugin = Sample(out sc);
            var r = Call(plugin, "{\"tool\":\"wait_frames\",\"callId\":\"w\",\"frames\":\"" + frames + "\"}");
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("1 to 240", r["error"].Value);
        }

        // ------------------------------------------------------------------- the golden manifest
        static string RepoRoot()
        {
            var dir = new DirectoryInfo(AppContext.BaseDirectory);
            while (dir != null && !Directory.Exists(Path.Combine(dir.FullName, "plugins", "mcp-tools-sample")))
                dir = dir.Parent;
            Assert.NotNull(dir);
            return dir.FullName;
        }

        /// <summary>The manifest the sample generates is committed as manifest.json, so the Python
        /// side can run `vam-mcp plugin check --strict` on it (tests/test_plugin_side.py). Set
        /// VAM_MCP_UPDATE_GOLDEN=1 to rewrite it on purpose.</summary>
        [Fact]
        public void The_generated_manifest_is_the_committed_golden_one()
        {
            SuperController sc;
            var plugin = Sample(out sc);
            string actual = plugin.GetStringJSONParam("vamMcpManifest").val;
            string golden = Path.Combine(RepoRoot(), "plugins", "mcp-tools-sample", "manifest.json");
            if (Environment.GetEnvironmentVariable("VAM_MCP_UPDATE_GOLDEN") == "1")
                File.WriteAllText(golden, actual + "\n");
            Assert.True(File.Exists(golden), "run once with VAM_MCP_UPDATE_GOLDEN=1");
            Assert.Equal(File.ReadAllText(golden).TrimEnd('\n', '\r'), actual);
        }
    }
}
