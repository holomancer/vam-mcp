// G-037 item 5: mount SEVERAL packages in one call (vamctl live-content-refresh's job), and re-sync
// the catalogs with none. ONE coroutine, ONE deadline, every package through the same MountCoreCo
// the single mount uses (G-24), one catalog rebuild at the end (B-08), and every package's entries
// RE-READ after the last mount: mounts were measured NON-cumulative in July (BACKLOG P3-03), so a
// batch measures its own premise on every call.
using System.Collections.Generic;
using MVR.FileManagement;
using SimpleJSON;
using UnityEngine;
using VamMcp;

namespace VamMcp.Tests
{
    public class MountBatchTests
    {
        const string A = "Creator.Alpha.1";
        const string B = "Creator.Beta.2";
        const string C = "Creator.Gamma.3";
        static string Path(string uid) { return "C:/Games/VaMX/AddonPackages/" + uid + ".var"; }

        static JSONClass Batch(params string[] pkgs)
        {
            var a = new JSONClass();
            var arr = new JSONArray();
            foreach (string p in pkgs) arr.Add(new JSONData(p));
            a["packages"] = arr;
            return a;
        }

        static JSONNode Run(VamWorld w, JSONClass args, string id = "b1")
        {
            JSONNode immediate = w.Bridge.T_MountPackageOp(args, id);
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), "must defer; got " + immediate);
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            Assert.Equal(1, w.Bridge.ReplyCountFor(id));
            return w.Bridge.LastReply;
        }

        static JSONNode Row(JSONNode content, string pkg)
        {
            JSONNode rows = content["packages"];
            for (int i = 0; i < rows.Count; i++)
                if (rows[i]["package"].Value == pkg) return rows[i];
            return null;
        }

        [Fact]
        public void ABatchMountsEveryPackageAndSaysSoPerPackage()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);
                FileManager.Stub_Install(B, Path(B), true, 6);

                JSONNode r = Run(w, Batch(A, B));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                JSONNode c = r["content"];
                Assert.Equal("mounted", c["status"].Value);
                Assert.True(c["complete"].AsBool);
                Assert.Equal(2, c["mounted"].AsInt);
                Assert.Equal("mounted", Row(c, A)["status"].Value);
                Assert.Equal(6, Row(c, B)["entryCount"].AsInt);
            }
        }

        [Fact]
        public void ABatchRowSaysRegisteredEntriesAndUsableAtEnd()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);

                JSONNode row = Row(Run(w, Batch(A))["content"], A);

                Assert.True(row["registered"].AsBool);
                Assert.Equal(4, row["entryCount"].AsInt);
                Assert.True(row["usableAtEnd"].AsBool);
            }
        }

        [Fact]
        public void APackageAnotherMountDroppedIsReportedDroppedNotMounted()
        {
            // The non-cumulative mounts of July, modelled: registering B unregisters A.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);
                FileManager.Stub_Install(B, Path(B), true, 4);
                w.Bridge.Stub_Vpb = delegate(string uid)
                {
                    if (uid == B) FileManager.UnregisterPackage(FileManager.GetPackage(A));
                    return null;
                };

                JSONNode r = Run(w, Batch(A, B));
                JSONNode c = r["content"];

                Assert.Equal("dropped", Row(c, A)["status"].Value);
                Assert.False(Row(c, A)["usableAtEnd"].AsBool);
                Assert.Equal("mounted", Row(c, B)["status"].Value);
                Assert.Equal("partial", c["status"].Value);
                Assert.False(c["complete"].AsBool);
                Assert.Equal(1, c["dropped"].AsInt);
            }
        }

        [Fact]
        public void AnUninstalledPackageInABatchFailsFast()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);
                JSONClass args = Batch("Nobody.Nothing.1", A);
                args["timeout"] = "8";

                JSONNode c = Run(w, args)["content"];

                JSONNode missing = Row(c, "Nobody.Nothing.1");
                Assert.Equal("not_installed", missing["status"].Value);
                Assert.True(missing["waitedSec"].AsFloat < 1f, "waited " + missing["waitedSec"].Value);
                Assert.Equal("mounted", Row(c, A)["status"].Value);   // the next one still ran
            }
        }

        [Fact]
        public void ABatchStopsAtItsDeadline()
        {
            using (var w = new VamWorld())
            {
                // Known to VaM but with NO entries and no recovery path: it polls the whole budget.
                FileManager.Stub_Install(A, Path(A), true, 0);
                FileManager.Stub_EntriesOnRegister = 0;
                FileManager.Stub_Install(B, Path(B), true, 4);
                JSONClass args = Batch(A, B);
                args["timeout"] = "1";

                JSONNode c = Run(w, args)["content"];

                Assert.Equal("timed_out", Row(c, A)["status"].Value);
                Assert.Equal("not_attempted", Row(c, B)["status"].Value);
                Assert.Contains("timeout", Row(c, B)["detail"].Value);
                Assert.True(c["retryable"].AsBool);
            }
        }

        [Fact]
        public void ABatchRebuildsTheCatalogsOnceAtTheEnd()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);
                FileManager.Stub_Install(B, Path(B), true, 4);
                FileManager.Stub_Install(C, Path(C), true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");

                JSONNode c = Run(w, Batch(A, B, C))["content"];

                Assert.Equal(1, geo.Stub_ClothesRefreshes);
                Assert.Equal(1, c["personCount"].AsInt);
            }
        }

        [Fact]
        public void ABatchNeverRefreshesTheIndex()
        {
            // B-01: FileManager.Refresh() unregisters everything mounted from outside AddonPackages.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);
                FileManager.Stub_Install(B, Path(B), true, 4);

                Run(w, Batch(A, B));

                Assert.Equal(0, FileManager.Stub_RefreshCount);
            }
        }

        [Fact]
        public void AnEmptyBatchResyncsEveryPerson()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector one = w.AddPersonWithGeometry("Person");
                DAZCharacterSelector two = w.AddPersonWithGeometry("Person#2");

                JSONNode r = Run(w, Batch());

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("resynced", r["content"]["status"].Value);
                Assert.Equal(1, one.Stub_ClothesRefreshes);
                Assert.Equal(1, two.Stub_ClothesRefreshes);
                Assert.Equal(2, r["content"]["personCount"].AsInt);
            }
        }

        [Fact]
        public void ABatchWhereNothingMountedIsATypedError()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Run(w, Batch("Nobody.Nothing.1", "Nobody.Else.2"));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("item_missing", r["category"].Value);
                Assert.Equal(2, r["content"]["packages"].Count);   // the detail travels
            }
        }

        [Fact]
        public void UserDisabledPackagesAreMountedFirstWithEnable()
        {
            // VaM's Enable refreshes and unregisters what is mounted from outside AddonPackages, so
            // an earlier on-demand mount would be lost to a later enable. Enabling first avoids it.
            using (var w = new VamWorld())
            {
                const string OnDemand = "C:/Games/VaMX/AllPackages/Creator.Alpha.1.var";
                FileManager.Stub_Install(A, OnDemand, true, 4);
                // B's Enable refreshes and drops A's on-demand registration; VPB hands A back.
                w.Bridge.Stub_Vpb = delegate(string uid) { return uid == A ? OnDemand : null; };
                FileManager.Stub_Install(B, Path(B), false, 4);
                FileManager.Stub_ScannedPaths.Add(Path(B));
                FileManager.Stub_Files.Add(Path(B) + ".disabled");
                JSONClass args = Batch(A, B);
                args["enable"] = "true";

                JSONNode c = Run(w, args)["content"];

                Assert.Equal(B, c["packages"][0]["package"].Value);   // enabled first
                Assert.Equal("mounted", Row(c, A)["status"].Value);
                Assert.True(Row(c, A)["usableAtEnd"].AsBool);
            }
        }

        [Fact]
        public void AUserDisabledPackageWithoutEnableIsSaidAndOthersStillMount()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);
                FileManager.Stub_Install(B, Path(B), false, 0);
                FileManager.Stub_Files.Add(Path(B) + ".disabled");
                JSONClass args = Batch(A, B);
                args["timeout"] = "1";

                JSONNode c = Run(w, args)["content"];

                Assert.Equal("user_disabled", Row(c, B)["status"].Value);
                Assert.Contains("enable: true", Row(c, B)["failures"][0].Value);
                Assert.Equal("mounted", Row(c, A)["status"].Value);
            }
        }

        [Fact]
        public void ABusyPackageRefusesTheWholeBatchBeforeAnythingStarts()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);
                w.Bridge.T_ClaimMountLane(B);

                JSONNode r = w.Bridge.T_MountPackageOp(Batch(A, B), "b1");

                Assert.Equal("queue_full", r["category"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void EveryLaneIsReleasedWhenTheBatchEnds()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);
                FileManager.Stub_Install(B, Path(B), true, 4);

                Run(w, Batch(A, B));

                Assert.False(w.Bridge.T_MountLaneBusy(A));
                Assert.False(w.Bridge.T_MountLaneBusy(B));
            }
        }

        [Fact]
        public void PackageAndPackagesTogetherAreRefused()
        {
            using (var w = new VamWorld())
            {
                JSONClass args = Batch(A);
                args["package"] = B;

                JSONNode r = w.Bridge.T_MountPackageOp(args, "b1");

                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void VerifyItemIsASinglePackageArgument()
        {
            using (var w = new VamWorld())
            {
                JSONClass args = Batch(A);
                args["verifyItem"] = A + ":/Custom/Clothing/Female/x/y.vam";

                JSONNode r = w.Bridge.T_MountPackageOp(args, "b1");

                Assert.Equal("bad_request", r["category"].Value);
            }
        }

        [Fact]
        public void ATooLongBatchIsRefused()
        {
            using (var w = new VamWorld())
            {
                var many = new List<string>();
                for (int i = 0; i < 33; i++) many.Add("Creator.P" + i + ".1");

                JSONNode r = w.Bridge.T_MountPackageOp(Batch(many.ToArray()), "b1");

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("32", r["error"].Value);
            }
        }

        [Fact]
        public void APathInTheListIsTrimmedToItsPackageAndDuplicatesCollapse()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);

                JSONNode c = Run(w, Batch(A + ":/Custom/Clothing/x.vam", A))["content"];

                Assert.Equal(1, c["packages"].Count);
                Assert.Equal(A, c["packages"][0]["package"].Value);
            }
        }

        // --- review fixes ----------------------------------------------------------------------

        [Fact]
        public void AStuckPackageGetsItsShareNotTheWholeDeadline()
        {
            // Review I4: one installed package whose entries never appear used to starve the rest.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 0);
                FileManager.Stub_EntriesOnRegister = 0;
                FileManager.Stub_Install(B, Path(B), true, 4);
                FileManager.Stub_Install(C, Path(C), true, 4);

                JSONNode r = Run(w, Batch(A, B, C));   // the default: 8 s per package
                JSONNode c = r["content"];

                Assert.Equal("timed_out", Row(c, A)["status"].Value);
                Assert.Equal("mounted", Row(c, B)["status"].Value);
                Assert.Equal("mounted", Row(c, C)["status"].Value);
                Assert.True(c["retryable"].AsBool);
            }
        }

        [Fact]
        public void ABatchThatThrowsStillRepliesOnceAndReleasesEveryLane()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);
                FileManager.Stub_Install(B, Path(B), true, 4);
                w.Controller.Stub_OnGetAtoms = delegate { throw new System.Exception("boom"); };

                w.Bridge.T_MountPackageOp(Batch(A, B), "b1");
                try
                {
                    Coro.RunToCompletion(
                        w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
                }
                catch (System.Exception) { }

                Assert.Equal(1, w.Bridge.ReplyCountFor("b1"));
                Assert.False(w.Bridge.LastReply["ok"].AsBool);
                Assert.False(w.Bridge.T_MountLaneBusy(A));
                Assert.False(w.Bridge.T_MountLaneBusy(B));
            }
        }

        [Fact]
        public void ABatchUsesTheSameMountAsOnePackage()
        {
            // G-24: each package goes through the single mount's register step (VPB first).
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);
                FileManager.Stub_Install(B, Path(B), true, 4);
                var asked = new List<string>();
                w.Bridge.Stub_Vpb = delegate(string uid) { asked.Add(uid); return null; };

                Run(w, Batch(A, B));

                Assert.Equal(new[] { A, B }, asked.ToArray());
            }
        }

        [Fact]
        public void ABatchMountsBeforeAnyCatalogRead()
        {
            // B-06: no catalog is read or rebuilt before every package has been registered.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(A, Path(A), true, 4);
                FileManager.Stub_Install(B, Path(B), true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                var rebuildsAtRegister = new List<int>();
                w.Bridge.Stub_Vpb = delegate(string uid)
                {
                    rebuildsAtRegister.Add(geo.Stub_ClothesRefreshes);
                    return null;
                };

                Run(w, Batch(A, B));

                Assert.Equal(new[] { 0, 0 }, rebuildsAtRegister.ToArray());
                Assert.Equal(1, geo.Stub_ClothesRefreshes);
            }
        }

        [Fact]
        public void ALatestInABatchMountsTheVersionVaMWouldUse()
        {
            // Review M6: '.latest' is the newest ENABLED version, as scene load resolves it.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install("Creator.Alpha.1", Path("Creator.Alpha.1"), true, 4);
                FileManager.Stub_Install("Creator.Alpha.2", Path("Creator.Alpha.2"), false, 4);

                JSONNode row = Run(w, Batch("Creator.Alpha.latest"))["content"]["packages"][0];

                Assert.Equal("Creator.Alpha.1", row["package"].Value);
                Assert.Equal("Creator.Alpha.latest", row["requested"].Value);
                Assert.Equal("mounted", row["status"].Value);
            }
        }

        [Fact]
        public void AResyncThatFailsIsNotCalledResynced()
        {
            using (var w = new VamWorld())
            {
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.Stub_ClothesThrows = "no";

                JSONNode c = Run(w, Batch())["content"];

                Assert.Equal("partial", c["status"].Value);
                Assert.False(c["complete"].AsBool);
            }
        }
    }
}
