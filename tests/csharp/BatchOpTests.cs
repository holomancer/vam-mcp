// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P2-09: N ops in ONE wire frame, still one-at-a-time on VaM's main thread.
//
// WHY THIS EXISTS AT ALL, measured rather than assumed: the hub's SerialOpQueue awaits each op to
// completion, so exactly one request is ever in flight and the bridge's maxOpsPerFrame never has
// more than one op to drain. `add_light_rig` pays 30 sequential round trips inside a SINGLE agent
// call (3 lights x 1 add_atom + 8 set_param + 1 set_transform).
//
// THE PROPERTY THAT MATTERS MOST here is not throughput, it is that an ASYNCHRONOUS op can never
// get inside a batch. An async op registers a pending reply that would later answer over the
// BATCH's request id and corrupt this frame's reply, so the refusal has to happen BEFORE dispatch.
// The test for that carries its own control: the same payload dispatched directly DOES start a
// coroutine, which is what makes "no coroutine started" evidence rather than a vacuous zero.
//
// NOT COVERED HERE: that every op on the allow-list is genuinely synchronous forever. That is a
// property of the list, and the honest guard is the backstop in BatchOp plus this file's async
// refusal test -- a list can still rot if someone makes a listed op asynchronous.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class BatchOpTests
    {
        static JSONClass Op(string tool, JSONClass args)
        {
            var o = new JSONClass();
            o["tool"] = tool;
            o["arguments"] = args ?? new JSONClass();
            return o;
        }

        static JSONNode RunBatch(VamWorld w, params JSONClass[] ops)
        {
            var arr = new JSONArray();
            foreach (JSONClass o in ops) arr.Add(o);
            var args = new JSONClass();
            args["ops"] = arr;
            return w.Bridge.T_Dispatch(Op("batch", args), "b-1");
        }

        static JSONClass MoveHip()
        {
            var args = new JSONClass();
            args["atom"] = "Person";
            args["controller"] = "hipControl";
            var v = new JSONClass();
            v["x"].AsFloat = 1; v["y"].AsFloat = 2; v["z"].AsFloat = 3;
            args["position"] = v;
            return args;
        }

        [Fact]
        public void EveryOpRUNSAndEachResultComesBackInOrder()
        {
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Mia");

                JSONNode reply = RunBatch(w,
                    Op("ping", null),
                    Op("list_atoms", null),
                    Op("ping", null));

                Assert.True(reply["ok"].AsBool);
                JSONNode c = reply["content"];
                Assert.Equal(3, c["count"].AsInt);
                Assert.Equal(3, c["okCount"].AsInt);
                // Indices map results back to the submitted ops -- a caller with 8 results and no
                // ordering cannot tell which one failed.
                Assert.Equal(0, c["ops"][0]["index"].AsInt);
                Assert.Equal("list_atoms", c["ops"][1]["tool"].Value);
                // The middle op REALLY executed: its content names the atom this world contains.
                // Asserting only ok=true would pass against an op that did nothing at all.
                Assert.Contains("Mia", c["ops"][1]["result"]["content"].ToString(""));
            }
        }

        [Fact]
        public void ABatchAnswersSYNCHRONOUSLYSoItCannotCollideWithADeferredReply()
        {
            using (var w = new VamWorld())
            {
                JSONNode reply = RunBatch(w, Op("ping", null));

                Assert.False(VamMcpBridge.T_IsAsyncPending(reply));
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void AnASYNCOpIsRefusedBEFOREItsCoroutineCanStart()
        {
            // THE corruption guard. A started coroutine would answer over the batch's request id.
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "hipControl");

                JSONNode reply = RunBatch(w, Op("ping", null), Op("transform", MoveHip()));

                JSONNode failed = reply["content"]["ops"][1]["result"];
                Assert.False(failed["ok"].AsBool);
                Assert.Equal("not_batchable", failed["category"].Value);
                // The evidence: nothing was started. Refusing AFTER dispatch would be too late.
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
                // ...and the ops around it still ran.
                Assert.True(reply["content"]["ops"][0]["result"]["ok"].AsBool);
            }
        }

        [Fact]
        public void CONTROL_ThatSamePayloadDoesStartACoroutineOnItsOwn()
        {
            // Without this, "no coroutine started" above proves nothing -- it would read the same
            // way if `transform` were synchronous, or if the args were too malformed to get that
            // far. This shows the refusal is what stopped it.
            using (var w = new VamWorld())
            {
                w.AddPerson("Person", "hipControl");

                JSONNode direct = w.Bridge.T_Dispatch(Op("transform", MoveHip()), "t-1");

                Assert.True(VamMcpBridge.T_IsAsyncPending(direct));
                Assert.Single(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void ANestedBatchIsRefused()
        {
            // Nesting would make the cap meaningless and the recursion unbounded.
            using (var w = new VamWorld())
            {
                var inner = new JSONClass();
                inner["ops"] = new JSONArray();

                JSONNode reply = RunBatch(w, Op("batch", inner));

                Assert.Equal("not_batchable", reply["content"]["ops"][0]["result"]["category"].Value);
            }
        }

        [Fact]
        public void AnOverCapBatchIsRefusedWHOLESALEAndRunsNothing()
        {
            // N ops take a single queue slot but occupy the lane for N ops' work, so an uncapped
            // batch would defeat the queue's round-robin fairness.
            using (var w = new VamWorld())
            {
                var ops = new JSONClass[VamMcpBridge.MaxBatchOps + 1];
                for (int i = 0; i < ops.Length; i++) ops[i] = Op("ping", null);

                JSONNode reply = RunBatch(w, ops);

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
                // Refused as a unit: a partially-executed over-cap batch would be the worst of both.
                Assert.DoesNotContain("okCount", reply.ToString(""));
            }
        }

        [Fact]
        public void ABatchAtTheCapIsAccepted()
        {
            // The other direction of the gate: the cap must be inclusive, or the advertised limit
            // is off by one from the one enforced.
            using (var w = new VamWorld())
            {
                var ops = new JSONClass[VamMcpBridge.MaxBatchOps];
                for (int i = 0; i < ops.Length; i++) ops[i] = Op("ping", null);

                JSONNode reply = RunBatch(w, ops);

                Assert.True(reply["ok"].AsBool);
                Assert.Equal(VamMcpBridge.MaxBatchOps, reply["content"]["okCount"].AsInt);
            }
        }

        [Fact]
        public void AnEmptyBatchIsRefused()
        {
            using (var w = new VamWorld())
            {
                JSONNode reply = RunBatch(w);

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
            }
        }

        [Fact]
        public void AFailingOpDoesNotABORTTheOnesAfterIt()
        {
            // Per-op results are the entire point: the caller needs to know WHICH of the N failed.
            using (var w = new VamWorld())
            {
                JSONNode reply = RunBatch(w,
                    Op("get_param", Args.Of("atom", "NoSuchAtom", "storable", "s", "param", "p")),
                    Op("ping", null));

                JSONNode c = reply["content"];
                Assert.Equal(2, c["count"].AsInt);
                Assert.Equal(1, c["okCount"].AsInt);
                Assert.False(c["ops"][0]["result"]["ok"].AsBool);
                Assert.True(c["ops"][1]["result"]["ok"].AsBool);
            }
        }
    }
}
