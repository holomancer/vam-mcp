// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033 part 2, live finding L2. `controller: lHandControl` aimed at `followWhenOffRB` (-0.585, 1.431,
// 0.157), 9.4 cm off the `lHand` that vam_core_list_body_parts reports (-0.634, 1.440, 0.077), while the
// reply said `focusFrom: body`. IL: set_followWhenOffRB keeps the Joint whose connectedBody is the
// controller's kinematicRB, so it IS a body the controller drives -- just not the listed hand. A
// controller is now framed at the body part list_body_parts names for it, and focusFrom says which.
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;
using Xunit;

namespace VamMcp.Tests
{
    public class CameraControllerFocusTests
    {
        static JSONNode Ok(VamWorld w, JSONClass args)
        {
            JSONNode r = w.Bridge.T_CameraOp(args);
            Assert.True(r["ok"].AsBool, r.ToString(""));
            return r["content"];
        }

        static void AddBody(Atom atom, Rigidbody rb)
        {
            var list = new List<Rigidbody>(atom.linkableRigidbodies);
            list.Add(rb);
            atom.linkableRigidbodies = list.ToArray();
        }

        static JSONClass FocusOn(string controller)
        {
            JSONClass a = CameraSubjectTests.Frame("Girl");
            a["controller"] = controller;
            return a;
        }

        [Fact]
        public void The_live_hand_frames_the_listed_lHand_not_the_driven_body_off_it()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = CameraSubjectTests.StagePerson(w, "Girl", 1f);
                AddBody(girl, CameraSubjectTests.Rb("lHand", -0.634f, 1.440f, 0.077f));
                Rigidbody driven = CameraSubjectTests.Rb("lHandDriven", -0.585f, 1.431f, 0.157f);
                CameraSubjectTests.GiveController(girl, "lHandControl", driven,
                                                  new Vector3(-0.641f, 1.456f, 0.079f));
                JSONNode c = Ok(w, FocusOn("lHandControl"));
                Assert.Equal("bodyPart", c["focusFrom"].Value);
                Assert.Equal("lHand", c["focusBody"].Value);
                Assert.Equal(-0.634f, c["lookAt"]["x"].AsFloat, 4);
                Assert.Equal(0.077f, c["lookAt"]["z"].AsFloat, 4);
                Assert.Equal("lHandControl", c["focus"].Value);
            }
        }

        [Fact]
        public void Without_a_name_match_a_listed_driven_body_is_the_part()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = CameraSubjectTests.StagePerson(w, "Girl", 1f);
                // A knee controller drives the shin: no `lKnee` part, but its driven body is listed.
                Rigidbody shin = null;
                foreach (Rigidbody rb in girl.linkableRigidbodies) if (rb.name == "lShin") shin = rb;
                CameraSubjectTests.GiveController(girl, "lKneeControl", shin, new Vector3(0.1f, 0.6f, 0.3f));
                JSONNode c = Ok(w, FocusOn("lKneeControl"));
                Assert.Equal("bodyPart", c["focusFrom"].Value);
                Assert.Equal("lShin", c["focusBody"].Value);
                Assert.Equal(0.5f, c["lookAt"]["y"].AsFloat, 4);
            }
        }

        [Fact]
        public void An_unlisted_driven_body_says_drivenBody()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Rigidbody driven = CameraSubjectTests.Rb("lBreastSoft", 0.1f, 1.3f, 0.12f);
                CameraSubjectTests.GiveController(girl, "lNippleControl", driven, new Vector3(0.1f, 1.3f, 0.3f));
                JSONNode c = Ok(w, FocusOn("lNippleControl"));
                Assert.Equal("drivenBody", c["focusFrom"].Value);
                Assert.Equal("lBreastSoft", c["focusBody"].Value);
                Assert.Equal(0.12f, c["lookAt"]["z"].AsFloat, 4);
            }
        }

        [Fact]
        public void A_listed_name_whose_body_is_inactive_falls_to_the_driven_body()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = CameraSubjectTests.StagePerson(w, "Girl", 1f);
                Rigidbody hand = CameraSubjectTests.Rb("lHand", -0.6f, 1.4f, 0f);
                hand.gameObject.Stub_ActiveInHierarchy = false;
                AddBody(girl, hand);
                Rigidbody driven = CameraSubjectTests.Rb("lHandDriven", -0.5f, 1.4f, 0.1f);
                CameraSubjectTests.GiveController(girl, "lHandControl", driven, new Vector3(-0.6f, 1.4f, 0f));
                JSONNode c = Ok(w, FocusOn("lHandControl"));
                Assert.Equal("drivenBody", c["focusFrom"].Value);
                Assert.Equal(-0.5f, c["lookAt"]["x"].AsFloat, 4);
            }
        }

        [Fact]
        public void No_body_at_all_frames_the_handle()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = CameraSubjectTests.StagePerson(w, "Girl", 1f);
                CameraSubjectTests.GiveController(girl, "propControl", null, new Vector3(0.3f, 2.5f, 0f));
                JSONNode c = Ok(w, FocusOn("propControl"));
                Assert.Equal("handle", c["focusFrom"].Value);
                Assert.False(c["focusBody"] is JSONData, c.ToString(""));
                Assert.Equal(2.5f, c["lookAt"]["y"].AsFloat, 4);
            }
        }

        [Fact]
        public void A_name_match_on_a_handle_body_is_not_taken()
        {
            using (var w = new VamWorld())
            {
                w.StageCameraRig();
                Atom girl = CameraSubjectTests.StagePerson(w, "Girl", 1f);
                // "control" itself ends in control: never a part, so the root controller ("control")
                // goes to its driven body or handle, never to the handle body.
                CameraSubjectTests.GiveController(girl, "control", null, new Vector3(0f, 0.01f, 0f));
                JSONNode c = Ok(w, FocusOn("control"));
                Assert.Equal("handle", c["focusFrom"].Value);
            }
        }
    }
}
