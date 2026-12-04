// Unit tier for P3-06, putting an item on a Person. Executes the shipped bepinex/ContentOps.cs.
//
// The thing that needs proving is NOT "did the bool get set". A bool going true says the request
// landed; it says nothing about whether the asset instantiated, and the difference is exactly what
// a screenshot would show and an API read-back would not. So the op is judged by the item's
// material/sim sub-storables appearing -- which happen late, and which nothing the plugin does can
// hurry -- and these tests drive that timing explicitly.
using System.Collections.Generic;
using MVR.FileManagement;
using SimpleJSON;
using UnityEngine;
using VamMcp;

namespace VamMcp.Tests
{
    public class WearItemTests
    {
        const string Pkg = "Creator.Heels.1";
        const string ItemPath = Pkg + ":/Custom/Clothing/Female/Creator/Heels/heels.vam";
        const string VarPath = "C:/Games/VaMX/AddonPackages/Creator.Heels.1.var";
        // OUTSIDE AddonPackages: an on-demand package, the case the mount exists for.
        const string OnDemandVarPath = "C:/Games/VaMX/AllPackages/Creator.Heels.1.var";
        const string RegUid = "Creator:Heels";

        /// <summary>A Person carrying the item in its catalog, with the bool VaM would register.</summary>
        static DAZCharacterSelector Dressed(VamWorld w, string atomUid, out Atom atom)
        {
            FileManager.Stub_Install(Pkg, VarPath, true, 6);
            DAZCharacterSelector geo = w.AddPersonWithGeometry(atomUid);
            var item = new DAZClothingItem
            {
                uid = RegUid,
                dynamicRuntimeLoadPath = ItemPath,
                displayName = "Heels",
                packageUid = Pkg,
            };
            geo.clothingItems = new[] { item };
            geo.Stub_AddItemToggle(item, false);
            atom = w.Controller.GetAtomByUid(atomUid);
            return geo;
        }

        /// <summary>The sub-storables VaM registers once the mesh instantiates.</summary>
        static void MeshArrivesAt(Atom atom, int frame)
        {
            atom.Stub_PendingStorables["Creator:HeelsMaterialHeel"] = new JSONStorable();
            atom.Stub_PendingStorables["Creator:HeelsMaterialSole"] = new JSONStorable();
            atom.Stub_StorablesArriveAtFrame = frame;
        }

        static JSONClass Args_(string atom, string item, bool? worn = null, string kind = null)
        {
            var a = new JSONClass();
            a["atom"] = atom;
            a["item"] = item;
            if (worn.HasValue) a["worn"] = worn.Value ? "true" : "false";
            if (kind != null) a["kind"] = kind;
            return a;
        }

        static JSONNode Run(VamWorld w, JSONClass args, string id = "w1")
        {
            JSONNode immediate = w.Bridge.T_WearItemOp(args, id);
            Assert.True(VamMcpBridge.T_IsAsyncPending(immediate), "must defer; got " + immediate);
            Coro.RunToCompletion(w.Bridge.Stub_StartedCoroutines[0]);
            Assert.Equal(1, w.Bridge.ReplyCountFor(id));
            return w.Bridge.LastReply;
        }

        [Fact]
        public void AnItemIsWornOnlyONCEITSMESHHASACTUALLYLOADED()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Dressed(w, "Person", out atom);
                MeshArrivesAt(atom, Time.frameCount + 90);   // ~1.5s of frames

