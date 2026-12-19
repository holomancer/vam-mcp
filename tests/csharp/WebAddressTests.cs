// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// Outside vam_core_browser, a url param takes a file, never a new web address. Web pages go through
// that tool, which a client can gate by name; any other route would go round the gate. So the other
// routes to a URL SPOT (a url param, a url param's own text box, a trigger action aimed at one, the
// audio library's clips[].url) refuse a web address, except that a storable_json restore may put
// back one that is already at a url spot. Other text is text. A WebBrowser's url is a registered
// JSONStorableUrl (VRWebBrowser.Init), so set_param, a storable_json restore and a typed UI field
// all reach it.
//
// The install-root check is not enough by itself: Mono's Path.GetFullPath keeps a mid-path colon,
// so it reads "zz:/x.png" as "<root>\zz:\x.png", inside VaM -- and "https://..." has the same
// shape.
using SimpleJSON;
using Xunit;

namespace VamMcp.Tests
{
    public class WebAddressTests
    {
        const string Uid = "Panel";
        const string Id = "Image";

        static JSONStorable Storable(VamWorld w)
        {
            var atom = new Atom { uid = Uid };
            var st = new JSONStorable();
            st.Stub_SetStoreId(Id);
            st.containingAtom = atom;
            atom.Stub_Storables[Id] = st;
            w.Controller.Stub_Atoms[Uid] = atom;
            return st;
        }

        static JSONNode Call(VamWorld w, string tool, JSONClass args)
        {
            var p = new JSONClass();
            p["tool"] = tool;
            p["arguments"] = args;
            return w.Bridge.T_Dispatch(p, "req-1");
        }

        static JSONNode SetParam(VamWorld w, string param, string value)
        {
            return Call(w, "set_param",
                Args.Of("atom", Uid, "storable", Id, "param", param, "value", value));
        }

        [Fact]
        public void SetParamRefusesAWebAddressOnAUrlParam()
        {
            using (var w = new VamWorld())
            {
                var url = new JSONStorableUrl { val = "Custom/Images/a.png" };
                Storable(w).Stub_UrlParams["url"] = url;

                JSONNode r = SetParam(w, "url", "https://example.invalid/x.png");

                Assert.False(r["ok"].AsBool);
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Equal("Custom/Images/a.png", url.val);
            }
        }

        [Fact]
        public void SetParamTakesAPackageTexture()
        {
            using (var w = new VamWorld())
            {
                var url = new JSONStorableUrl { val = "" };
                Storable(w).Stub_UrlParams["url"] = url;

                JSONNode r = SetParam(w, "url", "Creator.Pack.1:/Custom/Images/a.png");

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("Creator.Pack.1:/Custom/Images/a.png", url.val);
            }
        }

        // A browser reads only its url PARAM (BrowserGUI.url), so a STRING is a string. Refusing
        // one that holds a web address would refuse ordinary settings: the Intiface/Buttplug server
        // a device plugin connects to (ws://127.0.0.1:12345), a local TTS server, a credit line.
        [Theory]
        [InlineData("ws://127.0.0.1:12345")]
        [InlineData("http://localhost:5002")]
        [InlineData("Scene by X - https://example.invalid")]
        public void SetParamWritesAWebAddressIntoAString(string value)
        {
            using (var w = new VamWorld())
            {
                var s = new JSONStorableString { val = "old" };
                Storable(w).Stub_StringParams["address"] = s;

                JSONNode r = SetParam(w, "address", value);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal(value, s.val);
            }
        }

