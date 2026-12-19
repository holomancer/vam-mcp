// set_param compares its read-back with the request, and a write that did nothing is a failure.
//
// `vam_core_set_param` describes itself as "verified by read-back", so every kind of param has to
// COMPARE the value it reads back, not only return it: a param that ignored the write must not
// report ok with its unchanged value.
//
// The op measures the transition: after==want is VERIFIED, after!=want but moved is ADJUSTED (a
// clamp or a normalisation -- still a success, because the write landed), and after!=want with
// after==before is NO EFFECT, a failure, reported as `readback_mismatch` (except a constrained
// float clamped at the bound it already held, see SetParamRangeTests). A value that is not one of a
// chooser's choices is the caller's mistake and a `bad_request`, checked BEFORE the write: VaM's
// chooser stores any string, so its read-back would agree. Neither is `item_missing`, a retriable
// category that says the PARAM is missing.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class ReadBackTests
    {
        const string Uid = "Person";
        const string Id = "thing";

        static JSONStorable Storable(VamWorld w)
        {
            var atom = new Atom { uid = Uid };
            var st = new JSONStorable();
            atom.Stub_Storables[Id] = st;
            w.Controller.Stub_Atoms[Uid] = atom;
            return st;
        }

        static JSONNode Set(VamWorld w, string param, object value)
        {
            // Through Dispatch, not the method: the op is only useful if the WIRING reaches it, and a
            // direct call would not prove set_param is routed here at all.
            return w.Bridge.T_Dispatch(
                Payload("set_param", Args.Of("atom", Uid, "storable", Id, "param", param,
                                             "value", value)),
                "req-1");
        }

        static JSONClass Payload(string tool, JSONClass args)
        {
            var p = new JSONClass();
            p["tool"] = tool;
            p["arguments"] = args;
            return p;
        }

        /// <summary>A transform that refuses every write -- VaM's silent rejection.</summary>
        static float KeepOld(float incoming, float current) { return current; }

        // --- a param name that does not exist -------------------------------------------------
        // A mistyped param on a storable that EXISTS is `not_found`: the storable was found and the
        // name is simply wrong, which no retry can change. `item_missing` is a RETRIABLE category.

        [Fact]
        public void SET_on_a_param_name_that_does_not_exist_is_NOT_FOUND_not_retriable()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] = new JSONStorableFloat { min = 0f, max = 1f, val = 0.2f };

                JSONNode r = Set(w, "sise", 0.7f);

                Assert.Equal("not_found", r["category"].Value);
            }
        }

        [Fact]
        public void GET_of_a_param_name_that_does_not_exist_is_NOT_FOUND_not_retriable()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] = new JSONStorableFloat { min = 0f, max = 1f, val = 0.2f };

                JSONNode r = w.Bridge.T_Dispatch(
                    Payload("get_param", Args.Of("atom", Uid, "storable", Id, "param", "sise")), "req-1");

                Assert.Equal("not_found", r["category"].Value);
            }
        }

        // --- float -------------------------------------------------------------------------------

        [Fact]
        public void A_FLOAT_THAT_LANDS_is_VERIFIED()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] = new JSONStorableFloat { min = 0f, max = 1f, val = 0.2f };

                JSONNode r = Set(w, "size", 0.7f);

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal(0.7f, float.Parse(r["content"].Value,
                    System.Globalization.CultureInfo.InvariantCulture), 4);
            }
        }

        [Fact]
        public void A_FLOAT_THAT_DID_NOT_MOVE_AT_ALL_is_a_READBACK_MISMATCH()
        {
            // If a param that ignored the write answered ok with its old value, an agent would have
            // no signal that its change had not happened.
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] =
                    new JSONStorableFloat { min = 0f, max = 1f, val = 0.2f, Stub_Transform = KeepOld };

                JSONNode r = Set(w, "size", 0.7f);

                Assert.False(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Contains("NO EFFECT", r["error"].Value);
                // The stored value rides along, so the agent knows what it will actually read.
                Assert.Equal("0.2", r["content"]["stored"].Value);
                Assert.Equal("0.7", r["content"]["requested"].Value);
            }
        }

        [Fact]
        public void A_CLAMPED_FLOAT_is_a_SUCCESS_reporting_the_CLAMPED_value()
        {
            // A constrained slider refusing 5.0 and storing 1.0 is VaM working correctly, not a
            // failed write, so the verdict keeps "adjusted" apart from "no effect".
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] = new JSONStorableFloat
                {
                    min = 0f, max = 1f,
                    val = 0.2f,
                    Stub_Transform = delegate(float incoming, float current)
                    {
                        return incoming > 1f ? 1f : incoming;
                    },
                };

                JSONNode r = Set(w, "size", 5f);

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("1", r["content"].Value);
            }
        }

        [Fact]
        public void SETTING_A_FLOAT_TO_THE_VALUE_IT_ALREADY_HAS_is_a_SUCCESS()
        {
            // The case the check order exists for: after==before here, which is the NO-EFFECT shape,
            // but the value IS what was asked for. Testing after==want first is what gets this right,
            // and getting it wrong would fail every idempotent re-set.
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] =
                    new JSONStorableFloat { min = 0f, max = 1f, val = 0.5f, Stub_Transform = KeepOld };

                JSONNode r = Set(w, "size", 0.5f);

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]));
            }
        }

        [Fact]
        public void FLOAT_PRECISION_IS_NOT_A_MISMATCH()
        {
            // An exact != would fire on almost every float set. A tolerance is what keeps this check
            // meaningful rather than noise.
            using (var w = new VamWorld())
            {
                Storable(w).Stub_FloatParams["size"] = new JSONStorableFloat
                {
                    min = 0f, max = 1f,
                    val = 0f,
                    Stub_Transform = delegate(float incoming, float current)
                    {
                        return incoming + 1e-7f;   // the rounding a real store introduces
                    },
                };

                JSONNode r = Set(w, "size", 0.7f);

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]));
            }
        }

        // --- bool --------------------------------------------------------------------------------

        [Fact]
        public void A_BOOL_SET_TO_ZERO_TURNS_THE_PARAM_OFF_not_ON()
        {
            // `value` has no declared type in the published schema, so an agent may send 0 for a
            // bool. SimpleJSON's AsBool reads any non-empty unparseable string as true, so it would
            // turn the param ON; the op reads the value with _Truthy instead.
            using (var w = new VamWorld())
            {
                var flag = new JSONStorableBool();
                flag.val = true;
                Storable(w).Stub_BoolParams["enabled"] = flag;

                JSONNode r = Set(w, "enabled", 0);

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("false", r["content"].Value);
                Assert.False(flag.val);
            }
        }

        [Theory]
        [InlineData("no")]
        [InlineData("off")]
        [InlineData("false")]
        public void OTHER_DISABLING_WORDS_ALSO_TURN_IT_OFF(string raw)
        {
            using (var w = new VamWorld())
            {
                var flag = new JSONStorableBool();
                flag.val = true;
                Storable(w).Stub_BoolParams["enabled"] = flag;

                Set(w, "enabled", raw);

                Assert.False(flag.val);
            }
        }

        [Fact]
        public void A_BOOL_THAT_REFUSES_THE_WRITE_is_a_READBACK_MISMATCH()
        {
            using (var w = new VamWorld())
            {
                // A bool bound to a catalog item reports the ITEM's state, so an item that will not
                // activate is a bool that will not flip -- the real shape of this failure in VaM.
                var item = new DAZDynamicItem { active = false };
                Storable(w).Stub_BoolParams["clothing:x"] = new JSONStorableBool
                {
                    Stub_Item = item,
                    Stub_Transform = delegate(bool incoming, bool current) { return current; },
                };

                JSONNode r = Set(w, "clothing:x", true);

                Assert.False(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        // --- string ------------------------------------------------------------------------------

        [Fact]
        public void A_STRING_THAT_REFUSES_THE_WRITE_is_a_READBACK_MISMATCH()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_StringParams["label"] = new JSONStorableString
                {
                    val = "old",
                    Stub_Transform = delegate(string incoming, string current) { return current; },
                };

                JSONNode r = Set(w, "label", "new");

                Assert.False(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Equal("old", r["content"]["stored"].Value);
            }
        }

        [Fact]
        public void A_STRING_THAT_LANDS_is_VERIFIED()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_StringParams["label"] = new JSONStorableString { val = "old" };

                JSONNode r = Set(w, "label", "new");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("new", r["content"].Value);
            }
        }

        // --- chooser: two different failures -----------------------------------------------------

        [Fact]
        public void A_VALUE_OUTSIDE_THE_CHOICES_is_a_BAD_REQUEST_with_the_choices()
        {
            // The caller sent an invalid value: a retry cannot fix that, and the choice list can.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_ChooserParams["type"] = new JSONStorableStringChooser { val = "Spot" };
                st.Stub_ChooserChoices["type"] =
                    new System.Collections.Generic.List<string> { "Spot", "Point" };

                JSONNode r = Set(w, "type", "Banana");

                Assert.False(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("bad_request", r["category"].Value);
                Assert.Equal(2, r["choices"].Count);
                Assert.Equal("Spot", r["current"].Value);
                Assert.Equal("Spot", st.Stub_ChooserParams["type"].val);
            }
        }

        [Fact]
        public void A_LIST_FILLED_WHEN_IT_IS_OPENED_is_READ_AS_OPENING_IT_WOULD()
        {
            // Many choosers (an atom list, a file list) are only brought up to date when a person
            // opens them. A value that is valid by then must not be refused from the stale list.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                var ch = new JSONStorableStringChooser { val = "None" };
                st.Stub_ChooserParams["target"] = ch;
                st.Stub_ChooserChoices["target"] =
                    new System.Collections.Generic.List<string> { "None" };
                ch.Stub_OnPopupOpen = delegate
                {
                    st.Stub_ChooserChoices["target"] =
                        new System.Collections.Generic.List<string> { "None", "Cube" };
                };

                JSONNode r = Set(w, "target", "Cube");
                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString());
                Assert.Equal("Cube", ch.val);

                JSONNode refused = Set(w, "target", "Sphere");
                Assert.Equal("bad_request", refused["category"].Value);
                Assert.Equal(2, refused["choices"].Count);
                Assert.Equal("Cube", ch.val);
            }
        }

        [Theory]
        [InlineData(false)]
        [InlineData(true)]
        public void A_LIST_FILLED_BY_THE_POPUPS_OWN_EVENT_is_FILLED_TOO(bool alt)
        {
            // Plugins also fill the list from the dropdown's onOpenPopupHandlers (VaM's own
            // FloatParamRandomizer does, for its atom list), which the chooser knows nothing of.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                var ch = new JSONStorableStringChooser { val = "Person" };
                st.Stub_ChooserParams["atom"] = ch;
                st.Stub_ChooserChoices["atom"] =
                    new System.Collections.Generic.List<string> { "Person" };
                var popup = new UIPopup();
                if (alt) ch.popupAlt = popup; else ch.popup = popup;
                popup.onOpenPopupHandlers += delegate
                {
                    st.Stub_ChooserChoices["atom"] =
                        new System.Collections.Generic.List<string> { "Person", "Cube" };
                };

                JSONNode r = Set(w, "atom", "Cube");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString());
                Assert.Equal("Cube", ch.val);
                Assert.False(popup.visible);   // filled, not shown
            }
        }

        [Fact]
        public void A_LIST_OFFERING_ONLY_NONE_TAKES_ANY_VALUE()
        {
            // A CustomUnityAsset's assetName offers only "None" until its bundle has loaded, and VaM
            // applies the name it holds by then. Setting the url and then the name must work.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_ChooserParams["assetName"] = new JSONStorableStringChooser { val = "None" };
                st.Stub_ChooserChoices["assetName"] =
                    new System.Collections.Generic.List<string> { "None" };

                JSONNode r = Set(w, "assetName", "Assets/lamp.prefab");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString());
                Assert.Equal("Assets/lamp.prefab", r["content"].Value);
            }
        }

        [Fact]
        public void A_LIST_THAT_FAILS_TO_OPEN_is_STILL_A_BAD_REQUEST_and_SAYS_SO()
        {
            // Filling the list runs a plugin's own code, which can throw.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                var ch = new JSONStorableStringChooser { val = "Spot" };
                ch.Stub_OnPopupOpen = delegate { throw new System.InvalidOperationException("x"); };
                st.Stub_ChooserParams["type"] = ch;
                st.Stub_ChooserChoices["type"] =
                    new System.Collections.Generic.List<string> { "Spot", "Point" };

                JSONNode r = Set(w, "type", "Banana");

                Assert.Equal("bad_request", r["category"].Value);
                Assert.Contains("InvalidOperationException", r["error"].Value);
                Assert.Equal("Spot", ch.val);
            }
        }

        [Fact]
        public void A_LISTED_VALUE_is_SET_WITHOUT_OPENING_THE_LIST()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                bool opened = false;
                var ch = new JSONStorableStringChooser { val = "Spot" };
                ch.Stub_OnPopupOpen = delegate { opened = true; };
                st.Stub_ChooserParams["type"] = ch;
                st.Stub_ChooserChoices["type"] =
                    new System.Collections.Generic.List<string> { "Spot", "Point" };

                Assert.True(VamMcpBridge.T_Truthy(Set(w, "type", "Point")["ok"]));
                Assert.False(opened);
            }
        }

        [Theory]
        [InlineData("Auto", "Auto")]
        [InlineData("", null)]
        public void THE_DEFAULT_is_ACCEPTED_THOUGH_IT_IS_NOT_LISTED(string want, string defaultVal)
        {
            // VaM's own reset puts the default back, and a plugin often leaves it out of the list
            // (an empty one above all).
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                var ch = new JSONStorableStringChooser { val = "Spot", defaultVal = defaultVal };
                st.Stub_ChooserParams["type"] = ch;
                st.Stub_ChooserChoices["type"] =
                    new System.Collections.Generic.List<string> { "Spot", "Point" };

                JSONNode r = Set(w, "type", want);

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString());
                Assert.Equal(want, ch.val);
            }
        }

        [Fact]
        public void THE_VALUE_IT_ALREADY_HOLDS_is_ACCEPTED_THOUGH_IT_IS_NOT_LISTED()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_ChooserParams["target"] = new JSONStorableStringChooser { val = "Gone" };
                st.Stub_ChooserChoices["target"] =
                    new System.Collections.Generic.List<string> { "None", "Cube" };

                Assert.True(VamMcpBridge.T_Truthy(Set(w, "target", "Gone")["ok"]));
            }
        }

        [Theory]
        [InlineData(false)]
        [InlineData(true)]
        public void A_CHOOSER_WITH_NO_LIST_TAKES_ANY_VALUE(bool emptyList)
        {
            // Nothing to check against: the plugin may read any text here.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_ChooserParams["preset"] = new JSONStorableStringChooser { val = "" };
                if (emptyList)
                    st.Stub_ChooserChoices["preset"] = new System.Collections.Generic.List<string>();

                JSONNode r = Set(w, "preset", "Mine");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]), r.ToString());
                Assert.Equal("Mine", r["content"].Value);
            }
        }

        [Fact]
        public void A_LEGAL_CHOICE_THAT_DOES_NOT_TAKE_is_a_READBACK_MISMATCH()
        {
            // The other half, and the reason the two are split: this one is NOT the caller's fault,
            // and telling it "not one of the choices" while the choice list contains the value would
            // be actively wrong.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_ChooserParams["type"] = new JSONStorableStringChooser
                {
                    val = "Spot",
                    Stub_Transform = delegate(string incoming, string current) { return current; },
                };
                st.Stub_ChooserChoices["type"] =
                    new System.Collections.Generic.List<string> { "Spot", "Point" };

                JSONNode r = Set(w, "type", "Point");

                Assert.False(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("readback_mismatch", r["category"].Value);
                Assert.Contains("'Point'", r["error"].Value);
                Assert.Contains("still reads 'Spot'", r["error"].Value);
                Assert.Equal(2, r["choices"].Count);
                Assert.Equal("Spot", r["current"].Value);
            }
        }

        [Fact]
        public void A_CHOOSER_THAT_ACCEPTS_is_VERIFIED()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_ChooserParams["type"] = new JSONStorableStringChooser { val = "Spot" };
                st.Stub_ChooserChoices["type"] =
                    new System.Collections.Generic.List<string> { "Spot", "Point" };

                JSONNode r = Set(w, "type", "Point");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("Point", r["content"].Value);
            }
        }

        // --- url ---------------------------------------------------------------------------------

        [Fact]
        public void A_URL_THAT_IS_NORMALISED_is_a_SUCCESS_WITH_A_NOTE()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_UrlParams["texture"] = new JSONStorableUrl
                {
                    val = "",
                    Stub_Transform = delegate(string incoming, string current)
                    {
                        return incoming == null ? null : incoming.Replace("\\", "/");
                    },
                };

                JSONNode r = Set(w, "texture", "Custom\\a.png");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("Custom/a.png", r["content"]["value"].Value);
                Assert.Contains("normalised", r["content"]["note"].Value);
            }
        }

        [Fact]
        public void A_URL_THAT_IS_REFUSED_OUTRIGHT_is_a_READBACK_MISMATCH()
        {
            // Only the BEFORE value separates "normalised" from "refused".
            using (var w = new VamWorld())
            {
                Storable(w).Stub_UrlParams["texture"] = new JSONStorableUrl
                {
                    val = "Custom/old.png",
                    Stub_Transform = delegate(string incoming, string current) { return current; },
                };

                JSONNode r = Set(w, "texture", "Custom/new.png");

                Assert.False(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        // --- colour ------------------------------------------------------------------------------

        [Fact]
        public void A_COLOUR_THAT_REFUSES_THE_WRITE_is_a_READBACK_MISMATCH()
        {
            using (var w = new VamWorld())
            {
                Storable(w).Stub_ColorParams["Diffuse Color"] = new JSONStorableColor
                {
                    val = new HSVColor { H = 0f, S = 1f, V = 1f },
                    Stub_Transform = delegate(HSVColor incoming, HSVColor current)
                    {
                        return current;
                    },
                };

                JSONNode r = Set(w, "Diffuse Color", "#00FF00");

                Assert.False(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("readback_mismatch", r["category"].Value);
            }
        }

        [Fact]
        public void A_COLOUR_THAT_LANDS_is_VERIFIED_despite_the_RGB_HSV_ROUND_TRIP()
        {
            // The round trip is lossy, so an exact compare would report a mismatch on a colour that
            // arrived correctly. Green through #RRGGBB -> HSV -> stored has to read as verified.
            using (var w = new VamWorld())
            {
                Storable(w).Stub_ColorParams["Diffuse Color"] =
                    new JSONStorableColor { val = new HSVColor { H = 0f, S = 1f, V = 1f } };

                JSONNode r = Set(w, "Diffuse Color", "#00FF00");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("#00FF00", r["content"]["rgb"].Value);
            }
        }

        [Fact]
        public void SETTING_A_COLOUR_TO_WHITE_IS_NOT_A_MISMATCH_JUST_BECAUSE_THE_HUE_DID_NOT_CHANGE()
        {
            // At s=0 every hue is the same grey, so VaM keeping its own hue on a set-to-white is a
            // colour that landed EXACTLY right, and comparing H would call it a failure.
            //
            // The stored colour has to be a grey ALREADY: then after == before, so a compare that
            // counts the hue turns a correct set into `readback_mismatch`. From a saturated colour
            // the verdict would only change from Verified to Adjusted, and both are successes.
            using (var w = new VamWorld())
            {
                Storable(w).Stub_ColorParams["Diffuse Color"] = new JSONStorableColor
                {
                    val = new HSVColor { H = 0.33f, S = 0f, V = 1f },   // already white, hue retained
                    Stub_Transform = delegate(HSVColor incoming, HSVColor current)
                    {
                        // Stores saturation and value, keeps its own hue -- what a grey looks like.
                        return new HSVColor { H = current.H, S = incoming.S, V = incoming.V };
                    },
                };

                JSONNode r = Set(w, "Diffuse Color", "#FFFFFF");

                Assert.True(VamMcpBridge.T_Truthy(r["ok"]));
                Assert.Equal("#FFFFFF", r["content"]["rgb"].Value);
            }
        }
    }
}
