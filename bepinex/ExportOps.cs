// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// G-035 (spec docs/superpowers/specs/2026-11-28-person-export-design.md): export_person -- write a
// Person's finished body (morphed rest + posed this frame), skin weights, bones, worn clothing,
// linked props, textures and expression shapes under Saves/vam_mcp/exports/<name>/, in the files
// the prototype wrote (vam-scene-builder/bepinex/ExportOps.cs) and FairyTouch's vam_load.py reads.
//
// The scene is left as it was found. Every morph the export changes (the rest zeroing, each shape)
// and every face param it holds is recorded BEFORE it is set; the first sight of a morph is its
// ORIGINAL. Changes are put back newest first, and then -- a frame later, so a plugin or an
// animation that re-drives a value shows -- every touched morph and face param is compared with its
// original and any that did not go back is reported in notHeld (lessons E-09, E-10) -- or, when VaM
// itself writes that morph every frame (soft-body, bone-angle, eyelid or formula drivers), in
// `driven`, with the driver named (G-041: those lines are expected and buried the real one). A `finally`
// repeats the restore on any early end. The deadline, the hub link and the atom's identity are
// checked after EVERY frame the export waits, so a long export cannot outlive its caller (E-21).
//
// Main thread: morph changes, VaM's own snapshot (doSnap for 4 frames, E-01), copies of what VaM
// holds. Writer thread (ExportWorker): formatting and file writes, PNG encoding. Textures are read
// one per frame, after the morphs are restored, with one texture's pixels in flight at a time. One
// texture, wrap or prop renderer that fails is listed and the rest is still written (G-32); a core
// file that fails ends the export.
//
// The folder is built as <name>.partial and renamed to <name> only when everything is written, so
// only a complete export carries its name; an existing <name> is refused (never overwritten). The
// next export waits until the previous one's writer thread has finished (one at a time).
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        internal const string ExportDir = "Saves/vam_mcp/exports";
        internal const string PartialSuffix = ".partial";
        const float ExportDefaultBudgetSec = 120f;
        const float ExportMinBudgetSec = 10f;
        const float ExportMaxBudgetSec = 160f;
        const int ExportZeroSettleFrames = 6;     // the prototype's measured settle after zeroing
        const int ExportShapeFrames = 4;           // per shape: after setting, and after putting back
        const float ExportRestMinSq = 1e-12f;      // i/d: any vertex that moved at all (1 micron)
        const float ExportPosedMinSq = 1e-8f;      // pi/pd: >= 0.1 mm, below is snap-to-snap jitter
        const float ExportHeldTolerance = 1e-5f;
        const int ExportReportCap = 50;
        const int ExportMaxZero = 512, ExportMaxShapes = 128, ExportMaxShapeMorphs = 64, ExportMaxProps = 32;

        static readonly string[] ExportTexProps =
            { "_MainTex", "_DiffuseTex", "_Diffuse", "_AlbedoTex", "_BaseMap", "_Tex" };

        /// <summary>VaM's own face animation, held for the export when stillFace is on: the three
        /// params FairyTouch's live recapture recipe turns off (posing facts;
        /// DAZMeshEyelidControl.Init literals). The gaze is NOT held: that recipe keeps the eyes
        /// and the eyelid-follow on with a fixed camera ("agree to 0.02 mm"), and setting
        /// Eyes.lookMode None or eyelidLookMorphsEnabled false would change the captured face
        /// against it. The camera pose goes in export.json instead, so a recapture can put it
        /// back.</summary>
        static readonly string[][] ExportFaceHolds =
        {
            new[] { "AutoExpressions", "enabled" },
            new[] { "AutoJawMouthMorph", "enabled" },
            new[] { "EyelidControl", "blinkEnabled" },
        };

        bool _exportBusy;
        //: The last export's writer. An export that ended early cancels its writer, but the job
        //: running then finishes on its own thread; the next export waits for it (review I3), or
        //: its Prepare would delete the .partial folder that job is still writing into.
        ExportWorker _lastExportWorker;

        /// <summary>Test seam: the export's writer. Production: a real thread.</summary>
        internal virtual ExportWorker NewExportWorker() { return new ExportWorker(); }

        /// <summary>Test seam: does DeflateStream round-trip here? (PngWriter.SelfTest)</summary>
        internal virtual bool ExportDeflateWorks(out string why) { return PngWriter.SelfTest(out why); }

        sealed class FaceHold
        {
            public string Storable, Param, Before, Why;
            public JSONStorableBool Bool;
            public bool Held;
        }

        sealed class ZeroedMorph
        {
            public string Uid, Name, Why;
            public float Before;
        }

        sealed class ClothingEntry
        {
            public string Item, Wrap, File, Via, Skipped;
            public int Verts;
        }

        sealed class PropEntry
        {
            public string Atom, Why;
            public readonly List<string> Files = new List<string>();
            public readonly List<string> Skipped = new List<string>();
        }

        sealed class TextureEntry
        {
            public string File, Source;
            public int Width, Height;
            public long Bytes;
        }

        sealed class ExportRun
        {
            public Atom Atom;
            public string Uid;
            public int Removals;
            public DAZCharacterSelector Dcs;
            public DAZCharacterRun Run;
            public string Rel, Full, Partial, Name;
            public float Deadline;
            public float Started;
            public ExportWorker Worker;
            public bool Rest, LinkedProps, Textures, StillFace;
            public JSONNode Zero, Shapes, Props;

            // Restore discipline (E-09/E-10): one entry per change, pushed BEFORE the change; the
            // first sight of each morph is its original, kept until the final verify.
            public readonly List<KeyValuePair<DAZMorph, float>> Restore = new List<KeyValuePair<DAZMorph, float>>();
            public readonly List<KeyValuePair<DAZMorph, float>> Originals = new List<KeyValuePair<DAZMorph, float>>();
            public readonly List<FaceHold> Face = new List<FaceHold>();
            public int ZeroEntries;
            public bool Restored, Verified, FaceRestored, FaceVerified;

            public string Phase = "start";
            public string AbortReason, AbortCategory;

            public readonly List<string> Unresolved = new List<string>();
            public readonly List<string> NotHeld = new List<string>();
            // G-041: the morphs VaM itself writes every frame, with why (null: the scan failed or
            // has not run, and every check failure stays in NotHeld), and the check lines on them.
            public Dictionary<DAZMorph, List<string>> Drivers;
            public readonly HashSet<DAZMorph> Asked = new HashSet<DAZMorph>();   // named in the zero list
            public int VamDrivenComponent, VamDrivenEyelid, VamDrivenFormula;
            public int VamDriven = -1;
            public string DriverScan = "not run";
            public string DriverScanError;
            public readonly List<string> Driven = new List<string>();
            public readonly List<string> Log = new List<string>();
            public readonly List<ZeroedMorph> Zeroed = new List<ZeroedMorph>();
            public readonly List<ClothingEntry> Clothing = new List<ClothingEntry>();
            public readonly List<PropEntry> PropsReport = new List<PropEntry>();
            public readonly List<string> FailedShapes = new List<string>();
            public readonly List<string> FailedTextures = new List<string>();
            public readonly List<KeyValuePair<string, long>> Files = new List<KeyValuePair<string, long>>();
            public readonly object FilesLock = new object();
            public readonly List<TextureEntry> TextureReport = new List<TextureEntry>();
            public readonly object TextureLock = new object();

            public readonly Dictionary<Texture, string> TexNames = new Dictionary<Texture, string>();
            public readonly HashSet<string> TexUsed = new HashSet<string>();
            public readonly List<Texture> TexOrder = new List<Texture>();
            public readonly HashSet<string> PartNames = new HashSet<string>();
            public readonly HashSet<string> NoTexLogged = new HashSet<string>();

            public Vector3[] Rest0, Posed0, Normals0;
            public int NUV, NBase, UvMissing, Submeshes, Bones, WeightNodes, ShapesWritten;
            public float BoneMaxOffset, Jitter = -1f, Scale = -1f;
            public string WeightSource, Encoder;
            public bool PhysicsFrozen, HasCamera;
            public Vector3 CameraPos;
            public Quaternion CameraRot;
            public double LongestStepMs;
            public long HeapBefore = -1, HeapAfter = -1;
        }

        JSONNode ExportPersonOp(JSONNode args, string requestId)
        {
            var sc = SuperController.singleton;
            if (sc == null) return Err("indeterminate", "SuperController not ready");
            string uid = args["atom"].Value;
            Atom atom = string.IsNullOrEmpty(uid) ? null : sc.GetAtomByUid(uid);
            if (atom == null) return Err("not_found", "atom not found: " + uid);
            var dcs = atom.GetStorableByID("geometry") as DAZCharacterSelector;
            DAZCharacterRun run = atom.GetComponentInChildren<DAZCharacterRun>();
            if (dcs == null || run == null || run.skin == null)
                return Err("not_found", "'" + uid + "' has no skinned character (it is not a Person).");

            string rel = args["path"].Value;
            string full = string.IsNullOrEmpty(rel) ? null : ResolveUnderSaves(rel);
            string root = ResolveUnderSaves(ExportDir + "/x");
            root = root == null ? null : Path.GetDirectoryName(root) + Path.DirectorySeparatorChar;
            string leaf = full != null && root != null
                          && full.StartsWith(root, StringComparison.OrdinalIgnoreCase)
                ? full.Substring(root.Length) : null;
            if (leaf == null || !ExportNameOk(leaf))
                return Err("permission_denied", "an export is written by the hub to "
                           + ExportDir + "/<name>, <name> 1-64 of A-Z a-z 0-9 _ - . (was '" + rel + "')");
            if (Directory.Exists(full) || File.Exists(full))
                return Err("precondition_failed", "'" + ExportDir + "/" + leaf + "' already "
                           + "exists and an export never overwrites. Choose another name, or delete that folder.");

            JSONNode zero = args["zero"], shapes = args["shapes"], props = args["props"];
            string bad = ExportArgsError(zero, shapes, props);
            if (bad != null) return Err("bad_request", bad);
            // After the refusals a retry cannot change (review round 2, M1): a name that exists is
            // precondition_failed even while the last export's writer finishes.
            if (_exportBusy || (_lastExportWorker != null && _lastExportWorker.Busy))
                return Err("queue_full", "an export (or the writing of the last one) is "
                           + "still running; retry when it ends");

            float budget = ExportDefaultBudgetSec;
            if (args["timeout"] != null && args["timeout"].Value != "")
                budget = Mathf.Clamp(args["timeout"].AsFloat, ExportMinBudgetSec, ExportMaxBudgetSec);

            var r = new ExportRun
            {
                Atom = atom, Uid = uid, Removals = RemovalsOf(atom), Dcs = dcs, Run = run,
                // Built from the checked leaf, never echoed from the caller's text.
                Rel = ExportDir + "/" + leaf, Full = full, Partial = full + PartialSuffix, Name = leaf,
                Started = Time.realtimeSinceStartup,
                Rest = _Truthy(args["rest"]), LinkedProps = _TruthyOr(args["linkedProps"], true),
                Textures = _TruthyOr(args["textures"], true), StillFace = _TruthyOr(args["stillFace"], true),
                Zero = zero, Shapes = shapes, Props = props,
            };
            r.Deadline = r.Started + budget;

            var reply = new AsyncReply(this, requestId);
            _pendingReplies.Add(reply);
            _exportBusy = true;
            Coroutine started = null;
            try { started = StartCoroutine(ExportPersonCo(reply, r)); }
            catch (Exception e) { Logger.LogError("[vam-mcp] export_person failed to start: " + e); }
            if (started == null && !reply.Sent)
            {
                _pendingReplies.Remove(reply);
                _exportBusy = false;
                return Err("internal", "could not be started (plugin host inactive)");
            }
            return AsyncPending;
        }

        /// <summary>1-64 of A-Z a-z 0-9 _ - ., starting with a letter or digit, ending with neither
        /// '.' (Windows strips it, so the folder would not be the name) nor ".partial" (the hub
        /// enforces the same; this side does not trust that it ran). DOS device names are refused
        /// by ResolveUnderSaves before this runs.</summary>
        internal static bool ExportNameOk(string name)
        {
            if (string.IsNullOrEmpty(name) || name.Length > 64) return false;
            char first = name[0];
            if (!((first >= 'a' && first <= 'z') || (first >= 'A' && first <= 'Z') || (first >= '0' && first <= '9')))
                return false;
            for (int i = 0; i < name.Length; i++)
            {
                char c = name[i];
                bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')
                          || c == '_' || c == '-' || c == '.';
                if (!ok) return false;
            }
            return name[name.Length - 1] != '.' && !name.EndsWith(PartialSuffix, StringComparison.OrdinalIgnoreCase);
        }

        /// <summary>Was the argument sent at all? SimpleJSON answers a missing key with a lazy node
        /// whose Value is "", and a list or an object also has Value "": test the shape.</summary>
        static bool ExportPresent(JSONNode n)
        {
            return n is JSONClass || n is JSONArray || (n != null && n.Value != "");
        }

        static string ExportArgsError(JSONNode zero, JSONNode shapes, JSONNode props)
        {
            if (ExportPresent(zero))
            {
                if (!(zero is JSONArray)) return "'zero' must be a list of morph names or uids";
                if (zero.Count > ExportMaxZero) return "'zero' lists more than " + ExportMaxZero + " morphs";
            }
            if (ExportPresent(props))
            {
                if (!(props is JSONArray)) return "'props' must be a list of atom uids";
                if (props.Count > ExportMaxProps) return "'props' lists more than " + ExportMaxProps + " atoms";
            }
            if (ExportPresent(shapes))
            {
                var obj = shapes as JSONClass;
                if (obj == null) return "'shapes' must be {shape: {morph: value}}";
                if (obj.Count > ExportMaxShapes) return "'shapes' has more than " + ExportMaxShapes + " shapes";
                foreach (KeyValuePair<string, JSONNode> kv in obj)
                {
                    var m = kv.Value as JSONClass;
                    if (m == null || m.Count == 0) return "shape '" + kv.Key + "' must be {morph: value, ...}";
                    if (m.Count > ExportMaxShapeMorphs)
                        return "shape '" + kv.Key + "' sets more than " + ExportMaxShapeMorphs + " morphs";
                    foreach (KeyValuePair<string, JSONNode> mv in m)
                    {
                        float f;
                        if (!float.TryParse(mv.Value.Value, System.Globalization.NumberStyles.Float,
                                            System.Globalization.CultureInfo.InvariantCulture, out f)
                            || float.IsNaN(f) || float.IsInfinity(f))
                            return "shape '" + kv.Key + "': '" + mv.Key + "' needs a number";
                    }
                }
            }
            return null;
        }

        // --- the coroutine ----------------------------------------------------------------------

        /// <summary>Must the export stop now (deadline, link, atom)? Records why.</summary>
        bool ExportStop(ExportRun r)
        {
            if (r.AbortReason != null) return true;
            var sc = SuperController.singleton;
            if (Time.realtimeSinceStartup > r.Deadline)
            { r.AbortReason = "timeout"; r.AbortCategory = "timeout"; }
            else if (!HubConnected())
            { r.AbortReason = "link-lost"; r.AbortCategory = "vam_not_connected"; }
            else if (r.Atom == null || sc == null || !ReferenceEquals(sc.GetAtomByUid(r.Uid), r.Atom)
                     || RemovalsOf(r.Atom) != r.Removals)
            { r.AbortReason = "atom-gone"; r.AbortCategory = "indeterminate"; }
            return r.AbortReason != null;
        }

        static void ExportFail(ExportRun r, string category, string why)
        {
            if (r.AbortReason != null) return;
            r.AbortReason = why;
            r.AbortCategory = category;
        }

        /// <summary>Run one synchronous step, timing it (the "never block the frame" instrument).
        /// Returns the exception's text, or null.</summary>
        string ExportTry(ExportRun r, string what, Action step)
        {
            var sw = Stopwatch.StartNew();
            string error = null;
            try { step(); }
            catch (Exception e)
            {
                Logger.LogError("[vam-mcp] export_person " + what + ": " + e);
                error = e.GetType().Name + ": " + e.Message;
            }
            double ms = sw.Elapsed.TotalMilliseconds;
            if (ms > r.LongestStepMs) r.LongestStepMs = ms;
            return error;
        }

        /// <summary>A step whose failure ends the export, with the step named.</summary>
        bool ExportStep(ExportRun r, string what, Action step)
        {
            string error = ExportTry(r, what, step);
            if (error != null) ExportFail(r, "internal", what + ": " + error);
            return r.AbortReason == null;
        }

        IEnumerator ExportPersonCo(AsyncReply reply, ExportRun r)
        {
            try
            {
                r.Worker = NewExportWorker();
                _lastExportWorker = r.Worker;
                r.Phase = "prepare";
                if (!ExportStep(r, "prepare", () => ExportPrepare(r))) yield break;

                // 1. Hold the face, zero the rest + listed morphs (each recorded once, first sight).
                r.Phase = "zero";
                if (!ExportStep(r, "zero", () => ExportZero(r))) yield break;
                for (int f = 0; f < ExportZeroSettleFrames; f++) { yield return null; if (ExportStop(r)) yield break; }
                if (!ExportStep(r, "zero check", () => { ExportScanComponents(r); ExportCheckHeld(r, 0, r.Restore.Count, "zero"); })) yield break;

                // 2. Baseline: two snaps; A is exported, A vs B is the noise floor.
                r.Phase = "snapshot";
                Vector3[] restA = null, posedA = null, nrmA = null, posedB = null;
                bool snapped = false;
                r.Run.doSnap = true;
                for (int f = 0; f < SnapFrames; f++) { yield return null; if (ExportStop(r)) yield break; }
                r.Run.doSnap = false;
                if (!ExportStep(r, "snapshot", () => snapped = ExportTakeSnap(r, true, true, out restA, out posedA, out nrmA))) yield break;
                if (!snapped) yield break;
                r.Run.doSnap = true;
                for (int f = 0; f < SnapFrames; f++) { yield return null; if (ExportStop(r)) yield break; }
                r.Run.doSnap = false;
                Vector3[] unused1, unused2;
                if (!ExportStep(r, "snapshot", () => snapped = ExportTakeSnap(r, true, false, out unused1, out posedB, out unused2))) yield break;
                if (!snapped) yield break;
                r.Rest0 = restA; r.Posed0 = posedA; r.Normals0 = nrmA;
                r.Jitter = MaxDelta(posedA, posedB);

                // 3. Gather plain copies and queue the files.
                r.Phase = "gather";
                if (!ExportStep(r, "body", () => ExportBodyFiles(r))) yield break;
                yield return null; if (ExportStop(r)) yield break;
                if (!ExportStep(r, "clothing", () => ExportClothing(r))) yield break;
                yield return null; if (ExportStop(r)) yield break;
                if (!ExportStep(r, "props", () => ExportProps(r))) yield break;

                // 4. Shapes: set, snap, store both deltas, put back.
                r.Phase = "shapes";
                var shapes = new List<ExportShape>();
                var shapeObj = r.Shapes as JSONClass;
                if (shapeObj != null)
                    foreach (KeyValuePair<string, JSONNode> kv in shapeObj)
                    {
                        int from = r.Restore.Count;
                        string shapeName = kv.Key;
                        JSONClass morphs = kv.Value as JSONClass;
                        if (!ExportStep(r, "shape " + shapeName, () => ExportApplyShape(r, shapeName, morphs))) yield break;
                        for (int f = 0; f < ExportShapeFrames; f++) { yield return null; if (ExportStop(r)) yield break; }
                        if (!ExportStep(r, "shape " + shapeName, () => ExportCheckApplied(r, shapeName, morphs, from))) yield break;
                        r.Run.doSnap = true;
                        for (int f = 0; f < SnapFrames; f++) { yield return null; if (ExportStop(r)) yield break; }
                        r.Run.doSnap = false;
                        Vector3[] sRest = null, sPosed = null, sN;
                        bool ok = false;
                        if (!ExportStep(r, "shape " + shapeName, () => ok = ExportTakeSnap(r, false, false, out sRest, out sPosed, out sN))) yield break;
                        if (ok)
                        {
                            ExportShape s = null;
                            if (!ExportStep(r, "shape " + shapeName, () => s = ExportShapeDelta(r, shapeName, sRest, sPosed))) yield break;
                            shapes.Add(s);
                        }
                        else r.FailedShapes.Add(shapeName);
                        ExportRestoreTail(r, r.ZeroEntries);
                        for (int f = 0; f < ExportShapeFrames; f++) { yield return null; if (ExportStop(r)) yield break; }
                    }
                r.ShapesWritten = shapes.Count;
                ExportQueue(r, "shapes.json", o => ExportJson.Shapes(o, shapes));

                // 5. Put everything back, then a frame later compare every touched value with its
                // original: a value something re-drove after the restore shows here.
                // The face animators stay HELD through the morph check (review round 2, I1): they
                // drive expression and eyelid morphs the rest zeroing touched, and released first
                // they would read as morphs that "did not go back". Then the face goes back too.
                r.Phase = "restore";
                ExportRestoreMorphs(r);
                yield return null;
                ExportVerifyMorphs(r);
                ExportRestoreFace(r);
                // A frame later too (review round 3): a plugin that turns an animator back off
                // after our restore shows, not only a param that refused the value.
                yield return null;
                ExportVerifyFace(r);
                if (ExportStop(r)) yield break;

                // 6. Textures, read-only for the scene: one per frame, one in flight. One that fails
                // is listed and the rest are still written (G-32).
                r.Phase = "textures";
                r.HeapBefore = GC.GetTotalMemory(false);
                if (r.Textures && r.TexOrder.Count > 0)
                {
                    string why;
                    bool worker = ExportDeflateWorks(out why);
                    r.Encoder = worker ? "worker" : "unity";
                    if (!worker) r.Log.Add("deflate unavailable (" + why + "): textures encoded by Unity on the main thread");
                    for (int t = 0; t < r.TexOrder.Count; t++)
                    {
                        Texture tex = r.TexOrder[t];
                        string name = r.TexNames[tex];
                        string error = ExportTry(r, "texture " + name, () => ExportTexture(r, tex, name, worker));
                        if (error != null) r.FailedTextures.Add("tex/" + name + ".png: " + error);
                        while (r.Worker.Pending > 0) { yield return null; if (ExportStop(r)) yield break; }
                        yield return null;
                        if (ExportStop(r)) yield break;
                    }
                }
                else r.Encoder = r.Textures ? "none" : "skipped";
                r.HeapAfter = GC.GetTotalMemory(false);

                // 7. The manifest last, then the rename that makes the name mean "complete".
                r.Phase = "finish";
                while (r.Worker.Pending > 0) { yield return null; if (ExportStop(r)) yield break; }
                string[] errors = r.Worker.Errors();
                foreach (string e in errors)
                    if (!e.StartsWith("tex/", StringComparison.Ordinal))
                    {
                        ExportFail(r, "internal", "writing " + e);
                        yield break;
                    }
                    else r.FailedTextures.Add(e);
                int known = errors.Length;
                if (!ExportStep(r, "manifest", () => ExportQueueManifest(r))) yield break;
                while (r.Worker.Pending > 0) { yield return null; if (ExportStop(r)) yield break; }
                errors = r.Worker.Errors();
                if (errors.Length > known)
                {
                    ExportFail(r, "internal", "writing " + errors[errors.Length - 1]);
                    yield break;
                }
                // The report BEFORE the rename (review round 2, M2): an error after the rename would
                // point at a .partial folder that is no longer there.
                JSONClass report = null;
                if (!ExportStep(r, "report", () => report = ExportReport(r))) yield break;
                if (!ExportStep(r, "rename", () => Directory.Move(r.Partial, r.Full))) yield break;
                reply.Send(Ok(report));
            }
            finally
            {
                try { r.Run.doSnap = false; } catch (Exception) { }
                try { ExportRestoreMorphs(r); ExportVerifyMorphs(r); }
                catch (Exception e) { Logger.LogError("[vam-mcp] export_person restore: " + e); }
                try { ExportRestoreFace(r); ExportVerifyFace(r); }
                catch (Exception e) { Logger.LogError("[vam-mcp] export_person face restore: " + e); }
                if (r.Worker != null)
                {
                    if (r.AbortReason != null || !reply.Sent) r.Worker.Cancel();
                    r.Worker.Close();
                }
                _exportBusy = false;
                if (!reply.Sent)
                {
                    var c = new JSONClass();
                    c["phase"] = r.Phase;
                    c["reason"] = r.AbortReason ?? "internal";
                    c["partial"] = r.Rel + PartialSuffix;
                    c["restored"] = BoolNode(r.Restored);
                    c["notHeld"] = ExportList(r.NotHeld);
                    c["notHeldCount"].AsInt = r.NotHeld.Count;
                    ExportDrivenReport(r, c);
                    c["unresolved"] = ExportList(r.Unresolved);
                    reply.Send(Err(r.AbortCategory ?? "internal",
                        "stopped in phase '" + r.Phase + "': " + (r.AbortReason ?? "internal error")
                        + ". Every changed morph and face param was put back (notHeld lists any that did "
                        + "not go back; driven, those VaM itself moves every frame); the files written so far are in "
                        + r.Rel + PartialSuffix + ".", c));
                }
            }
        }

        // --- phases -----------------------------------------------------------------------------

        void ExportPrepare(ExportRun r)
        {
            // A stale <name>.partial is ours by construction (only this op writes that name).
            if (Directory.Exists(r.Partial)) Directory.Delete(r.Partial, true);
            Directory.CreateDirectory(Path.Combine(r.Partial, "tex"));
            Directory.CreateDirectory(Path.Combine(r.Partial, "items"));
            Directory.CreateDirectory(Path.Combine(r.Partial, "props"));
            r.PhysicsFrozen = r.Atom.isPhysicsFrozen;
            JSONStorable rs = r.Atom.GetStorableByID("rescaleObject");
            JSONStorableFloat sf = rs == null ? null : rs.GetFloatJSONParam("scale");
            r.Scale = sf == null ? -1f : sf.val;
            var sc = SuperController.singleton;
            Camera cam = sc == null ? null : sc.MonitorCenterCamera;
            if (cam != null)
            {
                r.HasCamera = true;
                r.CameraPos = cam.transform.position;
                r.CameraRot = cam.transform.rotation;
            }
            if (r.StillFace) ExportHoldFace(r);
        }

        void ExportHoldFace(ExportRun r)
        {
            foreach (string[] h in ExportFaceHolds)
            {
                var fh = new FaceHold { Storable = h[0], Param = h[1] };
                r.Face.Add(fh);
                JSONStorable st = r.Atom.GetStorableByID(h[0]);
                if (st == null) { fh.Why = "no storable"; continue; }
                fh.Bool = st.GetBoolJSONParam(h[1]);
                if (fh.Bool == null) { fh.Why = "no bool param"; continue; }
                fh.Before = fh.Bool.val ? "true" : "false";
                fh.Bool.val = false;
                fh.Held = !fh.Bool.val;
                if (!fh.Held) fh.Why = "did not take the value";
            }
        }

        static DAZMorphBank[] ExportBanks(DAZCharacterSelector dcs)
        {
            return new[] { dcs.morphBank1, dcs.morphBank2, dcs.morphBank3, dcs.morphBank1OtherGender };
        }

        /// <summary>One morph by uid (exact; a package path too) or by display name; ambiguous or
        /// missing is null with `why` (E-12: never a guess, never every collision).</summary>
        static DAZMorph ExportResolveMorph(DAZCharacterSelector dcs, string key, out string why)
        {
            why = null;
            if (string.IsNullOrEmpty(key)) { why = "empty name"; return null; }
            DAZMorph byUid = null;
            foreach (DAZMorphBank b in ExportBanks(dcs))
            {
                if (b == null) continue;
                byUid = b.GetMorphByUid(key);
                if (byUid != null) break;
            }
            if (byUid == null) byUid = FindPackageMorph(dcs, key);
            DAZMorph hit = byUid;
            if (hit == null)
            {
                var seenUid = new HashSet<string>();
                var hits = new List<DAZMorph>();
                foreach (DAZMorphBank b in ExportBanks(dcs))
                {
                    if (b == null) continue;
                    if (b.morphs != null)
                        foreach (DAZMorph m in b.morphs)
                            if (m != null && m.resolvedDisplayName == key && seenUid.Add(m.uid ?? "")) hits.Add(m);
                    DAZMorph d = b.GetMorphByDisplayName(key);
                    if (d != null && seenUid.Add(d.uid ?? "")) hits.Add(d);
                }
                if (hits.Count > 1)
                {
                    var uids = new List<string>();
                    foreach (DAZMorph m in hits) uids.Add(m.uid);
                    why = "ambiguous: " + hits.Count + " morphs are named so (uids " + string.Join(", ", uids.ToArray())
                          + "); name it by uid";
                    return null;
                }
                hit = hits.Count == 1 ? hits[0] : null;
            }
            if (hit == null) { why = "not found"; return null; }
            if (hit.jsonFloat == null) { why = "has no control (not settable)"; return null; }
            return hit;
        }

        static bool ExportRecorded(List<KeyValuePair<DAZMorph, float>> list, DAZMorph m, int from, int to)
        {
            for (int i = from; i < to; i++) if (ReferenceEquals(list[i].Key, m)) return true;
            return false;
        }

        /// <summary>Record a change BEFORE it is made: the restore entry, and -- at first sight
        /// only -- the original the final verify compares with.</summary>
        static void ExportPush(ExportRun r, DAZMorph m)
        {
            float now = m.jsonFloat.val;
            if (!ExportRecorded(r.Originals, m, 0, r.Originals.Count))
                r.Originals.Add(new KeyValuePair<DAZMorph, float>(m, now));
            r.Restore.Add(new KeyValuePair<DAZMorph, float>(m, now));
        }

        static void ExportZeroOne(ExportRun r, DAZMorph m, string why)
        {
            if (ExportRecorded(r.Restore, m, 0, r.Restore.Count)) return;   // first sight only (E-09)
            ExportPush(r, m);
            r.Zeroed.Add(new ZeroedMorph { Uid = m.uid ?? "", Name = m.resolvedDisplayName ?? "", Before = m.jsonFloat.val, Why = why });
            m.jsonFloat.val = 0f;
        }

        // G-041: which morphs VaM itself writes every frame, and why. Every per-frame writer of a
        // DAZMorph value in Assembly-CSharp (Cecil, 2026-11-28) is one of these three, or lip sync
        // (SpeechBlend, only while a voice clip plays: not classified):
        //  * another morph's formula: VaM's own DAZMorph.isDriven / drivenBy -- read BEFORE the
        //    zeroing (ExportScanFormulas), whose next morph pass may clear the flag of a child whose
        //    master it zeroed (review round 1, I3);
        //  * a SetDAZMorph component (soft-body / bone-angle / distance / random drivers; AdjustJoints'
        //    breast and glute morphs), which drives only while ON (its isOn follows OnEnable /
        //    OnDisable) -- its ONE morph resolved as its own InitMorphs does: GetBuiltInMorph over
        //    morphBank, then morphBankAlt, then morphBankAlt2, first found (it has a single morph1);
        //  * the EyelidControl storable (DAZMeshEyelidControl.UpdateWeights): the two top-down
        //    morphs on every update, the other six only while eyelidLookMorphsEnabled is on.
        // The last two are read at the zero CHECK, after the settle frames (ExportScanComponents):
        // a face animator stillFace turned off may switch its components off a frame later, and
        // read at once they would count as driving (review round 1, I3).
        // A scan that throws leaves Drivers null, so every failure is reported in notHeld (the
        // conservative side) and the reply says why.

        void ExportScanFormulas(ExportRun r)
        {
            var map = new Dictionary<DAZMorph, List<string>>();
            try
            {
                foreach (DAZMorphBank b in ExportBanks(r.Dcs))
                {
                    if (b == null || b.morphs == null) continue;
                    foreach (DAZMorph m in b.morphs)
                        if (m != null && m.isDriven) ExportAddDriver(map, m, "formula of '" + (m.drivenBy ?? "") + "'");
                }
                r.Drivers = map;
                r.DriverScan = "formulas only (the export ended before the component scan)";
                ExportCountDrivers(r);
            }
            catch (Exception e) { ExportScanFailed(r, e); }
        }

        void ExportScanComponents(ExportRun r)
        {
            if (r.Drivers == null) return;   // the formula scan failed: stay on the conservative side
            var map = new Dictionary<DAZMorph, List<string>>(r.Drivers);
            try
            {
                foreach (SetDAZMorph sd in r.Atom.GetComponentsInChildren<SetDAZMorph>(true))
                {
                    if (sd == null || !sd.isActiveAndEnabled || string.IsNullOrEmpty(sd.morph1Name)) continue;
                    DAZMorph m = ExportBuiltIn(sd.morphBank, sd.morph1Name)
                                 ?? ExportBuiltIn(sd.morphBankAlt, sd.morph1Name)
                                 ?? ExportBuiltIn(sd.morphBankAlt2, sd.morph1Name);
                    ExportAddDriver(map, m, sd.GetType().Name + " '" + sd.name + "'");
                }
                var ec = r.Atom.GetStorableByID("EyelidControl") as DAZMeshEyelidControl;
                if (ec != null && ec.isActiveAndEnabled && ec.morphBank != null)
                {
                    const string always = "EyelidControl (every update)";
                    ExportAddDriver(map, ExportBuiltIn(ec.morphBank, ec.LeftTopEyelidDownMorphName), always);
                    ExportAddDriver(map, ExportBuiltIn(ec.morphBank, ec.RightTopEyelidDownMorphName), always);
                    JSONStorableBool look = ec.GetBoolJSONParam("eyelidLookMorphsEnabled");
                    if (look != null && look.val)
                    {
                        const string looking = "EyelidControl (eyelidLookMorphsEnabled)";
                        foreach (string n in new[] {
                                     ec.LeftTopEyelidUpMorphName, ec.RightTopEyelidUpMorphName,
                                     ec.LeftBottomEyelidUpMorphName, ec.RightBottomEyelidUpMorphName,
                                     ec.LeftBottomEyelidDownMorphName, ec.RightBottomEyelidDownMorphName })
                            ExportAddDriver(map, ExportBuiltIn(ec.morphBank, n), looking);
                    }
                }
                r.Drivers = map;
                r.DriverScan = "complete";
                ExportCountDrivers(r);
            }
            catch (Exception e) { ExportScanFailed(r, e); }
        }

        /// <summary>vamDrivenMorphs: the morphs in the map. vamDrivenBy: the DRIVERS found, by kind --
        /// a morph with a formula and a component counts in both (review round 2, M1).</summary>
        static void ExportCountDrivers(ExportRun r)
        {
            r.VamDriven = r.Drivers.Count;
            r.VamDrivenComponent = r.VamDrivenEyelid = r.VamDrivenFormula = 0;
            foreach (List<string> whys in r.Drivers.Values)
                foreach (string why in whys)
                {
                    if (why.StartsWith("formula", StringComparison.Ordinal)) r.VamDrivenFormula++;
                    else if (why.StartsWith("EyelidControl", StringComparison.Ordinal)) r.VamDrivenEyelid++;
                    else r.VamDrivenComponent++;
                }
        }

        void ExportScanFailed(ExportRun r, Exception e)
        {
            r.DriverScan = "failed";
            r.Drivers = null;
            r.VamDriven = -1;
            r.VamDrivenComponent = r.VamDrivenEyelid = r.VamDrivenFormula = 0;
            r.DriverScanError = e.GetType().Name + ": " + e.Message;
            r.Log.Add("the scan for morphs VaM drives failed (" + r.DriverScanError
                      + "): every check failure is reported in notHeld");
            Logger.LogError("[vam-mcp] export_person driver scan: " + e);
        }

        static DAZMorph ExportBuiltIn(DAZMorphBank bank, string name)
        {
            return bank == null || string.IsNullOrEmpty(name) ? null : bank.GetBuiltInMorph(name);
        }

        /// <summary>One more reason for a morph; the same reason twice is kept once. Each morph
        /// keeps its own list (a fresh one in a copied map), joined only when a line is written.</summary>
        static void ExportAddDriver(Dictionary<DAZMorph, List<string>> map, DAZMorph m, string why)
        {
            if (m == null) return;
            List<string> had;
            if (!map.TryGetValue(m, out had)) { map[m] = new List<string> { why }; return; }
            if (had.Contains(why)) return;
            map[m] = new List<string>(had) { why };
        }

        const string DrivenSuffix = " -- VaM drives it: ";

        /// <summary>A morph check that failed. On a morph VaM itself writes every frame the line
        /// names the driver, and goes to `driven` (expected: a `rest` zero or a restore VaM undid)
        /// -- unless the caller ASKED for that value (the zero list, a shape): then the value did
        /// not take and what was exported is not what was asked, so it stays in `notHeld`, with
        /// the driver named as the reason (review round 1, I1). Any other morph: `notHeld`.</summary>
        static void ExportNotHeld(ExportRun r, DAZMorph m, string line, bool asked)
        {
            List<string> by;
            if (r.Drivers == null || m == null || !r.Drivers.TryGetValue(m, out by)) { r.NotHeld.Add(line); return; }
            string named = line + DrivenSuffix + string.Join(" + ", by.ToArray());
            if (asked) r.NotHeld.Add(named);
            else r.Driven.Add(named);
        }

        void ExportZero(ExportRun r)
        {
            ExportScanFormulas(r);
            if (r.Rest)
                foreach (DAZMorphBank b in ExportBanks(r.Dcs))
                {
                    if (b == null || b.morphs == null) continue;
                    foreach (DAZMorph m in b.morphs)
                        if (m != null && m.isPoseControl && m.jsonFloat != null && Math.Abs(m.jsonFloat.val) > 1e-6f)
                            ExportZeroOne(r, m, "pose control");
                }
            var zero = r.Zero as JSONArray;
            if (zero != null)
                for (int i = 0; i < zero.Count; i++)
                {
                    string why;
                    DAZMorph m = ExportResolveMorph(r.Dcs, zero[i].Value, out why);
                    if (m == null) { r.Unresolved.Add("zero/" + zero[i].Value + ": " + why); continue; }
                    r.Asked.Add(m);
                    ExportZeroOne(r, m, "zero list");
                }
            r.ZeroEntries = r.Restore.Count;
        }

        static void ExportCheckHeld(ExportRun r, int from, int to, string label)
        {
            for (int i = from; i < to; i++)
            {
                DAZMorph m = r.Restore[i].Key;
                if (Math.Abs(m.jsonFloat.val) > ExportHeldTolerance)
                    ExportNotHeld(r, m, label + ":" + m.resolvedDisplayName + " now=" + Fmt(m.jsonFloat.val), r.Asked.Contains(m));
            }
        }

        static string Fmt(float v) { return v.ToString("R", System.Globalization.CultureInfo.InvariantCulture); }

        void ExportApplyShape(ExportRun r, string shape, JSONClass morphs)
        {
            foreach (KeyValuePair<string, JSONNode> mv in morphs)
            {
                string why;
                DAZMorph m = ExportResolveMorph(r.Dcs, mv.Key, out why);
                if (m == null) { r.Unresolved.Add(shape + "/" + mv.Key + ": " + why); continue; }
                float v = float.Parse(mv.Value.Value, System.Globalization.CultureInfo.InvariantCulture);
                // Pushed BEFORE the set: a throw from here on is covered by the finally (E-10).
                ExportPush(r, m);
                m.jsonFloat.val = v;
            }
        }

        /// <summary>A shape morph that did not take its value (a plugin drives it, or VaM clamped
        /// it) is reported: its deltas are not what was asked.</summary>
        void ExportCheckApplied(ExportRun r, string shape, JSONClass morphs, int from)
        {
            foreach (KeyValuePair<string, JSONNode> mv in morphs)
            {
                string why;
                DAZMorph m = ExportResolveMorph(r.Dcs, mv.Key, out why);
                if (m == null || !ExportRecorded(r.Restore, m, from, r.Restore.Count)) continue;
                float want = float.Parse(mv.Value.Value, System.Globalization.CultureInfo.InvariantCulture);
                if (Math.Abs(m.jsonFloat.val - want) > ExportHeldTolerance)
                    ExportNotHeld(r, m, "shape:" + shape + "/" + mv.Key + " want=" + Fmt(want) + " now=" + Fmt(m.jsonFloat.val), true);
            }
        }

        /// <summary>Put morphs back newest first. Entries before keepFrom stay (the zeroing holds
        /// for the whole export); those from keepFrom are restored and removed. A morph in the zero
        /// list AND a shape has two entries; newest first leaves it at the oldest, its original.</summary>
        static void ExportRestoreTail(ExportRun r, int keepFrom)
        {
            var list = r.Restore;
            for (int i = list.Count - 1; i >= keepFrom; i--)
            {
                try { list[i].Key.jsonFloat.val = list[i].Value; }
                catch (Exception e) { r.NotHeld.Add("restore:" + list[i].Key.resolvedDisplayName + " threw " + e.GetType().Name); }
            }
            if (keepFrom < list.Count) list.RemoveRange(keepFrom, list.Count - keepFrom);
        }

        static void ExportRestoreMorphs(ExportRun r)
        {
            if (r.Restored) return;
            r.Restored = true;
            ExportRestoreTail(r, 0);
        }

        static void ExportRestoreFace(ExportRun r)
        {
            if (r.FaceRestored) return;
            r.FaceRestored = true;
            for (int i = r.Face.Count - 1; i >= 0; i--)
            {
                FaceHold h = r.Face[i];
                if (h.Before == null) continue;
                try { h.Bool.val = h.Before == "true"; }
                catch (Exception e) { r.NotHeld.Add("face:" + h.Storable + "." + h.Param + " threw " + e.GetType().Name); }
            }
        }

        /// <summary>Every morph the export touched, compared with its ORIGINAL (the first sight).
        /// Once: on the success path a frame after the restore, with the face animators still
        /// held; on an early end in the finally (which cannot wait a frame).</summary>
        static void ExportVerifyMorphs(ExportRun r)
        {
            if (r.Verified || !r.Restored) return;
            r.Verified = true;
            foreach (KeyValuePair<DAZMorph, float> o in r.Originals)
            {
                float now;
                try { now = o.Key.jsonFloat.val; } catch (Exception) { continue; }
                if (Math.Abs(now - o.Value) > ExportHeldTolerance)
                    ExportNotHeld(r, o.Key, "restore:" + o.Key.resolvedDisplayName + " now=" + Fmt(now) + " want=" + Fmt(o.Value), false);
            }
        }

        /// <summary>Every face param the export held, compared with its value before: a frame
        /// after its restore on the success path, at once in the finally.</summary>
        static void ExportVerifyFace(ExportRun r)
        {
            if (r.FaceVerified || !r.FaceRestored) return;
            r.FaceVerified = true;
            foreach (FaceHold h in r.Face)
            {
                if (h.Before == null) continue;
                string now;
                try { now = h.Bool.val ? "true" : "false"; } catch (Exception) { continue; }
                if (now != h.Before) r.NotHeld.Add("face:" + h.Storable + "." + h.Param + " now=" + now + " want=" + h.Before);
            }
        }

        /// <summary>Clone what is needed of VaM's snapped arrays (VaM reuses its buffers, E-01) and
        /// check they are UV-vertex indexed: one entry per mesh vertex (E-04). A mismatch stops the
        /// export unless `required` is false (a shape snap: that shape alone fails).</summary>
        bool ExportTakeSnap(ExportRun r, bool required, bool withNormals, out Vector3[] rest, out Vector3[] posed, out Vector3[] nrm)
        {
            rest = posed = nrm = null;
            DAZCharacterRun run = r.Run;
            Vector3[] a = run.snappedMorphedUVVertices, b = run.snappedSkinnedVertices, c = run.snappedMorphedUVNormals;
            Mesh mesh = run.skin == null ? null : run.skin.GetMesh();
            int want = mesh == null ? -1 : mesh.vertexCount;
            string why = null;
            if (a == null || b == null || c == null) why = "VaM produced no snapshot within " + SnapFrames + " frames";
            else if (want < 0) why = "the skin has no mesh";
            else if (a.Length != want || b.Length != want || c.Length != want)
                why = "the snapshot has " + a.Length + "/" + b.Length + "/" + c.Length + " vertices for a mesh of " + want
                      + " (not UV-vertex indexed)";
            if (why != null)
            {
                if (required) ExportFail(r, "indeterminate", why);
                else r.Log.Add(why);
                return false;
            }
            rest = (Vector3[])a.Clone(); posed = (Vector3[])b.Clone();
            if (withNormals) nrm = (Vector3[])c.Clone();
            return true;
        }

        static float MaxDelta(Vector3[] a, Vector3[] b)
        {
            if (a == null || b == null || a.Length != b.Length) return -1f;
            float max = 0f;
            for (int i = 0; i < a.Length; i++)
            {
                float dx = b[i].x - a[i].x, dy = b[i].y - a[i].y, dz = b[i].z - a[i].z;
                float d = dx * dx + dy * dy + dz * dz;
                if (d > max) max = d;
            }
            return (float)Math.Sqrt(max);
        }

        static void Delta(Vector3[] a, Vector3[] b, float minSq, out int[] idx, out float[] d)
        {
            var il = new List<int>();
            var dl = new List<float>();
            int n = Math.Min(a.Length, b.Length);
            for (int k = 0; k < n; k++)
            {
                float x = b[k].x - a[k].x, y = b[k].y - a[k].y, z = b[k].z - a[k].z;
                if (x * x + y * y + z * z < minSq) continue;
                il.Add(k); dl.Add(x); dl.Add(y); dl.Add(z);
            }
            idx = il.ToArray();
            d = dl.ToArray();
        }

        ExportShape ExportShapeDelta(ExportRun r, string name, Vector3[] rest, Vector3[] posed)
        {
            var s = new ExportShape { Name = name };
            Delta(r.Rest0, rest, ExportRestMinSq, out s.I, out s.D);
            Delta(r.Posed0, posed, ExportPosedMinSq, out s.PI, out s.PD);
            return s;
        }

        // --- gathering --------------------------------------------------------------------------

        static float[] Flat(Vector3[] v)
        {
            var f = new float[v.Length * 3];
            for (int i = 0; i < v.Length; i++) { f[3 * i] = v[i].x; f[3 * i + 1] = v[i].y; f[3 * i + 2] = v[i].z; }
            return f;
        }

        static float[] Flat(Vector2[] v)
        {
            if (v == null) return new float[0];
            var f = new float[v.Length * 2];
            for (int i = 0; i < v.Length; i++) { f[2 * i] = v[i].x; f[2 * i + 1] = v[i].y; }
            return f;
        }

        static float[] Flat(Matrix4x4 m)
        {
            var f = new float[16];
            for (int k = 0; k < 16; k++) f[k] = m[k / 4, k % 4];
            return f;
        }

        void ExportQueue(ExportRun r, string relFile, Action<JsonOut> fill)
        {
            string path = Path.Combine(r.Partial, relFile.Replace('/', Path.DirectorySeparatorChar));
            r.Worker.Enqueue(relFile, delegate
            {
                long n = ExportJson.WriteFile(path, fill);
                lock (r.FilesLock) r.Files.Add(new KeyValuePair<string, long>(relFile, n));
            });
        }

        void ExportBodyFiles(ExportRun r)
        {
            DAZSkinV2 skin = r.Run.skin;
            Mesh mesh = skin.GetMesh();
            DAZMesh dm = skin.dazMesh;
            if (mesh == null || dm == null) throw new InvalidOperationException("the skin has no mesh");
            int n = r.Rest0.Length;
            int nBase = dm.numBaseVertices;
            var u2b = new int[n];
            Dictionary<int, int> map = dm.uvVertToBaseVert;
            int missing = 0;
            for (int k = 0; k < n; k++)
            {
                int b;
                u2b[k] = k < nBase ? k : (map != null && map.TryGetValue(k, out b) ? b : -1);
                if (u2b[k] < 0) missing++;
            }
            var subs = new List<ExportSubmesh>();
            Material[] mats = dm.materials;
            string[] names = dm.materialNames;
            for (int s = 0; s < mesh.subMeshCount; s++)
            {
                Material mat = mats != null && s < mats.Length ? mats[s] : null;
                ExportSubmesh sub = ExportSub(r, mat, names != null && s < names.Length ? names[s] : "m" + s, mesh.GetTriangles(s));
                sub.Enabled = skin.materialsEnabled == null || s >= skin.materialsEnabled.Length || skin.materialsEnabled[s];
                subs.Add(sub);
            }
            var body = new ExportBody
            {
                NUV = n, NBase = nBase, Verts = Flat(r.Rest0), Normals = Flat(r.Normals0), Posed = Flat(r.Posed0),
                Uv = Flat(mesh.uv), UvToBase = u2b, SkinToWorld = Flat(skin.transform.localToWorldMatrix),
                Submeshes = subs,
            };
            r.NUV = n; r.NBase = nBase; r.UvMissing = missing; r.Submeshes = subs.Count;
            ExportQueue(r, "body.json", o => ExportJson.Body(o, body));

            // Bones (E-07): rest = morphedWorldPosition; restRot from morphedLocalToWorldMatrix via
            // LookRotation(col2, col1) -- the rest frame with scale stripped, not the euler.
            var bones = new List<ExportBone>();
            float maxDp = 0f;
            DAZBone[] dazBones = skin.root != null ? skin.root.dazBones : null;
            if (dazBones != null)
                foreach (DAZBone b in dazBones)
                {
                    if (b == null) continue;
                    Vector3 p = b.morphedWorldPosition;
                    Matrix4x4 rm = b.morphedLocalToWorldMatrix;
                    Vector4 c3 = rm.GetColumn(3), c2 = rm.GetColumn(2), c1 = rm.GetColumn(1);
                    float dx = c3.x - p.x, dy = c3.y - p.y, dz = c3.z - p.z;
                    maxDp = Math.Max(maxDp, (float)Math.Sqrt(dx * dx + dy * dy + dz * dz));
                    Quaternion q = Quaternion.LookRotation(new Vector3(c2.x, c2.y, c2.z), new Vector3(c1.x, c1.y, c1.z));
                    bones.Add(new ExportBone
                    {
                        Name = b.name, Parent = b.parentBone != null ? b.parentBone.name : "",
                        Rest = new[] { p.x, p.y, p.z }, RestRot = new[] { q.x, q.y, q.z, q.w },
                        Posed = Flat(b.transform.localToWorldMatrix),
                    });
                }
            r.Bones = bones.Count; r.BoneMaxOffset = maxDp;
            ExportQueue(r, "bones.json", o => ExportJson.Bones(o, bones));

            // Weights (E-06): DAZ per-axis; general when present, else the axis mean; plus the
            // fully weighted vertices (w = 1); each entry tagged with its source.
            var nodes = new List<ExportWeightNode>();
            bool gen = skin.hasGeneralWeights;
            if (skin.nodes != null)
                foreach (DAZSkinV2Node node in skin.nodes)
                {
                    if (node == null) continue;
                    bool useGen = gen && node.generalWeights != null && node.generalWeights.Length > 0;
                    int count = useGen ? node.generalWeights.Length : (node.weights != null ? node.weights.Length : 0);
                    int full = node.fullyWeightedVertices != null ? node.fullyWeightedVertices.Length : 0;
                    var v = new int[count + full];
                    var w = new float[count + full];
                    var src = new byte[count + full];
                    for (int k = 0; k < count; k++)
                    {
                        if (useGen) { v[k] = node.generalWeights[k].vertex; w[k] = node.generalWeights[k].weight; src[k] = 1; }
                        else
                        {
                            DAZSkinV2VertexWeights x = node.weights[k];
                            v[k] = x.vertex; w[k] = (x.xweight + x.yweight + x.zweight) / 3f; src[k] = 0;
                        }
                    }
                    for (int k = 0; k < full; k++) { v[count + k] = node.fullyWeightedVertices[k]; w[count + k] = 1f; src[count + k] = 2; }
                    nodes.Add(new ExportWeightNode { Bone = node.name, V = v, W = w, Src = src });
                }
            r.WeightNodes = nodes.Count;
            r.WeightSource = gen ? "general" : "per-axis mean";
            ExportQueue(r, "weights.json", o => ExportJson.Weights(o, nodes));
        }

        /// <summary>A submesh: material name, the texture's file stem (registered for the texture
        /// phase), _Color.</summary>
        ExportSubmesh ExportSub(ExportRun r, Material mat, string matName, int[] tris)
        {
            var sub = new ExportSubmesh { Material = matName, Texture = ExportTexName(r, mat), Tris = tris };
            if (mat != null && mat.HasProperty("_Color"))
            {
                Color c = mat.color;
                sub.Color = new[] { c.r, c.g, c.b, c.a };
            }
            if (sub.Texture.Length == 0 && mat != null && r.NoTexLogged.Add(mat.name ?? ""))
                r.Log.Add("no texture: material " + mat.name + " shader " + (mat.shader != null ? mat.shader.name : "?"));
            return sub;
        }

        internal static string Fnv8(string s)
        {
            uint h = 2166136261u;
            foreach (char ch in s) { h ^= ch; h *= 16777619u; }
            return h.ToString("x8");
        }

        /// <summary>A file-name part: SanitizeLabel's rule (letters, digits, - _; 40 chars), and
        /// "unnamed" where nothing is left -- never SanitizeLabel's checkpoint fallback.</summary>
        static string ExportLabel(string s)
        {
            if (!string.IsNullOrEmpty(s))
                foreach (char ch in s)
                    if (char.IsLetterOrDigit(ch) || ch == '-' || ch == '_') return SanitizeLabel(s);
            return "unnamed";
        }

        /// <summary>E-16: identity is the Texture INSTANCE; the file stem is the sanitised (40-char)
        /// name + width + an 8-hex hash of the FULL name, so names sharing a 40-char prefix cannot
        /// collide; a counter covers identical full names.</summary>
        string ExportTexName(ExportRun r, Material mat)
        {
            if (mat == null) return "";
            Texture t = null;
            foreach (string prop in ExportTexProps)
                if (mat.HasProperty(prop)) { t = mat.GetTexture(prop); if (t != null) break; }
            if (t == null) return "";
            string known;
            if (r.TexNames.TryGetValue(t, out known)) return known;
            string full = !string.IsNullOrEmpty(t.name) ? t.name : mat.name ?? "";
            string name = ExportLabel(full) + "_" + t.width + "_" + Fnv8(full + "|" + t.width + "x" + t.height);
            string baseName = name;
            int dup = 2;
            while (r.TexUsed.Contains(name)) name = baseName + "_" + (dup++);
            r.TexUsed.Add(name);
            r.TexNames[t] = name;
            r.TexOrder.Add(t);
            return name;
        }

        /// <summary>A file stem not used before in this export (two wraps or props can share a
        /// sanitised name).</summary>
        string ExportPartFile(ExportRun r, string dir, string stem)
        {
            string name = stem;
            int dup = 2;
            while (!r.PartNames.Add(dir + "/" + name)) name = stem + "_" + (dup++);
            return dir + "/" + name + ".json";
        }

        static readonly FieldInfo DrawVertsField =
            typeof(DAZSkinWrap).GetField("_drawVerts", BindingFlags.Instance | BindingFlags.NonPublic);
        static readonly FieldInfo DrawBufferField =
            typeof(DAZSkinWrap).GetField("_drawVerticesBuffer", BindingFlags.Instance | BindingFlags.NonPublic);

        /// <summary>E-14: a wrap's drawn vertices from the private CPU array, else the GPU draw
        /// buffer (stride 12, at least vertexCount, truncated: the buffer is padded to 256).
        /// `verts[0] == zero` means "not populated".</summary>
        static Vector3[] WrapVerts(DAZSkinWrap wrap, Mesh m, out string via, out string skip)
        {
            via = "cpu"; skip = null;
            Vector3[] verts = DrawVertsField == null ? null : DrawVertsField.GetValue(wrap) as Vector3[];
            if (verts == null || verts.Length == 0 || verts[0] == Vector3.zero)
            {
                var buf = DrawBufferField == null ? null : DrawBufferField.GetValue(wrap) as ComputeBuffer;
                if (buf == null || m == null) { skip = "no CPU wrap vertices and no GPU buffer"; return null; }
                if (buf.stride != 12 || buf.count < m.vertexCount)
                {
                    skip = "GPU buffer stride " + buf.stride + " count " + buf.count + " vs mesh " + m.vertexCount;
                    return null;
                }
                verts = new Vector3[buf.count];
                buf.GetData(verts);
                via = "gpu";
            }
            if (m == null) { skip = "no mesh"; return null; }
            if (verts.Length == 0 || verts[0] == Vector3.zero) { skip = "wrap vertices not populated"; return null; }
            if (verts.Length < m.vertexCount) { skip = "wrap vertices " + verts.Length + " < mesh " + m.vertexCount; return null; }
            if (verts.Length > m.vertexCount)
            {
                var cut = new Vector3[m.vertexCount];
                Array.Copy(verts, cut, cut.Length);
                verts = cut;
            }
            return verts;
        }

        void ExportClothing(ExportRun r)
        {
            DAZClothingItem[] items = r.Dcs.clothingItems;
            if (items == null) return;
            foreach (DAZClothingItem item in items)
            {
                if (item == null || !item.active) continue;
                foreach (DAZSkinWrap wrap in item.GetComponentsInChildren<DAZSkinWrap>(true))
                {
                    var e = new ClothingEntry { Item = item.displayName ?? "", Wrap = wrap.name ?? "" };
                    r.Clothing.Add(e);
                    DAZSkinWrap w = wrap;
                    // One wrap that throws (a GetData on a released buffer) is listed; the rest
                    // still export (G-32).
                    string error = ExportTry(r, "clothing " + e.Item, () => ExportWrap(r, item, w, e));
                    if (error != null) e.Skipped = "threw " + error;
                }
            }
        }

        void ExportWrap(ExportRun r, DAZClothingItem item, DAZSkinWrap wrap, ClothingEntry e)
        {
            Mesh m = wrap.Mesh;
            string via, skip;
            Vector3[] verts = WrapVerts(wrap, m, out via, out skip);
            if (verts == null) { e.Skipped = skip; return; }
            Material[] mats = wrap.GPUmaterials ?? (wrap.dazMesh != null ? wrap.dazMesh.materials : null);
            string[] names = wrap.dazMesh != null ? wrap.dazMesh.materialNames : null;
            var subs = new List<ExportSubmesh>();
            for (int s = 0; s < m.subMeshCount; s++)
                subs.Add(ExportSub(r, mats != null && s < mats.Length ? mats[s] : null,
                                   names != null && s < names.Length ? names[s] : "m" + s, m.GetTriangles(s)));
            var part = new ExportPart
            {
                Name = ExportLabel(item.displayName), Renderer = null, Verts = Flat(verts), Uv = Flat(m.uv), Submeshes = subs,
            };
            string file = ExportPartFile(r, "items", ExportLabel(item.displayName) + "_" + ExportLabel(wrap.name));
            ExportQueue(r, file, o => ExportJson.Part(o, part));
            e.File = file;
            e.Verts = verts.Length;
            e.Via = via;
        }

        /// <summary>E-17: atoms with a controller linked to one of this Person's bodies (her hair
        /// and hat CUAs on <person>:head), never another Person.</summary>
        List<KeyValuePair<Atom, string>> ExportLinkedProps(ExportRun r)
        {
            var found = new List<KeyValuePair<Atom, string>>();
            var sc = SuperController.singleton;
            if (sc == null) return found;
            var mine = new HashSet<Rigidbody>();
            if (r.Atom.linkableRigidbodies != null) foreach (Rigidbody b in r.Atom.linkableRigidbodies) if (b != null) mine.Add(b);
            if (r.Atom.rigidbodies != null) foreach (Rigidbody b in r.Atom.rigidbodies) if (b != null) mine.Add(b);
            foreach (Atom a in sc.GetAtoms())
            {
                if (a == null || ReferenceEquals(a, r.Atom) || a.type == "Person" || a.freeControllers == null) continue;
                foreach (FreeControllerV3 fc in a.freeControllers)
                    if (fc != null && fc.linkToRB != null && mine.Contains(fc.linkToRB))
                    {
                        found.Add(new KeyValuePair<Atom, string>(a, "linked to " + r.Uid + ":" + fc.linkToRB.name));
                        break;
                    }
            }
            return found;
        }

        void ExportProps(ExportRun r)
        {
            var sc = SuperController.singleton;
            var todo = new List<KeyValuePair<Atom, string>>();
            var seen = new HashSet<Atom>();
            var props = r.Props as JSONArray;
            if (props != null)
                for (int i = 0; i < props.Count; i++)
                {
                    Atom a = sc.GetAtomByUid(props[i].Value);
                    if (a == null) { r.Unresolved.Add("props/" + props[i].Value + ": no such atom"); continue; }
                    if (seen.Add(a)) todo.Add(new KeyValuePair<Atom, string>(a, "listed"));
                }
            if (r.LinkedProps)
                foreach (KeyValuePair<Atom, string> kv in ExportLinkedProps(r))
                    if (seen.Add(kv.Key)) todo.Add(kv);
            foreach (KeyValuePair<Atom, string> kv in todo) ExportProp(r, kv.Key, kv.Value);
        }

        /// <summary>E-15: every enabled, readable mesh renderer of the atom, in world space. A
        /// renderer that throws (a failing bake) is listed as skipped; the rest still export.</summary>
        void ExportProp(ExportRun r, Atom a, string why)
        {
            var e = new PropEntry { Atom = a.uid ?? "", Why = why };
            r.PropsReport.Add(e);
            foreach (Renderer rd in a.GetComponentsInChildren<Renderer>(true))
            {
                Renderer one = rd;
                string rdName;
                try { rdName = rd.name ?? ""; } catch (Exception) { rdName = "?"; }   // a destroyed renderer
                string error = ExportTry(r, "prop " + e.Atom, () => ExportRenderer(r, a, one, e));
                if (error != null) e.Skipped.Add(rdName + ": threw " + error);
            }
        }

        /// <summary>One renderer: a skinned one is baked, and the matrix (with / without scale) is
        /// the one whose result matches renderer.bounds (scale handling differs by Unity version).</summary>
        void ExportRenderer(ExportRun r, Atom a, Renderer rd, PropEntry e)
        {
            var smr = rd as SkinnedMeshRenderer;
            MeshFilter mf = rd.GetComponent<MeshFilter>();
            Mesh m = smr != null ? smr.sharedMesh : (mf != null ? mf.sharedMesh : null);
            string kind = smr != null ? "SkinnedMeshRenderer" : rd is MeshRenderer ? "MeshRenderer" : "Renderer";
            if (m == null || !(smr != null || rd is MeshRenderer)) { e.Skipped.Add(rd.name + ": no mesh"); return; }
            if (!rd.enabled || !rd.gameObject.activeInHierarchy) { e.Skipped.Add(rd.name + ": disabled"); return; }
            if (!m.isReadable) { e.Skipped.Add(rd.name + ": mesh not readable"); return; }
            Vector3[] v;
            Matrix4x4 toWorld = rd.transform.localToWorldMatrix;
            Mesh baked = null;
            try
            {
                if (smr != null)
                {
                    baked = new Mesh();
                    smr.BakeMesh(baked);
                    v = baked.vertices;
                    m = baked;
                    Matrix4x4 noScale = Matrix4x4.TRS(rd.transform.position, rd.transform.rotation, Vector3.one);
                    float eFull = BoundsErr(v, toWorld, rd.bounds), eNo = BoundsErr(v, noScale, rd.bounds);
                    if (eNo < eFull) toWorld = noScale;
                    r.Log.Add("prop " + a.uid + "/" + rd.name + " bake bounds err full=" + eFull.ToString("F4")
                              + " noScale=" + eNo.ToString("F4"));
                }
                else v = m.vertices;
                var w = new Vector3[v.Length];
                for (int k = 0; k < v.Length; k++) w[k] = toWorld.MultiplyPoint3x4(v[k]);
                Material[] mats = rd.sharedMaterials;
                var subs = new List<ExportSubmesh>();
                for (int s = 0; s < m.subMeshCount; s++)
                {
                    Material mat = mats != null && s < mats.Length ? mats[s] : null;
                    subs.Add(ExportSub(r, mat, mat != null ? mat.name : "m" + s, m.GetTriangles(s)));
                }
                var part = new ExportPart { Name = ExportLabel(a.uid), Renderer = kind, Verts = Flat(w), Uv = Flat(m.uv), Submeshes = subs };
                string file = ExportPartFile(r, "props", ExportLabel(a.uid) + "_" + e.Files.Count);
                ExportQueue(r, file, o => ExportJson.Part(o, part));
                e.Files.Add(file);
            }
            finally
            {
                if (baked != null) UnityEngine.Object.Destroy(baked);
            }
        }

        /// <summary>How far the transformed vertices' AABB is from the renderer's world bounds
        /// (centre + size, m). Empty: never chosen.</summary>
        static float BoundsErr(Vector3[] v, Matrix4x4 m, Bounds b)
        {
            if (v == null || v.Length == 0) return float.MaxValue;
            Vector3 lo = m.MultiplyPoint3x4(v[0]), hi = lo;
            for (int k = 1; k < v.Length; k++)
            {
                Vector3 p = m.MultiplyPoint3x4(v[k]);
                lo = Vector3.Min(lo, p);
                hi = Vector3.Max(hi, p);
            }
            Vector3 c = (lo + hi) * 0.5f, s = hi - lo;
            return (c - b.center).magnitude + (s - b.size).magnitude;
        }

        /// <summary>Any texture, readable or not: blit to an sRGB render texture and read it back
        /// (E-16). The worker encodes; without deflate, Unity's EncodeToPNG here instead. No
        /// Apply(): both GetPixels32 and EncodeToPNG read the CPU copy ReadPixels filled, and an
        /// Apply would upload 64 MB to the GPU per 4k texture for nothing.</summary>
        void ExportTexture(ExportRun r, Texture t, string name, bool worker)
        {
            int w = t.width, h = t.height;
            RenderTexture rt = RenderTexture.GetTemporary(w, h, 0, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB);
            Texture2D read = null;
            Color32[] px = null;
            byte[] png = null;
            RenderTexture prev = RenderTexture.active;
            try
            {
                Graphics.Blit(t, rt);
                RenderTexture.active = rt;
                read = new Texture2D(w, h, TextureFormat.RGBA32, false);
                read.ReadPixels(new Rect(0, 0, w, h), 0, 0);
                if (worker) px = read.GetPixels32();
                else png = read.EncodeToPNG();
            }
            finally
            {
                RenderTexture.active = prev;
                RenderTexture.ReleaseTemporary(rt);
                if (read != null) UnityEngine.Object.Destroy(read);
            }
            string rel = "tex/" + name + ".png";
            string path = Path.Combine(r.Partial, "tex" + Path.DirectorySeparatorChar + name + ".png");
            string source = t.name ?? "";
            r.Worker.Enqueue(rel, delegate
            {
                if (png != null) File.WriteAllBytes(path, png);
                else using (var fs = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.None, 65536))
                        PngWriter.Write(fs, px, w, h);
                long n = new FileInfo(path).Length;
                lock (r.FilesLock) r.Files.Add(new KeyValuePair<string, long>(rel, n));
                var e = new TextureEntry { File = rel, Source = source, Width = w, Height = h, Bytes = n };
                lock (r.TextureLock) r.TextureReport.Add(e);
            });
        }

        // --- reports ----------------------------------------------------------------------------

        static JSONArray ExportList(List<string> items)
        {
            var a = new JSONArray();
            for (int i = 0; i < items.Count && i < ExportReportCap; i++) a.Add(new JSONData(items[i]));
            return a;
        }

        static void ManifestStrings(JsonOut o, string key, List<string> items)
        {
            o.Raw(","); o.Prop(key); o.Raw("[");
            for (int i = 0; i < items.Count; i++) { if (i > 0) o.Raw(","); o.Str(items[i]); }
            o.Raw("]");
        }

        /// <summary>export.json, written by the project's own writer so numbers and booleans are
        /// TYPED (SimpleJSON quotes every scalar) and strings fully escaped (review I4). Everything
        /// is copied here, on the main thread; the writer thread only formats.</summary>
        void ExportQueueManifest(ExportRun r)
        {
            string created = DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ", System.Globalization.CultureInfo.InvariantCulture);
            var unresolved = new List<string>(r.Unresolved);
            var notHeld = new List<string>(r.NotHeld);
            var driven = new List<string>(r.Driven);
            int vamDriven = r.VamDriven;
            int byComponent = r.VamDrivenComponent, byEyelid = r.VamDrivenEyelid, byFormula = r.VamDrivenFormula;
            string scanError = r.DriverScanError, scanStage = r.DriverScan;
            var failedShapes = new List<string>(r.FailedShapes);
            var failedTex = new List<string>(r.FailedTextures);
            var log = new List<string>(r.Log);
            var zeroed = new List<ZeroedMorph>(r.Zeroed);
            var clothing = new List<ClothingEntry>(r.Clothing);
            var props = new List<PropEntry>(r.PropsReport);
            var face = new List<FaceHold>(r.Face);
            List<TextureEntry> textures;
            lock (r.TextureLock) textures = new List<TextureEntry>(r.TextureReport);
            List<KeyValuePair<string, long>> files;
            lock (r.FilesLock) files = new List<KeyValuePair<string, long>>(r.Files);
            string atom = r.Uid, name = r.Name, encoder = r.Encoder ?? "";
            float scale = r.Scale, jitter = r.Jitter;
            bool frozen = r.PhysicsFrozen, hasCam = r.HasCamera;
            Vector3 cp = r.CameraPos;
            Quaternion cr = r.CameraRot;
            int shapesWritten = r.ShapesWritten;
            long heapBefore = r.HeapBefore, heapAfter = r.HeapAfter;
            ExportQueue(r, "export.json", o =>
            {
                o.Raw("{"); o.Prop("format"); o.Str("vam-mcp-person-export/1");
                o.Raw(","); o.Prop("atom"); o.Str(atom);
                o.Raw(","); o.Prop("name"); o.Str(name);
                o.Raw(","); o.Prop("createdUtc"); o.Str(created);
                o.Raw(","); o.Prop("units"); o.Str("m");
                o.Raw(","); o.Prop("frames");
                o.Str("body.verts/normals: morphed REST, skin space; body.posed, items, props, bones.posed: "
                      + "WORLD this frame; skinToWorld maps skin space to world");
                o.Raw(","); o.Prop("scale"); o.Num(scale);
                o.Raw(","); o.Prop("physicsFrozen"); o.Bool(frozen);
                o.Raw(","); o.Prop("baselineJitterM"); o.Num(jitter);
                if (hasCam)
                {
                    o.Raw(","); o.Prop("camera");
                    o.Raw("{"); o.Prop("position"); o.Floats(new[] { cp.x, cp.y, cp.z });
                    o.Raw(","); o.Prop("rotation"); o.Floats(new[] { cr.x, cr.y, cr.z, cr.w });
                    o.Raw("}");
                }
                o.Raw(","); o.Prop("stillFace"); o.Raw("{");
                for (int i = 0; i < face.Count; i++)
                {
                    FaceHold h = face[i];
                    if (i > 0) o.Raw(",");
                    o.Prop(h.Storable + "." + h.Param);
                    o.Raw("{"); o.Prop("held"); o.Bool(h.Held);
                    if (h.Before != null) { o.Raw(","); o.Prop("before"); o.Bool(h.Before == "true"); }
                    if (h.Why != null) { o.Raw(","); o.Prop("why"); o.Str(h.Why); }
                    o.Raw("}");
                }
                o.Raw("}");
                o.Raw(","); o.Prop("zeroed"); o.Raw("[");
                for (int i = 0; i < zeroed.Count; i++)
                {
                    if (i > 0) o.Raw(",");
                    o.Raw("{"); o.Prop("uid"); o.Str(zeroed[i].Uid);
                    o.Raw(","); o.Prop("name"); o.Str(zeroed[i].Name);
                    o.Raw(","); o.Prop("before"); o.Num(zeroed[i].Before);
                    o.Raw(","); o.Prop("why"); o.Str(zeroed[i].Why);
                    o.Raw("}");
                }
                o.Raw("]");
                ManifestStrings(o, "unresolved", unresolved);
                ManifestStrings(o, "notHeld", notHeld);
                ManifestStrings(o, "driven", driven);
                o.Raw(","); o.Prop("driverScan"); o.Str(scanStage);
                o.Raw(","); o.Prop("vamDrivenMorphs"); o.Int(vamDriven);
                o.Raw(","); o.Prop("vamDrivenBy"); o.Raw("{"); o.Prop("component"); o.Int(byComponent);
                o.Raw(","); o.Prop("eyelid"); o.Int(byEyelid);
                o.Raw(","); o.Prop("formula"); o.Int(byFormula); o.Raw("}");
                if (scanError != null) { o.Raw(","); o.Prop("driverScanError"); o.Str(scanError); }
                o.Raw(","); o.Prop("shapes"); o.Raw("{"); o.Prop("written"); o.Int(shapesWritten);
                ManifestStrings(o, "failed", failedShapes);
                o.Raw("}");
                o.Raw(","); o.Prop("clothing"); o.Raw("[");
                for (int i = 0; i < clothing.Count; i++)
                {
                    ClothingEntry c = clothing[i];
                    if (i > 0) o.Raw(",");
                    o.Raw("{"); o.Prop("item"); o.Str(c.Item);
                    o.Raw(","); o.Prop("wrap"); o.Str(c.Wrap);
                    if (c.File != null) { o.Raw(","); o.Prop("file"); o.Str(c.File); o.Raw(","); o.Prop("verts"); o.Int(c.Verts); o.Raw(","); o.Prop("via"); o.Str(c.Via); }
                    if (c.Skipped != null) { o.Raw(","); o.Prop("skipped"); o.Str(c.Skipped); }
                    o.Raw("}");
                }
                o.Raw("]");
                o.Raw(","); o.Prop("props"); o.Raw("[");
                for (int i = 0; i < props.Count; i++)
                {
                    PropEntry p = props[i];
                    if (i > 0) o.Raw(",");
                    o.Raw("{"); o.Prop("atom"); o.Str(p.Atom);
                    o.Raw(","); o.Prop("why"); o.Str(p.Why);
                    ManifestStrings(o, "files", p.Files);
                    ManifestStrings(o, "skipped", p.Skipped);
                    o.Raw("}");
                }
                o.Raw("]");
                o.Raw(","); o.Prop("textures"); o.Raw("{"); o.Prop("encoder"); o.Str(encoder);
                o.Raw(","); o.Prop("files"); o.Raw("[");
                for (int i = 0; i < textures.Count; i++)
                {
                    TextureEntry t = textures[i];
                    if (i > 0) o.Raw(",");
                    o.Raw("{"); o.Prop("file"); o.Str(t.File);
                    o.Raw(","); o.Prop("source"); o.Str(t.Source);
                    o.Raw(","); o.Prop("width"); o.Int(t.Width);
                    o.Raw(","); o.Prop("height"); o.Int(t.Height);
                    o.Raw(","); o.Prop("bytes"); o.Int(t.Bytes);
                    o.Raw("}");
                }
                o.Raw("]");
                ManifestStrings(o, "failed", failedTex);
                o.Raw(","); o.Prop("managedHeapBefore"); o.Int(heapBefore);
                o.Raw(","); o.Prop("managedHeapAfter"); o.Int(heapAfter);
                o.Raw("}");
                o.Raw(","); o.Prop("files"); o.Raw("[");
                for (int i = 0; i < files.Count; i++)
                {
                    if (i > 0) o.Raw(",");
                    o.Raw("{"); o.Prop("path"); o.Str(files[i].Key);
                    o.Raw(","); o.Prop("bytes"); o.Int(files[i].Value);
                    o.Raw("}");
                }
                o.Raw("]");
                ManifestStrings(o, "log", log);
                o.Raw("}");
            });
        }

        JSONClass FaceReport(ExportRun r)
        {
            var c = new JSONClass();
            foreach (FaceHold h in r.Face)
            {
                var e = new JSONClass();
                e["held"] = BoolNode(h.Held);
                if (h.Before != null) e["before"] = h.Before;
                if (h.Why != null) e["why"] = h.Why;
                c[h.Storable + "." + h.Param] = e;
            }
            return c;
        }

        static JSONNode LongNode(long v)
        {
            return new JSONData(v.ToString(System.Globalization.CultureInfo.InvariantCulture));
        }

        /// <summary>G-041: `driven` (capped like every list) and its count; how far the scan got
        /// (`driverScan`: complete, formulas only, failed, not run); how many morphs VaM was found
        /// driving (-1: the scan failed or did not run), and why it failed.</summary>
        static void ExportDrivenReport(ExportRun r, JSONClass c)
        {
            c["driven"] = ExportList(r.Driven);
            c["drivenCount"].AsInt = r.Driven.Count;
            c["driverScan"] = r.DriverScan;
            c["vamDrivenMorphs"].AsInt = r.VamDriven;
            // Drivers by kind (review round 1, M1): a broken component resolution must show as 0
            // here even when eyelids or formulas keep the total above 0.
            var by = new JSONClass();
            by["component"].AsInt = r.VamDrivenComponent;
            by["eyelid"].AsInt = r.VamDrivenEyelid;
            by["formula"].AsInt = r.VamDrivenFormula;
            c["vamDrivenBy"] = by;
            if (r.DriverScanError != null) c["driverScanError"] = r.DriverScanError;
        }

        JSONClass ExportReport(ExportRun r)
        {
            var c = new JSONClass();
            c["path"] = r.Rel;
            long total = 0;
            int nFiles;
            lock (r.FilesLock)
            {
                foreach (KeyValuePair<string, long> f in r.Files) total += f.Value;
                nFiles = r.Files.Count;
            }
            c["files"].AsInt = nFiles;
            c["totalBytes"] = LongNode(total);
            c["nUV"].AsInt = r.NUV;
            c["nBase"].AsInt = r.NBase;
            c["uvToBaseMissing"].AsInt = r.UvMissing;
            c["submeshes"].AsInt = r.Submeshes;
            c["bones"].AsInt = r.Bones;
            c["boneRestMaxOffsetM"] = FloatNode(r.BoneMaxOffset);
            c["weightNodes"].AsInt = r.WeightNodes;
            c["weightSource"] = r.WeightSource ?? "";
            c["scale"] = FloatNode(r.Scale);
            c["baselineJitterM"] = FloatNode(r.Jitter);
            c["physicsFrozen"] = BoolNode(r.PhysicsFrozen);
            var clothing = new JSONArray();
            for (int i = 0; i < r.Clothing.Count && i < ExportReportCap; i++)
            {
                ClothingEntry e = r.Clothing[i];
                var j = new JSONClass();
                j["item"] = e.Item;
                j["wrap"] = e.Wrap;
                if (e.File != null) { j["file"] = e.File; j["verts"].AsInt = e.Verts; j["via"] = e.Via; }
                if (e.Skipped != null) j["skipped"] = e.Skipped;
                clothing.Add(j);
            }
            c["clothing"] = clothing;
            c["clothingCount"].AsInt = r.Clothing.Count;
            var props = new JSONArray();
            for (int i = 0; i < r.PropsReport.Count && i < ExportReportCap; i++)
            {
                PropEntry e = r.PropsReport[i];
                var j = new JSONClass();
                j["atom"] = e.Atom;
                j["why"] = e.Why;
                j["files"] = ExportList(e.Files);
                if (e.Skipped.Count > 0) j["skipped"] = ExportList(e.Skipped);
                props.Add(j);
            }
            c["props"] = props;
            c["propsCount"].AsInt = r.PropsReport.Count;
            var tx = new JSONClass();
            lock (r.TextureLock) tx["written"].AsInt = r.TextureReport.Count;
            tx["failed"] = ExportList(r.FailedTextures);
            tx["encoder"] = r.Encoder ?? "";
            if (r.HeapBefore >= 0 && r.HeapAfter >= 0) tx["managedHeapGrowthBytes"] = LongNode(r.HeapAfter - r.HeapBefore);
            c["textures"] = tx;
            var sh = new JSONClass();
            sh["written"].AsInt = r.ShapesWritten;
            sh["failed"] = ExportList(r.FailedShapes);
            c["shapes"] = sh;
            c["zeroed"].AsInt = r.Zeroed.Count;
            c["unresolved"] = ExportList(r.Unresolved);
            c["unresolvedCount"].AsInt = r.Unresolved.Count;
            c["notHeld"] = ExportList(r.NotHeld);
            c["notHeldCount"].AsInt = r.NotHeld.Count;
            ExportDrivenReport(r, c);
            c["faceHeld"] = FaceReport(r);
            c["seconds"] = FloatNode(Time.realtimeSinceStartup - r.Started);
            c["longestStepMs"] = FloatNode((float)r.LongestStepMs);
            c["meansWhat"] = "A complete export of " + r.Uid + " in " + r.Rel + " (export.json lists every file). "
                + "notHeld non-empty: a morph or face param did not hold, or did not go back a frame after "
                + "the restore; a zero-list or shape value VaM's own driver overrode is here too, the "
                + "driver named (what was exported is not what was asked). driven: a `rest` zero or a "
                + "restore that VaM undid on a morph it writes every frame itself (a soft-body, "
                + "bone-angle, eyelid or formula driver, named) -- expected, not a failure; "
                + "vamDrivenMorphs counts the morphs VaM drove, vamDrivenBy its drivers by kind (a morph with "
                + "two counts twice), driverScan how far that scan got. unresolved: a name that did not resolve (ambiguous names are refused, not "
                + "guessed). baselineJitterM: how far two snapshots of the unchanged body differ -- shape "
                + "deltas below it are noise. textures.failed / props[].skipped: what was not written, and why.";
            return c;
        }
    }
}
