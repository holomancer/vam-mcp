// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Final review 2026-11-18: the hub asks whether a load_scene target exists BEFORE it mints a token
// or takes a checkpoint. The answer is VaM's own resolver (FileManager.FileExists), the same call
// SuperController.Load gates on, so a package scene path counts.
using MVR.FileManagement;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class FileExistsOpTests
    {
        static JSONNode Ask(VamWorld w, string path)
        {
            var payload = new JSONClass();
            payload["tool"] = "file_exists";
            payload["arguments"] = path == null ? new JSONClass() : Args.Of("path", path);
            return w.Bridge.T_Dispatch(payload, "fe-1");
        }

        [Fact]
        public void AFileVaMResolvesExists()
        {
            using (var w = new VamWorld())
            {
                FileManager.Stub_Files.Add("Creator.Pkg.1:/Saves/scene/A.json");
                JSONNode r = Ask(w, "Creator.Pkg.1:/Saves/scene/A.json");
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["exists"].AsBool);
            }
        }

        [Fact]
        public void ABareNameDoesNot()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Ask(w, "GothTrad");
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.False(r["content"]["exists"].AsBool);
                Assert.Equal("false", r["content"]["exists"].Value);
            }
        }

        [Fact]
        public void NoPathIsABadRequest()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = Ask(w, null);
                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
            }
        }
    }
}