        [Fact]
        public void SetParamTakesOrdinaryTextWithAColon()
        {
            using (var w = new VamWorld())
            {
                var s = new JSONStorableString { val = "old" };
                Storable(w).Stub_StringParams["note"] = s;

                JSONNode r = SetParam(w, "note", "Note: meet at 10:30");

                Assert.True(r["ok"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void StorableJsonRestoreRefusesAWebAddressOnAUrlKeyAndAppliesNothing()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_UrlParams["url"] = new JSONStorableUrl { val = "Custom/Images/a.png" };
                st.Stub_Json["id"] = Id;
                st.Stub_Json["url"] = "Custom/Images/a.png";
                st.Stub_Json["label"] = "old";
                var args = Args.Of("mode", "restore", "atom", Uid, "storable", Id);
                var json = new JSONClass();
                json["label"] = "new";
                json["url"] = "zz:/x.png";
                args["json"] = json;

                JSONNode r = Call(w, "storable_json", args);

                Assert.False(r["ok"].AsBool);
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.Equal("old", st.Stub_Json["label"].Value);    // nothing applied
                Assert.Equal("Custom/Images/a.png", st.Stub_Json["url"].Value);
            }
        }

        [Fact]
        public void StorableJsonRestoreTakesAWebAddressInATextKey()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;
                var args = Args.Of("mode", "restore", "atom", Uid, "storable", Id);
                var json = new JSONClass();
                json["server"] = "ws://127.0.0.1:12345";
                args["json"] = json;

                JSONNode r = Call(w, "storable_json", args);

                Assert.True(r["ok"].AsBool, r.ToString(""));
                Assert.Equal("ws://127.0.0.1:12345", st.Stub_Json["server"].Value);
            }
        }

