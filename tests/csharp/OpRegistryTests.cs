// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Pre-launch spec 6a (Task 9 step 3): the bridge's op dispatch is ONE registry -- each op's wire
// name, its handler and whether it may travel in a batch, declared together in OpRegistry.cs.
//
// The two frozen lists below are what the bridge dispatched and batched BEFORE the registry
// replaced the `switch` and the separate BatchableTools allow-list (read from that source on
// 2026-11-16). They pin the move: an op lost, added or renamed, or a batch flag flipped, fails
// here. A deliberate change to the op set edits these lists in the same commit, with the reason.
// The wire fixtures (WireFixtureTests) separately prove each op still answers byte for byte.
using System.Collections.Generic;
using System.Linq;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class OpRegistryTests
    {
        static readonly string[] OpsBeforeTheMove = {
            "ping", "get_param", "set_param", "describe_atom", "list_atoms", "gpu_info", "camera",
            "load_scene", "remove_atom", "screenshot", "transform", "add_atom", "set_atom_state",
            "freeze", "vam_log", "get_state", "command", "storable_json", "game_mode",
            "apply_preset", "invoke_action", "bindings", "worn_items", "remove_all_worn",
            "refresh_packages", "diagnose_scene", "repair_scene", "list_plugins", "add_plugin",
            "remove_plugin", "reload_plugin", "link_controller", "press_button", "checkpoint",
            "save_scene", "overwrite_scene", "save_look", "audio_info", "list_body_parts",
            "pose_snapshot", "joint_limits", "pose_apply", "motion", "sample", "pixel_probe",
            "markers", "mesh_delta", "offscreen_capture", "restore", "mount_package", "wear_item",
            "content-status", "package_status", "unregister_package", "find_morphs", "engagement",
            "manifests", "plugin-call", "batch", "ui",
            // Added after the move (each with its own tests):
            "audio_import",   // Task 13 item 2
            "file_exists",    // final review 2026-11-18
            "overwrite_look", // refusal audit phase 6b (#63)
            "plugin_unquarantine", // refusal audit phase 6c (#8)
            "security_pref", // refusal audit phase 6c (#12, #13)
            "browser", // refusal audit phase 2b (#14)
            "ui_file",       // argument rename 2026-11-19 (was ui mode file)
            "last_load",     // scene-load progress 2026-11-20 (G-029)
            "frames",        // frame-time statistics 2026-11-20 (not batchable: a lifecycle)
            "export_person", // G-035 person export 2026-11-28 (not batchable: a coroutine)
        };

        static readonly string[] BatchableBeforeTheMove = {
            "ping", "get_param", "set_param", "describe_atom", "list_atoms", "gpu_info",
            "set_atom_state", "content-status", "find_morphs", "manifests", "get_state",
            "last_load", // scene-load progress 2026-11-20: a read, so batchable
            "list_body_parts", "audio_info", "worn_items", "diagnose_scene", "list_plugins",
            "vam_log", "pose_snapshot", "joint_limits",
        };

        static JSONClass Payload(string tool)
        {
            var o = new JSONClass();
            o["tool"] = tool;
            o["arguments"] = new JSONClass();
            return o;
        }

        [Fact]
        public void The_registry_holds_exactly_the_ops_the_bridge_dispatched_before()
        {
            string[] names = VamMcpBridge.T_OpNames();
            Assert.Equal(OpsBeforeTheMove.OrderBy(n => n, System.StringComparer.Ordinal),
                names.OrderBy(n => n, System.StringComparer.Ordinal));
        }

        [Fact]
        public void No_op_is_declared_twice()
        {
            string[] names = VamMcpBridge.T_OpNames();
            Assert.Equal(names.Length, new HashSet<string>(names).Count);
        }

        [Fact]
        public void Exactly_the_ops_that_were_batchable_still_are()
        {
            var batchable = VamMcpBridge.T_OpNames().Where(VamMcpBridge.T_IsBatchable);
            Assert.Equal(BatchableBeforeTheMove.OrderBy(n => n, System.StringComparer.Ordinal),
                batchable.OrderBy(n => n, System.StringComparer.Ordinal));
        }

        [Theory]
        [InlineData("transform")]   // shared by a sync read and a multi-frame write
        [InlineData("engagement")]  // a coroutine in window mode
        [InlineData("batch")]       // nesting would make the cap meaningless
        [InlineData("no_such_op")]
        [InlineData("")]
        public void An_async_unknown_or_nested_op_is_not_batchable(string tool)
        {
            Assert.False(VamMcpBridge.T_IsBatchable(tool));
        }

        [Theory]
        [InlineData("no_such_op")]
        [InlineData("")]
        public void An_unknown_op_gets_the_unknown_tool_reply(string tool)
        {
            using (var w = new VamWorld())
            {
                JSONNode reply = w.Bridge.T_Dispatch(Payload(tool), "r-1");
                Assert.False(reply["ok"].AsBool);
                Assert.Equal("unknown tool '" + tool + "'", reply["error"].Value);
            }
        }

        [Fact]
        public void An_unknown_op_is_indeterminate_and_names_are_case_sensitive()
        {
            // The category is what the hub maps the reply by; a wire name is matched exactly.
            using (var w = new VamWorld())
            {
                JSONNode reply = w.Bridge.T_Dispatch(Payload("GET_PARAM"), "r-1");
                Assert.Equal("indeterminate", reply["category"].Value);
                Assert.Equal("unknown tool 'GET_PARAM'", reply["error"].Value);
            }
            Assert.False(VamMcpBridge.T_IsBatchable("GET_PARAM"));
        }

        [Fact]
        public void A_name_declared_twice_fails_loudly_and_names_the_op()
        {
            // At type load in VaM this would stop the plugin loading: the message must say why.
            Assert.Equal(
                "vam-mcp op registry: 'get_param' is declared twice",
                VamMcpBridge.T_IndexTwice("get_param"));
        }

        [Fact]
        public void A_payload_without_a_tool_gets_the_unknown_tool_reply()
        {
            using (var w = new VamWorld())
            {
                var o = new JSONClass();
                o["arguments"] = new JSONClass();
                JSONNode reply = w.Bridge.T_Dispatch(o, "r-1");
                Assert.Equal("unknown tool ''", reply["error"].Value);
            }
        }

        [Fact]
        public void The_vpb_tag_ops_still_route_past_the_registry()
        {
            // Their names are not in the registry (they carry the adapter's full tool names); an
            // unknown-tool reply here would mean the registry swallowed them.
            using (var w = new VamWorld())
            {
                JSONNode reply = w.Bridge.T_Dispatch(Payload("vam_adapter_vpb_get_item_tags"), "r-1");
                Assert.NotEqual("unknown tool 'vam_adapter_vpb_get_item_tags'", reply["error"].Value);
            }
        }

        static string RepoRoot([System.Runtime.CompilerServices.CallerFilePath] string here = "")
        {
            return System.IO.Path.GetFullPath(
                System.IO.Path.Combine(System.IO.Path.GetDirectoryName(here), "..", ".."));
        }

        /// <summary>Who answered: ok, category, the refusal in the handler's own words, and the
        /// NAMES of the content fields (their values carry clocks and timings).</summary>
        static string Fingerprint(VamWorld w, string op)
        {
            JSONNode r;
            try { r = w.Bridge.T_Dispatch(Payload(op), "e-1"); }
            catch (System.Exception e) { return "threw " + e.GetType().Name; }
            if (r == null) return "null";
            if (VamMcpBridge.T_IsAsyncPending(r)) return "<answers later>";
            var keys = new List<string>();
            JSONClass content = r["content"] as JSONClass;
            if (content != null) foreach (string key in content.Keys) keys.Add(key);
            keys.Sort(System.StringComparer.Ordinal);
            string error = r["error"].Value.Replace(w.Root, "<ROOT>");
            return r["ok"].Value + " | " + r["category"].Value + " | " + error + " | "
                + string.Join(",", keys.ToArray());
        }

        /// <summary>Each op's reply to EMPTY arguments in a fresh world: which handler answered.</summary>
        static JSONClass EmptyArgumentReplies()
        {
            var got = new JSONClass();
            foreach (string op in VamMcpBridge.T_OpNames())
            {
                using (var w = new VamWorld())
                {
                    got[op] = Fingerprint(w, op);
                }
            }
            return got;
        }

        [Fact]
        public void Each_op_reaches_the_handler_it_reached_before_the_move()
        {
            // Review I1: an entry running ANOTHER op's handler (content-status -> FindMorphsOp,
            // package_status <-> unregister_package) passed every other test. Each handler refuses
            // empty arguments in its own words, so the reply names who answered. Recorded from the
            // registry right after the move, which re-ran byte for byte from the old switch
            // (scripts/extract_op_registry.py); re-record with VAM_OP_EMPTY_RECORD=1.
            string file = System.IO.Path.Combine(
                RepoRoot(), "tests", "fixtures", "bridge-empty-argument-replies.json");
            JSONClass got = EmptyArgumentReplies();
            if (System.Environment.GetEnvironmentVariable("VAM_OP_EMPTY_RECORD") == "1")
            {
                Assert.Equal(got.ToString(""), EmptyArgumentReplies().ToString(""));  // stable
                System.IO.File.WriteAllText(file, got.ToString("") + "\n");
            }
            JSONNode expected = JSON.Parse(System.IO.File.ReadAllText(file));
            var problems = new List<string>();
            foreach (string op in VamMcpBridge.T_OpNames())
                if (expected[op].Value != got[op].Value)
                    problems.Add(op + ": " + got[op].Value + "  (recorded: " + expected[op].Value + ")");
            Assert.Equal(expected.Count, VamMcpBridge.T_OpNames().Length);
            Assert.True(problems.Count == 0, string.Join("\n", problems.ToArray()));
        }

        [Fact]
        public void Every_registered_op_reaches_a_handler()
        {
            // Not "unknown tool" for any registered name: the registry's lookup and its entries
            // agree. Handlers may refuse the empty arguments; that is their business.
            using (var w = new VamWorld())
            {
                foreach (string op in VamMcpBridge.T_OpNames())
                {
                    if (op == "batch" || op == "ui") continue;  // need arguments to stay sync
                    JSONNode reply;
                    try { reply = w.Bridge.T_Dispatch(Payload(op), "r-" + op); }
                    catch (System.Exception) { continue; }  // a handler throwing is still reached
                    if (ReferenceEquals(reply, null)) continue;
                    Assert.NotEqual("unknown tool '" + op + "'", reply["error"].Value);
                }
            }
        }
    }
}
