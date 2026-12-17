// Cross-tier wire fixtures (pre-launch spec section 8), the bridge's half.
//
// scripts/wire_fixtures.py records the exact frames the hub sends -- for every published tool, one
// probe per mode, and for the hub's senders that are not tools -- into tests/fixtures/wire/. This
// test replays each probe's frames, IN ORDER, into the REAL bridge dispatcher in one stock world
// (WireWorld.cs), and:
//
//   * fails on an op the bridge does not know, by its exact "unknown tool" reply, also inside a
//     batch (where a sub-op's refusal sits in content.ops[i].result);
//   * fails on any op in the bridge's dispatch table that no fixture sends and NotRecorded does not
//     explain, so a new op cannot be added without a fixture;
//   * with VAM_WIRE_RECORD=1, writes each reply to tests/fixtures/wire/replies/<name>.json (the
//     Python side then attaches arguments, masks clock values and replays them against the hub);
//   * otherwise compares each reply's SHAPE (ok, category, every key path) with the recording and
//     reports REMOVED keys apart from ADDED ones: a removed key may be one the hub reads.
//
// It also pins the outer message format (envelope.json: a whole request frame from the hub, decoded
// here; the whole response frame written back) and the plugin_stall EVENT the bridge sends.
using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.RegularExpressions;
using SimpleJSON;
using VamMcp;

namespace VamMcp.Tests
{
    public class WireFixtureTests
    {
        /// <summary>Ops the bridge dispatches that no fixture sends, and why.</summary>
        static readonly Dictionary<string, string> NotRecorded = new Dictionary<string, string>
        {
            { "content-status", "sent only by live-test scripts (scripts/p3_*), never by the hub" },
            { "package_status", "sent only by live-test scripts (scripts/p2_07_*, p3_*), never by the hub" },
            { "unregister_package", "a live-test fixture (P3-25) armed by scripts, never sent by the hub" },
            { "last_load", "sent by vam_process status only while a scene load is tracked (2026-11-20): "
                + "its probe needs a load in flight, which the recorder does not stage" },
            { "engagement", "the hub reaches it only through sample's engagement metric, which runs it "
                + "inside the bridge (vam_core_watch#engagement pins that frame)" },
        };

        const string ReRecord =
            "Before re-recording, check the hub does not read what changed: "
            + "python scripts/wire_fixtures.py --record";

        static string RepoRoot([CallerFilePath] string here = "")
        {
            return Path.GetFullPath(Path.Combine(Path.GetDirectoryName(here), "..", ".."));
        }

        static string WireDir { get { return Path.Combine(RepoRoot(), "tests", "fixtures", "wire"); } }

        static bool Recording
        {
            get { return Environment.GetEnvironmentVariable("VAM_WIRE_RECORD") == "1"; }
        }

        static IEnumerable<string> FixtureFiles()
        {
            foreach (string f in Directory.GetFiles(WireDir, "*.json"))
                if (Path.GetFileName(f) != "envelope.json" && Path.GetFileName(f) != "hub-status.json") yield return f;
        }

        /// <summary>Dispatch one frame in an existing world; the reply, or a synthetic note.</summary>
        static JSONNode Dispatch(VamWorld w, string op, JSONNode args, string id)
        {
            var payload = new JSONClass();
            payload["tool"] = op;
            payload["arguments"] = args ?? new JSONClass();
            int started = w.Bridge.Stub_StartedCoroutines.Count;
            JSONNode reply;
            try
            {
                reply = w.Bridge.T_Dispatch(payload, id);
            }
            catch (Exception e)
            {
                return Note("threw", e.GetType().Name);
            }
            if (reply != null && VamMcpBridge.T_IsAsyncPending(reply))
            {
                try
                {
                    var routines = w.Bridge.Stub_StartedCoroutines;
                    for (int i = started; i < routines.Count; i++)
                        Coro.RunToCompletion((IEnumerator)routines[i], 600);
                }
                catch (Exception e)
                {
                    return Note("pending", e.GetType().Name);
                }
                reply = w.Bridge.ReplyCountFor(id) > 0 ? w.Bridge.LastReply : Note("pending", "no reply");
            }
            string text = reply == null ? "null" : reply.ToString("");
            return JSON.Parse(text.Replace(w.Root.Replace("\\", "\\\\"), "<ROOT>").Replace(w.Root, "<ROOT>"));
        }

        static JSONNode Note(string kind, string detail)
        {
            var n = new JSONClass();
            n["wireNote"] = kind;
            n["detail"] = detail;
            return n;
        }

