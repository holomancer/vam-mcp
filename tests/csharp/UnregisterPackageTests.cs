// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
//
// P3-25: the delayed-fire unregister TEST FIXTURE.
//
// It exists to stage the one thing four live sessions never produced spontaneously -- a package
// dropping out of VaM's catalog WHILE `wear_item` is mid-hold -- so the retry that rescues P3-06's
// flakiest failure can finally be exercised end to end.
//
// What matters here is not "does it call UnregisterPackage". It is:
//   * OFF BY DEFAULT, because it breaks VaM's package index on purpose;
//   * it ACKS BEFORE IT FIRES, which is the entire design -- the serial op queue holds the VaM lane
//     for a whole op, so a drop that had to come from the hub could never land mid-hold;
//   * the delay is BOUNDED, so an armed fixture cannot fire during unrelated work later and look
//     like a spontaneous VaM fault;
//   * the drop is VERIFIED BY EFFECT, not assumed from the call returning.
using System.Collections;
using MVR.FileManagement;
using SimpleJSON;
using VamMcp;

namespace VamMcp.Tests
{
    public class UnregisterPackageTests
    {
        const string Pkg = "Creator.Pack.1";
        const string AddonPath = "C:/Games/VaMX/AddonPackages/Creator.Pack.1.var";

        static JSONClass Args(string package, string afterSec = null)
        {
            var a = new JSONClass();
            if (package != null) a["package"] = package;
            if (afterSec != null) a["afterSec"] = afterSec;
            return a;
        }

        static IEnumerator LastRoutine(VamWorld w)
        {
            return w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1];
        }

