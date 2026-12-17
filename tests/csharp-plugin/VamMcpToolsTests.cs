// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The helper library a plugin author drops in (VamMcpTools.cs, pre-launch spec 7, Task 12).
// Every test drives it the way the vam-mcp bridge does: write vamMcpArgs, fire vamMcpInvoke, read
// vamMcpResult (and re-read it while "pending").
using System;
using System.Collections.Generic;
using SimpleJSON;
using VamMcpToolkit;

namespace McpToolsSample.Tests
{
    public class Host : MVRScript { }

    public class VamMcpToolsTests
    {
        static Host NewHost()
        {
            SuperController.singleton = new SuperController();
            return new Host();
        }

        static VamMcpTools Echo(Host host)
        {
            var tools = new VamMcpTools(host);
            tools.Tool("echo").Title("Echo").Description("Returns the text.").Read()
                .Arg("text", VamMcpTools.ArgType.String, true, "The text.")
                .Handler(delegate (VamMcpTools.Args a)
                {
                    var c = new JSONClass();
                    c["text"] = a.Str("text");
                    return VamMcpTools.Ok(c);
                });
            return tools;
        }

        static JSONNode Call(Host host, string args)
        {
            host.GetStringJSONParam("vamMcpArgs").val = args;
            host.CallAction("vamMcpInvoke");
            return JSON.Parse(host.GetStringJSONParam("vamMcpResult").val);
        }

        // ------------------------------------------------------------------- the manifest
        [Fact]
        public void The_manifest_carries_the_marker_the_abi_version_and_the_library_version()
        {
            var host = NewHost();
            Echo(host).Register();
            var m = JSON.Parse(host.GetStringJSONParam("vamMcpManifest").val);
            Assert.Equal("true", m["vam_mcp_manifest"].Value);
            Assert.Equal("1", m["abiVersion"].Value);
            Assert.Equal("VamMcpTools/" + VamMcpTools.LibraryVersion, m["library"].Value);
            var tool = m["tools"][0];
            Assert.Equal("echo", tool["name"].Value);
            Assert.Equal("Echo", tool["title"].Value);
            Assert.Equal("read", tool["permissionClass"].Value);
            Assert.Equal("string", tool["inputSchema"]["properties"]["text"]["type"].Value);
            Assert.Equal("The text.", tool["inputSchema"]["properties"]["text"]["description"].Value);
            Assert.Equal("text", tool["inputSchema"]["required"][0].Value);
        }

        [Fact]
        public void A_tool_is_destructive_unless_it_says_otherwise_and_a_job_requires_polling()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("poke").Description("d").Handler(delegate { return VamMcpTools.Ok(null); });
            tools.Tool("slow").Description("d").Job(delegate { return new Frames(1); });
            tools.Register();
            var m = JSON.Parse(host.GetStringJSONParam("vamMcpManifest").val);
            Assert.Equal("destructive", m["tools"][0]["permissionClass"].Value);
            Assert.Equal("true", m["tools"][1]["requiresPolling"].Value);
        }