        /// <summary>An op the bridge did not know, by its exact reply; also inside a batch.</summary>
        static string Unknown(string op, JSONNode reply)
        {
            if (reply == null) return null;
            if (reply["category"].Value == "indeterminate"
                && reply["error"].Value == "unknown tool '" + op + "'")
                return op;
            if (op != "batch") return null;
            JSONArray ops = reply["content"]["ops"].AsArray;
            if (ops == null) return null;
            for (int i = 0; i < ops.Count; i++)
            {
                JSONNode result = ops[i]["result"];
                string sub = ops[i]["tool"].Value;
                bool unknown = result["category"].Value == "indeterminate"
                    && result["error"].Value == "unknown tool '" + sub + "'";
                if (unknown || result["category"].Value == "not_batchable")
                    return "batch sub-op " + sub + " (" + result["error"].Value + ")";
            }
            return null;
        }

        /// <summary>The reply's shape: ok, category, and every key path (values dropped; an array
        /// contributes the union of its elements' paths).</summary>
        static SortedSet<string> Shape(JSONNode reply)
        {
            var paths = new SortedSet<string>(StringComparer.Ordinal);
            if (reply == null) { paths.Add("null"); return paths; }
            paths.Add("ok=" + reply["ok"].Value);
            paths.Add("category=" + reply["category"].Value);
            if (reply["wireNote"].Value != "") paths.Add("note=" + reply["wireNote"].Value);
            Walk(reply["content"], "content", paths);
            return paths;
        }

        static void Walk(JSONNode node, string prefix, SortedSet<string> paths)
        {
            var obj = node as JSONClass;
            if (obj != null)
            {
                foreach (string key in obj.Keys)
                {
                    string path = prefix + "." + key;
                    paths.Add(path);
                    Walk(obj[key], path, paths);
                }
                return;
            }
            var arr = node as JSONArray;
            if (arr != null)
                for (int i = 0; i < arr.Count; i++) Walk(arr[i], prefix + "[]", paths);
        }

        static JSONArray ToArray(IEnumerable<string> items)
        {
            var a = new JSONArray();
            foreach (string s in items) a.Add(s);
            return a;
        }

        static SortedSet<string> FromArray(JSONNode node)
        {
            var set = new SortedSet<string>(StringComparer.Ordinal);
            JSONArray a = node.AsArray;
            if (a != null) for (int i = 0; i < a.Count; i++) set.Add(a[i].Value);
            return set;
        }

        [Fact]
        public void EveryRecordedProbeReachesOpsTheBridgeKnowsWithAStableReply()
        {
            var files = new List<string>(FixtureFiles());
            Assert.True(files.Count > 50, "no wire fixtures found under " + WireDir);
            var problems = new List<string>();
            string replyDir = Path.Combine(WireDir, "replies");
            if (Recording) Directory.CreateDirectory(replyDir);

            foreach (string file in files)
            {
                JSONNode fixture = JSON.Parse(File.ReadAllText(file));
                string name = fixture["name"].Value;
                JSONArray probes = fixture["probes"].AsArray;
                string replyFile = Path.Combine(replyDir, name + ".json");
                JSONNode recordedDoc = File.Exists(replyFile) ? JSON.Parse(File.ReadAllText(replyFile)) : null;
                var outProbes = new JSONArray();
                for (int p = 0; p < probes.Count; p++)
                {
                    string label = probes[p]["label"].Value;
                    JSONArray frames = probes[p]["frames"].AsArray;
                    var entries = new JSONArray();
                    using (var w = new VamWorld())
                    try
                    {
                        WireWorld.Populate(w);
                        for (int i = 0; i < frames.Count; i++)
                        {
                            string op = frames[i]["op"].Value;
                            JSONNode reply = Dispatch(w, op, frames[i]["arguments"], "wire-" + p + "-" + i);
                            string unknown = Unknown(op, reply);
                            if (unknown != null)
                                problems.Add(name + "#" + label + " frame " + i
                                    + ": the bridge does not know " + unknown);
                            var entry = new JSONClass();
                            entry["op"] = op;
                            entry["shape"] = ToArray(Shape(reply));
                            entry["reply"] = reply;
                            entries.Add(entry);
                        }
                    }
                    finally
                    {
                        VamMcpBridge.T_ResetVpbTagSources();   // static: never leak VPB into other tests
                    }
                    var probe = new JSONClass();
                    probe["label"] = label;
                    probe["entries"] = entries;
                    outProbes.Add(probe);

                    if (Recording || recordedDoc == null) continue;
                    JSONNode was = null;
                    JSONArray wasProbes = recordedDoc["probes"].AsArray;
                    for (int k = 0; wasProbes != null && k < wasProbes.Count; k++)
                        if (wasProbes[k]["label"].Value == label) was = wasProbes[k];
                    if (was == null)
                    {
                        problems.Add(name + "#" + label + ": no recorded replies. " + ReRecord);
                        continue;
                    }
                    JSONArray wasEntries = was["entries"].AsArray;
                    if (wasEntries.Count != entries.Count)
                    {
                        problems.Add(name + "#" + label + ": " + entries.Count + " frames now, "
                            + wasEntries.Count + " recorded. " + ReRecord);
                        continue;
                    }
                    for (int i = 0; i < entries.Count; i++)
                    {
                        SortedSet<string> now = FromArray(entries[i]["shape"]);
                        SortedSet<string> then = FromArray(wasEntries[i]["shape"]);
                        var removed = new SortedSet<string>(then, StringComparer.Ordinal);
                        removed.ExceptWith(now);
                        var added = new SortedSet<string>(now, StringComparer.Ordinal);
                        added.ExceptWith(then);
                        if (removed.Count > 0)
                            problems.Add(name + "#" + label + " frame " + i + " ("
                                + entries[i]["op"].Value + "): REMOVED from the reply: "
                                + string.Join(", ", removed) + ". " + ReRecord);
                        if (added.Count > 0)
                            problems.Add(name + "#" + label + " frame " + i + " ("
                                + entries[i]["op"].Value + "): added to the reply: "
                                + string.Join(", ", added) + ". Re-record: python scripts/wire_fixtures.py --record");
                    }
                }
                if (Recording)
                {
                    var doc = new JSONClass();
                    doc["probes"] = outProbes;
                    File.WriteAllText(replyFile, Wire.EscapeControlChars(doc.ToString("")) + "\n");
                }
            }
            Assert.True(problems.Count == 0, string.Join("\n", problems.ToArray()));
        }