        [Fact]
        public void ItIsREFUSEDUnlessTheOperatorArmedIt()
        {
            // The default matters more than the feature. An agent must not be able to break VaM's
            // package index, and `freeze` set the precedent for a bridge-only, gated op.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 5);

                JSONNode reply = w.Bridge.T_UnregisterPackageOp(Args(Pkg));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("permission_denied", reply["category"].Value);
                // BY EFFECT: nothing was scheduled and nothing was dropped.
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
                Assert.NotNull(FileManager.GetPackage(Pkg));
            }
        }

        [Fact]
        public void ArmedItACKSIMMEDIATELYAndDropsThePackageLATER()
        {
            // THE WHOLE DESIGN IN ONE TEST. The ack must come back BEFORE the drop, because the
            // caller is about to issue the op this is meant to interfere with; if the op blocked
            // until the drop landed, the serial queue would serialise exactly what must overlap.
            using (var w = new VamWorld())
            {
                w.Bridge.AllowUnregisterPackage = true;
                FileManager.Stub_Install(Pkg, AddonPath, true, 5);

                JSONNode reply = w.Bridge.T_UnregisterPackageOp(Args(Pkg, "0.25"));

                Assert.True(reply["ok"].AsBool);
                Assert.True(reply["content"]["scheduled"].AsBool);
                // STILL REGISTERED at ack time -- the drop has not happened yet.
                Assert.NotNull(FileManager.GetPackage(Pkg));

                Coro.RunToCompletion(LastRoutine(w));

                Assert.Null(FileManager.GetPackage(Pkg));
                Assert.Contains("unregistered", w.Bridge.T_LastUnregisterResult);
            }
        }

        [Fact]
        public void TheDelayIsREALSoItCanLandMidHold()
        {
            // A "delayed" fire that completes on the first frame would drop the package before the
            // op it is meant to interrupt has even started, and the staged test would prove nothing.
            using (var w = new VamWorld())
            {
                w.Bridge.AllowUnregisterPackage = true;
                FileManager.Stub_Install(Pkg, AddonPath, true, 5);

                w.Bridge.T_UnregisterPackageOp(Args(Pkg, "0.5"));
                int frames = Coro.RunToCompletion(LastRoutine(w));

                // Stub time advances one frame per MoveNext at 60fps, so 0.5s is ~30 frames.
                Assert.True(frames > 10, "the drop fired almost immediately; frames=" + frames);
            }
        }

        [Fact]
        public void TheDelayIsBOUNDEDSoAnArmedFixtureCannotFireDuringUnrelatedWork()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.AllowUnregisterPackage = true;
                FileManager.Stub_Install(Pkg, AddonPath, true, 5);

                JSONNode reply = w.Bridge.T_UnregisterPackageOp(Args(Pkg, "600"));

                Assert.True(reply["content"]["afterSec"].AsFloat <= 30f,
                    "a 10-minute arm would fire during unrelated work and look like a VaM fault");
            }
        }

        [Fact]
        public void DroppingAPackageVaMDoesNotHaveIsReportedNotSilentlyCalledSuccess()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.AllowUnregisterPackage = true;

                w.Bridge.T_UnregisterPackageOp(Args("Nobody.Nothing.1", "0"));
                Coro.RunToCompletion(LastRoutine(w));

                Assert.Contains("not-registered", w.Bridge.T_LastUnregisterResult);
            }
        }

        [Fact]
        public void AnUnregisterThatDidNotTAKEIsReportedNotAssumed()
        {
            // The op re-reads the index after unregistering rather than trusting the call. Without
            // this the "still-registered" branch was unreachable and a mutation that replaced the
            // read-back with a hardcoded "unregistered" SURVIVED -- the check existed but nothing
            // could enter it. Real causes: VaM holding another reference, or a VPB hook
            // re-registering. A drop that silently did not happen is worse than one that never ran,
            // because the test it stages would then prove nothing.
            using (var w = new VamWorld())
            {
                w.Bridge.AllowUnregisterPackage = true;
                FileManager.Stub_Install(Pkg, AddonPath, true, 5);
                FileManager.Stub_UnregisterIsNoOp = true;

                w.Bridge.T_UnregisterPackageOp(Args(Pkg, "0"));
                Coro.RunToCompletion(LastRoutine(w));

                Assert.Contains("still-registered", w.Bridge.T_LastUnregisterResult);
            }
        }

        [Fact]
        public void TheDropREBUILDSThePersonCatalogsOrItStagesNOTHING()
        {
            // THE LESSON FROM 8 LIVE TRIALS THAT STAGED NOTHING. Unregistering alone moved
            // FileManager's INDEX, but wear_item's hold watches the PERSON'S CATALOG, so an
            // already-applied item stayed active and `droppedAfterApply` was false every time. The
            // rebuild is what makes the index change visible to the layer under test; without it
            // this fixture is an elaborate no-op.
            using (var w = new VamWorld())
            {
                w.Bridge.AllowUnregisterPackage = true;
                FileManager.Stub_Install(Pkg, AddonPath, true, 5);
                DAZCharacterSelector dcs = w.AddPersonWithGeometry("Person#0");
                int before = dcs.Stub_ClothesRefreshes;

                w.Bridge.T_UnregisterPackageOp(Args(Pkg, "0"));
                Coro.RunToCompletion(LastRoutine(w));

                Assert.True(dcs.Stub_ClothesRefreshes > before,
                    "the catalog was never rebuilt, so the drop stays invisible to wear_item");
                Assert.Contains("catalogs resynced: 1", w.Bridge.T_LastUnregisterResult);
            }
        }

        [Fact]
        public void ScopingToOneATOMRebuildsONLYThatPersonsCatalog()
        {
            // A fixture that rebuilds every Person in the scene does more than the test asked and
            // makes the result harder to attribute -- if a second Person's item also vanished, was
            // that the staged drop or the fixture's own side effect? A mutation deleting the filter
            // killed no test until this existed.
            using (var w = new VamWorld())
            {
                w.Bridge.AllowUnregisterPackage = true;
                FileManager.Stub_Install(Pkg, AddonPath, true, 5);
                DAZCharacterSelector target = w.AddPersonWithGeometry("Person#0");
                DAZCharacterSelector bystander = w.AddPersonWithGeometry("Person#1");
                int targetBefore = target.Stub_ClothesRefreshes;
                int bystanderBefore = bystander.Stub_ClothesRefreshes;

                JSONClass args = Args(Pkg, "0");
                args["atom"] = "Person#0";
                w.Bridge.T_UnregisterPackageOp(args);
                Coro.RunToCompletion(LastRoutine(w));

                Assert.True(target.Stub_ClothesRefreshes > targetBefore, "the named Person");
                Assert.Equal(bystanderBefore, bystander.Stub_ClothesRefreshes);
                Assert.Contains("catalogs resynced: 1", w.Bridge.T_LastUnregisterResult);
            }
        }

        [Fact]
        public void NamingNoPackageIsABADREQUEST()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.AllowUnregisterPackage = true;

                JSONNode reply = w.Bridge.T_UnregisterPackageOp(Args(null));

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }
    }
}
