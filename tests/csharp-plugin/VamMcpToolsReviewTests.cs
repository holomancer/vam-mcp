// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The review of Task 12 (opus, 2026-11-18): each finding of the helper library, as a test.
using System;
using System.Collections.Generic;
using SimpleJSON;
using VamMcpToolkit;

namespace McpToolsSample.Tests
{
    public class VamMcpToolsReviewTests
    {
        static Host NewHost()
        {
            SuperController.singleton = new SuperController();
            return new Host();
        }

        static JSONNode Call(Host host, string args)
        {
            host.GetStringJSONParam("vamMcpArgs").val = args;
            host.CallAction("vamMcpInvoke");
            return Result(host);
        }

        static JSONNode Result(Host host)
        {
            return JSON.Parse(host.GetStringJSONParam("vamMcpResult").val);
        }

        static void NumberTool(Host host)
        {
            var tools = new VamMcpTools(host);
            tools.Tool("n").Description("d")
                .Arg("f", VamMcpTools.ArgType.Number, false, "f")
                .Arg("i", VamMcpTools.ArgType.Integer, false, "i")
                .Handler(delegate (VamMcpTools.Args a)
                {
                    var c = new JSONClass();
                    c["i"] = a.Int("i").ToString(System.Globalization.CultureInfo.InvariantCulture);
                    return VamMcpTools.Ok(c);
                });
            tools.Register();
        }

        [Theory]
        [InlineData("NaN")]
        [InlineData("Infinity")]
        [InlineData("-Infinity")]
        public void A_non_finite_number_is_refused(string value)
        {
            // I-3: float.TryParse accepts these; a NaN position passes any "too far" guard.
            var host = NewHost();
            NumberTool(host);
            var r = Call(host, "{\"tool\":\"n\",\"callId\":\"c\",\"f\":\"" + value + "\"}");
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("'f'", r["error"].Value);
        }

        [Fact]
        public void An_integral_float_is_an_integer()
        {
            // I-3: the hub's schema check accepts 3.0 as an integer, and json.dumps writes "3.0".
            var host = NewHost();
            NumberTool(host);
            var r = Call(host, "{\"tool\":\"n\",\"callId\":\"c\",\"i\":\"3.0\"}");
            Assert.Equal("ok", r["status"].Value);
            Assert.Equal("3", r["content"]["i"].Value);
        }

        [Fact]
        public void The_arguments_are_consumed_so_a_trigger_cannot_replay_the_last_call()
        {
            // I-4: vamMcpInvoke is an ordinary action; a scene trigger firing it again must not
            // re-run the previous call with its old arguments.
            var host = NewHost();
            int runs = 0;
            var tools = new VamMcpTools(host);
            tools.Tool("poke").Description("d").Handler(delegate { runs++; return VamMcpTools.Ok(null); });
            tools.Register();
            Call(host, "{\"tool\":\"poke\",\"callId\":\"c\"}");
            Assert.Equal("", host.GetStringJSONParam("vamMcpArgs").val);
            host.CallAction("vamMcpInvoke");
            Assert.Equal(1, runs);
            Assert.Equal("error", Result(host)["status"].Value);
        }

        public class Never : VamMcpTools.Job
        {
            public override int MaxSteps { get { return 3; } }
            public override VamMcpTools.Result Step() { return null; }
        }

        [Fact]
        public void A_job_that_never_finishes_times_out_and_frees_the_slot()
        {
            // I-1: the hub stops waiting after its own budget; the slot must not stay busy for ever.
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("hang").Description("d").Job(delegate { return new Never(); });
            tools.Register();
            Call(host, "{\"tool\":\"hang\",\"callId\":\"j\"}");
            for (int i = 0; i < 3; i++) tools.Tick();
            var r = Result(host);
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("did not finish", r["error"].Value);
            Assert.Equal("j", r["callId"].Value);
            Assert.Equal("pending", Call(host, "{\"tool\":\"hang\",\"callId\":\"k\"}")["status"].Value);
        }

        [Fact]
        public void A_running_job_rewrites_pending_each_tick_so_its_slot_recovers()
        {
            // Review M-1: another writer may overwrite the single result slot mid-job.
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("slow").Description("d").Job(delegate { return new VamMcpToolsTests.Frames(5); });
            tools.Register();
            Call(host, "{\"tool\":\"slow\",\"callId\":\"j\"}");
            host.GetStringJSONParam("vamMcpResult").val = "{\"status\":\"error\",\"error\":\"x\"}";
            tools.Tick();
            var r = Result(host);
            Assert.Equal("pending", r["status"].Value);
            Assert.Equal("j", r["callId"].Value);
        }