        [Fact]
        public void StorableJsonRestoreTakesAWebAddressInATriggerThatSetsText()
        {
            // A trigger that writes a credit line into a text param sets no url.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;
                var args = Args.Of("mode", "restore", "atom", Uid, "storable", Id);
                var json = new JSONClass();
                var actions = new JSONArray();
                var action = new JSONClass();
                action["receiverTargetName"] = "text";
                action["stringValue"] = "https://example.invalid";
                actions.Add(action);
                json["trigger"]["startActions"] = actions;
                args["json"] = json;

                JSONNode r = Call(w, "storable_json", args);

                Assert.True(r["ok"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void StorableJsonRestoreFindsAWebAddressNestedInATrigger()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;
                var args = Args.Of("mode", "restore", "atom", Uid, "storable", Id);
                var json = new JSONClass();
                var actions = new JSONArray();
                var action = new JSONClass();
                action["receiverTargetName"] = "url";
                action["stringValue"] = "https://example.invalid";
                actions.Add(action);
                json["trigger"]["startActions"] = actions;
                args["json"] = json;

                JSONNode r = Call(w, "storable_json", args);

                Assert.False(r["ok"].AsBool);
                Assert.Equal("permission_denied", r["category"].Value);
                Assert.False(st.Stub_Json.HasKey("trigger"));
            }
        }

        [Fact]
        public void ATextFieldTakesAWebAddressOnItsStorableRoute()
        {
            using (var w = new VamWorld())
            {
                var atom = new Atom { uid = "Person", type = "Person" };
                var st = new JSONStorable();
                st.Stub_SetStoreId("plugin#0_Thing");
                var str = new JSONStorableString { val = "Notes" };
                st.Stub_StringParams["Notes"] = str;
                atom.Stub_Storables["plugin#0_Thing"] = st;
                w.Controller.Stub_Atoms["Person"] = atom;
                var tf = new UIDynamicTextField();
                tf.text = "Notes";
                UnityEngine.Resources.Stub_Objects.Add(tf);
                w.Bridge.T_SetWidgetOwner(tf, atom, st);
                string r = w.Bridge.T_RefOf(tf);

                JSONNode reply = w.Bridge.T_UiOp(Args.Of("mode", "set", "ref", r,
                    "label", "Notes", "value", "www.example.invalid"), "req-1");

                Assert.True(reply["ok"].AsBool, reply.ToString(""));
                Assert.Equal("www.example.invalid", str.val);
            }
        }

        [Fact]
        public void ADrivePathCannotSmuggleASchemeAfterTheDrive()
        {
            using (var w = new VamWorld())
            {
                string abs = w.Bridge.T_ResolveUnderVamRoot("Custom");
                Assert.NotNull(w.Bridge.T_UrlScopeError(abs + "/https://example.invalid/x.png"));
                // A second colon that is not a web shape at all is still not a file.
                Assert.NotNull(w.Bridge.T_UrlScopeError(abs + "/zz:/x.png"));
            }
        }

        // ---------------------------------------------------- shapes that only look like files

        [Theory]
        // VaM's browser whitelist reads the host from a scheme-less url, so a bare host on a url
        // param navigates; it has no colon, so the root check reads it as
        // "<root>\hub.virtamate.com".
        [InlineData("hub.virtamate.com")]
        [InlineData("hub.virtamate.com/resources/x")]
        [InlineData("www.virtamate.com")]
        [InlineData(@"https:\\hub.virtamate.com")]
        [InlineData("x.png")]                       // a bare file at the root reads as a host too
        public void AUrlParamRefusesAHostShapedValue(string want)
        {
            using (var w = new VamWorld())
                Assert.NotNull(w.Bridge.T_UrlScopeError(want));
        }

        [Theory]
        [InlineData("Custom/Sub.Folder/x.png")]     // a dot below the first segment is a file
        [InlineData("Saves/scene/a.b.json")]
        public void AUrlParamTakesDottedFileNamesInAFolder(string want)
        {
            using (var w = new VamWorld())
                Assert.Null(w.Bridge.T_UrlScopeError(want));
        }


        [Theory]
        [InlineData("Holo")]
        [InlineData("Version 1.2")]
        [InlineData("v1.2")]
        [InlineData("v1.22")]          // a host's TLD is letters, never a number
        [InlineData("10.30")]
        public void AUrlParamTakesAFileNamedLikeAVersion(string want)
        {
            // A host's labels are [a-z0-9-] and its TLD is letters: none of these is a host.
            using (var w = new VamWorld())
                Assert.Null(w.Bridge.T_UrlScopeError(want));
        }

        [Theory]
        [InlineData("url")]        // IsUrlAction recognises the target
        [InlineData("caption")]    // an unresolvable receiver: urlValue alone says it is a url
        public void StorableJsonRestoreRefusesAWebAddressAsATriggersUrlValue(string target)
        {
            // TriggerActionDiscrete.RestoreFromJSON reads "urlValue" into the same setter as
            // "stringValue", and GetJSON writes a url action's value back under "urlValue" -- so it
            // is a url spot, whatever the receiver.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;
                var args = Args.Of("mode", "restore", "atom", Uid, "storable", Id);
                var json = new JSONClass();
                var actions = new JSONArray();
                var action = new JSONClass();
                action["receiverAtom"] = "WebPanel";
                action["receiver"] = "BrowserGUI";
                action["receiverTargetName"] = target;
                action["urlValue"] = "https://example.invalid";
                actions.Add(action);
                var trigger = new JSONClass();
                trigger["startActions"] = actions;
                json["trigger"] = trigger;
                args["json"] = json;

                JSONNode r = Call(w, "storable_json", args);

                Assert.Equal("permission_denied", r["category"].Value);
                Assert.False(st.Stub_Json.HasKey("trigger"));
            }
        }

        static JSONArray UrlAction(string value)
        {
            var actions = new JSONArray();
            var action = new JSONClass();
            action["receiverTargetName"] = "url";
            action["stringValue"] = value;
            actions.Add(action);
            return actions;
        }

        [Fact]
        public void StorableJsonRefusesAHostInATriggerThatSetsAUrl()
        {
            // VaM's browser reads the host from a scheme-less url, so a bare host navigates too.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;
                var args = Args.Of("mode", "restore", "atom", Uid, "storable", Id);
                var json = new JSONClass();
                json["trigger"]["startActions"] = UrlAction("hub.virtamate.com");
                args["json"] = json;

                JSONNode r = Call(w, "storable_json", args);

                Assert.Equal("permission_denied", r["category"].Value);
                Assert.False(st.Stub_Json.HasKey("trigger"));
            }
        }

