// Unit tier for P3-03, the on-demand content mount. Executes the shipped bepinex/ContentOps.cs.
//
// What actually needs proving is not "did the op call some VaM methods". It is:
//   * a package registered while DISABLED is registered-but-EMPTY, and the op recovers it;
//   * `mounted` reports the INDEX, so it cannot go true on a package with no file entries;
//   * calling FileManager.Refresh() on this path would DESTROY the mount -- asserted by effect, by
//     running the refresh the design forbids and watching the mount disappear;
//   * a per-Person catalog rebuild that throws is REPORTED, not swallowed into a false success.
using System;
using System.Collections;
using MVR.FileManagement;
using SimpleJSON;
using UnityEngine;
using VamMcp;

namespace VamMcp.Tests
{
    public class MountPackageTests
    {
        const string Pkg = "Creator.Pack.1";

        // A VPB-style on-demand store: a real path, but NOT inside AddonPackages. That location is
        // the entire hazard -- it is what a refresh scan cannot see.
        const string OnDemandPath = "C:/Games/VaMX/AllPackages/Creator.Pack.1.var";
        const string AddonPath = "C:/Games/VaMX/AddonPackages/Creator.Pack.1.var";

        static JSONClass Args_(string package, string atom = null)
        {
            var a = new JSONClass();
            a["package"] = package;
            if (atom != null) a["atom"] = atom;
            return a;
        }