        [Fact]
        public void Content_text_with_control_characters_is_valid_json()
        {
            // Review M-4: VaM's SimpleJSON escapes only \\ " \n \r \t \b \f, so the library
            // serialises the result itself.
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("ctl").Description("d").Handler(delegate
            {
                var c = new JSONClass();
                c["t"] = "a\u0001b\"c\\d";
                var list = new JSONArray();
                list.Add(new JSONData("x\u0002"));
                c["l"] = list;
                return VamMcpTools.Ok(c);
            });
            tools.Register();
            Call(host, "{\"tool\":\"ctl\",\"callId\":\"c\"}");
            string raw = host.GetStringJSONParam("vamMcpResult").val;
            Assert.Contains("\\u0001", raw);
            Assert.Contains("\\u0002", raw);
            // A STRICT parser (the stub's SimpleJSON does not decode \u escapes; real VaM's does).
            using (var doc = System.Text.Json.JsonDocument.Parse(raw))
            {
                var content = doc.RootElement.GetProperty("content");
                Assert.Equal("a\u0001b\"c\\d", content.GetProperty("t").GetString());
                Assert.Equal("x\u0002", content.GetProperty("l")[0].GetString());
            }
        }

        public class ThrowingNode : JSONData
        {
            public ThrowingNode() : base("") { }
            public override string Value { get { throw new NullReferenceException("null"); } set { } }
        }

        public class UnwritableJob : VamMcpTools.Job
        {
            public override VamMcpTools.Result Step()
            {
                var c = new JSONClass();
                c["x"] = new ThrowingNode();
                return VamMcpTools.Ok(c);
            }
        }

        [Fact]
        public void A_job_result_that_cannot_be_written_becomes_an_error_not_pending_forever()
        {
            // I-2: a result that failed to serialise escaped Tick and left "pending" in the slot.
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("bad").Description("d").Job(delegate { return new UnwritableJob(); });
            tools.Register();
            Call(host, "{\"tool\":\"bad\",\"callId\":\"j\"}");
            tools.Tick();
            var r = Result(host);
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("could not be written", r["error"].Value);
            Assert.Equal("j", r["callId"].Value);
        }

        [Fact]
        public void A_handler_result_that_cannot_be_written_says_the_tool_ran()
        {
            // I-2: never "check the arguments, then try again" after a destructive tool ACTED.
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("acted").Description("d").Handler(delegate
            {
                var c = new JSONClass();
                c["x"] = new ThrowingNode();
                return VamMcpTools.Ok(c);
            });
            tools.Register();
            var r = Call(host, "{\"tool\":\"acted\",\"callId\":\"c\"}");
            Assert.Equal("error", r["status"].Value);
            Assert.Contains("ran but its result could not be written", r["error"].Value);
            Assert.DoesNotContain("try again", r["error"].Value);
        }

        [Theory]
        [InlineData("tool")]
        [InlineData("callId")]
        [InlineData("bad name")]
        public void A_reserved_or_invalid_argument_name_is_refused_at_Register(string name)
        {
            var tools = new VamMcpTools(NewHost());
            tools.Tool("t").Description("d").Arg(name, VamMcpTools.ArgType.String, false, "x")
                .Handler(delegate { return VamMcpTools.Ok(null); });
            Assert.Throws<InvalidOperationException>(delegate { tools.Register(); });
        }

        [Theory]
        [InlineData(-1)]
        [InlineData(6)]
        [InlineData(7)]
        public void An_argument_type_that_is_not_an_ArgType_is_refused_at_Register(int type)
        {
            // Review of the live fix (M-5): with int constants instead of an enum, a stray number
            // compiles, and it used to be published and checked silently as a string.
            var tools = new VamMcpTools(NewHost());
            tools.Tool("t").Description("d").Arg("a", type, false, "x")
                .Handler(delegate { return VamMcpTools.Ok(null); });
            Assert.Throws<InvalidOperationException>(delegate { tools.Register(); });
        }

        [Fact]
        public void A_duplicate_argument_name_is_refused_at_Register()
        {
            var tools = new VamMcpTools(NewHost());
            tools.Tool("t").Description("d")
                .Arg("a", VamMcpTools.ArgType.String, false, "x")
                .Arg("a", VamMcpTools.ArgType.Number, false, "y")
                .Handler(delegate { return VamMcpTools.Ok(null); });
            Assert.Throws<InvalidOperationException>(delegate { tools.Register(); });
        }

        [Theory]
        [InlineData("{\"type\":\"object\"} trailing")]
        [InlineData("{type:\"object\"}")]
        [InlineData("[1,2]")]
        [InlineData("{\"type\":\"object\"")]
        [InlineData("{\"a\":01}")]
        public void An_output_schema_that_is_not_one_strict_JSON_object_is_refused(string schema)
        {
            // Review M-3: the text is spliced into the manifest raw; a bad one would make the hub
            // reject the whole plugin, so it is refused here, loudly.
            var tools = new VamMcpTools(NewHost());
            tools.Tool("t").Description("d").Output(schema).Handler(delegate { return VamMcpTools.Ok(null); });
            Assert.Throws<InvalidOperationException>(delegate { tools.Register(); });
        }

