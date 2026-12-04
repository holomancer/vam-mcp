// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp P6-07: MARKERS and the PIXEL PROBE -- two small instruments for "which point" and "what
// colour", each answering a failure class already paid for in live work.
//
// MARKERS. The worst measurement errors so far were LANDMARK errors: two plugins' idea of the same
// orifice 5.8 cm and 9.5 cm apart, each reported with confidence. A marker drawn ON TOP of everything
// at the point a tool is actually using makes WHICH point visible in a screenshot. Rules:
//   * NO COLLIDER, ever -- a marker must not be able to shove a body. CreatePrimitive adds one and it
//     is destroyed IMMEDIATELY, before any physics step could see it.
//   * "on top" is REPORTED, not assumed: the ZTest-capable shader may not be in VaM's player build,
//     and a marker hidden inside a body would answer the landmark question wrongly while looking fine.
//   * markers do not outlive their use: a TTL (default 120 s), `clear`, or the plugin unloading.
//   * all-or-nothing: if any point fails to resolve, NOTHING is created.
//
// THE PIXEL PROBE answers "is the skin black / is it lit" without a whole image: colours at given
// screen points, read from the FINISHED frame (end of frame, like a screenshot). A point off screen
// is reported as such and never as a colour.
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
        const float DefaultMarkerSize = 0.02f;
        const float DefaultMarkerTtl = 120f;
        const float MaxMarkerTtl = 600f;
        const int MaxMarkers = 64;
        const int MaxProbePoints = 32;
        // CompareFunction.Always, and a render queue after transparent geometry (Overlay).
        const int ZTestAlways = 8;
        const int OverlayQueue = 4000;

        sealed class Marker
        {
            public string Id;
            public GameObject Go;
            public Rigidbody Follow;
            //: The atom Follow belongs to; null for a world point.
            public Atom Owner;
            public float ExpiresAt;
        }

        readonly List<Marker> _markers = new List<Marker>();
        int _markerSeq;
        bool _markerLoopRunning;

        /// <summary>A probe/marker point on the WIRE: a world [x,y,z] list (published to agents
        /// as {x,y,z}; the hub converts, P7-13), or {atom, bodyPart}.</summary>
        bool ResolvePoint(JSONNode p, out Vector3 world, out Rigidbody body, out JSONNode error)
        {
            world = new Vector3();
            body = null;
            error = null;
            JSONNode w = p["world"];
            if (w != null && w.Count == 3)
            {
                world = new Vector3(w[0].AsFloat, w[1].AsFloat, w[2].AsFloat);
                return true;
            }
            string uid = p["atom"].Value, part = p["bodyPart"].Value;
            if (!string.IsNullOrEmpty(uid) && !string.IsNullOrEmpty(part))
            {
                Atom atom = SuperController.singleton.GetAtomByUid(uid);
                if (atom == null)
                {
                    error = Err("not_found", "atom not found: " + uid);
                    return false;
                }
                body = FindBodyPart(atom, part);
                if (body == null)
                {
                    error = Err("item_missing",
                        "no body part '" + part + "' on " + uid
                        + ". Use list_body_parts to see the real names.");
                    return false;
                }
                world = body.position;
                return true;
            }
            error = Err("bad_request",
                "each point is a world position {world:{x,y,z}} (a 3-number list on the wire), "
                + "or 'atom' + 'bodyPart'.");
            return false;
        }

        static JSONArray Vec(Vector3 v)
        {
            var a = new JSONArray();
            a.Add(FloatNode(v.x));
            a.Add(FloatNode(v.y));
            a.Add(FloatNode(v.z));
            return a;
        }

        // --- markers -------------------------------------------------------------------------

        JSONNode MarkersOp(JSONNode args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string action = args["mode"].Value;
            // 'ids' (Task 13 follow-up and its review): SUPPLIED means it is a real list, or the
            // call is refused -- a malformed one used to fall through to clear-all. A missing key is
            // SimpleJSON's lazy creator, which Supplied() tells apart.
            JSONNode idsNode = args["ids"];
            bool idsGiven = Supplied(idsNode);
            if (action == "clear")
            {
                var c = new JSONClass();
                if (!idsGiven)
                {
                    int n = _markers.Count;
                    ClearMarkers();
                    c["cleared"].AsInt = n;
                    c["remaining"] = new JSONArray();
                    c["unknown"] = new JSONArray();
                    c["gone"] = new JSONArray();
                    return Ok(c);
                }
                JSONArray ids = idsNode as JSONArray;
                if (ids == null)
                    return Err("bad_request", "'ids' is a list of marker ids (from add).");
                if (ids.Count > MaxMarkers)
                    return Err("bad_request", "at most " + MaxMarkers + " ids at once.");
                var wanted = new HashSet<string>();
                for (int i = 0; i < ids.Count; i++) wanted.Add(ids[i].Value);
                int cleared = 0;
                var found = new HashSet<string>();
                for (int i = _markers.Count - 1; i >= 0; i--)
                {
                    Marker m = _markers[i];
                    if (!wanted.Contains(m.Id)) continue;
                    if (m.Go != null) UnityEngine.Object.Destroy(m.Go);
                    _markers.RemoveAt(i);
                    found.Add(m.Id);
                    cleared++;
                }
                // Expiry is reaped by the marker loop after Update; this reply must not wait for it.
                float at = Time.realtimeSinceStartup;
                var remaining = new JSONArray();
                for (int i = 0; i < _markers.Count; i++)
                    if (at < _markers[i].ExpiresAt) remaining.Add(_markers[i].Id);
                // An id this bridge issued that is no longer up (expired, or cleared earlier) is
                // GONE; one it never issued is UNKNOWN -- a check clearing its own marker after its
                // ttl must not read as a mistake.
                var gone = new JSONArray();
                var unknown = new JSONArray();
                foreach (string id in wanted)
                {
                    if (found.Contains(id)) continue;
                    if (IssuedMarkerId(id)) gone.Add(id); else unknown.Add(id);
                }
                c["cleared"].AsInt = cleared;
                c["remaining"] = remaining;
                c["gone"] = gone;
                c["unknown"] = unknown;
                return Ok(c);
            }
            if (idsGiven)
                return Err("bad_request", "'ids' is only for mode 'clear'.");
            if (action != "add")
                return Err("bad_request", "'mode' is 'add' or 'clear'.");

            JSONNode pts = args["points"];
            if (pts == null || pts.Count == 0)
                return Err("bad_request", "'points' is required (at least one).");
            if (_markers.Count + pts.Count > MaxMarkers)
                return Err("bad_request", "at most " + MaxMarkers + " at once; clear first.");

            // RESOLVE EVERY POINT FIRST: one bad point creates nothing, so a caller never has to
            // work out which half of a request actually happened.
            var worlds = new List<Vector3>();
            var bodies = new List<Rigidbody>();
            var owners = new List<Atom>();
            for (int i = 0; i < pts.Count; i++)
            {
                Vector3 w;
                Rigidbody b;
                JSONNode error;
                if (!ResolvePoint(pts[i], out w, out b, out error)) return error;
                worlds.Add(w);
                bodies.Add(b);
                owners.Add(b != null ? SuperController.singleton.GetAtomByUid(pts[i]["atom"].Value) : null);
            }

            float size = args["size"] != null && args["size"].Value != ""
                ? args["size"].AsFloat : DefaultMarkerSize;
            if (size <= 0f || size > 1f) size = DefaultMarkerSize;
            float ttl = args["ttl"] != null && args["ttl"].Value != ""
                ? args["ttl"].AsFloat : DefaultMarkerTtl;
            if (ttl <= 0f) ttl = DefaultMarkerTtl;
            if (ttl > MaxMarkerTtl) ttl = MaxMarkerTtl;
            Color color = ParseMarkerColor(args["color"].Value);

            bool onTop;
            Shader shader = MarkerShader(out onTop);
            var made = new JSONArray();
            float now = Time.realtimeSinceStartup;
            for (int i = 0; i < worlds.Count; i++)
            {
                GameObject go = GameObject.CreatePrimitive(PrimitiveType.Sphere);
                // BEFORE anything else: a marker must never be able to touch physics.
                Collider col = go.GetComponent<Collider>();
                if (col != null) UnityEngine.Object.DestroyImmediate(col);
                go.name = "vam_mcp_marker";
                go.transform.localScale = new Vector3(size, size, size);
                go.transform.position = worlds[i];
                Renderer r = go.GetComponent<Renderer>();
                if (r != null && shader != null)
                {
                    var mat = new Material(shader);
                    mat.SetColor("_Color", color);
                    if (onTop)
                    {
                        mat.SetInt("_ZTest", ZTestAlways);
                        mat.SetInt("_ZWrite", 0);
                    }
                    mat.renderQueue = OverlayQueue;
                    r.material = mat;
                }
                var m = new Marker
                {
                    Id = "m" + (++_markerSeq),
                    Go = go,
                    Follow = bodies[i],
                    Owner = owners[i],
                    ExpiresAt = now + ttl,
                };
                _markers.Add(m);
                var entry = new JSONClass();
                entry["id"] = m.Id;
                entry["position"] = Vec(worlds[i]);
                if (m.Follow != null) entry["follows"] = m.Follow.name ?? "";
                made.Add(entry);
            }
            if (!_markerLoopRunning)
            {
                _markerLoopRunning = true;
                try { StartCoroutine(MarkerLoop()); }
                catch (Exception e)
                {
                    _markerLoopRunning = false;
                    Logger.LogError("[vam-mcp] marker loop failed to start: " + e.Message);
                }
            }

            var content = new JSONClass();
            content["markers"] = made;
            content["drawsOnTop"].AsBool = onTop;
            content["ttl"] = FloatNode(ttl);
            if (!onTop)
                content["warning"] =
                    "The always-on-top shader is not available in this build, so markers can be "
                    + "HIDDEN inside a body. A marker you cannot see is not evidence of anything.";
            return Ok(content);
        }

        static Shader MarkerShader(out bool onTop)
        {
            Shader s = Shader.Find("Hidden/Internal-Colored");
            if (s != null) { onTop = true; return s; }
            onTop = false;
            return Shader.Find("Unlit/Color");
        }

        static Color ParseMarkerColor(string raw)
        {
            // Default: saturated magenta, which no skin, hair or common set dressing is.
            var c = new Color { r = 1f, g = 0f, b = 1f, a = 1f };
            if (string.IsNullOrEmpty(raw) || raw.Length != 7 || raw[0] != '#') return c;
            try
            {
                c.r = Convert.ToInt32(raw.Substring(1, 2), 16) / 255f;
                c.g = Convert.ToInt32(raw.Substring(3, 2), 16) / 255f;
                c.b = Convert.ToInt32(raw.Substring(5, 2), 16) / 255f;
            }
            catch (Exception) { }
            return c;
        }

        /// <summary>Follows body parts and expires markers; ends when none are left.</summary>
        IEnumerator MarkerLoop()
        {
            try
            {
                while (_markers.Count > 0)
                {
                    float now = Time.realtimeSinceStartup;
                    for (int i = _markers.Count - 1; i >= 0; i--)
                    {
                        Marker m = _markers[i];
                        if (now >= m.ExpiresAt)
                        {
                            UnityEngine.Object.Destroy(m.Go);
                            _markers.RemoveAt(i);
                            continue;
                        }
                        if (m.Follow != null) m.Go.transform.position = m.Follow.position;
                    }
                    yield return null;
                }
            }
            finally
            {
                _markerLoopRunning = false;
            }
        }

        /// <summary>Was `id` one this bridge handed out ("m" + a number up to the last issued)?</summary>
        bool IssuedMarkerId(string id)
        {
            if (string.IsNullOrEmpty(id) || id.Length < 2 || id[0] != 'm') return false;
            int n;
            if (!int.TryParse(id.Substring(1), System.Globalization.NumberStyles.None,
                    System.Globalization.CultureInfo.InvariantCulture, out n)) return false;
            return n >= 1 && n <= _markerSeq;
        }

        /// <summary>The atom left the scene (final review 2026-11-18). VaM pools a removed Person,
        /// so its body parts live on: a marker following one would keep tracking an atom that is
        /// gone.</summary>
        void DropMarkersOf(Atom atom)
        {
            for (int i = _markers.Count - 1; i >= 0; i--)
            {
                if (!ReferenceEquals(_markers[i].Owner, atom)) continue;
                if (_markers[i].Go != null) UnityEngine.Object.Destroy(_markers[i].Go);
                _markers.RemoveAt(i);
            }
        }

        void ClearMarkers()
        {
            for (int i = 0; i < _markers.Count; i++)
                if (_markers[i].Go != null) UnityEngine.Object.Destroy(_markers[i].Go);
            _markers.Clear();
        }

        // --- pixel probe ---------------------------------------------------------------------

        JSONNode PixelProbeOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            JSONNode pts = args["points"];
            if (pts == null || pts.Count == 0)
                return Err("bad_request", "'points' is required (at least one).");
            if (pts.Count > MaxProbePoints)
                return Err("bad_request", "at most " + MaxProbePoints + " points.");

            // Resolve now (precise errors in the same frame); read later, at end of frame.
            var probes = new List<ProbePoint>();
            for (int i = 0; i < pts.Count; i++)
            {
                JSONNode p = pts[i];
                var pp = new ProbePoint { Input = p };
                if (p["u"] != null && p["u"].Value != "")
                {
                    pp.Uv = true;
                    pp.U = p["u"].AsFloat;
                    pp.V = p["v"].AsFloat;
                }
                else
                {
                    Vector3 w;
                    Rigidbody b;
                    JSONNode error;
                    if (!ResolvePoint(p, out w, out b, out error)) return error;
                    pp.World = w;
                }
                probes.Add(pp);
            }

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            Coroutine started = null;
            try { started = StartCoroutine(ProbeCo(reply, probes)); }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] pixel_probe coroutine failed to start: " + e.Message);
            }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        sealed class ProbePoint
        {
            public JSONNode Input;
            public bool Uv;
            public float U, V;
            public Vector3 World;
        }

        IEnumerator ProbeCo(AsyncReply reply, List<ProbePoint> probes)
        {
            Texture2D px = null;
            try
            {
                // The finished frame, as a screenshot sees it.
                yield return new WaitForEndOfFrame();
                int sw = Screen.width, sh = Screen.height;
                Camera cam = SuperController.singleton.MonitorCenterCamera;
                var results = new JSONArray();
                px = new Texture2D(1, 1, TextureFormat.RGB24, false);
                for (int i = 0; i < probes.Count; i++)
                {
                    ProbePoint p = probes[i];
                    var r = new JSONClass();
                    r["input"] = p.Input;
                    float u = p.U, v = p.V;
                    bool onScreen = p.Uv;
                    if (!p.Uv)
                    {
                        if (cam == null)
                        {
                            r["onScreen"].AsBool = false;
                            r["reason"] = "no view camera to project through";
                            results.Add(r);
                            continue;
                        }
                        Vector3 vp = cam.WorldToViewportPoint(p.World);
                        u = vp.x;
                        v = vp.y;
                        onScreen = vp.z > 0f;
                        if (!onScreen) r["reason"] = "behind the camera";
                    }
                    if (onScreen && (u < 0f || u > 1f || v < 0f || v > 1f))
                    {
                        onScreen = false;
                        r["reason"] = "outside the frame";
                    }
                    r["onScreen"].AsBool = onScreen;
                    if (!onScreen)
                    {
                        results.Add(r);
                        continue;   // NEVER a colour for a point that is not on screen
                    }
                    int x = Mathf.Min(sw - 1, Mathf.Max(0, (int)(u * sw)));
                    int y = Mathf.Min(sh - 1, Mathf.Max(0, (int)(v * sh)));
                    RenderTexture.active = null;
                    px.ReadPixels(new Rect(x, y, 1, 1), 0, 0, false);
                    px.Apply();
                    Color c = px.GetPixel(0, 0);
                    var xy = new JSONArray();
                    xy.Add(new JSONData(x));
                    xy.Add(new JSONData(y));
                    r["px"] = xy;
                    var rgb = new JSONArray();
                    rgb.Add(FloatNode(c.r));
                    rgb.Add(FloatNode(c.g));
                    rgb.Add(FloatNode(c.b));
                    r["rgb"] = rgb;
                    r["luminance"] = FloatNode(c.r * 0.299f + c.g * 0.587f + c.b * 0.114f);
                    results.Add(r);
                }
                var content = new JSONClass();
                content["points"] = results;
                content["frame"].AsInt = Time.frameCount;
                reply.Send(Ok(content));
            }
            finally
            {
                if (px != null) UnityEngine.Object.Destroy(px);
                reply.Send(Err("internal", "ended without producing a result"));
            }
        }
    }
}
