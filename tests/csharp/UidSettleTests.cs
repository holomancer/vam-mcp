// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// `load_scene` must not return while atom uids are still settling.
//
// On a COLD instance VaM can rename a scene's Person atom about a second AFTER the commit gate
// passes (`Person` -> `Girl`), with the atom COUNT unchanged. So it is a rename, and an agent
// resolving a uid at that moment would hold a handle that dies.
//
// THE TESTS HAVE TO BE ABLE TO STAGE THE RENAME or they would prove nothing, so the coroutine is
// stepped BY HAND (MoveNext) and the atom registry is changed between steps.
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

        static int SamplesWithNoRename()
        {
            using (var w = new VamWorld())
            {
                w.AddPersonWithGeometry("Person");
                IEnumerator routine = StartLoad(w);
                while (routine.MoveNext()) Time.frameCount++;
                return w.Bridge.LastReply["content"]["uidSamples"].AsInt;
            }
        }

        [Fact]
        public void ARenameMIDLOADIsWaitedOutAndReadsAsStable()
        {
            int quiet = SamplesWithNoRename();
            // The atom is renamed while the load is still running, and the op must not return until
            // the set has stopped changing.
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
                    // Rename once the commit gate has had time to pass, as VaM does.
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
                Assert.True(quiet > 0 && content["uidSamples"].AsInt > quiet,
                    "expected more than the " + quiet + " samples of a load with no rename, got "
                    + content["uidSamples"].AsInt);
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
            // Real VaM promises no GetAtoms() order, so the uids are sorted before they are compared.
            // The stub reverses its order explicitly, because removing and re-adding a Dictionary key
            // reuses the slot and reorders nothing.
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
                    // Rename more often than the set is sampled, so it NEVER settles within the budget.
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