        [Fact]
        public void EveryOpTheBridgeDispatchesHasAFixtureOrAReason()
        {
            // Every op in the bridge's registry (OpRegistry.cs): the dispatch table itself.
            var dispatched = new SortedSet<string>(VamMcpBridge.T_OpNames(), StringComparer.Ordinal);
            Assert.True(dispatched.Count > 0, "the bridge's op registry is empty");

            var sent = new HashSet<string>(StringComparer.Ordinal);
            foreach (string file in FixtureFiles())
            {
                JSONArray probes = JSON.Parse(File.ReadAllText(file))["probes"].AsArray;
                for (int p = 0; p < probes.Count; p++)
                {
                    JSONArray frames = probes[p]["frames"].AsArray;
                    for (int i = 0; i < frames.Count; i++)
                    {
                        sent.Add(frames[i]["op"].Value);
                        if (frames[i]["op"].Value != "batch") continue;
                        JSONArray subs = frames[i]["arguments"]["ops"].AsArray;
                        for (int s = 0; subs != null && s < subs.Count; s++) sent.Add(subs[s]["tool"].Value);
                    }
                }
            }
            var missing = new List<string>();
            foreach (string op in dispatched)
                if (!sent.Contains(op) && !NotRecorded.ContainsKey(op)) missing.Add(op);
            Assert.True(missing.Count == 0,
                "bridge ops no fixture sends (add a probe, or a reason in NotRecorded): "
                + string.Join(", ", missing.ToArray()));
            foreach (string op in NotRecorded.Keys)
                Assert.True(dispatched.Contains(op), "NotRecorded names an op the bridge no longer has: " + op);
        }

        static byte[] FromHex(string hex)
        {
            var bytes = new byte[hex.Length / 2];
            for (int i = 0; i < bytes.Length; i++) bytes[i] = Convert.ToByte(hex.Substring(i * 2, 2), 16);
            return bytes;
        }

        static string ToHex(byte[] bytes)
        {
            return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant();
        }

        [Fact]
        public void AWholeRequestFrameFromTheHubDecodesAndIsAnswered()
        {
            string path = Path.Combine(WireDir, "envelope.json");
            JSONNode doc = JSON.Parse(File.ReadAllText(path));
            byte[] bytes = FromHex(doc["request"].Value);
            List<Frame> frames = new FrameReader().Feed(bytes, bytes.Length);
            Assert.Single(frames);
            Assert.Equal(FrameType.Request, frames[0].Type);
            Assert.Equal("wire-envelope", frames[0].Id);
            using (var w = new VamWorld())
            try
            {
                WireWorld.Populate(w);
                JSONNode reply = w.Bridge.T_Dispatch(frames[0].Payload, frames[0].Id);
                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                string response = ToHex(Wire.Encode(Wire.Response(frames[0].Id, reply)));
                if (Recording)
                {
                    doc["response"] = response;
                    File.WriteAllText(path, Wire.EscapeControlChars(doc.ToString("")) + "\n");
                }
            }
            finally
            {
                VamMcpBridge.T_ResetVpbTagSources();
            }
        }

