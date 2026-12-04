// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// P1-13 (c) (audit 03 rank 10, 1.14): SESSION-plugin presets were unreachable. apply_preset and
// save_look resolve their target with GetAtomByUid, and the session host atom's uid is EMPTY -- so
// no `atom` value could ever name it. VaM keeps the session preset manager on a field of its own,
// `SuperController.sessionPresetManagerControl` (probe), and `scope:"session"` goes straight there.
//
// It is the SAME class (MeshVR.PresetManagerControl) as a Person's AppearancePresets, so the load
// (LoadPresetWithPath action) and the modal-free store (StorePresetWithName) are the paths both ops
// already drive -- this widens WHERE they look, not WHAT they do.
using System.Collections.Generic;
using System.IO;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class SessionPresetTests
    {
        const string Folder = "Custom/PluginPresets";
        const string Prefix = "Preset_";

        sealed class Spy
        {
            public readonly List<string> Loaded = new List<string>();
            public readonly List<string> Merged = new List<string>();
            public readonly List<string> Stored = new List<string>();
            public string WriteTo;
        }

        static Spy StageSessionManager(VamWorld w)
        {
            var spy = new Spy();
            var pm = new MeshVR.PresetManagerControl();
            pm.Stub_SetStoreId("PluginManagerPresets");
            pm.Stub_PresetFilePathActions["LoadPresetWithPath"] = new JSONStorableActionPresetFilePath
            {
                name = "LoadPresetWithPath", storable = pm, actionCallback = p => spy.Loaded.Add(p),
            };
            pm.Stub_PresetFilePathActions["MergeLoadPresetWithPath"] =
                new JSONStorableActionPresetFilePath
                {
                    name = "MergeLoadPresetWithPath", storable = pm,
                    actionCallback = p => spy.Merged.Add(p),
                };
            pm.Stub_UrlParams["presetBrowsePath"] =
                new JSONStorableUrl { suggestedPath = Folder, fileRemovePrefix = Prefix };
            var byName = new JSONStorableString();
            byName.Stub_Transform = (incoming, current) =>
            {
                spy.Stored.Add(incoming);
                if (spy.WriteTo != null)
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(spy.WriteTo));
                    File.WriteAllText(spy.WriteTo, "{\"storables\":[]}");
                }
                return incoming;
            };
            pm.Stub_StringParams["StorePresetWithName"] = byName;
            w.Controller.sessionPresetManagerControl = pm;
            return spy;
        }

        const string PresetPath = "Custom/PluginPresets/Preset_Possession.vap";

        [Fact]
        public void APPLY_in_session_scope_loads_through_VaMs_session_preset_manager()
        {
            using (var w = new VamWorld())
            {
                Spy spy = StageSessionManager(w);
                JSONNode r = w.Bridge.T_ApplyPresetOp(Args.Of("scope", "session", "path", PresetPath));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { PresetPath }, spy.Loaded.ToArray());
                Assert.Equal("session", r["content"]["scope"].Value);
                Assert.Equal("PluginManagerPresets", r["content"]["storable"].Value);
            }
        }

        [Fact]
        public void APPLY_with_merge_in_session_scope_takes_VaMs_merge_action()
        {
            using (var w = new VamWorld())
            {
                Spy spy = StageSessionManager(w);
                JSONNode r = w.Bridge.T_ApplyPresetOp(
                    Args.Of("scope", "session", "path", PresetPath, "merge", "true"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Empty(spy.Loaded);
                Assert.Equal(new[] { PresetPath }, spy.Merged.ToArray());
            }
        }

        [Fact]
        public void SESSION_scope_with_an_atom_too_is_refused_as_ambiguous()
        {
            // Same rule as ResolveAtom (P1-26): naming both is a contradiction, not a narrowing.
            using (var w = new VamWorld())
            {
                Spy spy = StageSessionManager(w);
                JSONNode r = w.Bridge.T_ApplyPresetOp(
                    Args.Of("scope", "session", "atom", "Mia", "path", PresetPath));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(spy.Loaded);
            }
        }

        [Fact]
        public void SESSION_scope_rejects_a_kind_or_storable_it_cannot_honour()
        {
            // There is exactly ONE session preset manager. A `kind` (appearance, pose...) names a
            // Person storable that does not exist here; silently ignoring it would load into
            // something other than what the caller asked for.
            using (var w = new VamWorld())
            {
                Spy spy = StageSessionManager(w);
                JSONNode r = w.Bridge.T_ApplyPresetOp(
                    Args.Of("scope", "session", "kind", "appearance", "path", PresetPath));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("one session preset manager", r["error"].Value);
                Assert.Empty(spy.Loaded);
            }
        }

        [Fact]
        public void DISCOVERY_in_session_scope_names_the_session_manager()
        {
            using (var w = new VamWorld())
            {
                StageSessionManager(w);
                JSONNode r = w.Bridge.T_ApplyPresetOp(Args.Of("scope", "session"));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("PluginManagerPresets", r["content"]["presetStorables"][0].Value);
            }
        }

        [Fact]
        public void A_SESSION_scope_with_no_manager_yet_says_so()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = w.Bridge.T_ApplyPresetOp(Args.Of("scope", "session", "path", PresetPath));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("indeterminate", r["category"].Value);
            }
        }

        [Fact]
        public void An_UNKNOWN_scope_is_refused()
        {
            using (var w = new VamWorld())
            {
                Spy spy = StageSessionManager(w);
                JSONNode r = w.Bridge.T_ApplyPresetOp(Args.Of("scope", "galaxy", "path", PresetPath));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("scope", r["error"].Value);
                Assert.Empty(spy.Loaded);
            }
        }

        [Fact]
        public void SAVE_in_session_scope_stores_through_the_session_managers_modal_free_param()
        {
            using (var w = new VamWorld())
            {
                Spy spy = StageSessionManager(w);
                spy.WriteTo = Path.Combine(w.Root, "Custom", "PluginPresets", "Preset_Possession.vap");
                JSONNode r = w.Bridge.T_SaveLookOp(
                    Args.Of("scope", "session", "name", "Possession", "thumbnail", false));
                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "Possession" }, spy.Stored.ToArray());
                Assert.Equal(Folder + "/" + Prefix + "Possession.vap", r["content"]["preset"].Value);
                Assert.Equal("session", r["content"]["scope"].Value);
            }
        }

        [Fact]
        public void SAVE_in_session_scope_with_an_atom_too_is_refused()
        {
            using (var w = new VamWorld())
            {
                Spy spy = StageSessionManager(w);
                JSONNode r = w.Bridge.T_SaveLookOp(
                    Args.Of("scope", "session", "atom", "Mia", "name", "Possession"));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(spy.Stored);
            }
        }
    }
}
