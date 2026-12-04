// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp P7-08: JOINT LIMITS, read-only.
//
// A pose compiler needs VaM's REAL joint ranges, and they are not storables: they live on the Unity
// ConfigurableJoints of the Person's physics model. Traversal as Stopper.Contortionist (Hub 37058,
// CC BY) does it, read at source: `rescale2/PhysicsModel`, bodies whose names contain "collider"
// skipped. Limits are `.limit` in DEGREES about the joint's own axis / secondaryAxis (LOCAL to the
// body), measured from the joint's REST orientation (Unity captures it at joint setup) -- not from a
// controller's rotation value.
//
// THE TOPOLOGY (Assembly-CSharp IL, FreeControllerV3.set_followWhenOffRB): a controller's DRIVE
// joint sits ON the anatomy body itself -- it walks the body's GetComponents<ConfigurableJoint>() and
// takes the one whose connectedBody is the controller's own kinematic Rigidbody. So a body can carry
// two joints and "the first ConfigurableJoint" may be the drive joint. Each joint is CLASSIFIED: one
// connected to a body carrying a FreeControllerV3 is a drive joint and is never reported as a limit
// (code review of P7-08: the first version read whichever joint came first and claimed drive joints
// lived on the handles). Only ACTIVE bodies are read (Unity's GetComponentsInChildren skips inactive
// ones -- a female's Gen1-3), and the reply says whether the physics model itself is active, so an
// empty list is never passed off as a measured absence. Non-skeletal physics joints (pectoral, an
// active Gen) can appear: this is every jointed body, not a skeleton allowlist.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        const string PhysicsModelPath = "rescale2/PhysicsModel";
        const int MaxJointRows = 200;
        const int MaxJointNameChars = 128;

        static string ClipName(string name)
        {
            if (name == null) return "";
            return name.Length > MaxJointNameChars ? name.Substring(0, MaxJointNameChars) + "..." : name;
        }

        /// <summary>A controller's drive joint: connected to the controller's own kinematic body
        /// (IL: FreeControllerV3.kinematicRB = its own Rigidbody).</summary>
        static bool IsDriveJoint(ConfigurableJoint j)
        {
            Rigidbody other = j.connectedBody;
            return other != null && other.gameObject != null
                && other.gameObject.GetComponent<FreeControllerV3>() != null;
        }

        JSONNode JointLimitsOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string atomUid = args["atom"].Value;
            if (string.IsNullOrEmpty(atomUid)) return Err("bad_request", "requires an 'atom'");
            var atom = sc.GetAtomByUid(atomUid);
            if (atom == null) return Err("item_missing", "no atom '" + atomUid + "'");

            Transform physics = atom.transform.Find(PhysicsModelPath);
            if (physics == null)
                return Err("item_missing", "'" + atomUid + "' has no " + PhysicsModelPath
                    + " -- joint limits exist on a Person");

            string filter = args["keyword"].Value ?? "";
            var rows = new JSONArray();
            var driveOnly = new JSONArray();
            int total = 0;
            foreach (Rigidbody rb in physics.GetComponentsInChildren<Rigidbody>())
            {
                if (rb == null || rb.name == null || rb.gameObject == null) continue;
                if (rb.name.IndexOf("collider", StringComparison.OrdinalIgnoreCase) >= 0) continue;
                if (filter.Length > 0 && rb.name.IndexOf(filter, StringComparison.OrdinalIgnoreCase) < 0)
                    continue;
                ConfigurableJoint natural = null;
                int drives = 0, joints = 0;
                foreach (ConfigurableJoint j in rb.gameObject.GetComponents<ConfigurableJoint>())
                {
                    if (j == null) continue;
                    joints++;
                    if (IsDriveJoint(j)) drives++;
                    else if (natural == null) natural = j;
                }
                if (joints == 0) continue;
                if (natural == null)
                {
                    if (driveOnly.Count < MaxJointRows) driveOnly.Add(new JSONData(ClipName(rb.name)));
                    continue;
                }
                total++;
                if (rows.Count >= MaxJointRows) continue;

                var row = new JSONClass();
                row["body"] = ClipName(rb.name);
                row["connectedBody"] = natural.connectedBody != null
                    ? ClipName(natural.connectedBody.name) : "(world)";
                row["axis"] = Vec3Node(natural.axis);
                row["secondaryAxis"] = Vec3Node(natural.secondaryAxis);
                var motion = new JSONClass();
                motion["x"] = natural.angularXMotion.ToString();
                motion["y"] = natural.angularYMotion.ToString();
                motion["z"] = natural.angularZMotion.ToString();
                row["motion"] = motion;
                var lim = new JSONClass();
                lim["lowX"] = FloatNode(natural.lowAngularXLimit.limit);
                lim["highX"] = FloatNode(natural.highAngularXLimit.limit);
                lim["y"] = FloatNode(natural.angularYLimit.limit);
                lim["z"] = FloatNode(natural.angularZLimit.limit);
                row["limitsDeg"] = lim;
                if (drives > 0) row["driveJointsSkipped"].AsInt = drives;
                rows.Add(row);
            }

            bool physicsActive = physics.gameObject != null && physics.gameObject.activeInHierarchy;
            var content = new JSONClass();
            content["atom"] = atom.uid;
            content["physicsActive"].AsBool = physicsActive;
            content["count"].AsInt = rows.Count;
            content["total"].AsInt = total;
            content["joints"] = rows;
            if (driveOnly.Count > 0) content["driveOnlyBodies"] = driveOnly;
            content["meansWhat"] =
                "Only active bodies are read (an inactive one has no physics). Each one's natural joint: "
                + "LIVE limits in degrees about the joint's own axes "
                + "('axis' = X, 'secondaryAxis' = Y, Z their cross product; LOCAL to the body), "
                + "measured from the joint's rest orientation -- not world axes, not a controller's "
                + "rotation value. X has a low and a high limit; Y and Z are symmetric (+/- the value). "
                + "'motion' Locked/Limited/Free says whether a limit applies. Controller DRIVE joints "
                + "(on the same bodies) are never reported as limits: 'driveJointsSkipped' counts them "
                + "and 'driveOnlyBodies' names bodies that have nothing else. A plugin (e.g. "
                + "Contortionist) may have changed these from VaM's defaults; non-skeletal physics "
                + "joints (e.g. pectoral) appear too.";
            if (!physicsActive)
                content["note"] = "the physics model is inactive (the atom may be off): no joints are "
                    + "read, which is NOT a measured absence";
            if (total > rows.Count)
                content["truncated"] = "showing " + rows.Count + " of " + total + "; narrow with 'keyword'";
            return Ok(content);
        }
    }
}
