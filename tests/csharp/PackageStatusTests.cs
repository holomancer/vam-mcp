// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
//
// package_status: "does VaM RESOLVE this package?" -- the question a REGISTERED-PACKAGE COUNT cannot
// answer.
//
// A count is a fact about the REGISTRATION MODEL and its timing: with VPB, packages register on demand,
// so far fewer are registered than there are .var files, and an install may not change the number at
// all. Resolution is a fact about the PACKAGE, and it is true under either model. That is why the op
// asks about the package rather than counting.
//
// What these tests actually prove:
//   * an absent package is a clean `resolved:false`, not an exception and not a lie;
//   * a registered package resolves AND reports its path, so an install can be confirmed by name;
//   * REGISTERED IS NOT USABLE -- a package registered while disabled resolves with ZERO file
//     entries, and content applied from it silently drops, so `usable` must be false there while
//     `resolved` is true;
//   * the op MUTATES NOTHING -- asserted by effect, because a "read-only" op that quietly triggers
//     a refresh would destroy on-demand mounts.
using MVR.FileManagement;
using SimpleJSON;
using VamMcp;

namespace VamMcp.Tests
{
    public class PackageStatusTests
    {
        const string Pkg = "Creator.Sample.1";
        const string AddonPath = "C:/Games/VaMX/AddonPackages/Creator.Sample.1.var";

        static JSONClass One(string package)
        {
            var a = new JSONClass();
            a["package"] = package;
            return a;
        }

        static JSONNode Row(JSONNode reply, int i = 0)
        {
            return reply["content"]["packages"][i];
        }

        [Fact]
        public void APackageVaMDoesNotKnowIsRESOLVEDFalseNotAnError()
        {
            using (var w = new VamWorld())
            {
                JSONNode reply = w.Bridge.T_PackageStatusOp(One("Nobody.Nothing.1"));

                Assert.True(reply["ok"].AsBool, "an unknown package is an ANSWER, not a failure");
                Assert.False(Row(reply)["resolved"].AsBool);
                Assert.False(Row(reply)["usable"].AsBool);
            }
        }

        [Fact]
        public void AnInstalledPackageRESOLVESAndReportsItsPath()
        {
            // The install-confirmation case: after a .var lands and VaM knows it, the op says so by
            // NAME, which a count cannot give.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 3);

                JSONNode row = Row(w.Bridge.T_PackageStatusOp(One(Pkg)));

                Assert.True(row["resolved"].AsBool);
                Assert.True(row["usable"].AsBool);
                Assert.Equal(3, row["fileEntries"].AsInt);
                Assert.Equal(AddonPath, row["path"].Value);
            }
        }

        [Fact]
        public void REGISTEREDISNOTUSABLEWhenThePackageHasNoFileEntries()
        {
            // A package registered while DISABLED is registered-but-EMPTY, and content applied from
            // it silently drops. Reporting `resolved` alone would call that state a success.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, false, 0);

                JSONNode row = Row(w.Bridge.T_PackageStatusOp(One(Pkg)));

                Assert.True(row["resolved"].AsBool, "VaM does know it");
                Assert.False(row["usable"].AsBool, "but it has no file entries");
                Assert.Equal(0, row["fileEntries"].AsInt);
            }
        }

        [Fact]
        public void ItAnswersSEVERALPackagesInOneCall()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, AddonPath, true, 2);
                var args = new JSONClass();
                var arr = new JSONArray();
                arr.Add(new JSONData(Pkg));
                arr.Add(new JSONData("Nobody.Nothing.1"));
                args["packages"] = arr;

                JSONNode reply = w.Bridge.T_PackageStatusOp(args);

                Assert.Equal(2, reply["content"]["packages"].Count);
                Assert.True(Row(reply, 0)["resolved"].AsBool);
                Assert.False(Row(reply, 1)["resolved"].AsBool);
            }
        }

        [Fact]
        public void NamingNoPackageIsABADREQUESTNotAnEmptyPass()
        {
            // An empty answer would read as "nothing is installed", which is a different and much
            // more misleading statement than "you did not ask about anything".
            using (var w = new VamWorld())
            {
                JSONNode reply = w.Bridge.T_PackageStatusOp(new JSONClass());

                Assert.False(reply["ok"].AsBool);
                Assert.Equal("bad_request", reply["category"].Value);
            }
        }

        [Fact]
        public void ItMUTATESNOTHING()
        {
            // BY EFFECT, because the hazard is specific: FileManager.Refresh() UNREGISTERS every
            // package outside AddonPackages, which is exactly where VPB parks on-demand mounts. A
            // "read-only" status op that triggered one would silently destroy live mounts.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, AddonPath, false, 0);
                string marker = AddonPath + ".disabled";
                FileManager.Stub_Files.Add(marker);

                w.Bridge.T_PackageStatusOp(One(Pkg));

                Assert.Equal(0, FileManager.Stub_RefreshCount);
                Assert.False(vp.Enabled, "the op enabled a package it was only asked about");
                Assert.True(FileManager.Stub_Files.Contains(marker),
                    "the user's .disabled marker was removed by a READ");
            }
        }
    }
}
