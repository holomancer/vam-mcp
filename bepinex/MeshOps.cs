// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// mesh_delta -- did a morph, a fill or a deformation move the VISIBLE SURFACE?
//
// The failure class this closes: a deformation claimed from an AFTER-state alone ("the slider moved,
// so the shape changed"). It measures the TRANSITION -- a snapshot of the skinned vertices before and
// one after, and the movement between them.
//
// Two decisions, both stated:
//   * VaM's OWN snapshot path supplies the vertices: DAZCharacterRun.doSnap, held for a few frames,
//     fills snappedSkinnedVertices from the skinning pass -- what ExportCurrentCharacterOBJ uses.
//     They arrive in the WORLD frame (skinToWorld identity), so they are not
//     transformed again here.
//   * They are compared in a BODY-LOCAL frame (default the `hip` rigid body), so moving the whole body
//     is not mistaken for deformation.
//
// No snapshot, no `before`, or a changed vertex count is an ERROR, never a zero delta.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using System.Collections.Generic;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        // Measured settle: doSnap held for 4 frames gives a consistent array.
        const int SnapFrames = 4;
        const float DefaultMoveThreshold = 0.001f;   // 1 mm
        const int TopMovedVertices = 10;

        sealed class MeshSnapshot
        {
            public string FrameBody;
            public Vector3[] Local;   // body-local positions at `before`
            // Every body part's body-local position at `before`, so a `nearBodyPart` region can
            // compare each vertex with the part AT THE SAME TIME (nearBodyPart is an after-only
            // argument, so all parts are kept; a Person has ~68).
            public Dictionary<string, Vector3> PartsLocal;
            // The atom OBJECT the snapshot was taken from. A snapshot is keyed by uid, and a removed
            // atom's uid comes back with the next atom added under that name: without this, a new
            // Person's `after` would pair with the dead one's mesh.
            public Atom Owner;
        }

        // Keyed by atom uid; one pending `before` per Person.
        readonly Dictionary<string, MeshSnapshot> _meshSnapshots = new Dictionary<string, MeshSnapshot>();

        //: How many times each atom OBJECT has been removed. VaM pools a removed Person and can hand
        //: the same object back under the same uid, which an identity check cannot see; a count
        //: taken when an op starts can. Bounded by the atoms a session makes.
        readonly Dictionary<Atom, int> _removalsOf = new Dictionary<Atom, int>();

        void CountRemoval(Atom atom)
        {
            if (atom == null) return;
            int n;
            _removalsOf.TryGetValue(atom, out n);
            _removalsOf[atom] = n + 1;
        }

        int RemovalsOf(Atom atom)
        {
            int n;
            return atom != null && _removalsOf.TryGetValue(atom, out n) ? n : 0;
        }

        void DropMeshSnapshotsOf(Atom atom)
        {
            var gone = new List<string>();
            foreach (KeyValuePair<string, MeshSnapshot> kv in _meshSnapshots)
                if (ReferenceEquals(kv.Value.Owner, atom)) gone.Add(kv.Key);
            foreach (string uid in gone) _meshSnapshots.Remove(uid);
        }

        JSONNode MeshSnapOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string uid = args["atom"].Value;
            Atom atom = string.IsNullOrEmpty(uid) ? null : sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "atom not found: " + uid);
            DAZCharacterRun run = atom.GetComponentInChildren<DAZCharacterRun>();
            if (run == null)
                return Err("not_found",
                    "'" + uid + "' has no skinned character (it is not a Person).");

            string phase = args["phase"].Value;
            if (phase != "before" && phase != "after")
                return Err("bad_request", "'phase' is 'before' or 'after'.");
            if (args["radius"] != null && args["radius"].Value != "" && args["radius"].AsFloat <= 0f)
                return Err("bad_request",
                    "'radius' must be above 0 m -- a zero radius compares no vertices, "
                    + "which would read as 'nothing moved'.");
            MeshSnapshot before;
            if (_meshSnapshots.TryGetValue(uid, out before) && !ReferenceEquals(before.Owner, atom))
            {
                _meshSnapshots.Remove(uid);   // taken from a different atom object: never pair with it
                before = null;
            }
            if (phase != "after") before = null;
            if (phase == "after" && before == null)
                return Err("bad_request",
                    "no 'before' snapshot for '" + uid + "' -- take one first; an "
                    + "after-state alone says nothing about what moved.");

            string frameName = args["frame"].Value;
            if (string.IsNullOrEmpty(frameName))
                frameName = phase == "after" ? before.FrameBody : "hip";
            Rigidbody frame = FindBodyPart(atom, frameName);
            if (frame == null)
                return Err("item_missing", "no body part '" + frameName + "' to use "
                           + "as the frame. Use vam_core_list_body_parts to see the real names.");

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            int removals = RemovalsOf(atom);
            string uidAtStart = atom.uid;
            try
            {
                started = StartCoroutine(MeshSnapCo(reply, atom, run, frame, phase, before, args,
                                                    removals, uidAtStart));
            }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] mesh_delta coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        // `before` is resolved ONCE, when the op is accepted (null for phase=before), and checked
        // again after the frames the snapshot takes: a removal, a rename or a scene load in between
        // drops or replaces it, and then nothing must be paired.
        IEnumerator MeshSnapCo(AsyncReply reply, Atom atom, DAZCharacterRun run, Rigidbody frame,
                               string phase, MeshSnapshot before, JSONNode args,
                               int removalsAtStart, string uidAtStart)
        {
            try
            {
                // Ask VaM for a FRESH snapshot -- never read whatever array was left lying around.
                run.doSnap = true;
                for (int f = 0; f < SnapFrames; f++) yield return null;
                run.doSnap = false;
                Vector3[] snap = run.snappedSkinnedVertices;
                if (snap == null || snap.Length == 0)
                {
                    reply.Send(Err("indeterminate",
                        "VaM produced no skinned-vertex snapshot within " + SnapFrames
                        + " frames, so nothing can be measured."));
                    yield break;
                }

                var local = new Vector3[snap.Length];
                Transform ft = frame.transform;
                var axes = new BodyFrame(ft);
                for (int i = 0; i < snap.Length; i++) local[i] = axes.Local(snap[i]);

                if (phase == "before")
                {
                    // Still the scene's atom by that name? It may have been removed (VaM pools it)
                    // or renamed during the frames above, and a snapshot stored for it now would
                    // pair with whatever next carries the name.
                    if (RemovalsOf(atom) != removalsAtStart || atom.uid != uidAtStart
                        || !ReferenceEquals(SuperController.singleton.GetAtomByUid(atom.uid), atom))
                    {
                        reply.Send(Err("indeterminate",
                            "the atom was removed or renamed while the 'before' snapshot "
                            + "was taken, so nothing was stored. Take it again."));
                        yield break;
                    }
                    var parts = new Dictionary<string, Vector3>();
                    Rigidbody[] bodies = atom.linkableRigidbodies;
                    if (bodies != null)
                        foreach (Rigidbody b in bodies)
                            if (b != null && !string.IsNullOrEmpty(b.name))
                                parts[b.name] = axes.Local(b.position);
                    _meshSnapshots[atom.uid] = new MeshSnapshot
                    {
                        FrameBody = frame.name, Local = local, PartsLocal = parts, Owner = atom
                    };
                    var c0 = new JSONClass();
                    c0["stored"].AsBool = true;
                    c0["count"].AsInt = local.Length;
                    c0["frame"] = frame.name ?? "";
                    reply.Send(Ok(c0));
                    yield break;
                }

                MeshSnapshot current;
                if (!_meshSnapshots.TryGetValue(atom.uid, out current) || !ReferenceEquals(current, before))
                {
                    reply.Send(Err("bad_request",
                        "the 'before' snapshot was dropped while measuring (the atom was "
                        + "removed or renamed, or the scene changed), so nothing can be paired."));
                    yield break;
                }
                _meshSnapshots.Remove(atom.uid);   // one before, one after -- never reused silently
                if (before.Local.Length != local.Length)
                {
                    reply.Send(Err("indeterminate",
                        "the vertex count changed (" + before.Local.Length + " -> "
                        + local.Length + "), so vertices cannot be paired. Did the character "
                        + "change between the two calls?"));
                    yield break;
                }

                List<int> region = MeshRegion(atom, ft, before, local, args);
                if (region == null)
                {
                    reply.Send(Err("item_missing",
                        "'nearBodyPart' did not resolve. Use vam_core_list_body_parts."));
                    yield break;
                }
                float threshold = args["threshold"] != null && args["threshold"].Value != ""
                    ? args["threshold"].AsFloat : DefaultMoveThreshold;

                float max = 0f, sum = 0f;
                int maxIdx = -1, over = 0;
                var moves = new List<KeyValuePair<float, int>>();
                for (int k = 0; k < region.Count; k++)
                {
                    int i = region[k];
                    Vector3 a = before.Local[i], b = local[i];
                    float dx = b.x - a.x, dy = b.y - a.y, dz = b.z - a.z;
                    float d = (float)Math.Sqrt(dx * dx + dy * dy + dz * dz);
                    sum += d;
                    if (d > max) { max = d; maxIdx = i; }
                    if (d > threshold) over++;
                    moves.Add(new KeyValuePair<float, int>(d, i));
                }
                moves.Sort((x, y) => y.Key.CompareTo(x.Key));
                var top = new JSONArray();
                for (int t = 0; t < moves.Count && t < TopMovedVertices; t++)
                {
                    if (moves[t].Key <= 0f) break;
                    var e = new JSONClass();
                    e["vertex"].AsInt = moves[t].Value;
                    e["movement"] = FloatNode(moves[t].Key);
                    top.Add(e);
                }

                var c = new JSONClass();
                c["count"].AsInt = region.Count;
                c["frame"] = before.FrameBody ?? "";
                c["maxMovement"] = FloatNode(max);
                c["meanMovement"] = FloatNode(region.Count > 0 ? sum / region.Count : 0f);
                c["maxVertex"].AsInt = maxIdx;
                c["threshold"] = FloatNode(threshold);
                c["movedOver"].AsInt = over;
                c["mostMoved"] = top;
                reply.Send(Ok(c));
            }
            finally
            {
                run.doSnap = false;
                reply.Send(Err("internal", "ended without producing a result"));
            }
        }

        /// <summary>A body's position and axes, to express points relative to it in WORLD metres.
        /// Transform.InverseTransformPoint would also divide by the scale, and then every movement
        /// and radius on a scaled Person would be off by that factor.</summary>
        struct BodyFrame
        {
            readonly Vector3 _origin, _right, _up, _forward;

            public BodyFrame(Transform t)
            {
                _origin = t.position; _right = t.right; _up = t.up; _forward = t.forward;
            }

            public Vector3 Local(Vector3 world)
            {
                float x = world.x - _origin.x, y = world.y - _origin.y, z = world.z - _origin.z;
                return new Vector3(x * _right.x + y * _right.y + z * _right.z,
                                   x * _up.x + y * _up.y + z * _up.z,
                                   x * _forward.x + y * _forward.y + z * _forward.z);
            }
        }

        /// <summary>Is v within sqrt(r2) of c?</summary>
        static bool Near(Vector3 v, Vector3 c, float r2)
        {
            float dx = v.x - c.x, dy = v.y - c.y, dz = v.z - c.z;
            return dx * dx + dy * dy + dz * dz <= r2;
        }

        /// <summary>Which vertices to compare: an index list, the ones near a body part, or all.
        /// "Near" is judged at each time against the part AT THAT TIME: a vertex counts when it
        /// was near the part before the change, or is near it after. Null when the named body
        /// part does not resolve. The caller has already refused unequal vertex counts.</summary>
        static List<int> MeshRegion(Atom atom, Transform frame, MeshSnapshot before,
                                    Vector3[] afterLocal, JSONNode args)
        {
            Vector3[] beforeLocal = before.Local;
            var region = new List<int>();
            JSONNode idx = args["vertices"];
            if (idx != null && idx.Count > 0)
            {
                for (int k = 0; k < idx.Count; k++)
                {
                    int i = idx[k].AsInt;
                    if (i >= 0 && i < beforeLocal.Length) region.Add(i);
                }
                return region;
            }
            string near = args["nearBodyPart"].Value;
            if (!string.IsNullOrEmpty(near))
            {
                Rigidbody part = FindBodyPart(atom, near);
                if (part == null) return null;
                float radius = args["radius"] != null && args["radius"].Value != ""
                    ? args["radius"].AsFloat : 0.05f;
                Vector3 partAfter = new BodyFrame(frame).Local(part.position);
                Vector3 partBefore;
                if (before.PartsLocal == null || !before.PartsLocal.TryGetValue(part.name, out partBefore))
                    partBefore = partAfter;   // not recorded at `before`: the part as it is now
                float r2 = radius * radius;
                for (int i = 0; i < beforeLocal.Length; i++)
                {
                    if (Near(beforeLocal[i], partBefore, r2) || Near(afterLocal[i], partAfter, r2))
                        region.Add(i);
                }
                return region;
            }
            for (int i = 0; i < beforeLocal.Length; i++) region.Add(i);
            return region;
        }
    }
}
