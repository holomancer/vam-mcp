// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P3-31: `load_scene` must not return while atom uids are still settling.
//
// MEASURED FIRST, not theorised (docs/evidence/p3-30-uid-timing-2026-07-28.json): on a COLD
// instance VaM renames the scene's Person atom about a second AFTER the settle gate passes --
// `Person` -> `Girl` -- with the atom COUNT unchanged at 18 throughout. So it is a rename, and an
// agent resolving a uid the moment load_scene returns holds a handle that dies.
//
// THE FIXTURE HAS TO BE ABLE TO STAGE THE RENAME or these tests would prove nothing, so the
// coroutine is stepped BY HAND (MoveNext) and the atom registry is mutated between steps -- the
// same shape as the live sequence.
using System.Collections;
using MVR.FileManagement;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class UidSettleTests
    {
        const string ScenePath = "Saves/scene/Settle.json";

        static IEnumerator StartLoad(VamWorld w)
        {
            FileManager.Stub_FileText[ScenePath] = "{\"atoms\":[]}";
            SuperController.singleton.isLoading = false;
            SuperController.singleton.LoadedSceneName = "Settle";

            var payload = new JSONClass();
            payload["tool"] = "load_scene";
            payload["arguments"] = Args.Of("path", ScenePath, "timeout", "60.0");
            w.Bridge.T_Dispatch(payload, "settle-1");
            return w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1];
        }

        static void Rename(VamWorld w, string from, string to)
        {
            Atom atom = w.Controller.Stub_Atoms[from];
            w.Controller.Stub_Atoms.Remove(from);
            atom.uid = to;
            w.Controller.Stub_Atoms[to] = atom;
        }

        [Fact]
        public void ASTABLEAtomSetLetsTheLoadReturn()
        {
            // The direction that keeps the gate usable: nothing moving, so it must not hang.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");
                Coro.RunToCompletion(StartLoad(w));

                JSONNode content = w.Bridge.LastReply["content"];
                Assert.True(content["ready"].AsBool);
                Assert.True(content["uidStable"].AsBool);
            }
        }

        [Fact]
        public void ARenameMIDLOADIsWaitedOutAndTheFinalUidIsTheONEReported()
        {
            // THE ACTUAL BUG, reproduced: the atom is renamed while the load is still running, and
            // the op must not return until the set has stopped changing.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");
                IEnumerator routine = StartLoad(w);

                bool renamed = false;
                int frames = 0;
                while (routine.MoveNext())
                {
                    frames++;
                    Time.frameCount++;
                    // Rename once the gate has had time to pass -- exactly the live ordering.
                    if (!renamed && frames > 40)
                    {
                        Rename(w, "Person", "Girl");
                        renamed = true;
                    }
                    Assert.True(frames < 3000, "load coroutine never finished");
                }

                Assert.True(renamed, "the fixture never staged the rename; the test proves nothing");
                JSONNode content = w.Bridge.LastReply["content"];
                Assert.True(content["uidStable"].AsBool);
                // It waited PAST the rename: more than the two samples a never-changing set needs.
                Assert.True(content["uidSamples"].AsInt > 2,
                    "expected extra samples after the rename, got " + content["uidSamples"].AsInt);
                Assert.True(w.Controller.Stub_Atoms.ContainsKey("Girl"));
            }
        }

        [Fact]
        public void TheTwoWAITSAreReportedSEPARATELY()
        {
            // Two clocks are not one clock: `waitedSec` is the commit wait and `uidSettleSec` is the
            // stability wait. Collapsing them would hide which half was slow.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");
                Coro.RunToCompletion(StartLoad(w));

                string serialised = w.Bridge.LastReply["content"].ToString("");
                Assert.Contains("waitedSec", serialised);
                Assert.Contains("uidSettleSec", serialised);
            }
        }

        [Fact]
        public void ReORDERINGTheSameAtomsIsNOTAChange()
        {
            // A mutation removing the sort SURVIVED twice: first because nothing produced the same
            // set in a different order, then because removing and re-adding a Dictionary key reuses
            // the slot and does not reorder anything. The FIXTURE was what could not stage the
            // condition, so the stub gained an explicit order-reversal rather than the assertion
            // being weakened. Real VaM promises no GetAtoms() order.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Alpha");
                w.AddPersonWithGeometry("Beta");
                w.AddPersonWithGeometry("Gamma");
                string forward = VamMcpBridge.T_AtomUidFingerprint(w.Controller);

                w.Controller.Stub_ReverseAtomOrder = true;
                string reversed = VamMcpBridge.T_AtomUidFingerprint(w.Controller);

                Assert.Equal(forward, reversed);
            }
        }

        [Fact]
        public void AnUNSETTLEDSetIsREPORTEDRatherThanHidden()
        {
            // If the uids never stop moving, that is an OBSERVATION the caller needs -- not
            // something to bury behind ready=true.
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");
                IEnumerator routine = StartLoad(w);

                int frames = 0;
                int n = 0;
                while (routine.MoveNext())
                {
                    frames++;
                    Time.frameCount++;
                    // Rename on every step, so the set NEVER settles within the budget.
                    if (frames % 25 == 0)
                    {
                        Rename(w, n == 0 ? "Person" : "P" + n, "P" + (n + 1));
                        n++;
                    }
                    Assert.True(frames < 6000, "load coroutine never finished");
                }

                JSONNode content = w.Bridge.LastReply["content"];
                Assert.False(content["uidStable"].AsBool);
            }
        }
    }
}
