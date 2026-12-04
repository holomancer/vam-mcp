// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
//
// G-012 Task 1: binding VPB's internal tag store by reflection, and saying in `ping` whether it bound.
// The fakes in FakeVpb.cs copy the installed VPB's member shapes, so what runs here is the REAL
// reflection the plugin ships -- the binding is the risk, so the binding is what is tested.
using System;
using SimpleJSON;
using VamMcp.Tests.FakeVpb;
using Xunit;

namespace VamMcp.Tests
{
    public class VpbTagBindingTests
    {
        static void UseFakes(Type db)
        {
            Store.Reset();
            VamHookPlugin.Install("Scenes", "Appearance");
            VamMcpBridge.T_SetVpbTagTypes(db, typeof(VamHookPlugin));
        }

        [Fact]
        public void Binds_AllMembersAgainstVpbShapedTypes()
        {
            using (new VamWorld())
            {
                UseFakes(typeof(VpbLocalDatabase));
                VpbTagBinding b = VamMcpBridge.T_BindVpbTags();
                Assert.True(b.Available, string.Join(",", b.Missing.ToArray()));
                Assert.Empty(b.Missing);
            }
        }

        [Fact]
        public void MissingMember_IsNamedAndUnavailable()
        {
            using (new VamWorld())
            {
                UseFakes(typeof(VpbLocalDatabaseNoRemove));
                VpbTagBinding b = VamMcpBridge.T_BindVpbTags();
                Assert.False(b.Available);
                Assert.Contains("TryRemoveGalleryUserTagsFromRow", b.Missing);
            }
        }

        [Fact]
        public void AbsentVpb_IsUnavailableNotAThrow()
        {
            using (new VamWorld())
            {
                VamMcpBridge.T_SetVpbTagTypes(null, null);
                VpbTagBinding b = VamMcpBridge.T_BindVpbTags();
                Assert.False(b.Available);
                Assert.Contains("VPB.VpbLocalDatabase", b.Missing);
                Assert.Contains("VPB.VamHookPlugin", b.Missing);
            }
        }

        [Fact]
        public void Categories_AreDedupedAndPseudoExcluded()
        {
            using (new VamWorld())
            {
                UseFakes(typeof(VpbLocalDatabase));
                VamHookPlugin.Install("Scenes", "Clothing", "Clothing", "Clothing", "ALL VAR");
                VpbTagBinding b = VamMcpBridge.T_BindVpbTags();
                Assert.Equal(new[] { "Scenes", "Clothing" }, b.Categories().ToArray());
            }
        }

        [Fact]
        public void TagsForRow_BindsTheStringOverloadNotTheConnectionOne()
        {
            using (new VamWorld())
            {
                UseFakes(typeof(VpbLocalDatabase));
                Store.Seed("Scenes", "A.B.1", "Saves/scene/x.json", "red");
                VpbTagBinding b = VamMcpBridge.T_BindVpbTags();
                Assert.Contains("red", b.TagsForRow("Scenes", "A.B.1", "Saves/scene/x.json"));
            }
        }

        static JSONNode PingVpb(VamWorld w)
        {
            var payload = new JSONClass();
            payload["tool"] = "ping";
            payload["arguments"] = new JSONClass();
            return w.Bridge.T_Dispatch(payload, "req-1")["content"]["vpb"];
        }

        [Fact]
        public void PingReportsTagsAvailability()
        {
            using (var w = new VamWorld())
            {
                UseFakes(typeof(VpbLocalDatabase));
                JSONNode v = PingVpb(w);
                // On the SERIALISED JSON first: SimpleJSON returns a default node for a missing
                // key, so AsBool alone reads "false" whether the bridge said false or said nothing.
                Assert.Contains("\"available\"", v["tags"].ToString(""));
                Assert.True(v["tags"]["available"].AsBool);

                VamMcpBridge.T_SetVpbTagTypes(null, null);
                v = PingVpb(w);
                Assert.Contains("\"available\"", v["tags"].ToString(""));
                Assert.False(v["tags"]["available"].AsBool);
                Assert.Contains("VPB.VpbLocalDatabase", v["tags"]["missing"].ToString(""));
            }
        }
    }
}