        static JSONArray Action(string atom, string receiver, string target, string value)
        {
            var actions = new JSONArray();
            var action = new JSONClass();
            if (atom != null) action["receiverAtom"] = atom;
            if (receiver != null) action["receiver"] = receiver;
            action["receiverTargetName"] = target;
            action["stringValue"] = value;
            actions.Add(action);
            return actions;
        }

        static JSONNode RestoreTrigger(VamWorld w, JSONStorable st, JSONArray actions)
        {
            var args = Args.Of("mode", "restore", "atom", Uid, "storable", Id);
            var json = new JSONClass();
            json["trigger"]["startActions"] = actions;
            args["json"] = json;
            return Call(w, "storable_json", args);
        }

        [Fact]
        public void AnAddressPlantedAsTextCannotBeLaunderedIntoAUrl()
        {
            // Text is free to hold an address, so "already there" must mean already AT A URL. Call
            // 1 plants it as a text action; call 2 re-aims that action at the browser's url and
            // must be refused.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;
                st.Stub_Json["trigger"]["startActions"] =
                    Action("UIText", "Text", "text", "https://evil.example");

                JSONNode r = RestoreTrigger(w, st,
                    Action("WebBrowser", "BrowserGUI", "url", "https://evil.example"));

                Assert.Equal("permission_denied", r["category"].Value);
            }
        }

        [Fact]
        public void AStringParamHoldingAnAddressDoesNotExemptAUrlTrigger()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;
                st.Stub_Json["note"] = "https://evil.example";

                JSONNode r = RestoreTrigger(w, st,
                    Action("WebBrowser", "BrowserGUI", "url", "https://evil.example"));

                Assert.Equal("permission_denied", r["category"].Value);
            }
        }

        [Fact]
        public void AnUpperCaseUrlTargetIsAUrlToo()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;

                JSONNode r = RestoreTrigger(w, st,
                    Action("WebBrowser", "BrowserGUI", "URL", "https://evil.example"));

                Assert.Equal("permission_denied", r["category"].Value);
            }
        }

        [Fact]
        public void ATriggerAimedAtAUrlParamUnderAnotherNameIsChecked()
        {
            // A plugin may register a url param under any name; the receiver is resolved live, so
            // its url param is found by type, not by name.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;
                var other = new Atom { uid = "Board" };
                var plugin = new JSONStorable();
                plugin.Stub_SetStoreId("plugin#0_Gallery");
                plugin.containingAtom = other;
                plugin.Stub_UrlParams["imagePath"] = new JSONStorableUrl();
                other.Stub_Storables["plugin#0_Gallery"] = plugin;
                w.Controller.Stub_Atoms["Board"] = other;

                JSONNode r = RestoreTrigger(w, st,
                    Action("Board", "plugin#0_Gallery", "imagePath", "https://evil.example/a.png"));

                Assert.Equal("permission_denied", r["category"].Value);
            }
        }

        [Theory]
        // A url trigger gets the url rule itself, not only the web check.
        [InlineData("zz:/x.png")]
        [InlineData("Custom/CON.png")]
        [InlineData("steam:run/1")]
        public void AUrlTriggerTakesTheUrlRule(string value)
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;

                JSONNode r = RestoreTrigger(w, st, Action("WebBrowser", "BrowserGUI", "url", value));

                Assert.Equal("permission_denied", r["category"].Value);
            }
        }

        [Fact]
        public void AnActionsOtherFieldsAreNotReadAsAddresses()
        {
            // An atom may be named "tv.screen", which has the shape of a host.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;

                JSONNode r = RestoreTrigger(w, st,
                    Action("tv.screen", "ImageControl", "url", "Custom/Images/skin.png"));

                Assert.True(r["ok"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void TheSceneAudioLibraryRefusesAWebClip()
        {
            // URLAudioClipManager.RestoreFromJSON queues clips[].url, and QueueClip fetches an http
            // address once the user's web setting is on and VaM's site list allows it.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;
                var args = Args.Of("mode", "restore", "atom", Uid, "storable", Id);
                var json = new JSONClass();
                var clip = new JSONClass();
                clip["url"] = "https://host.example/x.mp3";
                var clips = new JSONArray();
                clips.Add(clip);
                json["clips"] = clips;
                args["json"] = json;

                JSONNode r = Call(w, "storable_json", args);

                Assert.Equal("permission_denied", r["category"].Value);
                Assert.False(st.Stub_Json.HasKey("clips"));
            }
        }

        [Fact]
        public void TheSceneAudioLibraryTakesALocalClip()
        {
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;
                var args = Args.Of("mode", "restore", "atom", Uid, "storable", Id);
                var json = new JSONClass();
                var clip = new JSONClass();
                clip["url"] = "Custom/Sounds/moan.wav";
                var clips = new JSONArray();
                clips.Add(clip);
                json["clips"] = clips;
                args["json"] = json;

                JSONNode r = Call(w, "storable_json", args);

                Assert.True(r["ok"].AsBool, r.ToString(""));
            }
        }

        [Fact]
        public void StorableJsonRoundTripsAWebAddressThatIsAlreadyThere()
        {
            // Get-then-restore of a blob that a HUMAN gave a url must work; only a NEW web address
            // is the agent's doing.
            using (var w = new VamWorld())
            {
                JSONStorable st = Storable(w);
                st.Stub_Json["id"] = Id;
                st.Stub_Json["trigger"]["startActions"] = UrlAction("https://example.invalid");
                var args = Args.Of("mode", "restore", "atom", Uid, "storable", Id);
                var json = new JSONClass();
                json["trigger"]["startActions"] = UrlAction("https://example.invalid");
                json["label"] = "new";
                args["json"] = json;

                JSONNode r = Call(w, "storable_json", args);

                Assert.True(r["ok"].AsBool, r.ToString(""));
            }
        }

        [Theory]
        [InlineData("http:/host.example")]
        [InlineData("//host.example/path")]
        [InlineData(@"\\host.example\path")]   // protocol-relative once '\' reads as '/'
        [InlineData("steam://run/1")]          // any scheme with "://", not just http(s)
        [InlineData("zz://x")]
        [InlineData("java\tscript:alert(1)")]
        [InlineData(@"https:\\x.example")]
        [InlineData("ht\u200Btps://x.example")]
        public void TheseAreWebAddressesToo(string s)
        {
            Assert.True(VamMcpBridge.T_LooksLikeWebAddress(s), s);
        }

        [Theory]
        [InlineData("About: me")]
        [InlineData("Data: 5")]
        [InlineData("File: x")]
        [InlineData("pose.json")]
        public void OrdinaryTextIsNotAWebAddress(string s)
        {
            Assert.False(VamMcpBridge.T_LooksLikeWebAddress(s), s);
        }

        [Theory]
        [InlineData("https://example.invalid")]
        [InlineData(" HTTP://x ")]
        [InlineData("www.example.invalid/page")]
        [InlineData("javascript:alert(1)")]
        [InlineData("data:text/html,hi")]
        [InlineData("about:blank")]
        [InlineData("file:///C:/x")]
        [InlineData("mailto:a@b.c")]
        [InlineData("ftp://x/y")]
        // Padding and case must not hide the prefix-only shapes (which have no "://").
        [InlineData("  www.example.invalid")]
        [InlineData("WWW.EXAMPLE.INVALID")]
        [InlineData(" JavaScript:alert(1)")]
        public void TheseAreWebAddresses(string s)
        {
            Assert.True(VamMcpBridge.T_LooksLikeWebAddress(s), s);
        }

        [Theory]
        [InlineData("")]
        [InlineData("Note: meet at 10:30")]
        [InlineData("Custom/Images/a.png")]
        [InlineData("Creator.Pack.1:/Custom/Images/a.png")]
        [InlineData("C:/Games/VaMX/Custom/a.png")]
        [InlineData("Hip Thrust with Embody")]
        public void TheseAreNot(string s)
        {
            Assert.False(VamMcpBridge.T_LooksLikeWebAddress(s), s);
        }
    }
}
