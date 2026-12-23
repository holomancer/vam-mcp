// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// list_body_parts -- WHERE A BODY PART ACTUALLY IS, as opposed to where its handle is.
//
// WHY IT EXISTS. `transform` reads a FreeControllerV3: a HANDLE at a joint centre, not the
// anatomy. This op reads a body part's world position. In a two-person scene with one Person at scale
// 1.0 and the other at 4.94:
//
//     hipControl      (0.325, 5.023, 0.159)      -- the handles agreed to 2 MILLIMETRES
//     penisTipControl (0.325, 5.023, 0.161)
//     female pelvis   (0.324, 4.958, 0.174)      -- the ANATOMY was 784mm apart,
//     male penis tip  (0.032, 4.397, -0.290)        561mm of it vertical
//
// So an agent aligning by handles reports success while the render is visibly wrong, and has no
// way to notice except by eye. The handle-to-anatomy offset is small at scale 1.0 and LARGE on a
// scaled atom -- it bites hardest in exactly the scenes where precision matters.
//
// WHY `linkableRigidbodies`. VaM exposes three arrays: `rigidbodies` (~452 on a Person, mostly
// colliders -- noise for this question), `linkableRigidbodies` (~68, the named set VaM itself offers
// as link targets, which is the anatomy an agent reasons about) and `realRigidbodies`. The linkable
// set is the one that answers "what body part is here"; the reply's `source` field names the
// array used, so the choice is inspectable rather than implicit.
//
// `near` IS THE POINT OF THE TOOL, not a convenience. "How far is this pelvis from that tip" and
// "what body part is at this world point" are THE contact-geometry questions, and they are what made
// both measurements above visible. Sorting by distance to a world point turns a 68-row dump into an
// answer.
//
// READ-ONLY. It reads `Rigidbody.position` and writes nothing. Positioning stays with
// `set_transform`, which acts on controllers.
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
        // Bounded so a Person's ~68 parts (or an unexpected atom's many more) cannot blow the
        // response budget. A `near` query wants a handful; a survey wants all of a Person.
        const int DefaultBodyPartLimit = 40;
        const int MaxBodyPartLimit = 200;

        static float Dist(Vector3 a, Vector3 b)
        {
            float dx = a.x - b.x, dy = a.y - b.y, dz = a.z - b.z;
            return (float)Math.Sqrt(dx * dx + dy * dy + dz * dz);
        }

        /// <summary>One body part, with its distance to the query point when there is one.</summary>
        sealed class BodyPart
        {
            public string Name;
            public Vector3 Position;
            public Vector3 Rotation;
            public float Distance;
            public bool HasDistance;
        }

        JSONNode ListBodyPartsOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");

            string uid = args == null ? null : args["atom"].Value;
            if (string.IsNullOrEmpty(uid))
                return Err("bad_request", "'atom' is required");
            var atom = sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "atom not found: " + uid);

            var content = new JSONClass();
            content["atom"] = uid;
            content["type"] = atom.type ?? "";
            content["source"] = "linkableRigidbodies";

            // NULL AND EMPTY ARE DIFFERENT ANSWERS AND BOTH ARE REPORTED. VaM's getter is a bare
            // field read, so an atom with no rigid bodies can hand back null. That is a normal,
            // explained reply: the tool says which atom TYPE it was asked about and that the type
            // carries no linkable bodies, which is a fact about the scene rather than a failure of
            // the call.
            Rigidbody[] bodies = atom.linkableRigidbodies;
            if (bodies == null || bodies.Length == 0)
            {
                content["parts"] = new JSONArray();
                content["total"].AsInt = 0;
                content["unsupported"].AsBool = true;
                // WHAT THIS DOES AND DOES NOT SAY. It reports that THIS ATOM has no rigid bodies --
                // not that non-Person atoms don't. A Cube exposes TWO
                // ("object" and "control"), so the type is no guide at all.
                content["note"] =
                    "atom type '" + (atom.type ?? "?") + "' exposes no linkable rigid bodies, so it "
                    + "has no body parts to report. Many non-Person atoms DO have them (a Cube "
                    + "reports 'object' and 'control'); use vam_core_get_transform for this "
                    + "one's position.";
                return Ok(content);
            }

            string filter = args["keyword"].Value;
            if (!string.IsNullOrEmpty(filter)) filter = filter.ToLowerInvariant();

            Vector3 near;
            bool hasNear = TryVec3(args["near"], out near);
            if (hasNear) content["near"] = Vec3Node(near);

            int limit = args["limit"] != null && args["limit"].Value != ""
                ? args["limit"].AsInt
                : DefaultBodyPartLimit;
            if (limit < 1) limit = DefaultBodyPartLimit;
            if (limit > MaxBodyPartLimit) limit = MaxBodyPartLimit;

            var matched = new List<BodyPart>();
            for (int i = 0; i < bodies.Length; i++)
            {
                Rigidbody rb = bodies[i];
                if (rb == null) continue;
                string name = rb.name ?? "";
                if (!string.IsNullOrEmpty(filter)
                    && name.ToLowerInvariant().IndexOf(filter, StringComparison.Ordinal) < 0)
                    continue;
                var part = new BodyPart();
                part.Name = name;
                part.Position = rb.position;
                if (rb.transform != null) part.Rotation = rb.transform.rotation.eulerAngles;
                if (hasNear)
                {
                    part.Distance = Dist(rb.position, near);
                    part.HasDistance = true;
                }
                matched.Add(part);
            }

            // TOTAL IS THE MATCH COUNT BEFORE THE LIMIT, so a caller can tell "there are 3" from
            // "I am showing you 3 of 68" -- the difference between an answer and a prefix.
            content["total"].AsInt = matched.Count;
            content["scanned"].AsInt = bodies.Length;

            if (hasNear)
            {
                // NEAREST FIRST. Insertion sort: the list is ~68 at worst and this runs on VaM's
                // main thread, where an allocation-free predictable pass beats a comparer object.
                for (int i = 1; i < matched.Count; i++)
                {
                    BodyPart key = matched[i];
                    int j = i - 1;
                    while (j >= 0 && matched[j].Distance > key.Distance)
                    {
                        matched[j + 1] = matched[j];
                        j--;
                    }
                    matched[j + 1] = key;
                }
            }

            var arr = new JSONArray();
            for (int i = 0; i < matched.Count && i < limit; i++)
            {
                BodyPart part = matched[i];
                var n = new JSONClass();
                n["name"] = part.Name;
                n["position"] = Vec3Node(part.Position);
                n["rotation"] = Vec3Node(part.Rotation);
                if (part.HasDistance) n["distance"] = FloatNode(part.Distance);
                arr.Add(n);
            }
            content["parts"] = arr;
            if (matched.Count > limit)
                content["truncated"] =
                    "showing " + limit + " of " + matched.Count + " matches; 'total' is the real "
                    + "count. Narrow with 'keyword', or use 'near' to rank by distance.";

            content["meansWhat"] =
                "These are rigid body positions: the ANATOMY, except a name ending in 'Control' (a "
                + "Cube's 'control' too), which is a control handle's own body. A handle "
                + "(vam_core_get_transform reads it) sits at a JOINT CENTRE and can be far from the body part it drives -- the gap grows with atom "
                + "scale. Measure contact with the anatomy; move with vam_core_set_transform.";
            return Ok(content);
        }
    }
}
