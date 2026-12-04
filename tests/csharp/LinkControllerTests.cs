// P8-03: link_controller -- choose the TARGET of a controller's link.
//
// The stub's link setters are modelled on VaM's IL (see FreeControllerV3 in VamApiStub.cs):
// SetLinkToAtom ignores an unknown uid, SetLinkToRigidbodyObject does nothing until an atom is set,
// and a rigidbody name that does not resolve leaves linkToRB null. Each of those let the reference
// implementation report a link it never made, so each has a test here.
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class LinkControllerTests
    {
        static Rigidbody Rb(string name) { return new Rigidbody { name = name }; }

        // A controller's own kinematic rigidbody: VaM makes it linkable because its GameObject
        // carries the FreeControllerV3 (IL: Atom.walkAndGetComponents).
        static Rigidbody KinematicOf(FreeControllerV3 fc)
        {
            var rb = Rb(fc.name);
            rb.gameObject.Stub_AddComponent(fc);
            return rb;
        }

        // FreeControllerV3.Init registers these two choosers when the state can be modified, and
        // they are what VaM's UI, get_param/set_param and scene save read.
        static void Choosers(FreeControllerV3 fc)
        {
            fc.Stub_ChooserParams["positionState"] = new JSONStorableStringChooser { val = "On" };
            fc.Stub_ChooserParams["rotationState"] = new JSONStorableStringChooser { val = "On" };
        }

        static string Chooser(FreeControllerV3 fc, string name)
        {
            return fc.GetStringChooserJSONParam(name).val;
        }

        // Person P: its rHandControl drives the rigidbody "rHand"; both controllers' own kinematic
        // rigidbodies are linkable too. Target atom T: two link targets.
        static FreeControllerV3 Stage(VamWorld w, out Atom target)
        {
            Atom p = w.AddPerson("P", "control", "rHandControl");
            Rigidbody hand = Rb("rHand");
            FreeControllerV3 fc = VamWorld.Ctrl(p, "rHandControl");
            FreeControllerV3 root = VamWorld.Ctrl(p, "control");
            p.linkableRigidbodies = new[] { hand, KinematicOf(fc), KinematicOf(root) };
            fc.followWhenOffRB = hand;
            Choosers(fc);

            target = new Atom { uid = "T" };
            target.linkableRigidbodies = new[] { Rb("object"), Rb("other") };
            w.Controller.Stub_Atoms["T"] = target;
            return fc;
        }

        static JSONNode Link(VamWorld w, params string[] kv)
        {
            var all = new List<string> { "atom", "P", "controller", "rHandControl" };
            all.AddRange(kv);
            return w.Bridge.T_LinkControllerOp(Args.Of(all.ToArray()));
        }

        [Fact]
        public void ParentLinkCallsVaMsSettersInTheUIsOrderAndReadsBack()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", "parent", "to", "T:object");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "atom:T", "rbObject:object", "rb:T:object",
                                     "pos:ParentLink", "rot:ParentLink" }, fc.Stub_Calls);
                Assert.Same(t.linkableRigidbodies[0], fc.linkToRB);
                Assert.Equal("T:object", r["content"]["linkTo"].Value);
                Assert.Equal("ParentLink", r["content"]["positionState"].Value);
                Assert.Equal("ParentLink", r["content"]["rotationState"].Value);
            }
        }

        [Theory]
        [InlineData("physics", "PhysicsLink", "PhysicsLink")]
        [InlineData("lookat", "On", "LookAt")]
        public void EachModeSetsItsStates(string mode, string pos, string rot)
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", mode, "to", "T:other");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(pos, fc.currentPositionState.ToString());
                Assert.Equal(rot, fc.currentRotationState.ToString());
                Assert.Same(t.linkableRigidbodies[1], fc.linkToRB);
            }
        }

        [Fact]
        public void AnOverrideReplacesTheModesState()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", "parent", "to", "T:object", "rotationState", "On");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("ParentLink", fc.currentPositionState.ToString());
                Assert.Equal("On", fc.currentRotationState.ToString());
            }
        }

        [Fact]
        public void LookAtWithAParentLinkPositionOverrideIsAllowed()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", "lookat", "to", "T:object",
                                  "positionState", "ParentLink");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("ParentLink", fc.currentPositionState.ToString());
                Assert.Equal("LookAt", fc.currentRotationState.ToString());
            }
        }

        [Theory]
        [InlineData("T:bogus")]
        [InlineData("T:object:x")]       // split at the FIRST colon: "object:x" does not resolve
        public void AnUnresolvedRigidbodyIsRefusedWithTheNamesAndNothingIsCalled(string to)
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", "parent", "to", to);

                Assert.False(r["ok"].AsBool);
                Assert.Equal("not_found", r["category"].Value);
                Assert.Equal(2, r["content"]["rigidbodies"].Count);
                Assert.Equal("object", r["content"]["rigidbodies"][0].Value);
                Assert.Equal("other", r["content"]["rigidbodies"][1].Value);
                Assert.Empty(fc.Stub_Calls);
                Assert.Null(fc.linkToRB);
                Assert.Equal("On", fc.currentPositionState.ToString());
            }
        }

        [Fact]
        public void ATargetWithoutARigidbodyIsRefusedWithTheNames()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", "parent", "to", "T");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(2, r["content"]["rigidbodies"].Count);
                Assert.Empty(fc.Stub_Calls);
            }
        }

        [Fact]
        public void ALinkModeWithoutATargetIsRefused()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", "parent");

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(fc.Stub_Calls);
            }
        }

        [Fact]
        public void AnUnknownAtomIsRefusedAndCameraRigNamesTheReason()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode none = Link(w, "mode", "parent", "to", "Nope:x");
                JSONNode rig = Link(w, "mode", "parent", "to", "[CameraRig]:LeftHand");

                Assert.Equal("not_found", none["category"].Value);
                Assert.Equal("not_found", rig["category"].Value);
                Assert.Contains("SelectLinkToRigidbody", rig["error"].Value);
                Assert.Empty(fc.Stub_Calls);
            }
        }

        [Theory]
        [InlineData("P:rHand")]          // the body it drives
        [InlineData("P:rHandControl")]   // its OWN kinematic rigidbody: it would follow its child
        public void LinkingAControllerToItselfIsRefused(string to)
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", "parent", "to", to);

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(fc.Stub_Calls);
            }
        }

        [Fact]
        public void AnotherControllersRigidbodyIsALegitimateTarget()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", "parent", "to", "P:control");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("P:control", r["content"]["linkTo"].Value);
            }
        }

        [Fact]
        public void TheStateChoosersFollowTheLinkAndTheUnlink()
        {
            // Review C1. SetPositionStateFromString writes only the field; VaM's UI, get_param,
            // set_param and scene save read the CHOOSER. Left stale, a saved link reloads dead and
            // a later set_param positionState=On is a silent no-op (the chooser already says On).
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                Link(w, "mode", "parent", "to", "T:object");
                Assert.Equal("ParentLink", Chooser(fc, "positionState"));
                Assert.Equal("ParentLink", Chooser(fc, "rotationState"));

                Link(w, "mode", "unlink");
                Assert.Equal("On", Chooser(fc, "positionState"));
                Assert.Equal("On", Chooser(fc, "rotationState"));
            }
        }

        [Fact]
        public void AControllerWhoseStateVaMFixesIsRefused()
        {
            // set_currentPositionState does nothing when stateCanBeModified is false, and Init
            // registers no chooser then. Writing the field anyway would bypass VaM's own lock.
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);
                fc.stateCanBeModified = false;

                JSONNode r = Link(w, "mode", "parent", "to", "T:object");

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(fc.Stub_Calls);
            }
        }

        [Fact]
        public void AControllerWithoutStateChoosersIsRefusedNotCrashed()
        {
            // Init registers the choosers only for a modifiable controller, so a missing one means
            // VaM keeps the state fixed -- and the state writer would dereference it mid-write.
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);
                fc.Stub_ChooserParams.Remove("rotationState");

                JSONNode r = Link(w, "mode", "parent", "to", "T:object");

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(fc.Stub_Calls);
            }
        }

        [Fact]
        public void ALinkWhoseStatesNeedNoTargetIsRefused()
        {
            // Review M3: a joint with On/On states drives nothing, and would report success.
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", "parent", "to", "T:object",
                                  "positionState", "On", "rotationState", "On");

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(fc.Stub_Calls);
            }
        }

        [Fact]
        public void UnlinkLeavesAStateThatIsNotALinkStateAlone()
        {
            // Review I2. VaM's own unlink resets only a LINK state. Knees and elbows are Off by
            // default, and a Comply hand is part of the contact recipe -- forcing On moves them.
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);
                fc.currentPositionState = "Comply";
                fc.currentRotationState = "Off";

                JSONNode r = Link(w, "mode", "unlink");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Comply", r["content"]["positionState"].Value);
                Assert.Equal("Off", r["content"]["rotationState"].Value);
            }
        }

        [Fact]
        public void LookAtLeavesThePositionStateAlone()
        {
            // Review I2. VaM's SelectLinkState.Rotation touches rotation only.
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);
                fc.currentPositionState = "Comply";

                JSONNode r = Link(w, "mode", "lookat", "to", "T:object");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Comply", r["content"]["positionState"].Value);
                Assert.Equal("LookAt", r["content"]["rotationState"].Value);
            }
        }

        [Fact]
        public void UnlinkClearsTheTargetEvenWhenTheAtomFieldIsUnset()
        {
            // SetLinkToAtom("") is ignored by VaM, and SetLinkToRigidbodyObject("") depends on the
            // private atom field. SetLinkToRigidbody("") clears the link whatever that field holds
            // -- staged here with the field unset, the case the other two calls cannot clear.
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);
                fc.linkToRB = t.linkableRigidbodies[0];
                fc.currentPositionState = "ParentLink";
                fc.currentRotationState = "ParentLink";

                JSONNode r = Link(w, "mode", "unlink");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(new[] { "rb:", "pos:On", "rot:On" }, fc.Stub_Calls);
                Assert.Null(fc.linkToRB);
                Assert.Equal("", r["content"]["linkTo"].Value);
                Assert.Equal("On", r["content"]["positionState"].Value);
            }
        }

        [Fact]
        public void UnlinkOfANeverLinkedControllerSucceeds()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", "unlink");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("", r["content"]["linkTo"].Value);
            }
        }

        [Fact]
        public void UnlinkRefusesATargetOrALinkState()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode withTo = Link(w, "mode", "unlink", "to", "T:object");
                JSONNode withState = Link(w, "mode", "unlink", "positionState", "ParentLink");
                JSONNode withLookAt = Link(w, "mode", "unlink", "rotationState", "LookAt");

                Assert.Equal("bad_request", withTo["category"].Value);
                Assert.Equal("bad_request", withState["category"].Value);
                Assert.Equal("bad_request", withLookAt["category"].Value);
                Assert.Empty(fc.Stub_Calls);
            }
        }

        [Fact]
        public void RelinkingReadsBackTheNewBody()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                Link(w, "mode", "parent", "to", "T:object");
                JSONNode r = Link(w, "mode", "parent", "to", "T:other");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Same(t.linkableRigidbodies[1], fc.linkToRB);
                Assert.Equal("T:other", r["content"]["linkTo"].Value);
            }
        }

        [Fact]
        public void AStateVaMDeclinesIsReportedNotClaimed()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);
                fc.Stub_IgnoreState = "ParentLink";

                JSONNode r = Link(w, "mode", "parent", "to", "T:object");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Equal("On", r["content"]["positionState"].Value);
            }
        }

        [Fact]
        public void ALinkVaMDidNotMakeIsReportedWithVaMsTargetNotTheRequest()
        {
            // The IL's silent-no-op shape: the setters run and linkToRB stays unset. The reply must
            // say what VaM holds (no target), not echo the 'to' it was asked for.
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);
                fc.Stub_IgnoreLink = true;

                JSONNode r = Link(w, "mode", "parent", "to", "T:object");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("provider_error", r["category"].Value);
                Assert.Equal("", r["content"]["linkTo"].Value);
            }
        }

        [Fact]
        public void ARelinkVaMDidNotTakeReportsTheBodyVaMStillHolds()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);
                Link(w, "mode", "parent", "to", "T:object");
                fc.Stub_IgnoreLink = true;

                JSONNode r = Link(w, "mode", "parent", "to", "T:other");

                Assert.Equal("provider_error", r["category"].Value);
                Assert.Equal("object", r["content"]["linkTo"].Value);   // VaM's body, not 'T:other'
            }
        }

        [Theory]
        [InlineData("positionState", "LookAt")]   // rotation-only
        [InlineData("rotationState", "Bogus")]
        public void AnInvalidStateNameIsRefusedBeforeVaM(string key, string value)
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode r = Link(w, "mode", "parent", "to", "T:object", key, value);

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Empty(fc.Stub_Calls);
            }
        }

        [Fact]
        public void UnknownModeAndMissingAtomOrControllerAreRefused()
        {
            using (var w = new VamWorld())
            {
                Atom t;
                FreeControllerV3 fc = Stage(w, out t);

                JSONNode mode = Link(w, "mode", "glue", "to", "T:object");
                JSONNode noAtom = w.Bridge.T_LinkControllerOp(Args.Of(
                    "atom", "Ghost", "controller", "rHandControl", "mode", "unlink"));
                JSONNode noCtrl = w.Bridge.T_LinkControllerOp(Args.Of(
                    "atom", "P", "controller", "tailControl", "mode", "unlink"));

                Assert.Equal("bad_request", mode["category"].Value);
                Assert.Equal("not_found", noAtom["category"].Value);
                Assert.Equal("not_found", noCtrl["category"].Value);
                Assert.Empty(fc.Stub_Calls);
            }
        }
    }
}
