// P3-42 save_look: STORE a preset -- the half apply_preset never had.
//
// THE MODAL TRAP IS THE REASON THIS OP EXISTS AS IT DOES, and it was re-grounded in Assembly-CSharp
// IL rather than carried over as folklore:
//   PresetManagerControl.StorePreset()               -> pm.StorePreset(true, FALSE)
//   PresetManagerControl.StorePresetWithScreenshot() -> pm.StorePreset(true, TRUE)
// and in PresetManager.StorePreset(bool, bool) the SECOND argument is the only guard on a call to
// SuperController.DoSaveScreenshot -- the "aim head and press select" modal that never completes
// over a bridge call and survives a scene reload until VaM restarts.
//
// So the op drives the registered JSONStorableString "StorePresetWithName", whose setter runs VaM's
// own SyncStorePresetWithName -> the MODAL-FREE StorePreset(). The tests below assert that: the
// store goes through that param, the modal action is never touched, the path comes from VaM's own
// suggestedPath/fileRemovePrefix rather than being computed here, an existing preset is refused,
// and a store that did not actually write a file is reported as a FAILURE.
using System;
using System.Collections;
using System.IO;
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class SaveLookTests
    {
        const string Folder = "Custom/Atom/Person/Appearance";
        const string Prefix = "Preset_";

        /// <summary>Records what VaM was asked to do, so a test can tell a real store from a no-op.</summary>
        internal sealed class PresetSpy
        {
            public readonly System.Collections.Generic.List<string> StoredNames =
                new System.Collections.Generic.List<string>();
            public readonly System.Collections.Generic.List<string> ModalCalls =
                new System.Collections.Generic.List<string>();
            public string WriteTo;          // when set, the "store" really writes this file (VaM did)
            public string Contents = "{\"setUnlistedParamsToDefault\":\"true\",\"storables\":[]}";
        }

        /// <summary>A Person carrying a preset storable shaped like VaM's: the modal-free
        /// StorePresetWithName string, the MODAL action (which must never be called), and the url
        /// param that carries the store folder + filename prefix.</summary>
        /// <summary>For OverwriteLookTests: a Person with an AppearancePresets store.</summary>
        internal static PresetSpy T_Stage(VamWorld w, bool storeWorks = true)
        {
            return StageLookAtom(w, "Person", "AppearancePresets", storeWorks);
        }

        static PresetSpy StageLookAtom(VamWorld w, string uid, string storableId,
                                       bool storeWorks = true)
        {
            var atom = new Atom { uid = uid, type = "Person" };
            var storable = new JSONStorable();
            var spy = new PresetSpy();

            var url = new JSONStorableUrl { suggestedPath = Folder, fileRemovePrefix = Prefix };
            storable.Stub_UrlParams["presetBrowsePath"] = url;

            var byName = new JSONStorableString();
            // THE SEAM. In VaM this assignment runs SyncStorePresetWithName, which stores the preset
            // and writes a .vap. The stub models the SIDE EFFECT, because without it "the op set a
            // string" and "VaM saved a preset" are the same observation -- which is exactly the trap
            // ApplyPresetTests records falling into.
            byName.Stub_Transform = (incoming, current) =>
            {
                spy.StoredNames.Add(incoming);
                if (storeWorks && spy.WriteTo != null)
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(spy.WriteTo));
                    File.WriteAllText(spy.WriteTo, spy.Contents);
                }
                return incoming;
            };
            storable.Stub_StringParams["StorePresetWithName"] = byName;

            // The MODAL path, present exactly so a test can prove it is never used.
            var modal = new JSONStorableString();
            modal.Stub_Transform = (incoming, current) =>
            {
                spy.ModalCalls.Add(incoming);
                return incoming;
            };
            storable.Stub_StringParams["StorePresetWithScreenshot"] = modal;

            atom.Stub_Storables[storableId] = storable;
            w.Controller.Stub_Atoms[uid] = atom;
            return spy;
        }

        static string Full(VamWorld w, string rel)
        {
            return Path.Combine(w.Root, rel.Replace('/', Path.DirectorySeparatorChar));
        }

        static string VapPath(VamWorld w, string name)
        {
            return Full(w, Folder + "/" + Prefix + name + ".vap");
        }

        /// <summary>The capture coroutine save_look started, for the tests that drive it by hand.</summary>
        static IEnumerator StartedRoutine(VamWorld w)
        {
            Assert.Single(w.Bridge.Stub_StartedCoroutines);
            return w.Bridge.Stub_StartedCoroutines[0];
        }

        [Fact]
        public void AStoreGOESTHROUGHVaMsMODALFREEParamAndReportsWhereTheVapLanded()
        {
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                spy.WriteTo = VapPath(w, "Mia");

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "Mia" }, spy.StoredNames.ToArray());
                Assert.Empty(spy.ModalCalls);
                Assert.Equal(Folder + "/" + Prefix + "Mia.vap", r["content"]["preset"].Value);
                Assert.True(File.Exists(spy.WriteTo));
            }
        }

        [Fact]
        public void ThePathCOMESFROMVaMRatherThanBeingComputedHere()
        {
            // The whole reason the caller cannot name a directory. If this op ever hardcoded
            // "Custom/Atom/Person/Appearance", a different atom type or a VaM change would send the
            // preset somewhere its own browser does not look -- silently.
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                var url = w.Controller.Stub_Atoms["Person"].Stub_Storables["AppearancePresets"]
                              .Stub_UrlParams["presetBrowsePath"];
                url.suggestedPath = "Custom/SomewhereElse/Looks";
                url.fileRemovePrefix = "Zed_";
                spy.WriteTo = Full(w, "Custom/SomewhereElse/Looks/Zed_Mia.vap");

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Custom/SomewhereElse/Looks/Zed_Mia.vap", r["content"]["preset"].Value);
            }
        }

        [Fact]
        public void AStorableWithNoPresetFolderIsREFUSEDRatherThanGuessedAt()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                atom.Stub_Storables["AppearancePresets"] = new JSONStorable();   // no url param
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("cannot tell where VaM would put the preset", r["error"].Value);
            }
        }

        [Fact]
        public void TheUnREGISTEREDDecoyUrlParamDoesNOTSatisfyTheFolderLookup()
        {
            // THE BUG THIS PINS, found by a live run rather than by reading. VaM's
            // PresetManagerControl.Init CONSTRUCTS two JSONStorableUrls carrying the same
            // GetStoreFolderPath(true) value -- `loadPresetWithPathUrl` and `presetBrowsePath` --
            // and only the SECOND is passed to RegisterUrl. The first is handed to a file-path
            // ACTION and is invisible to GetUrlJSONParam, so save_look refused every real Person
            // with a message claiming an AppearancePresets storable "is not a preset manager".
            //
            // CONSTRUCTED IS NOT REGISTERED. Reading the IL got the VALUE right and the
            // REACHABILITY wrong, and only running it against VaM could tell those apart. Staging
            // ONLY the decoy is what keeps the fix from silently reverting.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var storable = new JSONStorable();
                storable.Stub_UrlParams["loadPresetWithPathUrl"] =
                    new JSONStorableUrl { suggestedPath = Folder, fileRemovePrefix = Prefix };
                storable.Stub_StringParams["StorePresetWithName"] = new JSONStorableString();
                atom.Stub_Storables["AppearancePresets"] = storable;
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.False(r["ok"].AsBool);
                // And the refusal NAMES what the storable really exposes, so the next mismatch is
                // diagnosable from the error itself rather than from a separate probe run.
                Assert.Equal("loadPresetWithPathUrl", r["content"]["urlParams"][0].Value);
            }
        }

        [Fact]
        public void AStorableWithNoModalFreeParamIsREFUSEDRatherThanFallingBackToTheMODAL()
        {
            // The fallback that must NOT exist. StorePresetWithScreenshot would write the .vap and
            // then hang the bridge on a modal that outlives a scene reload.
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var storable = new JSONStorable();
                storable.Stub_UrlParams["presetBrowsePath"] =
                    new JSONStorableUrl { suggestedPath = Folder, fileRemovePrefix = Prefix };
                var modal = new JSONStorableString();
                bool modalUsed = false;
                modal.Stub_Transform = (incoming, current) => { modalUsed = true; return incoming; };
                storable.Stub_StringParams["StorePresetWithScreenshot"] = modal;
                atom.Stub_Storables["AppearancePresets"] = storable;
                w.Controller.Stub_Atoms["Person"] = atom;

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("modal", r["error"].Value);
                Assert.False(modalUsed);
            }
        }

        [Fact]
        public void AStoreThatWroteNOFileIsAFAILURENotASuccess()
        {
            // VERIFY BY EFFECT. PresetManager.StorePreset returns a bool that PresetManagerControl
            // swallows into a UI status line, so it never reaches us -- the file is the only
            // evidence. Without this check the op would report ok=true for VaM's own
            // "Failed to store preset" / "Not all preset parameters set" paths.
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets", storeWorks: false);
                spy.WriteTo = VapPath(w, "Mia");

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Contains("did not write", r["error"].Value);
                // And it DID try -- so this is a real failure report, not an early refusal.
                Assert.Single(spy.StoredNames);
            }
        }

        [Fact]
        public void AnEXISTINGPresetIsREFUSEDAndLeftBYTEForBYTEAlone()
        {
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                string path = VapPath(w, "Mia");
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                File.WriteAllText(path, "{\"IRREPLACEABLE\":\"1\"}");
                spy.WriteTo = path;

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.False(r["ok"].AsBool);
                Assert.Equal("precondition_failed", r["category"].Value);
                Assert.Contains("IRREPLACEABLE", File.ReadAllText(path));
                // Refused BEFORE the store, so nothing could have clobbered it first.
                Assert.Empty(spy.StoredNames);
            }
        }

        [Fact]
        public void ANameThatIsAPATHIsREFUSED()
        {
            // `name` is the ONLY caller-controlled part of the destination, so it is the only place
            // a path could be smuggled in.
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");

                foreach (string bad in new[]
                         {
                             "../../AddonPackages/evil",
                             "sub/dir",
                             "back\\slash",
                             "with:colon",
                             "",
                         })
                {
                    JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", bad, "thumbnail", false));
                    Assert.False(r["ok"].AsBool, "'" + bad + "' was not refused");
                    Assert.Equal("bad_request", r["category"].Value);
                }
                Assert.Empty(spy.StoredNames);
            }
        }

        [Fact]
        public void ProvenanceIsSTAMPEDIntoTheVapAndTheResidualIsSTATED()
        {
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                spy.WriteTo = VapPath(w, "Mia");
                w.Controller.LoadedSceneName = "MyScene";

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("written", r["content"]["provenance"].Value);
                JSONNode vap = JSON.Parse(File.ReadAllText(spy.WriteTo));
                Assert.Equal("vam-mcp", vap["vam_mcp"]["tool"].Value);
                Assert.Equal("Person", vap["vam_mcp"]["sourceAtom"].Value);
                Assert.Equal("MyScene", vap["vam_mcp"]["sourceScene"].Value);
                // VaM's own content SURVIVES the stamp -- a provenance write must never rewrite the
                // preset into something VaM cannot load.
                Assert.Equal("true", vap["setUnlistedParamsToDefault"].Value);
                // The residual is stated rather than left for the caller to discover.
                Assert.Contains("DROPS it", r["content"]["provenanceResidual"].Value);
            }
        }

        [Fact]
        public void AVapItCannotPARSEIsLeftEXACTLYAsVaMWroteIt()
        {
            // Provenance is best effort: the preset is already safely on disk by this point, and a
            // half-understood file must not be rewritten from a partial parse.
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                spy.WriteTo = VapPath(w, "Mia");
                spy.Contents = "this is not json at all";

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.True(r["ok"].AsBool, r.ToString(""));   // the SAVE still succeeded
                Assert.Equal("unavailable", r["content"]["provenance"].Value);
                Assert.Equal("this is not json at all", File.ReadAllText(spy.WriteTo));
            }
        }

        [Fact]
        public void TheTHUMBNAILIsWRITTENBesideTheVapAndTheReplyCarriesBOTHResults()
        {
            // THE DEVIATION THIS REVERSES, and why it had to be reversed. The first version returned
            // `thumbnailPath` and told the agent to call `screenshot` with it. A live run refused
            // every time: presets live under Custom/Atom/Person/Appearance/ and the screenshot op
            // confines its path to Saves/. The alternatives were to widen a write scope so a
            // caller-named path could reach Custom/ -- weakening a boundary to make a feature look
            // finished -- or to write it here. Written here.
            //
            // ONE REPLY, not two: the capture is the LAST step of save_look, so its coroutine
            // carries the preset fields through and the caller learns both outcomes together.
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                spy.WriteTo = VapPath(w, "Mia");

                JSONNode immediate = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia"));

                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                Assert.True(w.Bridge.T_CaptureBusy);
                Assert.Empty(w.Bridge.Replies);          // nothing answered in the dispatching frame

                Coro.RunToCompletion(StartedRoutine(w));

                JSONNode reply = w.Bridge.LastReply;
                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                JSONNode c = reply["content"];
                // BOTH halves in one answer.
                Assert.Equal(Folder + "/" + Prefix + "Mia.vap", c["preset"].Value);
                Assert.Equal(Folder + "/" + Prefix + "Mia.jpg", c["thumbnailPath"].Value);
                Assert.Equal("Person", c["atom"].Value);
                // VERIFY BY EFFECT: the picture is really beside the preset.
                Assert.True(File.Exists(Full(w, Folder + "/" + Prefix + "Mia.jpg")));
                Assert.True(File.Exists(spy.WriteTo));
                Assert.False(w.Bridge.T_CaptureBusy);     // lane released
            }
        }

        [Fact]
        public void ThumbnailFalseKeepsTheOpSYNCHRONOUSAndWritesNoPicture()
        {
            // The opt-out matters for a caller that will frame and shoot its own: the sibling
            // measured that a good look thumbnail wants crown headroom, a hip-centred axis and an
            // upper-thigh crop, and this op captures the CURRENT view rather than composing one.
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                spy.WriteTo = VapPath(w, "Mia");

                JSONNode r = w.Bridge.T_SaveLookOp(
                    Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("skipped", r["content"]["thumbnail"].Value);
                // The PATH is still reported, so a caller doing its own capture knows where to put it.
                Assert.Equal(Folder + "/" + Prefix + "Mia.jpg", r["content"]["thumbnailPath"].Value);
                Assert.False(File.Exists(Full(w, Folder + "/" + Prefix + "Mia.jpg")));
                Assert.False(w.Bridge.T_CaptureBusy);
            }
        }

        [Fact]
        public void ACaptureThatCannotSTARTIsAThumbnailLessSUCCESSNotALostPreset()
        {
            // The preset is already safe on disk by the time the capture begins. Turning a stored
            // look into an error because its picture failed would be the wrong trade -- the caller
            // would have to guess whether to retry the whole store.
            // THE CONTENTION IS STAGED FOR REAL, with a live screenshot holding the lane, rather
            // than by setting the busy flag by hand. The flag alone leaves the claim TIMESTAMP at
            // zero, which the lane reads as STUCK rather than in-flight -- so it reclaims, and the
            // capture proceeds. The first version of this test did exactly that and proved nothing.
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                spy.WriteTo = VapPath(w, "Mia");
                w.Bridge.T_ScreenshotAsync(Args.Of("path", w.SavesPath("busy.jpg")), "req-busy");
                Assert.True(w.Bridge.T_CaptureBusy);

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(Folder + "/" + Prefix + "Mia.vap", r["content"]["preset"].Value);
                Assert.Equal("failed", r["content"]["thumbnail"].Value);
                Assert.True(File.Exists(spy.WriteTo));    // the PRESET survived
            }
        }

        [Fact]
        public void AnUnknownKINDIsREFUSEDWithTheAtomsRealPresetStorables()
        {
            using (var w = new VamWorld())
            {
                StageLookAtom(w, "Person", "AppearancePresets");

                JSONNode r = w.Bridge.T_SaveLookOp(
                    Args.Of("atom", "Person", "name", "Mia", "kind", "nonsense", "thumbnail", false));

                Assert.False(r["ok"].AsBool);
                Assert.Contains("unknown kind", r["error"].Value);
            }
        }

        [Fact]
        public void AMissingAtomIsNOTFOUNDRatherThanAStoreIntoNothing()
        {
            using (var w = new VamWorld())
            {
                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Ghost", "name", "Mia", "thumbnail", false));
                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
            }
        }

        // ---- G-040 finding 6: includePhysical (vamctl live-save-look --physical) ---------------
        // IL: PresetManagerControl.Init registers `includeAppearance` / `includePhysical` as
        // JSONStorableBools, isStorable = isRestorable = false (UI state of that preset panel).

        static JSONStorable LookStorable(VamWorld w)
        {
            return w.Controller.Stub_Atoms["Person"].Stub_Storables["AppearancePresets"];
        }

        static JSONStorableBool Flag(JSONStorable s, string name, bool v)
        {
            var b = new JSONStorableBool { val = v };
            s.Stub_BoolParams[name] = b;
            return b;
        }

        [Fact]
        public void IncludePhysicalIsSetForTheStoreAndPutBack()
        {
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                spy.WriteTo = VapPath(w, "Mia");
                JSONStorable s = LookStorable(w);
                JSONStorableBool phys = Flag(s, "includePhysical", false);
                Flag(s, "includeAppearance", true);
                bool atStore = false;
                var byName = s.Stub_StringParams["StorePresetWithName"];
                var store = byName.Stub_Transform;
                byName.Stub_Transform = (incoming, current) =>
                {
                    atStore = phys.val;
                    return store(incoming, current);
                };

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia",
                                                           "thumbnail", false, "includePhysical", true));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(atStore);                  // VaM stored WITH the physical params
                Assert.False(phys.val);                // and the user's toggle is back
                Assert.True(r["content"]["includePhysical"].AsBool);
                Assert.True(r["content"]["includeAppearance"].AsBool);
            }
        }

        [Fact]
        public void AnIncludePhysicalVaMDidNotTakeIsRefusedBeforeStoring()
        {
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                spy.WriteTo = VapPath(w, "Mia");
                JSONStorableBool phys = Flag(LookStorable(w), "includePhysical", false);
                phys.Stub_Transform = (incoming, current) => current;   // the write does not take

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia",
                                                           "thumbnail", false, "includePhysical", true));

                Assert.False(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Empty(spy.StoredNames);
                Assert.False(File.Exists(spy.WriteTo));
                Assert.False(phys.val);
            }
        }

        [Fact]
        public void IncludePhysicalOnAnotherKindOrWithoutTheToggleIsRefused()
        {
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "PosePresets");
                Flag(w.Controller.Stub_Atoms["Person"].Stub_Storables["PosePresets"], "includePhysical", false);
                JSONNode pose = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "P", "kind", "pose",
                                                              "thumbnail", false, "includePhysical", true));
                Assert.Equal("bad_request", pose["category"].Value);
                Assert.Contains("includePhysical", pose["error"].Value);
                Assert.Empty(spy.StoredNames);
            }
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia",
                                                           "thumbnail", false, "includePhysical", false));
                Assert.Equal("bad_request", r["category"].Value);   // no toggle to set
                Assert.Empty(spy.StoredNames);
            }
        }

        [Fact]
        public void AnAppearanceSaveReportsBothIncludeFlagsAsStored()
        {
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                spy.WriteTo = VapPath(w, "Mia");
                Flag(LookStorable(w), "includePhysical", true);
                Flag(LookStorable(w), "includeAppearance", true);

                JSONNode r = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia", "thumbnail", false));

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.True(r["content"]["includePhysical"].AsBool);
                Assert.True(r["content"]["includeAppearance"].AsBool);
            }
        }

        // Review I1: the default save (thumbnail on) answers from the capture routine, which
        // carries only the fields handed to it -- the include flags must be among them.
        [Fact]
        public void TheIncludeFlagsReachTheReplyOfASaveWithAThumbnail()
        {
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                spy.WriteTo = VapPath(w, "Mia");
                JSONStorableBool phys = Flag(LookStorable(w), "includePhysical", false);
                Flag(LookStorable(w), "includeAppearance", true);

                JSONNode immediate = w.Bridge.T_SaveLookOp(Args.Of("atom", "Person", "name", "Mia",
                                                                   "includePhysical", true));
                Assert.True(VamMcpBridge.T_IsAsyncPending(immediate));
                Coro.RunToCompletion(StartedRoutine(w));

                JSONNode c = w.Bridge.LastReply["content"];
                Assert.True(c["includePhysical"].AsBool, c.ToString(""));
                Assert.True(c["includeAppearance"].AsBool, c.ToString(""));
                Assert.False(phys.val);
            }
        }

        [Fact]
        public void ItIsReachableThroughDispatchUnderItsOwnName()
        {
            using (var w = new VamWorld())
            {
                var spy = StageLookAtom(w, "Person", "AppearancePresets");
                spy.WriteTo = VapPath(w, "Mia");

                var payload = new JSONClass();
                payload["tool"] = "save_look";
                payload["arguments"] = Args.Of("atom", "Person", "name", "Mia", "thumbnail", false);

                JSONNode r = w.Bridge.T_Dispatch(payload, "r1");
                Assert.True(r["ok"].AsBool, r.ToString(""));
            }
        }
    }
}