        /// <summary>Final review (UI gaps) I1, end to end: a reply holding raw C0 control
        /// characters (VaM's SimpleJSON writes them raw) is recorded as the bridge frames it, and
        /// tests/test_wire_fixtures.py decodes it with the hub's own reader -- which rejected it
        /// before the encoder escaped them (a connection-fatal WireError).</summary>
        [Fact]
        public void AReplyWithControlCharactersIsRecorded()
        {
            string path = Path.Combine(WireDir, "codec", "control_chars.json");
            var payload = new JSONClass();
            payload["ok"].AsBool = true;
            payload["content"]["text"] = "a\u0001b\u001b[31mred\u001f end";
            string frame = ToHex(Wire.Encode(Wire.Response("wire-cc", payload)));
            if (Recording)
            {
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                var doc = new JSONClass();
                doc["frame"] = frame;
                File.WriteAllText(path, Wire.EscapeControlChars(doc.ToString("")) + "\n");
                return;
            }
            Assert.Equal(frame, JSON.Parse(File.ReadAllText(path))["frame"].Value);
        }

        [Fact]
        public void ThePluginStallEventIsRecorded()
        {
            string path = Path.Combine(WireDir, "events", "plugin_stall.json");
            JSONClass payload = VamMcpBridge.StallEventPayload(
                "atom|Person|plugin#0_Probe", "atom", "Person", "plugin#0_Probe", 2500);
            string frame = ToHex(Wire.Encode(Wire.Event(payload)));
            if (Recording)
            {
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                var doc = new JSONClass();
                doc["frame"] = frame;
                doc["shape"] = ToArray(Shape(payload));
                File.WriteAllText(path, Wire.EscapeControlChars(doc.ToString("")) + "\n");
                return;
            }
            JSONNode recorded = JSON.Parse(File.ReadAllText(path));
            var keys = new SortedSet<string>(StringComparer.Ordinal);
            Walk(payload, "", keys);
            var then = new SortedSet<string>(StringComparer.Ordinal);
            Walk(JSON.Parse(Encoding.UTF8.GetString(FromHex(recorded["frame"].Value), 4,
                FromHex(recorded["frame"].Value).Length - 4))["payload"], "", then);
            Assert.True(keys.SetEquals(then),
                "the plugin_stall event changed shape (the hub's translate_event reads it). " + ReRecord);
        }

        // 1.2 spec B3: the frames a press in VaM sends. The hub's tests read these files and
        // translate_event must accept each one (tests/test_update_wire.py), so the bridge's
        // builder must write exactly these bytes: key order event, mode, setting, on, and `on`
        // as the text SimpleJSON writes for a bool.
        [Theory]
        [InlineData("update_requested_check.json", "check", null, false)]
        [InlineData("update_requested_apply.json", "apply", null, false)]
        [InlineData("update_requested_set_auto_on.json", "set", "auto_update", true)]
        [InlineData("update_requested_set_check_off.json", "set", "update_check", false)]
        public void TheUpdateRequestedEventsAreTheRecordedBytes(string file, string mode, string setting, bool on)
        {
            string path = Path.Combine(WireDir, "events", file);
            JSONClass payload = VamMcpBridge.UpdateRequestPayload(mode, setting, on);
            string frame = ToHex(Wire.Encode(Wire.Event(payload)));
            Assert.Equal(JSON.Parse(File.ReadAllText(path))["frame"].Value, frame);
        }

        // App scope (spec 6.2): a BepInEx plugin's host carries its GUID in `atom`. The hub must
        // derive the SAME provider id from this event as from the sweep row, or a stall on it
        // withdraws nothing (tests/test_wire_fixtures.py reads this file).
        [Fact]
        public void ThePluginStallEventForAnAppHostIsRecorded()
        {
            string path = Path.Combine(WireDir, "events", "plugin_stall_app.json");
            const string guid = "holomancer.vammcp.apptoolssample";
            var route = new JSONClass();
            route["scope"] = "app"; route["atom"] = guid; route["storable"] = "vamMcp";
            JSONClass payload = VamMcpBridge.StallEventPayload(
                VamMcpBridge.T_HostKey(route), "app", guid, "vamMcp", 2500);
            string frame = ToHex(Wire.Encode(Wire.Event(payload)));
            if (Recording)
            {
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                var doc = new JSONClass();
                doc["frame"] = frame;
                File.WriteAllText(path, Wire.EscapeControlChars(doc.ToString("")) + "\n");
                return;
            }
            Assert.True(File.Exists(path), "no recorded app stall event. " + ReRecord);
            Assert.Equal(frame, JSON.Parse(File.ReadAllText(path))["frame"].Value);
        }
    }
}
