// Unit tier for the on-demand content mount. Executes the shipped bepinex/ContentOps.cs.
//
// What actually needs proving is not "did the op call some VaM methods". It is:
//   * a package registered while DISABLED is registered-but-EMPTY, and the op recovers it;
//   * `mounted` is judged by the item asked for, or with none by the package's file entries, so it
//     cannot go true on a package that is merely registered;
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

        // --- a user's disabled package is THEIR decision ----------------------------------------

        [Fact]
        public void AUserDisabledPackageIsLEFTALONEAndItsMarkerFileSURVIVES()
        {
            // VarPackage.Enabled is not a flag. Assigning true DELETES the user's ".disabled"
            // marker from disk and calls FileManager.Refresh(). So this is asserted BY EFFECT --
            // the file must still be there afterwards -- rather than by trusting that the code took
            // a branch.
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
            // For content in a package the user disabled and forgot. With enable:true, an argument
            // the user's MCP client can show before the call runs, the op does what VaM's own
            // Enable does (removes the marker, refreshes) and SAYS it lasts for later sessions too.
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
            // VaM's own Enable refreshes, and a refresh unregisters every package mounted from
            // OUTSIDE AddonPackages (VPB's on-demand store). The reply must name them and the route
            // back, not leave a scene silently losing content.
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
            // A wear retry remounts into the SAME reply. After the first pass enabled the package,
            // the second must not rewrite userDisabled/wasEnabled.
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
            // Recovery unregisters the package and registers it again from its .var. If that file
            // cannot be read, it must refuse before the unregister, so the package stays
            // registered.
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

        // --- item-level verification ------------------------------------------------------------

        [Fact]
        public void ARebuildThatFailedIsNotReportedAsRecoveredBecauseEntriesWereThereBefore()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 9);
                FileManager.Stub_Files.Remove(OnDemandPath);   // the .var is not readable
                w.AddPersonWithGeometry("Person");
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.Contains("not rebuilding", c["recoveryError"].Value);
                Assert.Equal(9, c["entryCount"].AsInt);
                Assert.False(c["recovered"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void ARebuildThatWorksClearsTheErrorOfAnEarlierMountInTheSameReply()
        {
            // A wear mounts again after a drop, into the same reply.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 0);
                var content = new JSONClass();
                content["recoveryError"] = "from the first mount";

                Coro.RunToCompletion(w.Bridge.T_MountCore(Pkg, content, new System.Collections.Generic.List<string>(), false));

                Assert.True(content["recoveryAttempted"].AsBool);
                Assert.False(content.HasKey("recoveryError"), content.ToString(""));
            }
        }

        [Fact]
        public void AMountThatNeedsNoRebuildDropsWhatAnEarlierOneSaidAboutItsOwn()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 9);
                var content = new JSONClass();
                content["recoveryError"] = "from the first mount";
                content["recovered"].AsBool = false;

                Coro.RunToCompletion(w.Bridge.T_MountCore(Pkg, content, new System.Collections.Generic.List<string>(), false));

                Assert.False(content["recoveryAttempted"].AsBool);
                Assert.False(content.HasKey("recoveryError"), content.ToString(""));
                Assert.False(content.HasKey("recovered"), content.ToString(""));
            }
        }

        [Fact]
        public void AMountClaimIsKeptForSecondsNotForANumberOfFrames()
        {
            // At a high frame rate thousands of frames pass inside one legal wear.
            using (var w = new VamWorld())
            {
                w.Bridge.T_ClaimMountLane(Pkg);
                Time.frameCount += 60 * 300;   // five minutes on the test clock
                Assert.True(w.Bridge.T_MountLaneBusy(Pkg));
                Time.frameCount += 60 * 360;   // eleven: abandoned
                Assert.False(w.Bridge.T_MountLaneBusy(Pkg));
            }
        }

        [Fact]
        public void TheFilenameFallbackWILLNOTMatchAcrossPackages()
        {
            // Matched on filename alone, an unrelated item could make a package with no entries at
            // all read as mounted. A fallback that can stray into another package is not a
            // fallback, it is a second chance to be wrong.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                // Same file name at the same relative path, different package.
                geo.clothingItems = new[]
                {
                    Item("Someone.Else.1:/custom/clothing/female/creator/heels/heels.vam"),
                };
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["mounted"].AsBool, "matched an item from a DIFFERENT package");
                Assert.Equal("not_found", c["status"].Value);
            }
        }

        [Fact]
        public void TheFilenameFallbackFindsAnItemOfTheSamePackage()
        {
            // The catalog spells the path in another case, so no exact comparison matches it.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 4);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new[]
                {
                    Item(Pkg + ":/custom/clothing/female/creator/heels/heels.vam"),
                };
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.True(c["mounted"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void AnItemWhoseUidIsCreatorMetadataIsFoundByItsLoadPath()
        {
            // The item's registered uid is creator metadata rather than the path, but its load path
            // is the one asked for. That is an exact match, so the filename fallback has no part
            // in it.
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
            // A package can hold file entries while the Person's clothing catalog gains NOTHING for
            // it: VarPackage.FileEntries is that package's own list, not the index item lookup goes
            // through. With a verifyItem the op must call this what it is: not_found.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 9);   // plenty of entries...
                w.AddPersonWithGeometry("Person");                      // ...and an empty catalog
                var args = VerifyArgs(Pkg, ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                // Entries are present throughout -- before recovery and after it -- so judging by
                // entries > 0 would call this a successful mount at both points.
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
            // VPB can have pre-registered the package: entries non-zero, catalog still empty. Gated
            // on entries==0, the unregister-then-reregister step would be skipped in precisely the
            // case that needs it.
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

        // --- never re-register a package for an item it lacks -----------------------------------

        [Fact]
        public void AnItemThePACKAGESOWNFILELISTLacksIsRefusedWithoutReRegisteringIt()
        {
            // Recovery here would unregister and re-register a package the user's scene may be
            // using, and resync every Person until the timeout, for an item no rebuild could ever
            // produce. The package's own file list says so.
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
            // among them, the catalog still empty. The file-list check must not skip it.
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
            // Erring toward "the package has it" keeps the recovery; only a clear absence skips it.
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

        // --- what the package's file list can and cannot decide ---------------------------------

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
            // A same-named file at another relative path is a stand-in, not the item: wearing it
            // could put a newer version's MOVED file on beside the item VaM already put on. The
            // resolver matches no other path, so the file-list check refuses it too.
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
            // A registered uid ("Creator:Heels") is not a file path; the package's file list cannot
            // say anything about it.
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
            // VaM keeps the raw ZipEntry.Name.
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
            // An unpacked (simulated) package is scanned once; a file added to the folder since is
            // only found by the rebuild.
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
            // The .var on disk is newer than the scan that built the list.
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
            // package and verifyItem are separate arguments.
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
            // An unreadable list is not "the package lacks it".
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
            // VaM's own lazy JSON commits a read of a missing key, so a later read would add the
            // field to live replies anyway. It is set explicitly so that stub and live agree.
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
            // The rebuild has to live INSIDE the retry loop, which the previous test does not show:
            // the very first rebuild satisfies it. This models the real sequence, where the content
            // becomes visible only after the package is re-registered AND the catalog is rebuilt
            // again. A single rebuild can never see it.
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

        // --- a package MORPH, verified in the Person's morph banks ------------------------------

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
                // Same path inside ANOTHER package: not the morph that was asked for.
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
            // VaM keeps a demand-loaded package morph OUT of `morphs` until something asks for it
            // by uid; walking the list would not find it, and its control does not exist yet. The
            // lookup by uid is what activates it.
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
            // Two persons, because the name says EVERY: with one, this would prove only that the
            // loop runs at all, and the scoped-mount test proves the opposite property (isolation).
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
                // from a re-check.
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
            // The settle/resync waits are invisible to an assertion on the final content, and they
            // matter: VaM's mount is not finished when the call returns. The exact frame counts
            // cannot be validated offline, but "it did not collapse to zero" can be.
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
            // repair.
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
                // VaM can fill a fresh registration over several frames, so at the instant of
                // re-registering it may be empty; "recovered" is judged after the wait, not then.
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
            // A package that already has its files must not be torn down and re-added underneath a
            // live scene for nothing. With no verifyItem, entries count as a hit, so recovery is
            // never reached -- and the check is that the SAME VarPackage instance survives, not
            // that some guard inside the recovery declined.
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
            // What the poll exists for. VPB registers through a hook that has not finished when the
            // call returns, so the entries can be several frames behind. With a fixed
            // settle-then-look, a package that was going to mount perfectly well would report
            // not_found because of one unlucky sample. Here the entries arrive only with time.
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
            // The recovery needs the .var path, and two of its three sources can be missing at
            // once: an unregistered package has no registration to read it from, and VPB may give
            // no path (it may not be installed, or may return none at that moment). With only those
            // two, the package could not be put back.
            //
            // Remembering the path VaM itself reported earlier survives the unregistration. This
            // invents no filesystem search: the only path here is one VaM handed over.
            using (var w = new VamWorld())
            {
                // Seen once, while registered -- this is what teaches the plugin the path.
                FileManager.Stub_Install(Pkg, OnDemandPath, true, 5);
                Assert.True(Run(w, Args_(Pkg))["content"]["mounted"].AsBool);

                // Now it goes away: unregistered, and VPB offers nothing.
                FileManager.UnregisterPackage(FileManager.GetPackage(Pkg));
                Assert.Null(FileManager.GetPackage(Pkg));
                w.Bridge.Stub_Vpb = null;

                JSONNode c = Run(w, Args_(Pkg), "m2")["content"];

                Assert.True(c["mounted"].AsBool, "unrecoverable after unregistration: " + c);
                Assert.Equal(OnDemandPath, c["recoveryPath"].Value);
                // WHICH SOURCE, not just which path: otherwise a success looks the same whether the
                // remembered path did any work or was never needed.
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
            // reclaim, that package would be locked out of BOTH wear_item and mount_package for the
            // rest of the session, and retrying could never help. CaptureOps does the same for its
            // capture lane.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                FileManager.Stub_EntriesArriveAtFrame = Time.frameCount + 100000;   // never lands

                Assert.True(VamMcpBridge.T_IsAsyncPending(w.Bridge.T_MountPackageOp(Args_(Pkg), "m1")));
                // A second attempt while it is genuinely running is still refused.
                Assert.Equal("queue_full",
                    w.Bridge.T_MountPackageOp(Args_(Pkg), "m2")["category"].Value);

                // Now pretend a very long time passed without the coroutine ever finishing.
                Time.frameCount += 60 * 660;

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

                // A mount that did not mount is a typed FAILURE, not a success-shaped envelope an
                // agent branching on isError would sail past. The diagnostic is not lost for it:
                // every field below travels with the error.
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
            // "Has entries" and "is registered" come apart here: registered, enabled,
            // re-registered, and STILL carrying no file entries (an empty or unreadable .var). That
            // is the failure this whole op exists to detect, so it must not report success.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandPath, false, 0);
                FileManager.Stub_EntriesOnRegister = 0;   // re-registering yields nothing either

                JSONNode reply = Run(w, Args_(Pkg));
                JSONNode c = reply["content"];

                // A typed failure -- but the whole VALUE of this case is that the flags all look
                // healthy while nothing resolves, so those flags must arrive with the error.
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
            // + the envelope's ok flag. 'partial' depends on the order: the verdict has to be
            // computed AFTER the per-Person resync, or a failed catalog rebuild would report a
            // clean 'mounted'.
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
            // for at all. The op must then use the path VPB resolved.
            using (var w = new VamWorld())
            {
                w.Bridge.Stub_Vpb = delegate (string uid) { return OnDemandPath; };
                // VPB resolving a path means the .var is really there; the recovery registers
                // nothing from a file it cannot read, so the file has to exist.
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