        [Fact]
        public void A_strict_output_schema_with_numbers_and_booleans_is_accepted_raw()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("t").Description("d")
                .Output("{\"type\":\"object\",\"additionalProperties\":false,"
                    + "\"properties\":{\"n\":{\"type\":\"number\",\"minimum\":-1.5e3}}}")
                .Handler(delegate { return VamMcpTools.Ok(null); });
            tools.Register();
            Assert.Contains("\"minimum\":-1.5e3", tools.ManifestJson);
            Assert.Contains("\"additionalProperties\":false", tools.ManifestJson);
        }

        [Theory]
        [InlineData("")]
        [InlineData("has space")]
        [InlineData("a234567890a234567890a234567890a234567890a2345678")]
        public void An_invalid_or_over_long_tool_name_is_refused(string name)
        {
            var tools = new VamMcpTools(NewHost());
            Assert.Throws<ArgumentException>(delegate { tools.Tool(name); });
        }

        [Fact]
        public void A_duplicate_tool_name_and_a_second_Register_are_refused()
        {
            var tools = new VamMcpTools(NewHost());
            tools.Tool("t").Description("d").Handler(delegate { return VamMcpTools.Ok(null); });
            Assert.Throws<ArgumentException>(delegate { tools.Tool("t"); });
            tools.Register();
            Assert.Throws<InvalidOperationException>(delegate { tools.Register(); });
        }

        [Fact]
        public void A_job_that_is_also_a_Keybindings_command_is_refused()
        {
            var tools = new VamMcpTools(NewHost());
            tools.Tool("t").Description("d").KeybindingCommand()
                .Job(delegate { return new VamMcpToolsTests.Frames(1); });
            Assert.Throws<InvalidOperationException>(delegate { tools.Register(); });
        }

        [Fact]
        public void A_job_factory_that_returns_nothing_is_an_error()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("t").Description("d").Job(delegate { return null; });
            tools.Register();
            Assert.Equal("error", Call(host, "{\"tool\":\"t\",\"callId\":\"c\"}")["status"].Value);
        }

        [Fact]
        public void After_Dispose_a_tick_does_nothing_and_the_library_cannot_be_reused()
        {
            // Review M-6.
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("slow").Description("d").Job(delegate { return new VamMcpToolsTests.Frames(2); });
            tools.Register();
            Call(host, "{\"tool\":\"slow\",\"callId\":\"j\"}");
            tools.Dispose();
            tools.Tick();
            Assert.Throws<InvalidOperationException>(delegate { tools.Tool("x"); });
            Assert.Throws<InvalidOperationException>(delegate { tools.Register(); });
        }

        [Fact]
        public void A_library_disposed_before_Register_cannot_be_used_either()
        {
            // Sweep plugin-side: with Register() done, the "after Register" guard hid the disposed
            // one. Disposed BEFORE Register, only the disposed guard can refuse.
            var tools = new VamMcpTools(NewHost());
            tools.Dispose();
            Assert.Throws<InvalidOperationException>(delegate { tools.Tool("x"); });
        }

        [Fact]
        public void The_Keybindings_list_starts_with_the_namespace()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host, "MyPlugin");
            tools.Tool("reset").Description("d").KeybindingCommand()
                .Handler(delegate { return VamMcpTools.Ok(null); });
            tools.Register();
            var bindings = new List<object>();
            tools.AddBindings(bindings);
            var ns = (Dictionary<string, string>)bindings[0];
            Assert.Equal("MyPlugin", ns["Namespace"]);
        }

        [Fact]
        public void A_Keybindings_command_that_fails_is_logged()
        {
            // Review M-5: an Error result was silently dropped.
            var host = NewHost();
            SuperController.Stub_LoggedErrors.Clear();
            var tools = new VamMcpTools(host);
            tools.Tool("reset").Description("d").KeybindingCommand()
                .Handler(delegate { return VamMcpTools.Error("nothing to reset"); });
            tools.Register();
            var bindings = new List<object>();
            tools.AddBindings(bindings);
            ((JSONStorableAction)bindings[1]).actionCallback();
            Assert.Contains(SuperController.Stub_LoggedErrors, m => m.Contains("nothing to reset"));
        }

        [Fact]
        public void The_manifest_is_readable_by_the_author()
        {
            // I-5: the hub refuses an agent's read of vamMcpManifest; the author gets it here.
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("t").Description("d").Handler(delegate { return VamMcpTools.Ok(null); });
            tools.Register();
            Assert.Equal(host.GetStringJSONParam("vamMcpManifest").val, tools.ManifestJson);
        }

        [Fact]
        public void The_hubs_own_keys_are_not_seen_as_unknown_arguments()
        {
            var host = NewHost();
            var tools = new VamMcpTools(host);
            tools.Tool("t").Description("d").Handler(delegate { return VamMcpTools.Ok(null); });
            tools.Register();
            Assert.Equal("ok", Call(host, "{\"tool\":\"t\",\"callId\":\"c\"}")["status"].Value);
        }
    }
}