        [Fact]
        public void A_declared_output_schema_is_carried_as_an_object()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("count").Description("d").Read()
                .Output("{\"type\":\"object\",\"properties\":{\"n\":{\"type\":\"integer\"}}}")
                .Handler(delegate { return VamMcpTools.Ok(null); });
            tools.Register();
            var m = JSON.Parse(host.GetStringJSONParam("vamMcpManifest").val);
            Assert.Equal("integer", m["tools"][0]["outputSchema"]["properties"]["n"]["type"].Value);
        }

        [Fact]
        public void The_four_abi_storables_are_registered_and_never_saved()
        {
            var host = NewHost();
            Echo(host).Register();
            foreach (var name in new[] { "vamMcpManifest", "vamMcpArgs", "vamMcpResult" })
            {
                var p = host.GetStringJSONParam(name);
                Assert.NotNull(p);
                Assert.False(p.isStorable, name);
                Assert.False(p.isRestorable, name);
            }
            Assert.NotNull(host.GetAction("vamMcpInvoke"));
        }

        [Fact]
        public void A_tool_added_after_Register_is_refused_loudly()
        {
            var host = NewHost();
            var tools = Echo(host);
            tools.Register();
            Assert.Throws<InvalidOperationException>(delegate { tools.Tool("late"); });
        }

        // ------------------------------------------------------------------- dispatch
        [Fact]
        public void A_call_runs_its_handler_and_echoes_the_call_id()
        {
            var host = NewHost();
            Echo(host).Register();
            var r = Call(host, "{\"text\":\"hi\",\"tool\":\"echo\",\"callId\":\"c1\"}");
            Assert.Equal("ok", r["status"].Value);
            Assert.Equal("hi", r["content"]["text"].Value);
            Assert.Equal("c1", r["callId"].Value);
        }

        [Fact]
        public void An_unknown_tool_is_an_error_naming_it_with_the_call_id()
        {
            var host = NewHost();
            Echo(host).Register();
            var r = Call(host, "{\"tool\":\"nope\",\"callId\":\"c2\"}");
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("nope", r["error"].Value);
            Assert.Equal("c2", r["callId"].Value);
        }

        [Fact]
        public void A_missing_required_argument_is_an_error_naming_it()
        {
            var host = NewHost();
            Echo(host).Register();
            var r = Call(host, "{\"tool\":\"echo\",\"callId\":\"c3\"}");
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("'text'", r["error"].Value);
            Assert.Equal("c3", r["callId"].Value);
        }

        [Fact]
        public void An_unknown_argument_is_refused_but_the_hubs_own_keys_are_not()
        {
            var host = NewHost();
            Echo(host).Register();
            var r = Call(host, "{\"tool\":\"echo\",\"callId\":\"c4\",\"text\":\"a\",\"txet\":\"b\"}");
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("'txet'", r["error"].Value);
        }

        [Fact]
        public void Arguments_are_coerced_from_the_quoted_strings_SimpleJSON_carries()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("typed").Description("d")
                .Arg("f", VamMcpTools.ArgType.Number, true, "f")
                .Arg("i", VamMcpTools.ArgType.Integer, true, "i")
                .Arg("b", VamMcpTools.ArgType.Boolean, true, "b")
                .Handler(delegate (VamMcpTools.Args a)
                {
                    var c = new JSONClass();
                    c["sum"] = (a.Num("f") + a.Int("i")).ToString(System.Globalization.CultureInfo.InvariantCulture);
                    c["b"] = a.Bool("b") ? "yes" : "no";
                    return VamMcpTools.Ok(c);
                });
            tools.Register();
            var r = Call(host, "{\"tool\":\"typed\",\"callId\":\"c\",\"f\":\"1.5\",\"i\":\"2\",\"b\":\"true\"}");
            Assert.Equal("ok", r["status"].Value);
            Assert.Equal("3.5", r["content"]["sum"].Value);
            Assert.Equal("yes", r["content"]["b"].Value);
        }

        [Theory]
        [InlineData("{\"tool\":\"typed\",\"callId\":\"c\",\"f\":\"x\",\"i\":\"2\",\"b\":\"true\"}", "'f'")]
        [InlineData("{\"tool\":\"typed\",\"callId\":\"c\",\"f\":\"1\",\"i\":\"2.5\",\"b\":\"true\"}", "'i'")]
        [InlineData("{\"tool\":\"typed\",\"callId\":\"c\",\"f\":\"1\",\"i\":\"2\",\"b\":\"maybe\"}", "'b'")]
        public void A_value_of_the_wrong_type_is_an_error_naming_the_argument(string args, string named)
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("typed").Description("d")
                .Arg("f", VamMcpTools.ArgType.Number, true, "f")
                .Arg("i", VamMcpTools.ArgType.Integer, true, "i")
                .Arg("b", VamMcpTools.ArgType.Boolean, true, "b")
                .Handler(delegate { return VamMcpTools.Ok(null); });
            tools.Register();
            var r = Call(host, args);
            Assert.Equal("error", r["status"].Value);
            Assert.Contains(named, r["error"].Value);
        }

        [Fact]
        public void A_handler_exception_is_an_error_with_a_next_step_not_a_crash()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("boom").Description("d")
                .Handler(delegate { throw new InvalidOperationException("no atom called Bob"); });
            tools.Register();
            var r = Call(host, "{\"tool\":\"boom\",\"callId\":\"c5\"}");
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("no atom called Bob", r["error"].Value);
            Assert.Contains("boom", r["error"].Value);
            Assert.Equal("c5", r["callId"].Value);
        }

        [Fact]
        public void A_handler_that_returns_nothing_is_an_error()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("none").Description("d").Handler(delegate { return null; });
            tools.Register();
            Assert.Equal("error", Call(host, "{\"tool\":\"none\",\"callId\":\"c\"}")["status"].Value);
        }

        [Theory]
        [InlineData("not json")]
        [InlineData("[1,2]")]
        [InlineData("")]
        public void Arguments_that_are_not_a_json_object_are_an_error(string args)
        {
            var host = NewHost();
            Echo(host).Register();
            Assert.Equal("error", Call(host, args)["status"].Value);
        }

        // ------------------------------------------------------------------- jobs
        public class Frames : VamMcpTools.Job
        {
            int _left;
            public Frames(int n) { _left = n; }
            public override VamMcpTools.Result Step()
            {
                if (--_left > 0) return null;
                return VamMcpTools.Ok(new JSONData("done"));
            }
        }

        [Fact]
        public void A_job_answers_pending_then_finishes_from_Tick_with_the_same_call_id()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("slow").Description("d").Job(delegate { return new Frames(3); });
            tools.Register();
            var r = Call(host, "{\"tool\":\"slow\",\"callId\":\"j1\"}");
            Assert.Equal("pending", r["status"].Value);
            Assert.Equal("j1", r["callId"].Value);
            tools.Tick();
            tools.Tick();
            Assert.Equal("pending", JSON.Parse(host.GetStringJSONParam("vamMcpResult").val)["status"].Value);
            tools.Tick();
            var done = JSON.Parse(host.GetStringJSONParam("vamMcpResult").val);
            Assert.Equal("ok", done["status"].Value);
            Assert.Equal("done", done["content"].Value);
            Assert.Equal("j1", done["callId"].Value);
            tools.Tick();   // idle: nothing changes, nothing throws
            Assert.Equal("ok", JSON.Parse(host.GetStringJSONParam("vamMcpResult").val)["status"].Value);
        }

        [Fact]
        public void A_second_call_while_a_job_runs_is_refused_and_the_job_still_finishes()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("slow").Description("d").Job(delegate { return new Frames(2); });
            tools.Register();
            Call(host, "{\"tool\":\"slow\",\"callId\":\"j1\"}");
            var busy = Call(host, "{\"tool\":\"slow\",\"callId\":\"j2\"}");
            Assert.Equal("error", busy["status"].Value);
            Assert.Contains("busy", busy["error"].Value);
            Assert.Equal("j2", busy["callId"].Value);
            tools.Tick();
            tools.Tick();
            var done = JSON.Parse(host.GetStringJSONParam("vamMcpResult").val);
            Assert.Equal("ok", done["status"].Value);
            Assert.Equal("j1", done["callId"].Value);
        }

        static VamMcpTools Mixed(Host host)
        {
            var tools = new VamMcpTools(host);
            tools.Tool("slow").Description("d").Job(delegate { return new Frames(3); });
            tools.Tool("mixed").Description("d").Arg("mode", VamMcpTools.ArgType.String, true, "m")
                .Job(delegate (VamMcpTools.Args a) { return a.Str("mode") == "quick" ? new Frames(1) : new Frames(2); })
                .InstantWhen(delegate (VamMcpTools.Args a) { return a.Str("mode") == "quick"; });
            tools.Register();
            return tools;
        }

        [Fact]
        public void An_instant_call_answers_at_once_even_while_another_job_runs()
        {
            var host = NewHost();
            var tools = Mixed(host);
            Call(host, "{\"tool\":\"slow\",\"callId\":\"j1\"}");
            var quick = Call(host, "{\"tool\":\"mixed\",\"mode\":\"quick\",\"callId\":\"j2\"}");
            Assert.Equal("ok", quick["status"].Value);
            Assert.Equal("done", quick["content"].Value);
            Assert.Equal("j2", quick["callId"].Value);
            tools.Tick();
            tools.Tick();
            tools.Tick();
            var done = JSON.Parse(host.GetStringJSONParam("vamMcpResult").val);
            Assert.Equal("ok", done["status"].Value);
            Assert.Equal("j1", done["callId"].Value);
        }

        [Fact]
        public void A_slow_call_of_a_tool_with_instant_calls_is_still_refused_while_a_job_runs()
        {
            var host = NewHost();
            Mixed(host);
            Call(host, "{\"tool\":\"slow\",\"callId\":\"j1\"}");
            var slow = Call(host, "{\"tool\":\"mixed\",\"mode\":\"long\",\"callId\":\"j2\"}");
            Assert.Equal("error", slow["status"].Value);
            Assert.Contains("busy", slow["error"].Value);
        }

        [Fact]
        public void An_instant_call_that_does_not_finish_on_its_first_step_is_an_error_and_holds_no_slot()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("liar").Description("d").Job(delegate { return new Frames(2); })
                .InstantWhen(delegate { return true; });
            tools.Tool("slow").Description("d").Job(delegate { return new Frames(1); });
            tools.Register();
            var r = Call(host, "{\"tool\":\"liar\",\"callId\":\"j1\"}");
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("first step", r["error"].Value);
            Assert.Equal("pending", Call(host, "{\"tool\":\"slow\",\"callId\":\"j2\"}")["status"].Value);
        }

        [Fact]
        public void A_throwing_instant_test_counts_as_not_instant()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("slow").Description("d").Job(delegate { return new Frames(3); });
            tools.Tool("odd").Description("d").Job(delegate { return new Frames(1); })
                .InstantWhen(delegate { throw new Exception("bad test"); });
            tools.Register();
            Call(host, "{\"tool\":\"slow\",\"callId\":\"j1\"}");
            var r = Call(host, "{\"tool\":\"odd\",\"callId\":\"j2\"}");
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("busy", r["error"].Value);
        }

        public class Throws : VamMcpTools.Job
        {
            public override VamMcpTools.Result Step() { throw new Exception("gone"); }
        }

        [Fact]
        public void A_job_that_throws_finishes_as_an_error_and_frees_the_slot()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("bad").Description("d").Job(delegate { return new Throws(); });
            tools.Tool("slow").Description("d").Job(delegate { return new Frames(1); });
            tools.Register();
            Call(host, "{\"tool\":\"bad\",\"callId\":\"j1\"}");
            tools.Tick();
            var r = JSON.Parse(host.GetStringJSONParam("vamMcpResult").val);
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("gone", r["error"].Value);
            Assert.Equal("pending", Call(host, "{\"tool\":\"slow\",\"callId\":\"j2\"}")["status"].Value);
        }

        // ------------------------------------------------------------------- Keybindings
        [Fact]
        public void No_tool_is_a_Keybindings_command_unless_it_opts_in()
        {
            var host = NewHost();
            var tools = Echo(host);
            tools.Tool("reset").Description("d").Handler(delegate { return VamMcpTools.Ok(null); });
            tools.Register();
            var bindings = new List<object>();
            tools.AddBindings(bindings);
            Assert.Empty(bindings);
        }

        [Fact]
        public void An_argument_less_tool_that_opts_in_is_a_Keybindings_command_that_runs_it()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            int ran = 0;
            tools.Tool("reset").Description("d").KeybindingCommand()
                .Handler(delegate { ran++; return VamMcpTools.Ok(null); });
            tools.Register();
            var bindings = new List<object>();
            tools.AddBindings(bindings);
            JSONStorableAction action = null;
            foreach (var b in bindings) if (b is JSONStorableAction) action = (JSONStorableAction)b;
            Assert.NotNull(action);
            Assert.Equal("reset", action.name);
            action.actionCallback();
            Assert.Equal(1, ran);
        }

        [Fact]
        public void A_tool_with_arguments_cannot_be_a_Keybindings_command()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("move").Description("d").KeybindingCommand()
                .Arg("dy", VamMcpTools.ArgType.Number, true, "dy")
                .Handler(delegate { return VamMcpTools.Ok(null); });
            Assert.Throws<InvalidOperationException>(delegate { tools.Register(); });
        }

        [Fact]
        public void Register_announces_a_Keybindings_provider_only_when_one_is_offered()
        {
            var host = NewHost();
            Echo(host).Register();
            Assert.DoesNotContain(SuperController.singleton.Stub_MessagesReceived,
                m => m.Key == "OnActionsProviderAvailable");
            var host2 = NewHost();
            var tools = new VamMcpTools(host2);
            tools.Tool("reset").Description("d").KeybindingCommand()
                .Handler(delegate { return VamMcpTools.Ok(null); });
            tools.Register();
            Assert.Contains(SuperController.singleton.Stub_MessagesReceived,
                m => m.Key == "OnActionsProviderAvailable" && m.Value == (object)host2);
        }

        [Fact]
        public void Dispose_withdraws_the_storables_and_the_Keybindings_provider()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("reset").Description("d").KeybindingCommand()
                .Handler(delegate { return VamMcpTools.Ok(null); });
            tools.Register();
            tools.Dispose();
            Assert.Null(host.GetStringJSONParam("vamMcpManifest"));
            Assert.Null(host.GetAction("vamMcpInvoke"));
            Assert.Contains(SuperController.singleton.Stub_MessagesReceived,
                m => m.Key == "OnActionsProviderDestroyed");
        }
    }
}
