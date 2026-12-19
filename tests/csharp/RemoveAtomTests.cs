// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// remove_atom is DESTRUCTIVE, so it looks the atom up again before it reports `removed`. Real VaM
// (read from its IL): SuperController.RemoveAtom takes the atom out of its `atoms` dictionary
// IMMEDIATELY (so GetAtomByUid sees it at once), and returns SILENTLY, removing nothing, when the
// atom is already marked `destroyed`. The stub does both.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class RemoveAtomTests
    {
        static JSONNode Remove(VamWorld w, string uid)
        {
            var p = new JSONClass();
            p["tool"] = "remove_atom";
            p["arguments"] = Args.Of("atom", uid);
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        [Fact]
        public void ARemovedAtomIsGoneAndTheReplySaysSo()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_Atoms["Box"] = new Atom { uid = "Box" };

                JSONNode r = Remove(w, "Box");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Box", r["content"]["removed"].Value);
                Assert.Null(w.Controller.GetAtomByUid("Box"));   // the effect, not the report
            }
        }

        [Fact]
        public void ARemoveThatSilentlyDidNothingIsAFailureNotASuccess()
        {
            // VaM's own early return: an atom already marked `destroyed` is left where it is.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Box" };
                atom.destroyed = true;
                w.Controller.Stub_Atoms["Box"] = atom;

                JSONNode r = Remove(w, "Box");

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.NotNull(w.Controller.GetAtomByUid("Box"));
            }
        }

        [Fact]
        public void AnUnknownAtomIsItemMissing()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Remove(w, "Nope");
                Assert.Equal("item_missing", r["category"].Value);
            }
        }
    }
}