                JSONNode reply = Run(w, Args_("Person", ItemPath));
                JSONNode c = reply["content"];

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.True(c["worn"].AsBool, c.ToString(""));
                Assert.Equal("worn", c["status"].Value);
                // Toggled through VaM's OWN UI path, keyed by the REGISTERED uid.
                Assert.Equal("clothing:" + RegUid, c["paramKey"].Value);
                Assert.Equal("boolParam", c["activatedVia"].Value);
                Assert.True(geo.Stub_BoolParams["clothing:" + RegUid].val);
                // It genuinely waited for the mesh rather than trusting the toggle.
                Assert.True(c["waitedForMeshSec"].AsFloat > 0.5f,
                    "did not wait for the mesh: " + c["waitedForMeshSec"].Value);
            }
        }

        [Fact]
        public void TheRECOLOURTARGETSComeBackSoAnAgentCanActOnThem()
        {
            // Without these an agent cannot recolour at all: the storable ids follow a per-creator
            // naming convention it would otherwise have to guess.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, "Person", out atom);
                MeshArrivesAt(atom, Time.frameCount + 5);

                JSONNode c = Run(w, Args_("Person", ItemPath))["content"];

                var subs = new List<string>();
                for (int i = 0; i < c["subStorables"].Count; i++)
                    subs.Add(c["subStorables"][i].Value);
                Assert.Contains("Creator:HeelsMaterialHeel", subs);
                Assert.Contains("Creator:HeelsMaterialSole", subs);
                Assert.Contains("Diffuse Color", c["recolourWith"].Value);
            }
        }

        [Fact]
        public void AMULTIWORDItemNameStillMatchesItsStorables()
        {
            // The bug a reviewer found and my first mutation attempt could not reach: VaM builds a
            // storable id by concatenating the display name, and it DROPS the spaces --
            // "Bra Strap" becomes "BraStrapMaterial". Matching with the path normaliser (which
            // keeps spaces) found nothing, so the wear never settled and a fully-rendered garment
            // reported load_timeout. Every fixture here used a SINGLE-WORD name ("Heels"), which
            // matches either way -- the exact partial pass that hides this.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, VarPath, true, 6);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                var item = new DAZClothingItem
                {
                    uid = RegUid,
                    dynamicRuntimeLoadPath = ItemPath,
                    displayName = "Bra Strap",          // SPACED display name...
                    packageUid = Pkg,
                };
                geo.clothingItems = new[] { item };
                geo.Stub_AddItemToggle(item, false);
                Atom atom = w.Controller.GetAtomByUid("Person");
                // ...and the id VaM generates from it, with the space GONE.
                atom.Stub_PendingStorables["BraStrapMaterial"] = new JSONStorable();
                atom.Stub_StorablesArriveAtFrame = Time.frameCount + 5;

                JSONNode c = Run(w, Args_("Person", ItemPath))["content"];

                Assert.True(c["worn"].AsBool, c.ToString(""));
                Assert.Equal("worn", c["status"].Value);
                var targets = new List<string>();
                for (int i = 0; i < c["recolourTargets"].Count; i++)
                    targets.Add(c["recolourTargets"][i].Value);
                Assert.Contains("BraStrapMaterial", targets);
            }
        }

        [Fact]
        public void AnItemThatLOADSTHENVANISHESIsNotReportedAsWorn()
        {
            // MEASURED LIVE, and the single worst failure this op can have. Run 3 reported
            // worn=true, status=worn, complete=true, itemActive=true with both sub-storables
            // present -- while the Person's own catalog said not active, the storable the report
            // handed back no longer existed, and the render showed nothing at all. The item had
            // satisfied every load signal and then been dropped, because something unregistered its
            // package underneath it.
            //
            // A signal that can evaporate the instant after it is read is not a completion signal
            // unless it is RE-READ. This is that re-read.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, "Person", out atom);
                MeshArrivesAt(atom, Time.frameCount + 5);
                // Gone moments later, and PERMANENTLY -- so the retry cannot rescue it and the op
                // has to report the failure rather than hide it behind an attempt that worked.
                atom.Stub_StorablesVanishAtFrame = Time.frameCount + 12;

                JSONNode c = Run(w, Args_("Person", ItemPath))["content"];

                Assert.False(c["worn"].AsBool, "reported worn for an item that vanished: " + c);
                Assert.Equal("dropped_after_load", c["status"].Value);
                Assert.False(c["reverified"].AsBool);
                Assert.Contains("DISAPPEARED", c["failures"][0].Value);
                // It says the cause is UNKNOWN rather than naming one. The message used to blame a
                // package scan; that hypothesis was tested live and REFUTED, and a plausible wrong
                // cause is worse than an admitted unknown because it sends the reader somewhere
                // there is nothing to find.
                Assert.Contains("NOT KNOWN", c["failures"][0].Value);
                Assert.DoesNotContain("package scan", c["failures"][0].Value);
            }
        }

        [Fact]
        public void ADropIsRETRIEDOnceAndAnItemThatComesBackIsWornForReal()
        {
            // THE MITIGATION, and the half that a permanent-drop fixture CANNOT test: if the retry
            // never had a chance of working, a test using one would pass whether the retry ran or
            // not. So here the catalog loses the item and then GETS IT BACK, the way a re-mounted
            // package would, and the op has to come out of it actually wearing the thing.
            //
            // Live basis: across two five-cycle runs the first wear of a session failed both times
            // (0/2) and every later wear succeeded (8/8), so a re-mount-and-re-apply is the obvious
            // thing to try. Whether it rescues the LIVE drop is what the live run decides -- this
            // proves only that the retry path works when a retry is capable of helping.
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector dcs = Dressed(w, "Person", out atom);
                MeshArrivesAt(atom, Time.frameCount + 5);
                // The CATALOG drops the item, then re-lists it -- the observable the op trusts.
                dcs.Stub_BoolParamsVanishAtFrame = Time.frameCount + 12;
                dcs.Stub_BoolParamsReturnAtFrame = Time.frameCount + 120;

                JSONNode c = Run(w, Args_("Person", ItemPath))["content"];

                Assert.True(c["worn"].AsBool, "the retry should have rescued it: " + c);
                Assert.Equal("worn", c["status"].Value);
                // ...and it says so, rather than passing a retried wear off as a clean one.
                Assert.True(c["droppedAfterApply"].AsBool, c.ToString(""));
                Assert.True(c["retriedAfterDrop"].AsBool, c.ToString(""));
                Assert.Equal(2, c["attempts"].AsInt);
            }
        }

        [Fact]
        public void AWearThatNeverDropsIsNotReportedAsRetried()
        {
            // The negative control for the field above. Without it, "droppedAfterApply" could be
            // hardcoded true and both of the tests around it would still pass.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, "Person", out atom);
                MeshArrivesAt(atom, Time.frameCount + 5);

                JSONNode c = Run(w, Args_("Person", ItemPath))["content"];

                Assert.True(c["worn"].AsBool, c.ToString(""));
                Assert.False(c["droppedAfterApply"].AsBool, c.ToString(""));
                Assert.False(c["retriedAfterDrop"].AsBool, c.ToString(""));
                Assert.Equal(1, c["attempts"].AsInt);
            }
        }

        [Fact]
        public void AnItemTheLIVECATALOGNoLongerListsIsNotWorn_EvenIfTheItemObjectSaysActive()
        {
            // THE ACCEPTANCE-RUN FAILURE, reproduced. Live, the op reported worn=true,
            // status=worn, complete=true, REVERIFIED=true, itemActive=true with both sub-storables
            // present -- while content-status said found=false and the render changed 45 pixels out
            // of 1,026,081. The re-read passed, so staleness was never the problem: the SIGNAL was
            // wrong. A DAZDynamicItem reference can keep answering "active" after the catalog that
            // produced it has been rebuilt out from under it.
            //
            // Across five live runs the catalog's view agreed with the RENDER every time and the
            // item object's did not, so the catalog is what the op must believe.
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Dressed(w, "Person", out atom);
                MeshArrivesAt(atom, Time.frameCount + 5);

                // The param EXISTS at activation, so the op takes the bool-param path exactly as
                // it did live (activatedVia=boolParam) -- and then the catalog stops listing it,
                // while the item object keeps insisting it is on.
                geo.clothingItems[0].active = true;
                geo.Stub_BoolParamsVanishAtFrame = Time.frameCount + 8;
                var args = Args_("Person", ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["worn"].AsBool, "believed the item object over the catalog: " + c);
                Assert.NotEqual("worn", c["status"].Value);
            }
        }

        [Fact]
        public void WhenTheCatalogCANAnswerItIsTheOneBelieved()
        {
            // The other direction, so the fix is not just "always say no": with a param present and
            // true, the catalog confirms and the wear succeeds -- and the report says WHICH view
            // was used, so a future disagreement is visible in the evidence.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, "Person", out atom);
                MeshArrivesAt(atom, Time.frameCount + 5);

                JSONNode c = Run(w, Args_("Person", ItemPath))["content"];

                Assert.True(c["worn"].AsBool, c.ToString(""));
                Assert.Equal("catalog", c["verifiedBy"].Value);
                Assert.True(c["catalogAndItemAgree"].AsBool);
            }
        }

        [Fact]
        public void RecolourTargetsEXCLUDETheItemsPhysicsStorables()
        {
            // subStorables is a MIXED bag: it also holds the item's Sim/Sim2 physics storables,
            // which have no 'Diffuse Color'. Telling a caller to "use one of subStorables" meant it
            // could pick one and get a flat item_missing back -- the handoff would not compose.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, "Person", out atom);
                atom.Stub_PendingStorables["Creator:HeelsMaterialHeel"] = new JSONStorable();
                atom.Stub_PendingStorables["Creator:HeelsSim"] = new JSONStorable();
                atom.Stub_StorablesArriveAtFrame = Time.frameCount + 5;

                JSONNode c = Run(w, Args_("Person", ItemPath))["content"];

                var subs = new List<string>();
                for (int i = 0; i < c["subStorables"].Count; i++)
                    subs.Add(c["subStorables"][i].Value);
                var targets = new List<string>();
                for (int i = 0; i < c["recolourTargets"].Count; i++)
                    targets.Add(c["recolourTargets"][i].Value);

                Assert.Contains("Creator:HeelsSim", subs);          // still reported...
                Assert.DoesNotContain("Creator:HeelsSim", targets); // ...but never as recolourable
                Assert.Contains("Creator:HeelsMaterialHeel", targets);
            }
        }

        [Fact]
        public void AWrongGenderItemSaysSOInsteadOfBlamingThePath()
        {
            // Measured live: a MALE item on a FEMALE Person never enters her catalog, so it lands
            // in the same branch as a typo. A caller told only "the path is wrong" would check the
            // path forever.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, "Person", out atom);
                var args = Args_("Person", Pkg + ":/Custom/Clothing/Male/Creator/Mask/mask.vam");
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.Equal("item_not_found", c["status"].Value);
                Assert.Contains("OTHER GENDER", c["failures"][0].Value);
            }
        }

        // --- B2 (smoke review 2026-11-16, measured live): an item with NO material storable ------

        [Fact]
        public void AnActiveItemThatNEVERRegistersAMaterialTimesOutWithTheHINTNotAFalseWorn()
        {
            // Live: a decal-like item (Molmark DripDrop) was on the body -- worn_items listed it --
            // while wear_item said load_timeout, because such an item registers no material storable
            // ever. Its skin is NO help: measured live, DAZDynamicItem.skin exists the frame an item
            // activates, before a dress's three materials registered, so trusting it would call
            // items worn before they load. A slow item and a material-less one look the same at the
            // timeout -- so the verdict stays load_timeout and the failure SAYS which case it may be.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, "Person", out atom);   // toggles on, but no sub-storables ever arrive
                var args = Args_("Person", ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["worn"].AsBool);
                Assert.Equal("load_timeout", c["status"].Value);
                Assert.True(c["activeWithoutMaterials"].AsBool, c.ToString(""));
                Assert.Contains("no material storable", c["failures"].ToString());
                Assert.Contains("worn_items", c["failures"].ToString());
            }
        }

        [Fact]
        public void AnItemThatHADMaterialsAndDroppedThemGetsNoMaterialHint()
        {
            // Review I3/P4: the permanent-drop scenario -- materials appeared, then vanished.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, "Person", out atom);
                atom.Stub_PendingStorables["Creator:HeelsMaterialHeel"] = new JSONStorable();
                atom.Stub_StorablesArriveAtFrame = Time.frameCount + 5;
                atom.Stub_StorablesVanishAtFrame = Time.frameCount + 12;

                JSONNode c = Run(w, Args_("Person", ItemPath))["content"];

                Assert.False(c["activeWithoutMaterials"].AsBool, c["failures"].ToString(""));
            }
        }

        [Fact]
        public void ARemovalThatTimesOutGetsNoMaterialHint()
        {
            // Review minor 7: the hint is about WEARING; a removal whose toggle never takes is not
            // "on without materials".
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Dressed(w, "Person", out atom);
                geo.clothingItems[0].active = true;
                geo.Stub_BoolParams["clothing:" + RegUid].Stub_Transform = (incoming, current) => current;
                var args = Args_("Person", ItemPath, worn: false);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["activeWithoutMaterials"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void TheMaterialHintIsWordedAsAPossibility()
        {
            // Review minor 5: a slow item and a material-less one look the same, so the hint must
            // not contradict "raise the timeout".
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, "Person", out atom);
                var args = Args_("Person", ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.Contains("if it has none, a longer timeout will not help", c["failures"].ToString());
            }
        }

        [Fact]
        public void WearingAnItemThePackageLacksSaysOnlyThat()
        {
            // Review minor 4: the precise B1 reason, not the generic OTHER-GENDER cause list.
            using (var w = new VamWorld())
            {
                VarPackage vp = FileManager.Stub_Install(Pkg, VarPath, true, 0);
                vp.FileEntries.Add(FileManager.Stub_Entry("Custom/Clothing/Female/Creator/Heels/other.vam"));
                w.AddPersonWithGeometry("Person");
                var args = Args_("Person", ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.Contains("does not contain", c["failures"].ToString());
                Assert.DoesNotContain("OTHER GENDER", c["failures"].ToString());
            }
        }

        [Fact]
        public void AnItemTheCatalogDoesNotListAsOnGetsNoMaterialHint()
        {
            // The hint is only for an item that IS on; one the catalog does not list as on is not
            // "on without materials", it is simply not on.
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Dressed(w, "Person", out atom);
                geo.Stub_BoolParamsVanishAtFrame = Time.frameCount + 2;   // the catalog drops it
                var args = Args_("Person", ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["worn"].AsBool);
                Assert.False(c["activeWithoutMaterials"].AsBool, c.ToString(""));
            }
        }

        [Fact]
        public void ATOGGLETHATLANDSBUTNEVERLOADSIsALoadTimeoutAndISRetryable()
        {
            // The distinction that matters to an agent deciding what to do next: a mesh that has
            // not finished is worth waiting for again; an item that is not in the catalog is not.
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, "Person", out atom);
                // No sub-storables ever arrive.
                var args = Args_("Person", ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["worn"].AsBool);
                Assert.Equal("load_timeout", c["status"].Value);
                Assert.True(c["retryable"].AsBool, "a load timeout must be retryable");
                Assert.Contains("raise 'timeout'", c["failures"][0].Value);
                // Handed back as a NUMBER so a retry does not have to parse our own prose.
                Assert.True(c["suggestedTimeout"].AsFloat > 1.0f, c["suggestedTimeout"].Value);
            }
        }

        [Fact]
        public void AnItemThatIsNotInTheCatalogIsNotRetryable()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                Dressed(w, "Person", out atom);
                var args = Args_("Person", Pkg + ":/Custom/Clothing/Female/Creator/Nope/nope.vam");
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                Assert.False(c["worn"].AsBool);
                Assert.Equal("item_not_found", c["status"].Value);
                Assert.False(c["retryable"].AsBool, "retrying a missing item can only spin");
                Assert.Contains("cannot be worn", c["failures"][0].Value);
            }
        }

        [Fact]
        public void RemovingAnItemTogglesItOffAndReportsRemoved()
        {
            // RENAMED after a QA review showed the old name ("...WhenItsStorablesHaveGONE") was an
            // overclaim that could not fail: the fixture never registered any sub-storables, so the
            // storables-are-gone condition was true on the first poll regardless of the code. The
            // op now judges removal by `active` alone -- deactivation is synchronous in VaM, so
            // there is genuinely nothing to wait for -- and this proves that and no more.
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Dressed(w, "Person", out atom);
                geo.Stub_BoolParams["clothing:" + RegUid].val = true;
                geo.clothingItems[0].active = true;

                JSONNode c = Run(w, Args_("Person", ItemPath, worn: false))["content"];

                Assert.False(geo.Stub_BoolParams["clothing:" + RegUid].val);
                Assert.Equal("removed", c["status"].Value);
                Assert.False(c["worn"].AsBool);
            }
        }

        [Fact]
        public void WithNoBoolParamItFallsBackToVaMsOwnActivationCall()
        {
            // The bool param is a UI binding, not a purpose-built API, and the sibling kept a
            // native fallback even with the item resolved -- which implies the key is not always
            // reliable. Dropping it made this op REFUSE items VaM itself could put on.
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Dressed(w, "Person", out atom);
                geo.Stub_BoolParams.Clear();          // VaM registered no toggle for it
                MeshArrivesAt(atom, Time.frameCount + 5);

                JSONNode c = Run(w, Args_("Person", ItemPath))["content"];

                Assert.Equal("native", c["activatedVia"].Value);
                Assert.True(c["worn"].AsBool, c.ToString(""));
                // ...and it really activated, not merely got called.
                Assert.True(geo.clothingItems[0].active);
            }
        }

        [Fact]
        public void WhenBOTHActivationPathsFailItSaysWHICHKeyItTried()
        {
            using (var w = new VamWorld())
            {
                Atom atom;
                DAZCharacterSelector geo = Dressed(w, "Person", out atom);
                geo.Stub_BoolParams.Clear();
                geo.clothingItems = new DAZClothingItem[0];   // native has nothing to flip either
                // The item is still resolvable through the catalog the mount rebuilt.
                geo.Stub_PendingClothing.Add(new DAZClothingItem
                {
                    uid = RegUid,
                    dynamicRuntimeLoadPath = ItemPath,
                    displayName = "Heels",
                    packageUid = Pkg,
                });
                var args = Args_("Person", ItemPath);
                args["timeout"] = "1.0";

                JSONNode c = Run(w, args)["content"];

                // Either it could not activate, or it activated and no mesh came -- both are
                // honest failures, and neither may claim the item is worn.
                Assert.False(c["worn"].AsBool, c.ToString(""));
                Assert.NotEqual("worn", c["status"].Value);
            }
        }

        [Fact]
        public void ANonPersonAtomIsRejectedBeforeAnythingStarts()
        {
            using (var w = new VamWorld())
            {
                w.Controller.Stub_Atoms["Cube"] = new Atom { uid = "Cube", type = "Cube" };

                JSONNode r = w.Bridge.T_WearItemOp(Args_("Cube", ItemPath), "w1");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("item_missing", r["category"].Value);
                Assert.Contains("not a Person", r["error"].Value);
                Assert.Empty(w.Bridge.Stub_StartedCoroutines);
            }
        }

        // AMalformedItemPathIsRejectedUpFront moved to WearBuiltInTests (G-037 item 6): a bare
        // name is now looked up in the catalog, so it ends item_not_found with candidates.

        [Fact]
        public void WearingAnUNMOUNTEDPackagesItemMountsItFirst()
        {
            // REWRITTEN after a QA review: the old fixture pre-installed the package ENABLED with
            // entries AND put the item straight into the catalog, so the mount machinery never had
            // to do anything and the test passed on a bare call counter. Here the package starts
            // registered-but-EMPTY and the item is NOT in the catalog -- it only appears once the
            // recovery has rebuilt the entries and the catalog has been rebuilt again. Nothing but
            // a working mount can make this pass.
            using (var w = new VamWorld())
            {
                FileManager.Stub_Install(Pkg, OnDemandVarPath, false, 0);
                DAZCharacterSelector geo = w.AddPersonWithGeometry("Person");
                geo.clothingItems = new DAZClothingItem[0];        // catalog does NOT have it yet
                var item = new DAZClothingItem
                {
                    uid = RegUid,
                    dynamicRuntimeLoadPath = ItemPath,
                    displayName = "Heels",
                    packageUid = Pkg,
                };
                geo.Stub_PendingClothing.Add(item);
                geo.Stub_PendingSurfacesOnRefresh = 2;             // only after a SECOND rebuild
                geo.Stub_AddItemToggle(item, false);
                Atom atom = w.Controller.GetAtomByUid("Person");
                MeshArrivesAt(atom, Time.frameCount + 10);

                JSONNode c = Run(w, Args_("Person", ItemPath))["content"];

                Assert.True(c["worn"].AsBool, c.ToString(""));
                Assert.True(c["recoveryAttempted"].AsBool, "the mount recovery never ran");
                Assert.True(c["entryCount"].AsInt > 0, "entries were never rebuilt");
                Assert.True(c["rounds"].AsInt >= 2, "the catalog was rebuilt only once");
            }
        }
    }
}
