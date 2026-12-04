// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// vam-mcp G-034 (spec docs/superpowers/specs/2026-11-28-undo-design.md): the bridge half of a
// per-change undo. The undo STACK is the hub's (it knows whose session a change was); the bridge
// knows the SCENE, so it does the two things only it can do in the frame it writes:
//
//  * on a write the hub flags (`undoRecord`), report what the write REPLACED -- read in the same
//    main-thread step, before the write, so nothing can land between the read and the set -- and
//    the scene and atom epochs the change was made under;
//  * on a revert, check the hub's guards BEFORE writing anything: the same scene (a load, a
//    restore, New Scene or a merge moves the generation), the same atom object (VaM pools a removed
//    Person and can hand the same object back under the same uid -- MeshOps' removal count sees
//    that), the same morph, and the value the change left (someone changed it since).
//
// THE PROTOTYPE'S DEFECTS THIS EXISTS NOT TO REPEAT (lessons U-02, U-03, U-06): vamctl's stack had
// no scene key, so a revert after a load wrote into another scene; and a morph revert restored the
// value but left the slider range VaM had widened. Range order, from the IL of JSONStorableFloat:
// set_min/set_max only store the bound and set the sliders' min/maxValue -- they never touch val --
// so the value goes back FIRST (it lies inside the widened range) and the bounds SECOND; with the
// value inside the old range, no Unity slider clamps it.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Collections.Generic;
using System.Globalization;
using SimpleJSON;
using UnityEngine;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        //: Minted when the plugin loads, so a VaM restart can never match an epoch recorded before it.
        readonly string _undoInstance = Guid.NewGuid().ToString("N").Substring(0, 12);
        //: Moves when a load STARTS and when one COMPLETES. Even reloading the same file is a new
        //: generation: the atoms an entry pointed at are gone.
        int _sceneGeneration;
        //: Review I1: an atom OBJECT's serial, minted the first time an undo sees it. A removal
        //: count alone is 0 for a NEW object that takes a freed uid (a Cube re-added, an atom
        //: renamed onto it) -- the same 0 the original had. Bounded by the atoms a session makes.
        readonly Dictionary<Atom, int> _undoAtomSerials = new Dictionary<Atom, int>();
        int _nextUndoAtomSerial = 1;

        //: The position a revert's "changed since" check allows: the transform held tolerance.
        const float UndoPositionToleranceM = TransformHeldToleranceM;
        //: Per Euler axis, wrapped. Errs only toward a refusal: close triples are close rotations.
        const float UndoRotationToleranceDeg = 2f;

        static readonly string[] UndoGuardArgs = {
            "undoExpectSceneEpoch", "undoExpectAtomEpoch", "undoExpectValue", "undoExpectMorph",
            "undoExpectPosition", "undoExpectRotation",
        };

        void BumpSceneGeneration() { _sceneGeneration++; }

        string UndoSceneEpoch()
        {
            return _undoInstance + "." + _sceneGeneration.ToString(CultureInfo.InvariantCulture);
        }

        /// <summary>Which atom OBJECT, and how many times it was removed: "serial.removals". The
        /// hub treats it as opaque. A pooled Person handed back under its uid keeps its serial
        /// and moves its removal count; a new object under the same uid gets a new serial.</summary>
        string UndoAtomEpoch(Atom atom)
        {
            if (atom == null) return "0.0";
            int serial;
            if (!_undoAtomSerials.TryGetValue(atom, out serial))
            {
                serial = _nextUndoAtomSerial++;
                _undoAtomSerials[atom] = serial;
            }
            return serial.ToString(CultureInfo.InvariantCulture) + "."
                + RemovalsOf(atom).ToString(CultureInfo.InvariantCulture);
        }

        static bool UndoGuarded(JSONNode args)
        {
            for (int i = 0; i < UndoGuardArgs.Length; i++)
                if (HasNode(args[UndoGuardArgs[i]])) return true;
            return false;
        }

        void AddUndoEpochs(JSONClass content, Atom atom)
        {
            content["undoSceneEpoch"] = UndoSceneEpoch();
            content["undoAtomEpoch"] = UndoAtomEpoch(atom);
        }

        /// <summary>A flagged move's undo fields: the absolute pose it replaced (published as
        /// `before`) and the epochs it was made under (the hub's own: it strips them).</summary>
        static void AddUndoPose(JSONClass reply, Vector3 position, Vector3 rotation, string sceneEpoch,
                                string atomEpoch)
        {
            var was = new JSONClass();
            was["position"] = Vec3Node(position);
            was["rotation"] = Vec3Node(rotation);
            reply["before"] = was;
            reply["undoSceneEpoch"] = sceneEpoch;
            reply["undoAtomEpoch"] = atomEpoch;
        }

        /// <summary>A revert's guards ran and passed (the hub refuses to pop without this).</summary>
        static void MarkUndoGuarded(JSONClass reply) { reply["undoGuarded"].AsBool = true; }

        /// <summary>The scene / atom epoch half of a revert's guards: null when they pass (or were
        /// not sent), else the refusal, with `undoStale` naming which one moved.</summary>
        JSONNode UndoStaleRefusal(JSONNode args, Atom atom)
        {
            JSONNode scene = args["undoExpectSceneEpoch"];
            if (HasNode(scene) && scene.Value != UndoSceneEpoch())
                return UndoRefusal("scene", atom,
                    "refused: the scene changed since this change was made (a scene load, a "
                    + "restore, New Scene or a merge). Nothing was written.");
            JSONNode atomEpoch = args["undoExpectAtomEpoch"];
            if (HasNode(atomEpoch) && atomEpoch.Value != UndoAtomEpoch(atom))
                return UndoRefusal("atom", atom,
                    "refused: the atom '" + (atom != null ? atom.uid : "") + "' was removed "
                    + "since this change was made (the atom there now is not the one it changed). "
                    + "Nothing was written.");
            return null;
        }

        /// <summary>A stale refusal, with the CURRENT epochs: the hub drops every entry not under
        /// them (review m3), not only the one it tried.</summary>
        JSONNode UndoRefusal(string stale, Atom atom, string message)
        {
            var c = new JSONClass();
            c["undoStale"] = stale;
            AddUndoEpochs(c, atom);
            return Err("precondition_failed", message, c);
        }

        static JSONNode UndoConflict(string what, JSONNode current, JSONNode expected)
        {
            var c = new JSONClass();
            var conflict = new JSONClass();
            conflict["current"] = current ?? new JSONData("");
            conflict["expected"] = expected ?? new JSONData("");
            c["undoConflict"] = conflict;
            return Err("precondition_failed",
                "refused: " + what + " changed since this change was made (another session, "
                + "the user, an animation or physics). Nothing was written; force: true reverts it "
                + "anyway.", c);
        }

        /// <summary>A param's current value in the shape get_param returns it, or null when the
        /// storable has no such param. The one reader get_param, the before-capture and the
        /// "changed since" check share.</summary>
        static JSONNode ParamNow(JSONStorable st, string param)
        {
            var f = st.GetFloatJSONParam(param);
            if (f != null) return FloatNode(f.val);
            var b = st.GetBoolJSONParam(param);
            if (b != null) return BoolNode(b.val);
            var s = st.GetStringJSONParam(param);
            if (s != null) return StrNode(s.val);
            var ch = st.GetStringChooserJSONParam(param);
            if (ch != null) return StrNode(st.GetStringChooserParamValue(param));
            var u = st.GetUrlJSONParam(param);
            if (u != null) return StrNode(st.GetUrlParamValue(param));
            var c = st.GetColorJSONParam(param);
            if (c != null) return ColorNode(st.GetColorParamValue(param));
            var v3 = st.GetVector3JSONParam(param);
            if (v3 != null) return Vec3Node(st.GetVector3ParamValue(param));
            return null;
        }

        /// <summary>Does the param still hold `expect` (what the change left)? Compared the way
        /// set_param's own read-back judges each kind: a float relatively (1e-4), a colour in HSV
        /// (hue ignored without saturation), a vector per component, the rest exactly. An
        /// expectation that does not parse for the param's kind never matches.</summary>
        static bool UndoValueMatches(JSONStorable st, string param, JSONNode expect,
                                     out JSONNode current)
        {
            current = ParamNow(st, param);
            if (current == null) return false;
            var f = st.GetFloatJSONParam(param);
            if (f != null)
            {
                float e;
                return float.TryParse(expect.Value, NumberStyles.Float, CultureInfo.InvariantCulture,
                                      out e) && NearlyEqual(f.val, e);
            }
            var b = st.GetBoolJSONParam(param);
            if (b != null)
            {
                string e = (expect.Value ?? "").ToLowerInvariant();
                return (e == "true" || e == "false") && (e == "true") == b.val;
            }
            if (st.GetColorJSONParam(param) != null)
            {
                HSVColor e;
                string why;
                return TryParseColorNode(expect, out e, out why)
                    && HsvNearlyEqual(st.GetColorParamValue(param), e);
            }
            if (st.GetVector3JSONParam(param) != null)
            {
                Vector3 e;
                string why;
                return TryParamVec3(expect, out e, out why)
                    && Vec3NearlyEqual(st.GetVector3ParamValue(param), e);
            }
            return current.Value == (expect.Value ?? "");
        }

        /// <summary>The param half of a revert's guards, checked before anything is written: null
        /// when every guard sent passes.</summary>
        JSONNode UndoParamRefusal(JSONNode args, Atom atom, JSONStorable st, string param)
        {
            JSONNode stale = UndoStaleRefusal(args, atom);
            if (stale != null) return stale;
            JSONNode morphUid = args["undoExpectMorph"];
            if (HasNode(morphUid))
            {
                var f = st.GetFloatJSONParam(param);
                var dcs = st as DAZCharacterSelector;
                DAZMorph morph = f != null && dcs != null ? MorphOfControl(dcs, f) : null;
                if (morph == null || (morph.uid ?? "") != morphUid.Value)
                    return Err("precondition_failed",
                        "refused: '" + param + "' reaches "
                        + (morph == null ? "no morph" : "the morph '" + (morph.uid ?? "") + "'")
                        + " now, not '" + morphUid.Value + "', the morph the change was made to. "
                        + "Nothing was written.");
            }
            JSONNode expect = args["undoExpectValue"];
            if (HasNode(expect))
            {
                JSONNode current;
                if (!UndoValueMatches(st, param, expect, out current))
                    return UndoConflict("'" + param + "'", current, expect);
            }
            return null;
        }

        /// <summary>The transform half of a revert's guards, checked before the move's coroutine
        /// starts (so a refusal moves nothing): null when every guard sent passes.</summary>
        JSONNode UndoTransformRefusal(JSONNode args, Atom atom, FreeControllerV3 fc)
        {
            JSONNode stale = UndoStaleRefusal(args, atom);
            if (stale != null) return stale;
            JSONNode rawPos = args["undoExpectPosition"], rawRot = args["undoExpectRotation"];
            Vector3 wantPos = new Vector3(), wantRot = new Vector3();
            string why;
            if (HasNode(rawPos) && !TryParamVec3(rawPos, out wantPos, out why))
                return Err("bad_request", "undoExpectPosition: " + why);
            if (HasNode(rawRot) && !TryParamVec3(rawRot, out wantRot, out why))
                return Err("bad_request", "undoExpectRotation: " + why);
            Transform t = fc.transform;
            bool posOk = !HasNode(rawPos)
                || Vector3.Distance(t.position, wantPos) <= UndoPositionToleranceM;
            bool rotOk = !HasNode(rawRot)
                || EulerNear(t.rotation.eulerAngles, wantRot, UndoRotationToleranceDeg);
            if (posOk && rotOk) return null;
            var current = new JSONClass();
            current["position"] = Vec3Node(t.position);
            current["rotation"] = Vec3Node(t.rotation.eulerAngles);
            var expected = new JSONClass();
            if (HasNode(rawPos)) expected["position"] = Vec3Node(wantPos);
            if (HasNode(rawRot)) expected["rotation"] = Vec3Node(wantRot);
            return UndoConflict("the pose of '" + fc.name + "' on '" + atom.uid + "'", current,
                                expected);
        }

        /// <summary>set_param with the undo half around it. Unflagged and unguarded, it is exactly
        /// the old op. Flagged, the reply is always an object with `before` and the epochs;
        /// guarded, the guards run first and a pass says `undoGuarded`.</summary>
        JSONNode SetParam(JSONNode args)
        {
            bool record = _Truthy(args["undoRecord"]);
            bool guarded = UndoGuarded(args);
            if (!record && !guarded) return SetParamCore(args);

            string err;
            JSONStorable st = ResolveStorable(args, out err);
            if (st == null) return Err("item_missing", err);
            Atom atom = ResolveAtom(args, out err);
            string param = args["param"].Value;
            if (guarded)
            {
                JSONNode refusal = UndoParamRefusal(args, atom, st, param);
                if (refusal != null) return refusal;
            }
            JSONNode before = record ? ParamNow(st, param) : null;

            JSONNode r = SetParamCore(args);
            if (!_Truthy(r["ok"])) return r;

            JSONClass content = r["content"] as JSONClass;
            if (content == null || !content.HasKey("value"))
            {
                // A bare read-back (or a vector / colour node, which has no `value` key) becomes
                // the object every flagged reply is.
                var wrapped = new JSONClass();
                wrapped["value"] = r["content"];
                content = wrapped;
            }
            if (guarded)
            {
                RestoreUndoRange(args, st, param, content);
                MarkUndoGuarded(content);
            }
            if (record)
            {
                if (!content.HasKey("before") && before != null) content["before"] = before;
                AddUndoEpochs(content, atom);
            }
            r["content"] = content;
            return r;
        }

        /// <summary>U-06: a revert of a change VaM widened puts the old range back, after the value
        /// (see the header), and only around a value it can hold.</summary>
        static void RestoreUndoRange(JSONNode args, JSONStorable st, string param, JSONClass content)
        {
            JSONNode rawMin = args["undoRestoreMin"], rawMax = args["undoRestoreMax"];
            if (!HasNode(rawMin) && !HasNode(rawMax)) return;
            float lo, hi;
            var f = st.GetFloatJSONParam(param);
            if (f == null
                || !float.TryParse(rawMin.Value, NumberStyles.Float, CultureInfo.InvariantCulture, out lo)
                || !float.TryParse(rawMax.Value, NumberStyles.Float, CultureInfo.InvariantCulture, out hi)
                || float.IsNaN(lo) || float.IsNaN(hi) || float.IsInfinity(lo) || float.IsInfinity(hi)
                || lo > hi)
            {
                content["rangeRestored"].AsBool = false;
                content["rangeNote"] = "the range to restore was not a float range for this param";
                return;
            }
            bool inside = (f.val >= lo || NearlyEqual(f.val, lo)) && (f.val <= hi || NearlyEqual(f.val, hi));
            if (!inside)
            {
                content["rangeRestored"].AsBool = false;
                content["rangeNote"] = "the value " + Num(f.val) + " lies outside the range to "
                    + "restore [" + Num(lo) + ", " + Num(hi) + "], so the range was left at ["
                    + Num(f.min) + ", " + Num(f.max) + "]";
                return;
            }
            f.min = lo;
            f.max = hi;
            content["rangeRestored"].AsBool = true;
            content["min"] = FloatNode(f.min);
            content["max"] = FloatNode(f.max);
        }

        /// <summary>U-07: a colour from the object get_param returns ({h, s, v}; `rgb` is ignored
        /// when all three are there), set exactly in HSV; anything else through the text parser.</summary>
        static bool TryParseColorNode(JSONNode raw, out HSVColor hsv, out string why)
        {
            var obj = raw as JSONClass;
            if (obj != null && HasNode(obj["h"]) && HasNode(obj["s"]) && HasNode(obj["v"]))
            {
                hsv = new HSVColor();
                why = null;
                float h, s, v;
                if (!float.TryParse(obj["h"].Value, NumberStyles.Float, CultureInfo.InvariantCulture, out h)
                    || !float.TryParse(obj["s"].Value, NumberStyles.Float, CultureInfo.InvariantCulture, out s)
                    || !float.TryParse(obj["v"].Value, NumberStyles.Float, CultureInfo.InvariantCulture, out v))
                {
                    why = "h, s and v must be numbers";
                    return false;
                }
                if (!(h >= 0f && h <= 1f && s >= 0f && s <= 1f && v >= 0f && v <= 1f))
                {
                    why = "h, s and v must each be between 0 and 1";
                    return false;
                }
                hsv.H = h;
                hsv.S = s;
                hsv.V = v;
                return true;
            }
            if (obj != null && HasNode(obj["rgb"])) return TryParseColor(obj["rgb"].Value, out hsv, out why);
            return TryParseColor(raw == null ? null : raw.Value, out hsv, out why);
        }

        /// <summary>Two Euler triples within `tolDeg` on every axis, each difference wrapped into
        /// [-180, 180). Close triples are close rotations, so this errs only toward "not near".</summary>
        static bool EulerNear(Vector3 a, Vector3 b, float tolDeg)
        {
            return AngleNear(a.x, b.x, tolDeg) && AngleNear(a.y, b.y, tolDeg)
                && AngleNear(a.z, b.z, tolDeg);
        }

        static bool AngleNear(float a, float b, float tolDeg)
        {
            double d = (a - b) % 360.0;
            if (d >= 180.0) d -= 360.0;
            if (d < -180.0) d += 360.0;
            return Math.Abs(d) <= tolDeg;
        }
    }
}
