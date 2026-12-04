// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-033: frame an atom BY NAME -- spec docs/superpowers/specs/2026-11-27-camera-framing-design.md.
//
// Live 2026-11-27, a frame on the `head` and foot body parts put the CROWN on the top edge with the
// hair cut off, at scale 1 and at 4.5x: the `head` body part sits at the JAW, and nothing added
// headroom. The sibling engine (ClaudeBridge CameraOps.cs, proven live) framed a Person from her
// name, with headroom; this is that capability, on ANATOMY rather than on control handles:
//
//  * KEY POINTS ARE BODY PARTS. `linkableRigidbodies` also lists the handles' own kinematic bodies
//    (`control` at the floor, a held `lHandControl` 7 cm or a metre off the hand -- live fixture
//    live-shapes-posing-2026-11-16.json), so every name ending in "control" is left out.
//  * HEADROOM is one more point, above the head ALONG neck -> head (so it follows a body that leans
//    or lies down), 0.24 m at scale 1 -- the reference engine's live-proven thumbnail headroom --
//    times the subject's OWN scale (VaM's `rescaleObject.scale`), never the viewer's worldScale.
//  * THE FIT IS IN THE CAMERA PLANE and recentres the aim on the box, so the headroom actually
//    lands above the head instead of being split around a fixed aim point.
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
        internal const float HeadroomAtScale1M = 0.24f;   // above the head body part (which is at the jaw)
        internal const float SubjectFitFloorM = 0.12f;    // the smallest half-extent a shot fits, at scale 1
        internal const float PartFocusFloorM = 0.16f;     // a one-part (hand-sized) crop, at scale 1

        // Shot sizes, each the parts that BOUND the shot (film conventions, as in the reference
        // engine's ShotSets, on body parts). `full` is every body part. Missing parts are skipped.
        static readonly string[] FaceParts = { "head", "neck" };
        static readonly string[] ChestParts = { "head", "neck", "chest", "lShldr", "rShldr" };
        static readonly string[] WaistParts =
            { "head", "neck", "chest", "lShldr", "rShldr", "abdomen", "abdomen2", "hip", "pelvis" };
        static readonly string[] CowboyParts =
            { "head", "neck", "chest", "lShldr", "rShldr", "abdomen", "abdomen2", "hip", "pelvis",
              "lThigh", "rThigh", "lShin", "rShin" };

        static string[] ShotSet(string shot)
        {
            switch (shot)
            {
                case "face": return FaceParts;
                case "chest": return ChestParts;
                case "waist": return WaistParts;
                case "cowboy": return CowboyParts;
                default: return null;   // full (every part) -- the caller checked the name
            }
        }

        /// <summary>What a subject shot frames: its points (the headroom one included), each named.</summary>
        sealed class SubjectShot
        {
            public Atom Subject;
            public float Scale = 1f;
            public string Shot = "";        // "" for a part focus
            public string Focus;            // the controller / body part focused, or null
            public string FocusFrom;        // bodyPart / drivenBody / handle, for a controller focus
            public string FocusBody;        // the rigidbody framed, when it is one
            public readonly List<string> Names = new List<string>();
            public readonly List<Vector3> Points = new List<Vector3>();
            public readonly JSONArray ShotParts = new JSONArray();
            public float HeadroomM;
            public bool HasHip;
            public Vector3 Hip;
            public float FloorHalf;
            // F5: the atoms a GROUP shot frames together (null for one subject).
            public List<Atom> Group;
            // F6: rule of thirds -- the head part on the upper third; lead room toward LeadFront.
            public bool HasHead;
            public Vector3 Head;
            public bool Thirds;
            public bool HasLeadFront;
            public Vector3 LeadFront;
            public float Aspect = 1f;
        }

        /// <summary>
        /// Part 2, live finding L3: the headroom is a CROWN estimate, and the fit's margin already adds
        /// room in proportion to the shot -- so a fixed 0.24 m (the calibrated full-body value) was
        /// more than the whole head on a face shot (hair top ~23% down the frame, live). 0.75 on a
        /// face is 0.18 m, the measured crown height at scale 1: the margin is then the room above
        /// the hair (about 10% of the frame).
        /// </summary>
        internal static float HeadroomShotFactor(string shot)
        {
            switch (shot)
            {
                case "face": return 0.75f;
                case "chest": return 0.8f;
                case "waist": return 0.85f;
                case "cowboy": return 0.9f;
                default: return 1f;   // full
            }
        }

        static bool IsHandleBody(string name)
        {
            return name != null && name.EndsWith("control", StringComparison.OrdinalIgnoreCase);
        }

        // VaM's own scale for the atom: SetTransformScale's "scale" on the `rescaleObject` storable
        // (it sets that transform's localScale and calls Atom.ScaleChanged, IL). An atom without it,
        // or a value that is not a usable scale, counts as 1.
        static float SubjectScale(Atom a)
        {
            JSONStorable st = a == null ? null : a.GetStorableByID("rescaleObject");
            JSONStorableFloat f = st == null ? null : st.GetFloatJSONParam("scale");
            if (f == null) return 1f;
            float v = f.val;
            return Finite(v) && v > 1e-3f ? v : 1f;
        }

        // The anatomy: linkable bodies that are not handle bodies, keyed by name (first wins).
        static Dictionary<string, Vector3> BodyParts(Atom a, List<string> order)
        {
            var parts = new Dictionary<string, Vector3>();
            Rigidbody[] bodies = a.linkableRigidbodies;
            if (bodies == null) return parts;
            for (int i = 0; i < bodies.Length; i++)
            {
                Rigidbody rb = bodies[i];
                if (rb == null || string.IsNullOrEmpty(rb.name) || IsHandleBody(rb.name)) continue;
                // An INACTIVE body has no physics and reads (0,0,0): live finding F4 (a female's
                // Gen2/Gen3). One such point would frame the world origin.
                if (rb.gameObject == null || !rb.gameObject.activeInHierarchy) continue;
                if (parts.ContainsKey(rb.name)) continue;
                Vector3 p = rb.position;
                if (!Finite(p)) continue;
                parts[rb.name] = p;
                order.Add(rb.name);
            }
            return parts;
        }

        static bool KnownShot(string shot)
        {
            return shot == "full" || shot == "face" || shot == "chest" || shot == "waist"
                || shot == "cowboy";
        }

        /// <summary>Resolve what a subject shot frames. Null on success, else the refusal.</summary>
        /// <remarks>`crown` (part 2, the reference's lesson "crown framing only on frame/portrait"):
        /// the headroom point is added only where the shot is FITTED (frame, view-set); an orbit or a
        /// place keeps its caller's distance, and a crown point there only raised the aim.</remarks>
        JSONNode ResolveSubjectShot(JSONNode args, Atom subject, bool crown, out SubjectShot shot)
        {
            shot = new SubjectShot();
            shot.Subject = subject;
            shot.Scale = SubjectScale(subject);
            shot.FloorHalf = SubjectFitFloorM * shot.Scale;

            var order = new List<string>();
            Dictionary<string, Vector3> parts = BodyParts(subject, order);
            if (parts.Count == 0)
                return Err("bad_request", "subject '" + subject.uid + "' has no body parts "
                    + "to frame; pass keyPoints (vam_core_get_transform reads its position)");

            bool byController = Given(args, "controller"), byPart = Given(args, "bodyPart");
            if (byController || byPart)
                return ResolvePartFocus(args, subject, parts, byController, byPart, shot);

            string shotName = Supplied(args["shot"]) ? args["shot"].Value : "";
            if (shotName == "") shotName = "full";
            if (!KnownShot(shotName))
                return Err("bad_request", "shot must be full, cowboy, waist, chest or face; got '"
                    + shotName + "'");
            shot.Shot = shotName;

            string[] set = ShotSet(shotName);
            if (set != null && !parts.ContainsKey("head"))
                return Err("bad_request", "shot '" + shotName + "' frames a head, and '"
                    + subject.uid + "' has no 'head' body part; use shot 'full'");
            IEnumerable<string> names = set ?? (IEnumerable<string>)order;
            foreach (string n in names)
            {
                Vector3 p;
                if (!parts.TryGetValue(n, out p)) continue;
                shot.Names.Add(n);
                shot.Points.Add(p);
                shot.ShotParts.Add(new JSONData(n));
            }
            Vector3 hip;
            if (parts.TryGetValue("hip", out hip)) { shot.HasHip = true; shot.Hip = hip; }
            Vector3 headPart;
            if (parts.TryGetValue("head", out headPart) && shot.Names.Contains("head"))
            {
                shot.HasHead = true;
                shot.Head = headPart;
            }

            Vector3 head;
            if (crown && parts.TryGetValue("head", out head) && shot.Names.Contains("head"))
            {
                Vector3 up = Vector3.up;
                Vector3 neck;
                if (parts.TryGetValue("neck", out neck))
                {
                    Vector3 d = head - neck;
                    if (d.sqrMagnitude > 1e-8f) up = d.normalized;
                }
                shot.HeadroomM = HeadroomAtScale1M * HeadroomShotFactor(shotName) * shot.Scale;
                shot.Names.Add("headroom");
                shot.Points.Add(head + up * shot.HeadroomM);
            }
            return null;
        }

        // The arguments that choose key points FROM the subject.
        static readonly string[] SubjectChoosers = { "shot", "topFrac", "controller", "bodyPart" };

        // Part 2: the move-only arguments get and reset refuse too (a silent drop would mislead).
        static readonly string[] MoveOnly =
            { "thirds", "dof", "aperture", "viewer", "sceneCamera", "avoid" };

        static JSONNode RefuseFramingArgs(JSONNode args, string mode)
        {
            for (int i = 0; i < MoveOnly.Length; i++)
                if (Given(args, MoveOnly[i]))
                    return Err("bad_request", "'" + MoveOnly[i] + "' shapes a move; " + mode
                        + " takes none");
            for (int i = 0; i < SubjectChoosers.Length; i++)
                if (Given(args, SubjectChoosers[i]))
                    return Err("bad_request", "'" + SubjectChoosers[i] + "' frames a move "
                        + "(place, orbit, frame, view-set); " + mode + " takes none");
            if (Given(args, "facing"))
                return Err("bad_request", "'facing' turns a move's yaw; " + mode
                    + " takes none");
            return null;
        }

        static bool Given(JSONNode args, string key)
        {
            JSONNode n = args[key];
            return Supplied(n) && n.Value != "";
        }

        /// <summary>
        /// G-033 ruling 1: `subject` is the atom the view is about. On a move it joins `subjects`
        /// (its own colliders never block it) and, with no keyPoints, its body parts become them.
        /// Null on success (shot null when no subject shot applies), else the refusal. Nothing
        /// moves before this has run.
        /// </summary>
        JSONNode ResolveSubjectArgs(JSONNode args, string mode, bool keyPointsGiven,
                                    List<Atom> subjects, out Atom subject, out SubjectShot shot)
        {
            shot = null;
            subject = null;
            bool hasSubject = Given(args, "subject");
            JSONNode groupNode = args["subjects"];
            bool hasGroup = !hasSubject && groupNode is JSONArray && groupNode.Count > 0;
            for (int i = 0; i < SubjectChoosers.Length; i++)
            {
                string k = SubjectChoosers[i];
                if (!Given(args, k)) continue;
                if (keyPointsGiven)
                    return Err("bad_request", "'" + k + "' chooses key points from the "
                        + "subject, and keyPoints were given too; drop keyPoints");
                // F5: a shot (or its topFrac cut) frames a GROUP; one part of one body needs one.
                bool groupOk = k == "shot" || k == "topFrac";
                if (!hasSubject && !(hasGroup && groupOk))
                    return Err("bad_request", "'" + k + "' chooses key points from the "
                        + "subject; pass 'subject' (an atom uid)"
                        + (groupOk ? ", or 'subjects' to frame several atoms together" : ""));
            }
            if (!hasSubject)
            {
                if (!hasGroup || !(Given(args, "shot") || Given(args, "topFrac"))) return null;
                return ResolveGroupShot(args, mode, groupNode, out shot);
            }
            string uid = args["subject"].Value;
            subject = SuperController.singleton.GetAtomByUid(uid);
            if (subject == null) return Err("not_found", "subject atom not found: " + uid);
            if (!InSubjects(subject, subjects)) subjects.Add(subject);
            if (keyPointsGiven) return null;
            return ResolveSubjectShot(args, subject, mode == "frame" || mode == "view-set", out shot);
        }

        /// <summary>
        /// F5: frame every atom in `subjects` together -- the union of each one's shot parts, named
        /// "uid:part", each head with its own "uid:headroom". The largest scale sets the fit floor and
        /// is reported; there is no single hip, so a topFrac cut centres on the kept box. Within a
        /// group frame an unknown uid is not_found: it is framed, not merely skipped as an occluder.
        /// </summary>
        JSONNode ResolveGroupShot(JSONNode args, string mode, JSONNode uids, out SubjectShot shot)
        {
            shot = null;
            var group = new SubjectShot();
            group.Group = new List<Atom>();
            group.Scale = 0f;
            bool crown = mode == "frame" || mode == "view-set";
            for (int i = 0; i < uids.Count; i++)
            {
                string uid = uids[i].Value;
                Atom a = SuperController.singleton.GetAtomByUid(uid);
                if (a == null)
                    return Err("not_found", "a group shot frames every atom in subjects, and "
                        + "there is no atom '" + uid + "'");
                if (group.Group.Contains(a)) continue;
                SubjectShot one;
                JSONNode bad = ResolveSubjectShot(args, a, crown, out one);
                if (bad != null) return bad;
                group.Group.Add(a);
                for (int k = 0; k < one.Points.Count; k++)
                {
                    group.Points.Add(one.Points[k]);
                    group.Names.Add(uid + ":" + one.Names[k]);
                }
                for (int k = 0; k < one.ShotParts.Count; k++)
                    group.ShotParts.Add(new JSONData(uid + ":" + one.ShotParts[k].Value));
                group.Shot = one.Shot;
                if (one.Scale > group.Scale) group.Scale = one.Scale;
                if (one.FloorHalf > group.FloorHalf) group.FloorHalf = one.FloorHalf;
                if (one.HeadroomM > group.HeadroomM) group.HeadroomM = one.HeadroomM;
            }
            group.Subject = group.Group[0];
            shot = group;
            return null;
        }

        // G-033 ruling 6: frame ONE part -- a controller at the body it drives, or a body part. No
        // headroom (a hand has no crown); the fit's floor is a hand-sized crop.
        static JSONNode ResolvePartFocus(JSONNode args, Atom subject, Dictionary<string, Vector3> parts,
                                         bool byController, bool byPart, SubjectShot shot)
        {
            if (byController && byPart)
                return Err("bad_request", "pass 'controller' or 'bodyPart', not both");
            if (Given(args, "shot") || Given(args, "topFrac"))
                return Err("bad_request", "'shot' and 'topFrac' frame a region of the "
                    + "subject, 'controller' / 'bodyPart' one part of it; pass one or the other");
            shot.FloorHalf = PartFocusFloorM * shot.Scale;
            Vector3 p;
            if (byPart)
            {
                string part = args["bodyPart"].Value;
                if (!parts.TryGetValue(part, out p))
                    return Err("not_found", "'" + subject.uid + "' has no body part '" + part
                        + "' to frame (vam_core_list_body_parts lists them; handle bodies ending in "
                        + "'control' and inactive bodies are not framed)");
                shot.Focus = part;
            }
            else
            {
                string name = args["controller"].Value;
                FreeControllerV3 fc = null;
                FreeControllerV3[] fcs = subject.freeControllers;
                if (fcs != null)
                    for (int i = 0; i < fcs.Length && fc == null; i++)
                        if (fcs[i] != null && fcs[i].name == name) fc = fcs[i];
                if (fc == null)
                    return Err("not_found", "'" + subject.uid + "' has no controller '" + name
                        + "'");
                shot.Focus = name;
                p = ControllerFocusPoint(fc, parts, shot);
            }
            shot.Names.Add(shot.Focus);
            shot.Points.Add(p);
            return null;
        }

        /// <summary>
        /// Part 2, live finding L2: where a controller focus aims -- the body part
        /// vam_core_list_body_parts names for it, so the frame and the list agree. Live, a hand
        /// controller's followWhenOffRB sat 9.4 cm off the listed `lHand`; IL (set_followWhenOffRB
        /// keeps the Joint whose connectedBody is the controller's kinematicRB) says it is a body the
        /// controller drives, just not the one the list names. In order: the part named by the
        /// controller without its "Control" suffix; the driven body when it IS a listed part; the
        /// driven body itself (drivenBody); the handle.
        /// </summary>
        static Vector3 ControllerFocusPoint(FreeControllerV3 fc, Dictionary<string, Vector3> parts,
                                            SubjectShot shot)
        {
            Vector3 p;
            string name = fc.name ?? "";
            const string Suffix = "Control";
            if (name.Length > Suffix.Length && name.EndsWith(Suffix, StringComparison.Ordinal)
                && parts.TryGetValue(name.Substring(0, name.Length - Suffix.Length), out p))
            {
                shot.FocusFrom = "bodyPart";
                shot.FocusBody = name.Substring(0, name.Length - Suffix.Length);
                return p;
            }
            Rigidbody rb = fc.followWhenOffRB;
            bool usable = rb != null && Finite(rb.position) && rb.gameObject != null
                && rb.gameObject.activeInHierarchy;
            if (usable && rb.name != null && parts.TryGetValue(rb.name, out p)
                && (p - rb.position).sqrMagnitude < 1e-10f)
            {
                shot.FocusFrom = "bodyPart";
                shot.FocusBody = rb.name;
                return p;
            }
            if (usable)
            {
                shot.FocusFrom = "drivenBody";
                shot.FocusBody = rb.name;
                return rb.position;
            }
            shot.FocusFrom = "handle";
            return fc.transform.position;
        }

        /// <summary>
        /// G-033 ruling 7: the world yaw of the subject's FRONT, from its shoulder line (right =
        /// rShldr - lShldr, flattened; front = right x up -- the reference engine's live-verified
        /// formula, on the shoulder BODIES instead of their handles). False, with yaw 0, when there
        /// is no usable shoulder line: the caller falls back to world yaw and says so.
        /// </summary>
        static bool SubjectFacingYaw(Atom subject, out float yawDeg)
        {
            yawDeg = 0f;
            var order = new List<string>();
            Dictionary<string, Vector3> parts = BodyParts(subject, order);
            Vector3 l, r;
            if (!parts.TryGetValue("lShldr", out l) || !parts.TryGetValue("rShldr", out r)) return false;
            // A lying body's shoulder line is level too, and would read a "front" along head-to-feet:
            // a spine (hip -> neck) more horizontal than vertical has no front for a yaw.
            Vector3 hip, neck;
            if (parts.TryGetValue("hip", out hip) && parts.TryGetValue("neck", out neck))
            {
                Vector3 spine = neck - hip;
                // |y| below sin 45 deg: the spine is more horizontal than vertical.
                if (spine.sqrMagnitude > 1e-6f && Mathf.Abs(spine.normalized.y) < 0.7071f) return false;
            }
            Vector3 right = r - l;
            right.y = 0f;
            if (right.sqrMagnitude < 1e-4f) return false;
            Vector3 front = Vector3.Cross(right.normalized, Vector3.up);
            if (front.sqrMagnitude < 1e-6f) return false;
            yawDeg = Mathf.Atan2(front.x, front.z) * Mathf.Rad2Deg;
            if (yawDeg < 0f) yawDeg += 360f;
            return true;
        }

        /// <summary>Parse `facing`; facingYaw is what to add to the caller's yaw. Null, else the
        /// refusal.</summary>
        static JSONNode ResolveFacing(JSONNode args, string mode, Atom subject, out string facing,
                                      out float facingYaw, out bool fallback)
        {
            facingYaw = 0f;
            fallback = false;
            facing = Given(args, "facing") ? args["facing"].Value : "world";
            if (facing != "world" && facing != "subject")
                return Err("bad_request", "facing must be 'world' or 'subject'; got '"
                    + facing + "'");
            if (facing != "subject") return null;
            if (subject == null)
                return Err("bad_request", "facing 'subject' turns yaw to ONE subject's "
                    + "front; pass 'subject' (an atom uid) -- a group has no one front");
            if (mode == "place" || mode == "pov" || mode == "scene-camera")
                return Err("bad_request", "facing turns orbit / frame / view-set yaw, and "
                    + mode + " has none (its vantage is fixed)");
            fallback = !SubjectFacingYaw(subject, out facingYaw);
            return null;
        }

        static void ReportFacing(JSONClass rep, string facing, float facingYaw, bool fallback)
        {
            rep["facing"] = facing;
            if (facing != "subject") return;
            rep["facingYaw"].AsFloat = facingYaw;
            rep["facingFallback"].AsBool = fallback;
        }

        /// <summary>`topFrac`: keep the top fraction (0 &lt; f &lt;= 1) of a frame / view-set subject
        /// shot -- a preset thumbnail. 1 when not given. Null, else the refusal.</summary>
        static JSONNode ParseTopFrac(JSONNode args, string mode, bool lookAtGiven, out float topFrac)
        {
            topFrac = 1f;
            if (!Given(args, "topFrac")) return null;
            float v;
            if (!float.TryParse(args["topFrac"].Value, System.Globalization.NumberStyles.Float,
                                System.Globalization.CultureInfo.InvariantCulture, out v)
                || !Finite(v) || v <= 0f || v > 1f)
                return Err("bad_request", "topFrac keeps the top fraction of the shot, "
                    + "above 0 and at most 1; got '" + args["topFrac"].Value + "'");
            if (mode != "frame" && mode != "view-set")
                return Err("bad_request", "topFrac shapes a fit, so frame or view-set only "
                    + "(mode '" + mode + "')");
            if (lookAtGiven)
                return Err("bad_request", "topFrac recentres the aim on the kept part of the "
                    + "shot, so it cannot take a lookAt; drop lookAt");
            topFrac = v;
            return null;
        }

        // Keep only the points the fit kept; returns how many were cut.
        static int KeepOnly(List<int> kept, ref List<Vector3> keys, ref List<string> names)
        {
            int cut = keys.Count - kept.Count;
            var k2 = new List<Vector3>(kept.Count);
            var n2 = new List<string>(kept.Count);
            for (int i = 0; i < kept.Count; i++)
            {
                k2.Add(keys[kept[i]]);
                n2.Add(names[kept[i]]);
            }
            keys = k2;
            names = n2;
            return cut;
        }

        // Place a subject shot fitted at `yaw`: the report carries the fit (fitDistance, the aim as
        // subjectFitLookAt, croppedParts), so an autoSearch reports the yaw it picked.
        // G-033 F3: `fixedDist` (not NaN) places at that distance instead of the fitted one; the aim
        // is still the fitted box, and the report then has no fitDistance.
        JSONClass PlaceSubjectShot(SubjectShot s, float yaw, float pitch, float fov, float margin,
                                   float topFrac, float radius, List<Atom> subjects,
                                   float fixedDist = float.NaN)
        {
            var kept = new List<int>();
            Vector3 look;
            float d;
            bool lead = SubjectFit(s, yaw, pitch, fov, margin, topFrac, out look, out d, kept);
            bool fit = float.IsNaN(fixedDist);
            if (!fit) d = fixedDist;
            List<Vector3> keys = s.Points;
            List<string> names = s.Names;
            int cut = KeepOnly(kept, ref keys, ref names);
            JSONClass r = PlaceAndReport(OrbitPosition(look, yaw, pitch, d), look, radius, subjects,
                                         keys, names);
            if (fit) r["fitDistance"].AsFloat = d;
            r["subjectFitLookAt"] = VecNode(look);
            r["croppedParts"].AsInt = cut;
            if (s.Thirds) r["leadRoom"].AsBool = lead;
            return r;
        }

        // The camera basis for an orbit at (yaw, pitch), shared with FitDistance.
        static void CameraBasis(float yawDeg, float pitchDeg, out Vector3 right, out Vector3 up)
        {
            float yaw = yawDeg * Mathf.Deg2Rad, pitch = pitchDeg * Mathf.Deg2Rad;
            var dir = new Vector3();
            dir.x = Mathf.Sin(yaw) * Mathf.Cos(pitch);
            dir.y = Mathf.Sin(pitch);
            dir.z = Mathf.Cos(yaw) * Mathf.Cos(pitch);
            Vector3 fwd = dir * -1f;
            right = Vector3.Cross(Vector3.up, fwd);
            if (right.sqrMagnitude < 1e-6f) right = Vector3.right;
            right = right.normalized;
            up = Vector3.Cross(fwd, right).normalized;
        }

        /// <summary>
        /// Fit a subject shot in the camera plane: the box of the points (top fraction kept when
        /// topFrac &lt; 1, measured down from the top), the aim recentred on it, and the distance at
        /// which its larger half-extent, with margin, fills the vertical fov. `kept` gets the indices
        /// of the points inside the kept band. Returns whether F6's lead room moved the aim.
        /// </summary>
        static bool SubjectFit(SubjectShot s, float yawDeg, float pitchDeg, float vFovDeg, float margin,
                               float topFrac, out Vector3 lookAt, out float dist, List<int> kept)
        {
            Vector3 right, up;
            CameraBasis(yawDeg, pitchDeg, out right, out up);
            List<Vector3> pts = s.Points;
            var c = new Vector3();
            for (int i = 0; i < pts.Count; i++) c = c + pts[i];
            c = c / pts.Count;

            float minU = float.MaxValue, maxU = float.MinValue;
            for (int i = 0; i < pts.Count; i++)
            {
                float u = Vector3.Dot(pts[i] - c, up);
                if (u < minU) minU = u;
                if (u > maxU) maxU = u;
            }
            if (topFrac < 1f) minU = maxU - topFrac * (maxU - minU);

            float minR = float.MaxValue, maxR = float.MinValue;
            kept.Clear();
            for (int i = 0; i < pts.Count; i++)
            {
                float u = Vector3.Dot(pts[i] - c, up);
                if (u < minU - 1e-4f) continue;
                kept.Add(i);
                float r = Vector3.Dot(pts[i] - c, right);
                if (r < minR) minR = r;
                if (r > maxR) maxR = r;
            }
            float cR = (minR + maxR) * 0.5f;
            // A thumbnail crop centres on the body's midline, not on a box a flung arm skews.
            if (topFrac < 1f && s.HasHip) cR = Vector3.Dot(s.Hip - c, right);
            float cU = (minU + maxU) * 0.5f;
            lookAt = c + right * cR + up * cU;

            float half = (maxU - minU) * 0.5f;
            for (int k = 0; k < kept.Count; k++)
            {
                float r = Mathf.Abs(Vector3.Dot(pts[kept[k]] - c, right) - cR);
                if (r > half) half = r;
            }
            if (margin <= 0f) margin = 1.25f;
            half = Mathf.Max(half * margin, s.FloorHalf);
            bool lead = false;
            if (s.Thirds && s.HasHead)
            {
                // F6 (part 2 ruling): the HEAD on the upper third line (+half/3 above the aim), the
                // frame grown when needed so the box top -- the headroom point -- stays inside the
                // margin (at most half/margin above the aim). The designed "0.34 x half below the
                // box centre" put that point out of the frame at margin 1.25.
                float uHead = Vector3.Dot(s.Head - c, up);
                float room = 1f / margin - 1f / 3f;
                if (room > 1e-3f) half = Mathf.Max(half, (maxU - uHead) / room);
                cU = uHead - half / 3f;
                // Parts the shift pushes below the frame are not scored (as a topFrac cut).
                for (int k = kept.Count - 1; k >= 0; k--)
                    if (Vector3.Dot(pts[kept[k]] - c, up) < cU - half - 1e-4f) kept.RemoveAt(k);
                // Lead room: aim toward the side she faces, so she sits on the far third.
                if (s.HasLeadFront)
                {
                    float side = Vector3.Dot(s.LeadFront, right);
                    if (Mathf.Abs(side) > LeadRoomMinAcross)
                    {
                        cR += (side > 0f ? 1f : -1f) * LeadRoomShare * half * s.Aspect;
                        lead = true;
                    }
                }
                lookAt = c + right * cR + up * cU;
            }
            float t = Mathf.Tan(Mathf.Max(vFovDeg, 5f) * 0.5f * Mathf.Deg2Rad);
            if (t < 1e-4f) t = 1e-4f;
            dist = Mathf.Max(half / t, MinFocusDistance);
            return lead;
        }

        internal const float LeadRoomMinAcross = 0.2f;   // her front must cross the view this much
        internal const float LeadRoomShare = 0.30f;      // of the half-width, toward where she faces

        /// <summary>F6: `thirds` composes a frame / view-set subject shot with a head. Null, else
        /// the refusal; on success the shot carries what the fit needs.</summary>
        static JSONNode ResolveThirds(JSONNode args, string mode, bool lookAtGiven, SubjectShot shot,
                                      string facing, bool facingFallback, float facingYaw, float aspect)
        {
            if (!_TruthyOr(args["thirds"], false)) return null;
            if (mode != "frame" && mode != "view-set")
                return Err("bad_request", "thirds composes a fitted shot, so frame or "
                    + "view-set only (mode '" + mode + "')");
            if (lookAtGiven)
                return Err("bad_request", "thirds moves the aim, so it cannot take a lookAt; "
                    + "drop lookAt");
            // Review I1: the composition is solved for the FITTED frame; a fixed distance renders
            // another one, where the head would no longer sit on the third.
            if (Given(args, "distance"))
                return Err("bad_request", "thirds composes the fitted frame, and 'distance' "
                    + "replaces the fit; drop one");
            if (shot == null || shot.Group != null || shot.Focus != null)
                return Err("bad_request", "thirds puts ONE subject's head on the upper third; "
                    + "pass 'subject' with a shot (not keyPoints, a group, controller or bodyPart)");
            if (!shot.HasHead)
                return Err("bad_request", "thirds puts the head on the upper third, and '"
                    + shot.Subject.uid + "' has no 'head' body part");
            shot.Thirds = true;
            shot.Aspect = Finite(aspect) && aspect > 0.01f ? aspect : 1f;
            if (facing == "subject" && !facingFallback)
            {
                float y = facingYaw * Mathf.Deg2Rad;
                shot.HasLeadFront = true;
                shot.LeadFront = new Vector3(Mathf.Sin(y), 0f, Mathf.Cos(y));
            }
            return null;
        }

        // Say what a subject shot framed.
        static void ReportSubject(JSONClass rep, SubjectShot s, Atom subject)
        {
            if (s == null)
            {
                // keyPoints given: the subject only joined the occlusion skip, but it is the subject.
                if (subject != null) rep["subject"] = subject.uid;
                return;
            }
            if (s.Group != null)
            {
                var framed = new JSONArray();
                for (int i = 0; i < s.Group.Count; i++) framed.Add(new JSONData(s.Group[i].uid));
                rep["framedSubjects"] = framed;
            }
            else rep["subject"] = s.Subject.uid;
            rep["subjectScale"].AsFloat = s.Scale;
            if (s.Focus != null)
            {
                rep["focus"] = s.Focus;
                if (s.FocusFrom != null) rep["focusFrom"] = s.FocusFrom;
                if (!string.IsNullOrEmpty(s.FocusBody)) rep["focusBody"] = s.FocusBody;
            }
            else
            {
                rep["shot"] = s.Shot;
                rep["shotParts"] = s.ShotParts;
            }
            rep["headroomM"].AsFloat = s.HeadroomM;
        }
    }
}
