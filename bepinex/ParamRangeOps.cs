// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// set_param on a FLOAT says what VaM did to its RANGE, and on a MORPH says which morph it reached
// and what it held before.
//
// THE MECHANISM, from the IL of JSONStorableFloat.InternalSetVal: a CONSTRAINED float clamps the
// value to [min, max]; an UNCONSTRAINED one stores it and then GROWS min/max to fit it. Both are
// VaM's own setter working as designed, so neither is undone here -- real content drives morphs
// past their UI range on purpose -- but without a note both would come back as a bare
// {"result":"5"}, and a caller could not tell "set 5" from "set 5 and stretched a 0..1 morph to
// 0..5".
//
// THE MORPH PATH. DAZCharacterSelector.ResyncMorphRegistry registers each active morph's jsonFloat as
// "morph: <display name>" ("morphOtherGender: " for the other bank) with altName = the display name,
// and SKIPS a name already registered -- so a param name reaches exactly one morph, and this finds
// it by REFERENCE (the registered control is the morph's own jsonFloat), never by name text.
//
// A MORPH WITHOUT A PARAM. The registry lists what the morph UI lists, which is only the morphs with
// `visible` on (IL: GenerateDAZMorphsControlUI.ResyncMorphs). A hidden morph has its own control,
// named by the display name, and no param; FloatParam reaches it by that name. Many hidden morphs are
// driven: a formula of another morph, or a component on the Person, writes them every frame.
//
// Keep ASCII, Mono-2.0/.NET-3.5, C#5.
using System;
using System.Globalization;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        JSONNode SetFloatParam(JSONStorable st, string param, JSONStorableFloat f, float wantF)
        {
            // NaN / +-Infinity parse as floats, and VaM's setter would STORE them (an
            // unconstrained float's max would become +inf). No slider wants one; nothing is written.
            if (float.IsNaN(wantF) || float.IsInfinity(wantF))
                return Err("bad_request",
                    "set '" + param + "': " + Num(wantF) + " is not a finite number; nothing was "
                    + "written");
            float beforeF = f.val;
            float origMin = f.min, origMax = f.max;
            bool constrained = f.constrained;
            f.val = wantF;
            float afterF = f.val;                           // read-back (verify by effect)

            bool outside = wantF < origMin && !NearlyEqual(wantF, origMin)
                || wantF > origMax && !NearlyEqual(wantF, origMax);
            bool landed = NearlyEqual(afterF, wantF);
            // Widened: VaM's unconstrained setter took a value outside the range it had.
            bool widened = !constrained && outside && landed;
            // Clamped: a constrained float took the bound instead -- INCLUDING the bound it already
            // held, which the bare read-back judge would call "no effect" when the write DID land.
            // Directional: a value above the range clamps to MAX, below it to MIN. A
            // float that stayed at the OTHER bound ignored the write, and that is no effect.
            bool clamped = constrained && outside && !landed
                && NearlyEqual(afterF, wantF > origMax ? origMax : origMin);

            if (!clamped
                && JudgeReadBack(landed, NearlyEqual(afterF, beforeF)) == ReadBack.NoEffect)
                return NoEffectErr(param,
                    wantF.ToString("R", CultureInfo.InvariantCulture),
                    afterF.ToString("R", CultureInfo.InvariantCulture));

            DAZCharacterSelector dcs = st as DAZCharacterSelector;
            DAZMorph morph = dcs != null ? MorphOfControl(dcs, f) : null;
            if (!widened && !clamped && morph == null) return Ok(FloatNode(afterF));

            var o = new JSONClass();
            o["value"] = FloatNode(afterF);
            o["before"] = FloatNode(beforeF);
            o["min"] = FloatNode(f.min);
            o["max"] = FloatNode(f.max);
            o["rangeWidened"].AsBool = widened;
            o["clamped"].AsBool = clamped;
            if (widened)
            {
                o["origMin"] = FloatNode(origMin);
                o["origMax"] = FloatNode(origMax);
                o["note"] = "VaM's own setter widened this param's range from ["
                    + Num(origMin) + ", " + Num(origMax) + "] to [" + Num(f.min) + ", " + Num(f.max)
                    + "] to take " + Num(wantF) + ". The value is kept; a value outside the range it "
                    + "was made for often distorts (a morph in particular). Set it back inside the "
                    + "old range if that was not intended.";
            }
            if (clamped)
            {
                o["requested"] = FloatNode(wantF);
                o["note"] = "this param is constrained to [" + Num(origMin) + ", " + Num(origMax)
                    + "], so VaM clamped " + Num(wantF) + " to " + Num(afterF) + ".";
            }
            if (morph != null)
            {
                var m = new JSONClass();
                m["uid"] = morph.uid ?? "";
                m["displayName"] = morph.resolvedDisplayName ?? "";
                m["region"] = morph.resolvedRegionName ?? "";
                m["package"] = morph.packageUid ?? "";
                o["morph"] = m;
                o["valueMeans"] = "the morph's CONTROL read back (VaM applies it to the mesh on the "
                    + "next frame): vam_core_mesh_delta or a capture shows the surface.";
                string warn = MaleMorphWarning(dcs, morph);
                if (!morph.visible)
                    warn = (warn == null ? "" : warn + " ")
                        + "VaM hides this morph from its morph list. It drives many of these itself "
                        + "and puts its own value back on the next frame: vam_core_watch mode hold "
                        + "says whether this one stays. The value is not saved with a scene or a "
                        + "look, and loading one does not reset it.";
                if (warn != null) o["warning"] = warn;
            }
            return Ok(o);
        }

        static string Num(float v) { return v.ToString("R", CultureInfo.InvariantCulture); }

        /// <summary>The float a name reaches on a storable: the registered param, else, on a
        /// Person's `geometry`, the control of a hidden morph. Null when no float answers to it. Every
        /// tool that takes a float param by name resolves it here, so they all reach the same
        /// ones.</summary>
        static JSONStorableFloat FloatParam(JSONStorable st, string param)
        {
            JSONStorableFloat f = st.GetFloatJSONParam(param);
            if (f != null) return f;
            var dcs = st as DAZCharacterSelector;
            if (dcs == null || string.IsNullOrEmpty(param)) return null;
            // A param of another kind keeps its name.
            if (st.GetBoolJSONParam(param) != null || st.GetStringJSONParam(param) != null
                || st.GetStringChooserJSONParam(param) != null || st.GetUrlJSONParam(param) != null
                || st.GetColorJSONParam(param) != null || st.GetVector3JSONParam(param) != null)
                return null;
            DAZMorphBank[] banks;
            try { banks = MorphBanks(dcs); }
            catch (Exception) { return null; }
            for (int b = 0; b < banks.Length; b++)
            {
                if (banks[b] == null || banks[b].morphs == null) continue;
                foreach (DAZMorph m in banks[b].morphs)
                    if (m != null && !m.visible && m.jsonFloat != null && m.jsonFloat.name == param)
                        return m.jsonFloat;
            }
            return null;
        }

        /// <summary>The name that sets this morph and no other, or "" when there is none: it has no
        /// control yet, or its control's name reaches another morph or param. It never asks VaM's
        /// display-name lookup, which could load another package's morph of the same name.</summary>
        static string MorphParamName(DAZCharacterSelector dcs, DAZMorph morph)
        {
            if (morph.jsonFloat == null) return "";
            string name = morph.jsonFloat.name ?? "";
            JSONStorableFloat reached = FloatParam(dcs, name);
            // A visible morph no name reaches yet is a package morph VaM has just activated. VaM
            // registers it when it next rebuilds its lists, and it answers to this name from then on.
            if (reached == null && morph.visible) return name;
            return ReferenceEquals(reached, morph.jsonFloat) ? name : "";
        }

        /// <summary>The morph whose control IS this float, by reference. The bank walk
        /// comes FIRST: GetMorphByDisplayName DEMAND-ACTIVATES what it finds (IL: Init ->
        /// _morphsByDisplayName -> DemandActivateMorph), so asking the wrong bank for a name would
        /// load an unrelated same-named package morph. Only a morph VaM has not added to
        /// `morphs` yet falls through to the lookup, and only in the bank(s) the param's own prefix
        /// names. Null: not a morph.</summary>
        static DAZMorph MorphOfControl(DAZCharacterSelector dcs, JSONStorableFloat f)
        {
            DAZMorphBank[] banks;
            try { banks = MorphBanks(dcs); }
            catch (Exception) { return null; }
            for (int b = 0; b < banks.Length; b++)
            {
                if (banks[b] == null || banks[b].morphs == null) continue;
                foreach (DAZMorph m in banks[b].morphs)
                    if (m != null && ReferenceEquals(m.jsonFloat, f)) return m;
            }
            string name = f.name ?? "";
            if (string.IsNullOrEmpty(f.altName)) return null;
            // ResyncMorphRegistry (IL): "morph: " = this gender's banks (1-3), "morphOtherGender: "
            // = morphBank1OtherGender. Anything else is not a morph control.
            int from, to;
            if (name.StartsWith("morphOtherGender: ", StringComparison.Ordinal)) { from = 3; to = 3; }
            else if (name.StartsWith("morph: ", StringComparison.Ordinal)) { from = 0; to = 2; }
            else return null;
            for (int b = from; b <= to && b < banks.Length; b++)
            {
                if (banks[b] == null) continue;
                DAZMorph m = null;
                try { m = banks[b].GetMorphByDisplayName(f.altName); }
                catch (Exception) { }
                // A namesake that is not ours: move on to the next bank of this prefix. Its
                // activation has already happened -- VaM's lookup does that.
                if (m != null && ReferenceEquals(m.jsonFloat, f)) return m;
            }
            return null;
        }

        /// <summary>A morph from a package's /male/ folder on a FEMALE Person whose
        /// "Use Male Morphs on Female" is off. By the uid PATH only: on a female, universal morphs
        /// report from the other-gender bank too, so bank membership says nothing.
        /// The setting is read from the LIVE param; when it cannot be read, nothing is claimed.</summary>
        static string MaleMorphWarning(DAZCharacterSelector dcs, DAZMorph morph)
        {
            string uid = morph.uid ?? "";
            if (uid.IndexOf("/male/", StringComparison.OrdinalIgnoreCase) < 0) return null;
            if (dcs.gender != DAZCharacterSelector.Gender.Female) return null;
            JSONStorableBool umm = null;
            try { umm = dcs.GetBoolJSONParam("useMaleMorphsOnFemale"); }
            catch (Exception) { }
            if (umm == null || umm.val) return null;
            return "a morph from a male folder on a female Person while 'Use Male Morphs on Female' "
                + "(geometry useMaleMorphsOnFemale) is off: it may not render or save. Turn that on "
                + "first if this morph is meant to show.";
        }
    }
}