        static JSONNode Run(VamWorld w, JSONClass args, string id = "m1")
        {
            JSONNode immediate = w.Bridge.T_MountPackageOp(args, id);
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate),
                "mount_package must defer; got " + immediate);
            // The LAST coroutine, not the first: a test that calls twice would otherwise re-run the
            // already-finished first one and see no reply for the second.
            Coro.RunToCompletion(
                w.Bridge.Stub_StartedCoroutines[w.Bridge.Stub_StartedCoroutines.Count - 1]);
            Assert.Equal(1, w.Bridge.ReplyCountFor(id));
            return w.Bridge.LastReply;
        }

        const string ItemPath = Pkg + ":/Custom/Clothing/Female/Creator/Heels/heels.vam";

        static DAZClothingItem Item(string loadPath, string uid = null)
        {
            return new DAZClothingItem
            {
                uid = uid ?? loadPath,
                dynamicRuntimeLoadPath = loadPath,
                displayName = "Heels",
            };
        }

        static JSONClass VerifyArgs(string package, string item, string kind = null)
        {
            JSONClass a = Args_(package);
            a["verifyItem"] = item;
            if (kind != null) a["kind"] = kind;
            return a;
        }

        // --- Tier-0: a user's disabled package is THEIR decision --------------------------------

        [Fact]
        public void AUserDisabledPackageIsLEFTALONEAndItsMarkerFileSURVIVES()
        {
            // VarPackage.Enabled is not a flag. Assigning it DELETES the user's ".disabled" marker
            // from disk and calls FileManager.Refresh(). So this is asserted BY EFFECT -- the file
            // must still be there afterwards -- rather than by trusting that the code took a branch.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                string marker = OnDemandPath + ".disabled";
                FileManager.Stub_Files.Add(marker);
                var args = Args_(Pkg);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.True(FileManager.Stub_Files.Contains(marker),
                    "the user's .disabled marker was DELETED");
                Assert.False(vp.Enabled, "the package was re-enabled behind the user's back");
                Assert.True(c["userDisabled"].AsBool);
                Assert.False(c["complete"].AsBool);
                // Actionable: it says whose decision it is and what to do.
                Assert.Contains("DISABLED BY THE USER", c["failures"][0].Value);
            }
        }

        [Fact]
        public void WithEnableTheUserDisabledPackageIsEnabledAsVaMWouldAndTheReplySaysSo()
        {
            // Refusal audit phase 6b (#40): "put the suit on her" from a package the user disabled
            // and forgot. With enable:true -- shown in the client's prompt -- the op does what
            // VaM's own Enable does (removes the marker, refreshes) and SAYS it is permanent.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                string marker = OnDemandPath + ".disabled";
                FileManager.Stub_Files.Add(marker);
                var args = Args_(Pkg);
                args["timeout"] = "1.0";
                args["enable"] = "true";

                JSONNode c = Run(w, args)["content"];

                Assert.True(vp.Enabled, "enable:true did not enable the package");
                Assert.False(FileManager.Stub_Files.Contains(marker));
                Assert.True(c["enabledUserDisabled"].AsBool);
                Assert.Contains("disable it again in VaM", c["enabledNote"].Value);
                foreach (JSONNode f in c["failures"].AsArray)
                    Assert.DoesNotContain("DISABLED BY THE USER", f.Value);
            }
        }

        [Fact]
        public void EnablingSaysWhichOtherOnDemandMountsTheRefreshDropped()
        {
            // Review of phase 6b, I1: VaM's own Enable refreshes, and a refresh unregisters every
            // package mounted from OUTSIDE AddonPackages (VPB's on-demand store). The reply must
            // name them and the route back, not leave a scene silently losing content.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, AddonPath, false, 0);
                FileManager.Stub_ScannedPaths.Add(AddonPath);
                FileManager.Stub_Install("Other.Pack.1", "C:/Games/VaMX/AllPackages/Other.Pack.1.var", true, 4);
                FileManager.Stub_Files.Add(AddonPath + ".disabled");
                var args = Args_(Pkg);
                args["timeout"] = "1.0";
                args["enable"] = "true";

                JSONNode c = Run(w, args)["content"];

                Assert.True(vp.Enabled);
                Assert.Equal("Other.Pack.1", c["droppedMounts"][0].Value);
                Assert.Contains("re-mount", c["enabledNote"].Value);
            }
        }

        [Fact]
        public void ARetryRemountKeepsTheFirstMountsAccountOfWhatTheUserHad()
        {
            // Review of phase 6b, M7: a wear retry remounts into the SAME reply. After the first
            // pass enabled the package, the second must not rewrite userDisabled/wasEnabled.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, false, 0);
                FileManager.Stub_ScannedPaths.Add(AddonPath);
                FileManager.Stub_Files.Add(AddonPath + ".disabled");
                var content = new JSONClass();
                var failures = new System.Collections.Generic.List<string>();

                Coro.RunToCompletion(w.Bridge.T_MountCore(Pkg, content, failures, true));
                Coro.RunToCompletion(w.Bridge.T_MountCore(Pkg, content, failures, true));

                Assert.True(content["enabledUserDisabled"].AsBool);
                Assert.True(content["userDisabled"].AsBool);
                Assert.False(content["wasEnabled"].AsBool);
            }
        }

        [Fact]
        public void WithoutEnableTheRefusalNamesTheArgument()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                FileManager.Stub_Files.Add(OnDemandPath + ".disabled");
                var args = Args_(Pkg);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.Contains("enable: true", c["failures"][0].Value);
            }
        }

        [Fact]
        public void EnablingAPackageWithNoMarkerDoesNOTTouchTheDiskOrRefresh()
        {
            // The other half: a package that is merely not-enabled, with no marker, is ours to
            // enable -- and doing so must not trigger the Refresh that would drop on-demand mounts.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);

                JSONNode c = Run(w, Args_(Pkg))["content"];

                Assert.False(c["userDisabled"].AsBool);
                Assert.True(vp.Enabled || c["mounted"].AsBool);
                Assert.Equal(0, FileManager.Stub_RefreshCount);
            }
        }

        [Fact]
        public void RecoveryWILLNOTUnregisterAPackageItCannotPutBack()
        {
            // Measured live: after an unregister whose re-register failed, the package stayed
            // unmountable for the rest of the session. Refusing to start is the only safe option.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, OnDemandPath, true, 0);
                FileManager.Stub_Files.Remove(OnDemandPath);   // the .var is not readable
                var args = Args_(Pkg);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.Contains("not rebuilding", c["recoveryError"].Value);
                // Still registered: we did not destroy what we could not restore.
                Assert.Same(vp, FileManager.GetPackage(Pkg));
            }
        }

        // --- item-level verification (the live-run-1 finding) -----------------------------------

        [Fact]
        public void TheFilenameFallbackWILLNOTMatchAcrossPackages()
        {
            // A live FALSE POSITIVE: Shavone.Jane_Doe.6 reported status=mounted with entryCount=0,
            // because an unrelated item matched on filename alone. A fallback that can stray into
            // another package is not a fallback, it is a second chance to be wrong.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                // Same FILE NAME, different package.
                geo.clothingItems = new[]
                {
                    Item("Someone.Else.1:/Custom/Clothing/Female/Someone/Heels/heels.vam"),
                };
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["mounted"].AsBool, "matched an item from a DIFFERENT package");
                Assert.Equal("not_found", c["status"].Value);
            }
        }

        [Fact]
        public void TheFilenameFallbackSTILLMatchesWithinTheRightPackage()
        {
            // The fallback must still earn its keep: a same-package item whose registered uid is
            // creator metadata rather than the path is exactly what it exists to catch.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                var it = Item(Pkg + ":/Custom/Clothing/Female/Creator/Heels/heels.vam",
                              uid: "Creator:HeelsMeta");
                it.packageUid = Pkg;
                geo.clothingItems = new[] { it };

                JSONNode c = Run(w, VerifyArgs(Pkg, ItemPath))["content"];

                Assert.True(c["mounted"].AsBool, c.ToString(""));
                Assert.Equal("Creator:HeelsMeta", c["resolvedUid"].Value);
            }
        }

        [Fact]
        public void ENTRIESWITHOUTACATALOGITEMISNOTAMOUNT()
        {
            // THE defect live run 1 exposed, now a test. Four packages reported mounted=true with
            // entryCount 5-9 while the Person's clothing catalog gained NOTHING for them --
            // VarPackage.FileEntries is that package's own list, not the index item lookup goes
            // through. With a verifyItem the op must call this what it is: not_found.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 9);   // plenty of entries...
                w.AddPersonWithGeometry("Person");                      // ...and an empty catalog
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                // Entries are present throughout -- before recovery and after it. The OLD signal
                // (entries > 0) would have called this a successful mount at every point.
                Assert.Equal(9, c["entriesBeforeRecovery"].AsInt);
                Assert.True(c["entryCount"].AsInt > 0);
                Assert.False(c["mounted"].AsBool);
                Assert.Equal("not_found", c["status"].Value);
                Assert.True(c["verifiedByItem"].AsBool);
                Assert.Contains("did not appear", c["failures"][0].Value);
            }
        }

        [Fact]
        public void RecoveryFiresOnACATALOGMissEvenWhenTheEntryCountIsHealthy()
        {
            // The ported bug. Gating recovery on entries==0 meant that when VPB had already
            // pre-registered the package -- entries non-zero, catalog still empty -- the
            // unregister-then-reregister step was skipped in precisely the case that needed it.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 9);
                w.AddPersonWithGeometry("Person");
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.Equal(9, c["entriesBeforeRecovery"].AsInt);
                Assert.True(c["recoveryAttempted"].AsBool, "recovery was skipped on a healthy count");
            }
        }

        // --- B1 (smoke review 2026-11-16): never re-register a package for an item it lacks ------

        [Fact]
        public void AnItemThePACKAGESOWNFILELISTLacksIsRefusedWithoutReRegisteringIt()
        {
            // Measured live: a verifyItem path the ENABLED package does not hold made the op
            // unregister and re-register the user's in-use package and resync every Person for ~8.5s
            // -- for an item no rebuild could ever produce. The package's own file list says so.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, AddonPath, true, 0);
                vp.FileEntries.Add(FileManager.Stub_Entry("Custom/Clothing/Female/Creator/Heels/other.vam"));
                vp.FileEntries.Add(FileManager.Stub_Entry("meta.json"));
                w.AddPersonWithGeometry("Person");
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "5.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["recoveryAttempted"].AsBool, "re-registered a package for an item it lacks");
                Assert.True(c["notInPackage"].AsBool);
                Assert.Same(vp, FileManager.GetPackage(Pkg));   // still the user's registration
                Assert.False(c["mounted"].AsBool);
                Assert.Equal("not_found", c["status"].Value);
                Assert.Contains("does not contain", c["failures"].ToString());
                // ...and ONLY that: the generic "probably not installed" line would contradict it.
                Assert.Equal(1, c["failures"].Count);
                Assert.True(c["waitedSec"].AsFloat < 5.0f, "waited out the timeout for nothing");
            }
        }

        [Fact]
        public void AnItemThePackageDOESListIsStillRecovered()
        {
            // The VPB pre-registered case the recovery exists for: entries present, the item's file
            // among them, the catalog still empty. B1 must not skip it.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, OnDemandPath, true, 0);
                vp.FileEntries.Add(FileManager.Stub_Entry("Custom/Clothing/Female/Creator/Heels/heels.vam"));
                w.AddPersonWithGeometry("Person");
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.True(c["recoveryAttempted"].AsBool, "skipped the recovery the item needed");
                Assert.False(c["notInPackage"].AsBool);
            }
        }

        [Fact]
        public void TheFileListMatchIgnoresCase()
        {
            // Erring toward "the package has it" keeps the proven recovery; only a clear absence
            // skips it.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, OnDemandPath, true, 0);
                vp.FileEntries.Add(FileManager.Stub_Entry("Custom/Clothing/Female/Creator/HEELS/HEELS.VAM"));
                w.AddPersonWithGeometry("Person");
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.True(c["recoveryAttempted"].AsBool);
            }
        }

        // --- B1 review fixes (vam-mcp-bridge-mount-wear-review-2026-11-16.md) -------------------

        static VarPackage InstallListing(string path, string entryPath)
        {
            VarPackage vp = FileManager.Stub_Install(Pkg, path, true, 0);
            vp.FileEntries.Add(FileManager.Stub_Entry(entryPath));
            return vp;
        }

        static JSONClass LateArgs(DAZCharacterSelector geo, DAZClothingItem it, string verifyItem)
        {
            // The item surfaces only on the SECOND catalog rebuild: a gate that ends the loop after
            // round one refuses it.
            geo.clothingItems = new DAZClothingItem[0];
            geo.Stub_PendingClothing.Add(it);
            geo.Stub_PendingSurfacesOnRefresh = 2;
            var args = VerifyArgs(Pkg, verifyItem);
            args["timeout"] = "2.0";
            return args;
        }

        [Fact]
        public void ARightFilenameInAnotherFolderIsRefusedNotWornAsAStandIn()
        {
            // REVERSED by the perf validation of d60e35bb (it used to be "not refused", review
            // I1/P1): a same-named file at another relative path is a stand-in, not the item --
            // recovery wore v2's MOVED Face_F3 beside the v1 item VaM had already put on. The
            // resolver no longer matches another path, so the gate refuses it too.
            using (var w = new VamWorld())
            {
                InstallListing(OnDemandPath, "Custom/Clothing/Female/Creator/Heels/heels.vam");
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                var it = Item(ItemPath); it.packageUid = Pkg;
                var args = LateArgs(geo, it, Pkg + ":/Custom/Clothing/Female/Creator/heels.vam");

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["mounted"].AsBool, c.ToString(""));
                Assert.True(c["notInPackage"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void AnIdentityUidThatIsNotAPathIsNotRefused()
        {
            // Review I1/P2: a registered uid ("Creator:Heels") is not a file path; the package's
            // file list cannot say anything about it.
            using (var w = new VamWorld())
            {
                InstallListing(OnDemandPath, "Custom/Clothing/Female/Creator/Heels/heels.vam");
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                string uidLike = Pkg + ":/Creator:Heels";
                var it = Item(ItemPath, uidLike); it.packageUid = Pkg;
                var args = LateArgs(geo, it, uidLike);

                JSONNode c = Run(w, args)["content"];

                Assert.True(c["mounted"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void ABackslashZipEntryStillMatches()
        {
            // Review minor 1/P3: VaM keeps the raw ZipEntry.Name.
            using (var w = new VamWorld())
            {
                InstallListing(OnDemandPath, "Custom\\Clothing\\Female\\Creator\\Heels\\heels.vam");
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                var args = LateArgs(geo, Item(ItemPath), ItemPath);

                JSONNode c = Run(w, args)["content"];

                Assert.True(c["mounted"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void AnUnpackedPackagesListIsNotTrusted()
        {
            // Review I2: an unpacked (simulated) package is scanned once; a file added to the folder
            // since is only found by the rebuild.
            using (var w = new VamWorld())
            {
                VarPackage vp = InstallListing(OnDemandPath, "Custom/Clothing/Female/Creator/Heels/other.vam");
                vp.IsSimulated = true;
                w.AddPersonWithGeometry("Person");
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.True(c["recoveryAttempted"].AsBool, c.ToString(""));
                Assert.False(c["notInPackage"].AsBool);
            }
        }

        [Fact]
        public void AVarReplacedSinceItWasScannedIsNotTrusted()
        {
            // Review I2: the .var on disk is newer than the scan that built the list.
            string tmp = System.IO.Path.GetTempFileName();
            try
            {
                using (var w = new VamWorld())
                {
                    VarPackage vp = InstallListing(tmp, "Custom/Clothing/Female/Creator/Heels/other.vam");
                    vp.LastWriteTime = System.IO.File.GetLastWriteTime(tmp).AddDays(-1);
                    w.AddPersonWithGeometry("Person");
                    var args = VerifyArgs(Pkg, ItemPath);
                    args["timeout"] = "1.0";

                    JSONNode c = Run(w, args)["content"];

                    Assert.True(c["recoveryAttempted"].AsBool, c.ToString(""));
                }
            }
            finally { System.IO.File.Delete(tmp); }
        }

        [Fact]
        public void AnUnchangedVarIsTrusted()
        {
            // The control for the test above: same file, same time -> the list is believed.
            string tmp = System.IO.Path.GetTempFileName();
            try
            {
                using (var w = new VamWorld())
                {
                    VarPackage vp = InstallListing(tmp, "Custom/Clothing/Female/Creator/Heels/other.vam");
                    vp.LastWriteTime = System.IO.File.GetLastWriteTime(tmp);
                    w.AddPersonWithGeometry("Person");
                    var args = VerifyArgs(Pkg, ItemPath);
                    args["timeout"] = "1.0";

                    JSONNode c = Run(w, args)["content"];

                    Assert.True(c["notInPackage"].AsBool, c.ToString(""));
                    Assert.False(c["recoveryAttempted"].AsBool);
                }
            }
            finally { System.IO.File.Delete(tmp); }
        }

        [Fact]
        public void AVerifyItemFromAnotherPackageIsNotJudgedByThisOnesList()
        {
            // Review minor 2: package and verifyItem are separate arguments.
            using (var w = new VamWorld())
            {
                InstallListing(OnDemandPath, "Custom/Clothing/Female/Creator/Heels/other.vam");
                w.AddPersonWithGeometry("Person");
                var args = VerifyArgs(Pkg, "Other.Pack.1:/Custom/Clothing/Female/Creator/Heels/heels.vam");
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["notInPackage"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void AListThatThrowsOrIsMissingReadsAsUnknown()
        {
            // Review minor 7: an unreadable list is not "the package lacks it".
            using (var w = new VamWorld())
            {
                VarPackage vp = InstallListing(OnDemandPath, "Custom/Clothing/Female/Creator/Heels/other.vam");
                vp.FileEntries[0].Stub_Throws = true;
                w.AddPersonWithGeometry("Person");
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.True(c["recoveryAttempted"].AsBool, c.ToString(""));
            }
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, OnDemandPath, true, 0);
                vp.FileEntries = null;
                w.AddPersonWithGeometry("Person");
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["notInPackage"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void TheRefusalKeepsTheRoundsOwnFailuresAndSaysWhatItDidNotDo()
        {
            using (var w = new VamWorld())
            {
                InstallListing(AddonPath, "Custom/Clothing/Female/Creator/Heels/other.vam");
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.Stub_ClothesThrows = "clothes refresh boom";
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.Contains("clothes refresh boom", c["failures"].ToString());
                Assert.Contains("was not re-registered", c["failures"].ToString());
            }
        }

        [Fact]
        public void EveryMountReplySaysWhetherThePackageLackedTheItem()
        {
            // Review minor 6: VaM's own lazy JSON commits a read of a missing key, so the field
            // appeared in live replies anyway -- set it explicitly so stub and live agree.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(ItemPath) };

                JSONNode c = Run(w, VerifyArgs(Pkg, ItemPath))["content"];

                Assert.Equal("false", c["notInPackage"].Value);
            }
        }

        [Fact]
        public void AnItemThatAppearsOnlyAFTERACatalogRebuildIsFound()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];
                geo.Stub_PendingClothing.Add(Item(ItemPath));

                JSONNode c = Run(w, VerifyArgs(Pkg, ItemPath))["content"];

                Assert.True(c["mounted"].AsBool, c.ToString(""));
                Assert.Equal("mounted", c["status"].Value);
                Assert.True(c["verifiedByItem"].AsBool);
                Assert.Equal(ItemPath, c["loadPath"].Value);
                Assert.True(geo.Stub_ClothesRefreshes >= 1);
            }
        }

        [Fact]
        public void TheCatalogIsRebuiltAGAINAfterRecoveryNotJustOnce()
        {
            // Added because a MUTATION survived: doing the rebuild ONCE, outside the retry, broke
            // nothing -- the previous test was satisfied by the very first rebuild, so it never
            // proved the rebuild lives inside the loop. This models the real sequence, where the
            // content becomes visible only after the package is re-registered AND the catalog is
            // rebuilt again. A single rebuild can never see it.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 9);   // healthy count, empty catalog
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];
                geo.Stub_PendingClothing.Add(Item(ItemPath));
                geo.Stub_PendingSurfacesOnRefresh = 2;                  // only the SECOND rebuild

                JSONNode c = Run(w, VerifyArgs(Pkg, ItemPath))["content"];

                Assert.True(c["mounted"].AsBool, c.ToString(""));
                Assert.True(c["rounds"].AsInt >= 2, "expected more than one round");
                Assert.True(geo.Stub_ClothesRefreshes >= 2,
                    "catalog rebuilt " + geo.Stub_ClothesRefreshes + " time(s)");
                Assert.True(c["recoveryAttempted"].AsBool);
            }
        }

        [Fact]
        public void TheResolvedUidIsReportedBecauseItIsOftenNOTThePathPassedIn()
        {
            // VaM keys items by their REGISTERED uid, which for many items is creator metadata
            // rather than the file path. A caller that kept using its own path to address the item
            // afterwards would be addressing nothing.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[] { Item(ItemPath, uid: "Creator:HeelsMetaUid") };

                JSONNode c = Run(w, VerifyArgs(Pkg, ItemPath))["content"];

                Assert.True(c["mounted"].AsBool);
                Assert.Equal("Creator:HeelsMetaUid", c["resolvedUid"].Value);
                Assert.NotEqual(ItemPath, c["resolvedUid"].Value);
            }
        }

        // --- P8-06: a package MORPH, verified in the Person's morph banks ---------------------------

        const string MorphPath = Pkg + ":/Custom/Atom/Person/Morphs/female/Creator/Nose.vmi";

        static DAZMorph PackageMorph(string uid, string package)
        {
            return new DAZMorph
            {
                uid = uid, packageUid = package, resolvedDisplayName = "Nose Tip",
                lowerCaseResolvedDisplayName = "nose tip", min = -1f, max = 1f,
                jsonFloat = new JSONStorableFloat { name = "Nose Tip", val = 0f },
            };
        }

        [Fact]
        public void AMorphIsVerifiedInTheMorphBanksAfterTheyAreRebuilt()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];
                geo.Stub_PendingMorphs.Add(PackageMorph(MorphPath, Pkg));

                JSONNode c = Run(w, VerifyArgs(Pkg, MorphPath, "morph"))["content"];

                Assert.True(c["mounted"].AsBool, c.ToString(""));
                Assert.Equal("morph", c["itemKind"].Value);
                Assert.Equal(MorphPath, c["resolvedUid"].Value);
                Assert.Equal("Nose Tip", c["paramName"].Value);   // what set_param on geometry wants
                Assert.True(geo.Stub_MorphRefreshes >= 1);
            }
        }

        [Fact]
        public void AMorphIsNOTFoundInTheClothingCatalogOrAnotherPackage()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                // Same path, wrong catalog: a resolver that looked in clothing would say yes.
                geo.clothingItems = new[] { Item(MorphPath) };
                // Same path inside ANOTHER package: the fallback must stay within the package.
                geo.Stub_AddMorph(1, "Other.Pack.1:/Custom/Atom/Person/Morphs/female/Creator/Nose.vmi",
                                  "Nose Tip", "Morph/Face").packageUid = "Other.Pack.1";
                var args = VerifyArgs(Pkg, MorphPath, "morph");
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["mounted"].AsBool, c.ToString(""));
                Assert.Equal("morph", c["itemKind"].Value);
            }
        }

        [Fact]
        public void ADemandLoadedMorphIsActivatedThroughVaMsOwnLookup()
        {
            // Review C1: VaM keeps a just-imported package morph OUT of `morphs` until something
            // asks for it by uid; walking the list never finds it, and its control does not exist
            // yet. The paramName proves it was activated, not merely seen.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];
                geo.Stub_PendingMorphs.Add(PackageMorph(MorphPath, Pkg));

                JSONNode c = Run(w, VerifyArgs(Pkg, MorphPath, "morph"))["content"];

                Assert.True(c["mounted"].AsBool, c.ToString(""));
                // Activated (its control exists) but, as in VaM, not yet in `morphs`.
                Assert.NotNull(geo.morphBank1.Stub_Unactivated[0].jsonFloat);
                Assert.Equal("Nose Tip", c["paramName"].Value);
            }
        }

        [Fact]
        public void ABackslashMorphPathResolves()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];
                geo.Stub_PendingMorphs.Add(PackageMorph(MorphPath, Pkg));

                JSONNode c = Run(w, VerifyArgs(Pkg, MorphPath.Replace('/', '\\')
                    .Replace(":\\", ":/"), "morph"))["content"];

                Assert.True(c["mounted"].AsBool, c.ToString(""));
                Assert.Equal(MorphPath, c["resolvedUid"].Value);
            }
        }

        [Fact]
        public void HairIsSearchedInTheHairCatalogNotTheClothingOne()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                string hairPath = Pkg + ":/Custom/Hair/Female/Creator/Bob/bob.vam";
                // Deliberately put a same-named item in the CLOTHING list: a resolver that searched
                // the wrong catalog would find it and report a false success.
                geo.clothingItems = new[] { Item(hairPath) };
                geo.hairItems = new DAZHairGroup[0];
                var args = VerifyArgs(Pkg, hairPath, "hair");
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["mounted"].AsBool);
                Assert.Equal("hair", c["itemKind"].Value);
            }
        }

        [Fact]
        public void AMalformedVerifyItemOrKindIsRejectedUpFront()
        {
            using (var w = new VamWorld())
            {
                // A bare filename cannot identify a package's content.
                JSONNode r = w.Bridge.T_MountPackageOp(VerifyArgs(Pkg, "heels.vam"), "m1");
                Assert.False(r["ok"].AsBool);
                Assert.Contains("full addressed path", r["error"].Value);

                JSONNode r2 = w.Bridge.T_MountPackageOp(VerifyArgs(Pkg, ItemPath, "pose"), "m2");
                Assert.False(r2["ok"].AsBool);
                Assert.Contains("morph", r2["error"].Value);

                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        [Fact]
        public void WithoutAVerifyItemTheScopeSaysTheAnswerIsWeaker()
        {
            // Honesty about what an entry count does and does not prove -- in the response, where a
            // caller reading the result will actually see it.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 5);

                JSONNode c = Run(w, Args_(Pkg))["content"];

                Assert.True(c["mounted"].AsBool);
                Assert.False(c["verifiedByItem"].AsBool);
                Assert.Contains("does NOT mean an item is usable", c["scope"].Value);
            }
        }

        [Fact]
        public void AnAlreadyIndexedPackageMountsAndResyncsEVERYPerson()
        {
            // Two persons, because the name says EVERY: with one, this proved only that the loop
            // runs at all, and the scoped-mount test proves the opposite property (isolation).
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 7);
                DAZCharacterSelector a = w.AddPersonWithGeometry("Alice");
                DAZCharacterSelector b = w.AddPersonWithGeometry("Bob");

                JSONNode reply = Run(w, Args_(Pkg));
                JSONNode c = reply["content"];

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.True(c["mounted"].AsBool);
                Assert.Equal(7, c["entryCount"].AsInt);
                // The pre-recovery count is a DIAGNOSTIC an operator reads to tell a fresh problem
                // from a re-check. Asserted non-zero here because every case that pinned it
                // expected 0, so hardcoding it to 0 would have gone unnoticed.
                Assert.Equal(7, c["entriesBeforeRecovery"].AsInt);
                Assert.True(c["complete"].AsBool);
                Assert.Equal("mounted", c["status"].Value);
                Assert.Equal(2, c["personCount"].AsInt);
                foreach (DAZCharacterSelector geo in new[] { a, b })
                {
                    Assert.Equal(1, geo.Stub_ClothesRefreshes);
                    Assert.Equal(1, geo.Stub_HairRefreshes);
                    Assert.Equal(1, geo.Stub_MorphRefreshes);
                }
            }
        }

        [Fact]
        public void TheOpActuallyWAITSRatherThanCompletingInASingleFrame()
        {
            // The settle/resync waits are invisible to an assertion on the final content, so
            // deleting them changed nothing any test could see -- on an op whose entire reason to
            // exist is that VaM's mount is not finished when the call returns. The exact frame
            // counts cannot be validated offline, but "it did not collapse to zero" can be.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 4);
                w.AddPersonWithGeometry("Person");

                w.Bridge.T_MountPackageOp(Args_(Pkg), "m1");
                int frames = Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);

                Assert.True(frames >= 5, "expected the settle+resync waits, ran in " + frames + " frames");
            }
        }

        [Fact]
        public void APackageThatComesBackDISABLEDFromRecoveryIsReEnabled()
        {
            // VaM populates a package's entries only while it is Enabled AT REGISTRATION, and a
            // package's enabled state comes from user prefs -- so a re-registration can legitimately
            // return a DISABLED, and therefore still-empty, package. Without the re-enable step the
            // recovery would "succeed" into exactly the registered-but-empty state it exists to
            // repair. The stub used to hardcode enabled=true, which made this branch unreachable.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                FileManager.Stub_EnabledOnRegister = false;

                JSONNode c = Run(w, Args_(Pkg))["content"];

                VarPackage after = FileManager.GetPackage(Pkg);
                Assert.NotNull(after);
                Assert.True(after.Enabled, "recovery left the package disabled");
                Assert.True(after.forceRefresh, "forceRefresh not set after a re-enable");
            }
        }

        [Fact]
        public void ANonPersonAtomIsNeverResyncedEvenIfItExposesAGeometryStorable()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 3);
                DAZCharacterSelector person = w.AddPersonWithGeometry("Person");
                // A prop that happens to expose a same-named storable. The type filter is the only
                // thing stopping it being treated as a character.
                var prop = new Atom { uid = "Prop", type = "Cube" };
                var propGeo = new DAZCharacterSelector();
                prop.Stub_Storables["geometry"] = propGeo;
                w.Controller.Stub_Atoms["Prop"] = prop;

                JSONNode c = Run(w, Args_(Pkg))["content"];

                Assert.Equal(1, c["personCount"].AsInt);
                Assert.Equal(1, person.Stub_ClothesRefreshes);
                Assert.Equal(0, propGeo.Stub_ClothesRefreshes);
            }
        }

        [Fact]
        public void APackageRegisteredWhileDisabledIsEmptyAndIsRecovered()
        {
            // VaM's nastiest content failure: every flag says the package is fine, and every lookup
            // inside it misses, because RegisterPackage only builds FileEntries while Enabled.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);

                JSONNode c = Run(w, Args_(Pkg))["content"];

                Assert.Equal(0, c["entriesBeforeRecovery"].AsInt);
                // P05-4 (k): VaM fills a fresh registration over frames, so at the instant of re-
                // registering it is empty; "recovered" is judged after the wait, not then.
                Assert.Equal(0, c["entriesAtReregister"].AsInt);
                Assert.True(c["recovered"].AsBool, c.ToString(""));
                Assert.True(c["mounted"].AsBool);
                Assert.True(c["entryCount"].AsInt > 0);
                Assert.False(c["wasEnabled"].AsBool);
                Assert.True(c["nowEnabled"].AsBool);
                // Recovery had to go through the path, since the uid registration was replaced.
                Assert.Equal(OnDemandPath, c["recoveryPath"].Value);
            }
        }

        [Fact]
        public void AHealthyPackageIsNeverUnregisteredAndRebuilt()
        {
            // This is the safety property behind the recovery: a package that is already resolving
            // files must not be torn down and re-added underneath a live scene. It holds because
            // recovery is gated on an entry count of 0 -- so the check is that the SAME VarPackage
            // instance survives, not that some guard inside the recovery declined.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, OnDemandPath, true, 3);

                JSONNode c = Run(w, Args_(Pkg))["content"];

                Assert.True(c["mounted"].AsBool);
                Assert.Equal(3, c["entryCount"].AsInt);
                Assert.Same(vp, FileManager.GetPackage(Pkg));
                Assert.Equal("", c["recoveryPath"].Value);   // recovery never ran
            }
        }

        [Fact]
        public void AFileManagerRefreshWOULDDestroyAnOnDemandMount()
        {
            // The design rule "never refresh on the mount path" is proven HERE, by effect: mount a
            // package the way the op does, then run the refresh the op deliberately omits, and
            // watch the package vanish from the index. If VaM's Refresh ever stopped dropping
            // out-of-folder packages, this test would fail and the rule could be revisited -- which
            // is the point of asserting the hazard rather than asserting a call count.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                FileManager.Stub_ScannedPaths.Add(AddonPath);   // AddonPackages holds something else

                JSONNode c = Run(w, Args_(Pkg))["content"];
                Assert.True(c["mounted"].AsBool);
                Assert.NotNull(FileManager.GetPackage(Pkg));
                Assert.Equal(0, FileManager.Stub_RefreshCount);   // the op did not call it

                FileManager.Refresh();

                Assert.Null(FileManager.GetPackage(Pkg));
            }
        }

        [Fact]
        public void AMountThatLandsLATEIsStillReportedAsMounted()
        {
            // THE regression the poll exists for. VPB registers through a hook that has not
            // finished when the call returns, so the entries can be several frames behind. With a
            // fixed settle-then-look, a package that was going to mount perfectly well reports
            // not_found because of one unlucky sample -- and no amount of retrying by the caller
            // fixes a race it cannot see. Nothing the op DOES makes the entries appear here; only
            // waiting does.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                FileManager.Stub_EntriesArriveAtFrame = Time.frameCount + 120;   // ~2s at 60fps

                JSONNode c = Run(w, Args_(Pkg))["content"];

                Assert.True(c["mounted"].AsBool, c.ToString(""));
                Assert.Equal("mounted", c["status"].Value);
                Assert.True(c["waitedSec"].AsFloat > 0.5f, "expected a real wait, got " + c["waitedSec"].Value);
            }
        }

        [Fact]
        public void AMountThatNEVERLandsGivesUpAtTheDeadlineInsteadOfHanging()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                FileManager.Stub_EntriesOnRegister = 0;                 // it can never gain entries
                var args = Args_(Pkg);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["mounted"].AsBool);
                Assert.Equal("not_found", c["status"].Value);
                // Honoured the caller's deadline rather than the 8s default.
                Assert.True(c["waitedSec"].AsFloat < 4f, "waited " + c["waitedSec"].Value);
            }
        }

        [Fact]
        public void ASecondMountOfTHESAMEPackageIsRefusedWhileTheFirstIsRunning()
        {
            // Two concurrent mounts of one uid would both see zero entries and both enter the
            // unregister-then-reregister recovery, so one can read the package midway through the
            // other's unregister. The bridge is a writable socket surface and must not assume the
            // hub serialises for it.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                FileManager.Stub_EntriesArriveAtFrame = Time.frameCount + 300;

                JSONNode first = w.Bridge.T_MountPackageOp(Args_(Pkg), "m1");
                Assert.True(VamMcpBridge.T_IsAsyncPending(first));

                JSONNode second = w.Bridge.T_MountPackageOp(Args_(Pkg), "m2");

                Assert.False(VamMcpBridge.T_IsAsyncPending(second));
                Assert.False(second["ok"].AsBool);
                Assert.Equal("queue_full", second["category"].Value);
                Assert.Single(w.Bridge.Stub_StartedCoroutines);

                // ...and the claim is released, so a retry after it finishes is admitted.
                Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
                JSONNode third = w.Bridge.T_MountPackageOp(Args_(Pkg), "m3");
                Assert.True(VamMcpBridge.T_IsAsyncPending(third));
            }
        }

        [Fact]
        public void APackageThatWasUNREGISTEREDIsStillRecoverableFromTheRememberedPath()
        {
            // MEASURED LIVE, and it made an item unwearable for the rest of the session. The
            // recovery had exactly two sources for the .var path -- the still-registered VarPackage
            // and whatever VPB returned -- and BOTH vanish together: once a package is
            // unregistered, GetPackage gives null AND VPB returns null (it reports null for a
            // package it considers already known). The recovery then failed with "no .var path
            // known", 3 of 3 trials after the first.
            //
            // Remembering the path VaM itself reported earlier survives the unregistration. This
            // invents no filesystem search: the only path here is one VaM handed over.
            using (var w = new VamWorld())
            {
                // Seen once, while registered -- this is what teaches the plugin the path.
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 5);
                Assert.True(Run(w, Args_(Pkg))["content"]["mounted"].AsBool);

                // Now it goes away, exactly as measured: unregistered, and VPB offers nothing.
                FileManager.UnregisterPackage(FileManager.GetPackage(Pkg));
                Assert.Null(FileManager.GetPackage(Pkg));
                w.Bridge.Stub_Vpb = null;

                JSONNode c = Run(w, Args_(Pkg), "m2")["content"];

                Assert.True(c["mounted"].AsBool, "unrecoverable after unregistration: " + c);
                Assert.Equal(OnDemandPath, c["recoveryPath"].Value);
                // WHICH SOURCE, not just which path. The P3-23 verification run could not tell
                // whether this fix did any work or was simply never needed, because a success
                // looked the same either way. Naming the source is what makes the next live run
                // able to answer that.
                Assert.Equal("remembered", c["recoveryPathSource"].Value);
            }
        }

        [Fact]
        public void AStillRegisteredPackageRecoversFromItsOWNPathNotTheRememberedOne()
        {
            // The other direction, and the one that gives the assertion above its meaning: in the
            // ordinary case the registration still has the path, so the remembered fallback is NOT
            // what rescued the mount. Without this, a report hard-coded to "remembered" would pass
            // the test above and quietly overstate how load-bearing that fallback is.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 9);   // healthy count, empty catalog
                w.AddPersonWithGeometry("Person");
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.True(c["recoveryAttempted"].AsBool, "recovery did not run: " + c);
                Assert.Equal("registration", c["recoveryPathSource"].Value);
            }
        }

        [Fact]
        public void AnABANDONEDClaimIsRECLAIMEDInsteadOfLockingThePackageForever()
        {
            // Unity does not reliably Dispose an abandoned coroutine's iterator, so a coroutine
            // parked on a yield when its host is destroyed may never run its finally. Without a
            // reclaim, that package is locked out of BOTH wear_item and mount_package for the rest
            // of the session and retrying can never help. CaptureOps already learned this for its
            // capture lane; the first cut of this file cited that precedent and then ported only
            // half of it (security review).
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                FileManager.Stub_EntriesArriveAtFrame = Time.frameCount + 100000;   // never lands

                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_MountPackageOp(Args_(Pkg), "m1")));
                // A second attempt while it is genuinely running is still refused.
                Assert.Equal("queue_full",
                    w.Bridge.T_MountPackageOp(Args_(Pkg), "m2")["category"].Value);

                // Now pretend a very long time passed without the coroutine ever finishing.
                Time.frameCount += 60 * 200;

                JSONNode third = w.Bridge.T_MountPackageOp(Args_(Pkg), "m3");

                Assert.True(VamMcpBridge.T_IsAsyncPending(third),
                    "a stale claim was never reclaimed: " + third);
            }
        }

        [Fact]
        public void MountingADIFFERENTPackageConcurrentlyIsAllowed()
        {
            // The guard is per package on purpose -- a global lane would serialise unrelated work.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                FileManager.Stub_Install("Other.Pack.1", "C:/Games/VaMX/AllPackages/Other.Pack.1.var", true, 2);
                FileManager.Stub_EntriesArriveAtFrame = Time.frameCount + 300;

                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_MountPackageOp(Args_(Pkg), "m1")));
                JSONNode other = w.Bridge.T_MountPackageOp(Args_("Other.Pack.1"), "m2");

                Assert.True(VamMcpBridge.T_IsAsyncPending(other));
                Assert.Equal(2, w.Bridge.Stub_StartedCoroutines.Count);
            }
        }

        [Fact]
        public void AnUninstalledPackageFailsWithAnActionableReasonRatherThanASilentPass()
        {
            using (var w = new VamWorld())
            {
                JSONNode reply = Run(w, Args_("Nobody.Missing.1"));
                JSONNode c = reply["content"];

                // P3-27: a mount that did not mount is now a typed FAILURE, not a
                // success-shaped envelope an agent branching on isError would sail past. The
                // point of the rest of this test is that flipping the verdict did NOT cost the
                // diagnostic -- every field below still travels with the error.
                Assert.False(reply["ok"].AsBool);
                Assert.Equal("item_missing", reply["category"].Value);
                Assert.False(c["mounted"].AsBool);
                Assert.False(c["registered"].AsBool);
                Assert.False(c["complete"].AsBool);
                Assert.True(c["failures"].Count > 0);
                Assert.Contains("not installed", c["failures"][0].Value);
                // No path from anywhere, so there was nothing to register -- said, not implied.
                Assert.Contains("no .var path known", c["recoveryError"].Value);
            }
        }

        [Fact]
        public void APackageThatIsRegisteredButStillEmptyDoesNotCountAsMounted()
        {
            // Added because a MUTATION survived: replacing `mounted = entries > 0` with
            // `mounted = the package is registered` broke nothing, since in every other case the
            // two agree. They come apart exactly here -- registered, enabled, re-registered, and
            // STILL carrying no file entries (an empty or unreadable .var). That is the failure
            // this whole op exists to detect, so it must not report success.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                FileManager.Stub_EntriesOnRegister = 0;   // re-registering yields nothing either

                JSONNode reply = Run(w, Args_(Pkg));
                JSONNode c = reply["content"];

                // P3-27: reported as a typed failure now -- but the whole VALUE of this case is
                // that the flags all look healthy while nothing resolves, so those flags must
                // still arrive. They do: the diagnostic travels with the error.
                Assert.False(reply["ok"].AsBool);
                Assert.Equal("item_missing", reply["category"].Value);
                Assert.True(c["registered"].AsBool);        // ...and every flag says it is fine...
                Assert.True(c["nowEnabled"].AsBool);
                Assert.NotNull(FileManager.GetPackage(Pkg));
                Assert.Equal(0, c["entryCount"].AsInt);     // ...and nothing inside it resolves
                Assert.False(c["mounted"].AsBool);
                Assert.False(c["complete"].AsBool);
                Assert.Contains("no file entries", c["failures"][0].Value);
            }
        }

        [Fact]
        public void TheVerdictFieldDistinguishesMountedFromPartialFromNotFound()
        {
            // One field a caller can act on without synthesising a verdict from mounted + complete
            // + the envelope's ok flag (agent-operator review). 'partial' is the case that caught a
            // real ordering bug: the verdict has to be computed AFTER the per-Person resync, or a
            // failed catalog rebuild still reports a clean 'mounted'.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 5);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.Stub_HairThrows = "hair catalog exploded";

                JSONNode c = Run(w, Args_(Pkg))["content"];

                Assert.True(c["mounted"].AsBool);
                Assert.Equal("partial", c["status"].Value);
            }

            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 5);
                w.AddPersonWithGeometry("Person");

                JSONNode c = Run(w, Args_(Pkg))["content"];

                Assert.Equal("mounted", c["status"].Value);
            }

            using (var w = new VamWorld())
            {
                JSONNode c = Run(w, Args_("Nobody.Missing.1"))["content"];

                Assert.Equal("not_found", c["status"].Value);
                // The "do not retry" guidance has to be in the RESPONSE: an agent deciding whether
                // to loop may no longer be holding the tool description.
                Assert.False(c["retryable"].AsBool);
            }
        }

        [Fact]
        public void AResyncFailureIsReportedInsteadOfSwallowed()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 5);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.Stub_HairThrows = "hair catalog exploded";

                JSONNode c = Run(w, Args_(Pkg))["content"];

                // The MOUNT succeeded, so a caller reading only that would think all was well.
                Assert.True(c["mounted"].AsBool);
                Assert.False(c["complete"].AsBool);
                Assert.Contains("hair catalog exploded", c["failures"][0].Value);
                // and the unrelated types still ran rather than being abandoned mid-way
                Assert.Equal(1, geo.Stub_ClothesRefreshes);
                Assert.Equal(1, geo.Stub_MorphRefreshes);
                Assert.True(c["persons"][0]["clothes"].AsBool);
                Assert.False(c["persons"][0]["hair"].AsBool);
            }
        }

        [Fact]
        public void VpbsResolvedPathMountsAPackageTheIndexHasNeverSeen()
        {
            // VPB's register is the only thing that can pull in a package VaM has no registration
            // for at all. The op must then use the path VPB resolved -- there is no other source.
            using (var w = new VamWorld())
            {
                w.Bridge.Stub_Vpb = delegate (string uid) { return OnDemandPath; };
                // VPB resolving a path means the .var is really there; the recovery now refuses to
                // unregister anything it could not put back, so the file has to exist.
                FileManager.Stub_Files.Add(OnDemandPath);

                JSONNode c = Run(w, Args_(Pkg))["content"];

                Assert.True(c["usedVpb"].AsBool);
                Assert.Equal(OnDemandPath, c["vpbPath"].Value);
                Assert.False(c["registered"].AsBool);          // not in the index when we looked
                Assert.True(c["mounted"].AsBool);              // ...and mounted anyway, via that path
                Assert.Equal(OnDemandPath, c["recoveryPath"].Value);
            }
        }

        [Fact]
        public void AbsentVpbIsANormalConfigurationNotAnError()
        {
            using (var w = new VamWorld())
            {
                w.Bridge.Stub_VpbNote = "VPB not loaded";
                FileManager.Stub_Install(Pkg, AddonPath, false, 0);

                JSONNode reply = Run(w, Args_(Pkg));
                JSONNode c = reply["content"];

                Assert.True(reply["ok"].AsBool);
                Assert.False(c["usedVpb"].AsBool);
                Assert.Equal("VPB not loaded", c["vpbNote"].Value);
                Assert.True(c["mounted"].AsBool);   // native reflection-RegisterPackage did the work
            }
        }

        [Fact]
        public void AContentPathIsAcceptedWhereAPackageUidWasMeant()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 2);

                JSONNode c = Run(w, Args_(Pkg + ":/Custom/Clothing/Female/x/y.vam"))["content"];

                Assert.Equal(Pkg, c["package"].Value);
                Assert.True(c["mounted"].AsBool);
            }
        }

        [Fact]
        public void AMissingPackageArgumentIsRejectedBeforeAnythingIsStarted()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = w.Bridge.T_MountPackageOp(new JSONClass(), "m1");

                Assert.False(VamMcpBridge.T_IsAsyncPending(r));
                Assert.False(r["ok"].AsBool);
                Assert.Contains("package", r["error"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
                Assert.Equal(0, w.Bridge.T_PendingReplyCount);
            }
        }

        [Fact]
        public void AnUnknownTargetAtomIsRejectedRatherThanSilentlyResyncingEveryone()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 2);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");

                JSONNode r = w.Bridge.T_MountPackageOp(Args_(Pkg, "NoSuchAtom"), "m1");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("item_missing", r["category"].Value);
                Assert.Equal(0, geo.Stub_ClothesRefreshes);
            }
        }

        [Fact]
        public void ScopingToOneAtomLeavesTheOthersAlone()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 2);
                DAZCharacterSelector a = w.AddPersonWithGeometry("Alice");
                DAZCharacterSelector b = w.AddPersonWithGeometry("Bob");

                JSONNode c = Run(w, Args_(Pkg, "Alice"))["content"];

                Assert.Equal(1, c["personCount"].AsInt);
                Assert.Equal(1, a.Stub_ClothesRefreshes);
                Assert.Equal(0, b.Stub_ClothesRefreshes);
            }
        }

        [Fact]
        public void ASceneWithNoPersonSaysSoInsteadOfLookingLikeASuccessfulResync()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 2);

                JSONNode c = Run(w, Args_(Pkg))["content"];

                Assert.True(c["mounted"].AsBool);
                Assert.Equal(0, c["personCount"].AsInt);
                Assert.Contains("no Person atoms", c["resyncNote"].Value);
                // Not a failure: mounting a package with no Person present is legitimate.
                Assert.True(c["complete"].AsBool);
            }
        }
    }
}
