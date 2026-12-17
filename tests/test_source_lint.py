"""P1-12 D-005 source-lint: bans code-exec/native/reflection-invoke APIs in the plugin C# source."""

from __future__ import annotations

import os

import pytest

from scripts.source_lint import BEPINEX, EXAMPLES, MVRSCRIPT_BANNED, scan, scan_dir


def test_the_real_plugin_source_has_no_banned_api() -> None:
    # The shipped in-VaM component must stay on the sandbox-safe surface.
    assert scan_dir(BEPINEX) == []


def test_the_example_template_is_sandbox_clean() -> None:
    # P2-15: examples/ are MVRScript plugins inside VaM's script sandbox, so they get the STRICTER
    # rule set. This is the file third-party authors copy.
    assert scan_dir(EXAMPLES, extra=MVRSCRIPT_BANNED) == []


@pytest.mark.parametrize(
    "snippet",
    [
        "using System.Reflection;",
        "var f = typeof(Foo).GetField(name, BindingFlags.NonPublic);",
        "FieldInfo fi = null;",
        "var t = obj.GetType();",
    ],
)
def test_reflection_is_banned_in_examples_but_allowed_in_the_bepinex_plugin(snippet: str) -> None:
    # The two scopes differ on purpose: the BepInEx plugin is NOT sandboxed and legitimately
    # reflects a private VaM field, while an MVRScript doing the same fails only once VaM loads it.
    assert scan(snippet, extra=MVRSCRIPT_BANNED) != []


def test_the_bepinex_reflection_idiom_stays_allowed_IN_ITS_REVIEWED_FILE() -> None:
    # Guard against the stricter example rules leaking onto the bridge and breaking its build.
    #
    # P3-18 TIGHTENED THIS, and the test's premise changed with it. GetField used to be unbanned,
    # so the idiom passed ANYWHERE and this scanned with no path at all. It is now allowed only
    # where it is reviewed -- (file, literal) -- so the path is what the assertion turns on. The
    # guard it was written for is unchanged and still asserted; what moved is the scope.
    line = 'var f = typeof(MVRPluginManager).GetField("plugins", BindingFlags.Instance);'
    assert scan(line, path="bepinex/VamMcpBridge.cs") == []


def test_a_reflective_invoke_is_exempt_only_by_exact_file_and_literal_name() -> None:
    """The exemption's teeth: it is keyed to a file AND a literal method name.

    Loosening the reflection ban to build the content mount (P3-03) is only safe because nothing a
    CALLER supplies can reach the choice of method. These cases are what enforce that -- if any of
    them stopped flagging, the ban would have become a formality.
    """
    allowed_file = "bepinex/ContentOps.cs"
    literal = '_m = typeof(FileManager).GetMethod("RegisterPackage", BindingFlags.NonPublic);'

    # the reviewed pair: permitted
    assert scan(literal, path=allowed_file) == []
    # ...but only in that file
    assert scan(literal, path="bepinex/CameraOps.cs") != []
    # ...and only for that name -- a different literal is not covered by the entry
    assert scan('_m = typeof(FileManager).GetMethod("DeleteEverything");', path=allowed_file) != []
    # ...and a VARIABLE name is never exempt anywhere, which is the dangerous shape the ban is for
    assert scan("_m = t.GetMethod(nameFromTheWire);", path=allowed_file) != []
    assert scan('_m = t.GetMethod(prefix + "RegisterPackage");', path=allowed_file) != []
    # ...INCLUDING literal-then-dynamic. This is the case the first cut of the exemption got wrong:
    # the pattern matched a PREFIX, so a concatenation that merely STARTS with the reviewed literal
    # was accepted while the name resolved at runtime was whatever `suffix` held. Only the
    # dynamic-then-literal ordering above was covered, so nothing caught it (security review).
    assert scan('_m = t.GetMethod("RegisterPackage" + suffix, flags);', path=allowed_file) != []
    assert scan('_m = t.GetMethod("RegisterPackage".Replace(x, y));', path=allowed_file) != []


def test_a_NAMED_type_lookup_is_caught_on_any_receiver() -> None:
    """The gap a security review found: only `Type.GetType(` was banned.

    `assembly.GetType("Some.Type")` resolves a type by name just as dynamically, and nothing
    matched it -- so a reflective lookup sat OUTSIDE this gate while the gate's own docstring
    claimed a new one would require a reviewed diff. The no-argument `obj.GetType()` is ordinary
    C# and must stay allowed, so only a NAMED lookup may match.
    """
    allowed_file = "bepinex/ContentOps.cs"

    # ordinary C#, must not be flagged
    assert scan("var t = value.GetType();", path=allowed_file) == []
    # the reviewed pair: permitted
    assert scan('t = asms[i].GetType("VPB.VamOnDemandLoader", false);', path=allowed_file) == []
    # ...but only in that file
    assert scan('t = a.GetType("VPB.VamOnDemandLoader");', path="bepinex/CameraOps.cs") != []
    # ...and only for that name
    assert scan('t = a.GetType("System.Diagnostics.Process");', path=allowed_file) != []
    # ...and a VARIABLE name is never exempt, which is the dangerous shape
    assert scan("t = a.GetType(nameFromTheWire, false);", path=allowed_file) != []


@pytest.mark.parametrize(
    "snippet",
    [
        'System.Diagnostics.Process.Start("cmd");',
        "var p = new Process();",
        "Assembly.Load(name);",
        "Assembly.LoadFrom(path);",
        '[DllImport("kernel32")]',
        "Activator.CreateInstance(t);",
        "var ty = Type.GetType(userSuppliedName);",
        "var m = obj.GetType().GetMethod(name);",
        "MethodInfo mi = ...;",
    ],
)
def test_each_banned_api_is_flagged(snippet: str) -> None:
    assert scan(snippet) != []


def test_the_allowed_transport_surface_is_not_flagged() -> None:
    allowed = """
    using System.Net.Sockets;
    var client = new TcpClient();
    client.Connect(host, port);
    var stream = client.GetStream();
    stream.Read(buf, 0, buf.Length);
    var f = st.GetFloatJSONParam(param);
    f.val = value.AsFloat;
    catch (IOException) { }
    """
    assert scan(allowed) == []


def test_a_line_comment_is_ignored() -> None:
    # A banned token inside a // comment is documentation, not a call.
    assert scan("// never use Process.Start here") == []
    assert scan("Process.Start(x);  // real call") != []  # the code line still flags


class TestP429SendMessageMustNameALiteral:
    """P4-29: SendMessage dispatches BY NAME, so it is a dynamic-invoke primitive -- but banning it
    outright would forbid speaking the Keybindings actions-provider protocol, which is how a large
    part of the VaM ecosystem publishes its commands (see bepinex/BindingOps.cs).

    So the rule is INVERTED relative to the reflection rules: allowed only with a literal first
    argument, banned with anything else. The literal is what a reviewer sees in the diff; a const,
    a field or a wire value is not, and would turn the op into a call-anything gadget.
    """

    def test_the_protocol_call_with_its_literal_is_allowed(self) -> None:
        line = 'storable.SendMessage("OnBindingsListRequested", raw, opts);'
        assert not scan(line, path="bepinex/BindingOps.cs")

    @pytest.mark.parametrize(
        ("label", "source"),
        [
            ("variable", "o.SendMessage(method, arg, opts);"),
            ("const_field", "o.SendMessage(BindingsRequestMethod, arg, opts);"),
            ("concatenated", 'o.SendMessage("On" + suffix, arg, opts);'),
            ("wire_value", 'o.SendMessage(args["method"].Value, arg, opts);'),
            ("broadcast", "sc.BroadcastMessage(name, this);"),
            ("upwards", "o.SendMessageUpwards(name);"),
        ],
    )
    def test_a_NON_LITERAL_name_is_flagged(self, label: str, source: str) -> None:
        assert scan(source, path="bepinex/BindingOps.cs"), label

    @pytest.mark.parametrize(
        ("label", "source"),
        [
            # THE GAP A REVIEW SEAT FOUND: the rule was anchored on a RECEIVER (`x.SendMessage`),
            # and VamMcpBridge is a MonoBehaviour -- so deleting `storable.` leaves legal C# that
            # dispatches a caller-chosen name on the bridge's own GameObject, and passed the lint.
            # That is exactly the "one-character edit" the rule's comment claimed to prevent.
            ("bare_sendmessage", 'SendMessage(args["method"].Value, raw, opts);'),
            ("bare_broadcast", "BroadcastMessage(evil, raw);"),
            ("bare_upwards", "SendMessageUpwards(evil);"),
            # MonoBehaviour.Invoke(string, float) is the same gadget by another name, and nothing in
            # the plugin uses the bare form -- so banning it costs nothing. The DOTTED form
            # (`actionCallback.Invoke()`, `onClick.Invoke()`) is an ordinary delegate call and must
            # stay allowed; that is why these rules are anchored on the BARE form only.
            ("bare_invoke", 'Invoke(args["m"].Value, 0f);'),
            ("bare_invoke_repeating", "InvokeRepeating(evil, 0f, 1f);"),
            ("this_invoke", 'this.Invoke(args["m"].Value, 0f);'),
        ],
    )
    def test_the_BARE_receiverless_forms_are_flagged_too(self, label: str, source: str) -> None:
        assert scan(source, path="bepinex/BindingOps.cs"), label

    @pytest.mark.parametrize(
        ("label", "source"),
        [
            ("delegate_invoke", "match.actionCallback.Invoke();"),
            ("button_invoke", "button.button.onClick.Invoke();"),
            ("coroutine_with_a_real_call", "started = StartCoroutine(ScreenshotCo(reply, path));"),
            ("coroutine_with_an_ienumerator_variable", "yield return StartCoroutine(inner);"),
        ],
    )
    def test_the_ORDINARY_forms_stay_allowed(self, label: str, source: str) -> None:
        # A gate that fires on the idioms the plugin genuinely uses gets disabled, not obeyed.
        assert not scan(source, path="bepinex/CaptureOps.cs"), label

    def test_the_string_overload_of_StartCoroutine_is_flagged(self) -> None:
        # PARTIAL, and recorded as such in the rule: `StartCoroutine(string)` and
        # `StartCoroutine(IEnumerator)` are indistinguishable by regex when the argument is a bare
        # identifier, and the IEnumerator form is used throughout the plugin. So only the shapes
        # that are unambiguously by-NAME are caught: a string literal, or a wire value.
        assert scan('StartCoroutine("EvilCo");', path="bepinex/BindingOps.cs")
        assert scan('StartCoroutine(args["co"].Value);', path="bepinex/BindingOps.cs")

    def test_the_allowance_is_NOT_file_scoped_because_the_literal_is_the_protection(self) -> None:
        # Unlike the reflection exemptions (keyed to a reviewed FILE as well as a literal),
        # this one deliberately is not: the hazard is a name chosen at runtime, and a literal is
        # equally reviewable wherever it appears. Recording the difference so it is a decision
        # rather than an oversight someone later "fixes".
        assert not scan(
            'x.SendMessage("OnBindingsListRequested", raw, o);', path="bepinex/CameraOps.cs"
        )


class TestP318DynamicInvokePrimitives:
    """P3-18: the routes to dynamic invoke that the ban list did not cover.

    The security reviewer said all of these produced ZERO violations, and re-running them against
    the scanner confirmed it for seven -- but NOT for the eighth. `var mi = t.GetMethod(name)` was
    already caught, because the `GetMethod(` rule fires regardless of the inferred type; the
    reviewer's point that `var` dodges the MethodInfo TOKEN is true and irrelevant, since a
    different rule catches the call. Recorded because acting on the claim unchecked would have
    meant "fixing" something that was never broken.

    The seven real gaps split by whether an exemption is even conceivable:
      * no reviewable NAME (GetMethods/GetMembers/InvokeMember/CreateDelegate) -> never exempt;
      * a named lookup (GetProperty/GetField/GetEvent) -> exemptible on a string literal, exactly
        like GetMethod, and only in a reviewed file.
    """

    @pytest.mark.parametrize(
        ("label", "source"),
        [
            ("GetMethods_then_Invoke", "var ms = t.GetMethods(); ms[0].Invoke(o, null);"),
            ("GetMembers", "foreach (var m in t.GetMembers()) { }"),
            ("InvokeMember", "t.InvokeMember(n, BindingFlags.InvokeMethod, null, o, a);"),
            ("CreateDelegate", "var d = Delegate.CreateDelegate(typeof(Action), o, n);"),
            ("GetProperty_then_SetValue", "t.GetProperty(n).SetValue(o, v, null);"),
            ("GetField_then_SetValue", "t.GetField(n).SetValue(o, v);"),
            ("GetEvent", "t.GetEvent(n).AddEventHandler(o, h);"),
        ],
    )
    def test_each_primitive_is_FLAGGED(self, label: str, source: str) -> None:
        assert scan(source, path="bepinex/Evil.cs"), f"{label} is not flagged"

    @pytest.mark.parametrize(
        "source",
        [
            'var ms = t.GetMethods("Foo");',
            't.InvokeMember("Foo", BindingFlags.InvokeMethod, null, o, a);',
            'Delegate.CreateDelegate(typeof(Action), o, "Foo");',
        ],
    )
    def test_a_STRING_LITERAL_does_NOT_exempt_the_nameless_primitives(self, source: str) -> None:
        # These have no single reviewable target, so a literal nearby proves nothing: GetMethods
        # still returns everything, and InvokeMember/CreateDelegate resolve at runtime. They must
        # stay banned even in an allowlisted file, or the exemption becomes a bypass.
        assert scan(source, path="bepinex/ContentOps.cs"), source

    def test_the_plugins_field_read_IS_exempt_where_it_is_reviewed(self) -> None:
        line = 'x = typeof(MVRPluginManager).GetField("plugins", BindingFlags.Instance);'
        assert not scan(line, path="bepinex/VamMcpBridge.cs")

    def test_the_SAME_read_is_flagged_in_any_other_file(self) -> None:
        # The exemption is (file, literal). Moving the identical line elsewhere must not inherit it.
        line = 'x = typeof(MVRPluginManager).GetField("plugins", BindingFlags.Instance);'
        assert scan(line, path="bepinex/CameraOps.cs")

    def test_a_NON_LITERAL_field_name_is_never_exempt(self) -> None:
        assert scan("x = t.GetField(name, BindingFlags.Instance);", path="bepinex/VamMcpBridge.cs")

    def test_a_CONCATENATED_field_name_is_never_exempt(self) -> None:
        # The prefix-match trap that once let GetMethod("RegisterPackage" + suffix) through: the
        # literal must be the WHOLE argument, or the name resolved at runtime is caller-chosen.
        assert scan(
            'x = t.GetField("plugins" + suffix, BindingFlags.Instance);',
            path="bepinex/VamMcpBridge.cs",
        )

    def test_an_unlisted_literal_is_flagged_even_in_a_reviewed_file(self) -> None:
        assert scan(
            'x = t.GetField("secretKey", BindingFlags.Instance);', path="bepinex/VamMcpBridge.cs"
        )

    def test_the_PLURAL_is_not_exempted_by_the_SINGULAR_rule(self) -> None:
        # "GetMethods" contains "GetMethod", so a reason-substring check in the wrong order would
        # hand the plural the singular's exemption. This is why _exempt rules out the plural first.
        assert scan("t.GetMethods();", path="bepinex/ContentOps.cs")
        assert scan('var m = t.GetMethods("RegisterPackage");', path="bepinex/ContentOps.cs")

    def test_the_REAL_plugin_source_still_passes(self) -> None:
        # The gate is only useful if the shipped source satisfies it; a ban that forces a
        # permanent local suppression is a ban nobody keeps.
        assert scan_dir(BEPINEX) == []


class TestTheWireBoolBanReachesLocalALIASES:
    """P2-23: the P3-40 ban, paid for a second time.

    The rule is keyed to ``args[...]``, and ``set_param`` read its bool through a local alias --
    ``JSONNode value = args["value"];`` then ``value.AsBool`` -- so the lint could not see it and an
    agent sending ``0`` for a bool param was turning it ON. The alias pass is per-FILE and
    line-oriented rules cannot express it, so it is checked separately here.
    """

    ALIAS = '    JSONNode value = args["value"];\n'

    def test_the_EXACT_shape_that_got_through_is_now_flagged(self) -> None:
        assert scan(self.ALIAS + "    bool b = value.AsBool;", path="bepinex/VamMcpBridge.cs")

    def test_the_HELPER_is_not_flagged(self) -> None:
        # A ban with no accepted alternative is a ban that gets suppressed.
        source = self.ALIAS + "    bool b = _Truthy(value);"
        assert scan(source, path="bepinex/VamMcpBridge.cs") == []

    def test_a_WRITE_into_a_node_WE_built_is_not_flagged(self) -> None:
        # `content["x"].AsBool = true` is serialisation, not interpretation of an incoming value.
        assert (
            scan(self.ALIAS + '    content["ok"].AsBool = true;', path="bepinex/VamMcpBridge.cs")
            == []
        )

    def test_a_READ_of_a_node_the_PLUGIN_built_is_not_flagged(self) -> None:
        # The narrowness that makes the rule survivable: AsBool on our own report is correct, and a
        # rule that screamed about it would train people to ignore the one that matters.
        source = '    JSONNode r = Build();\n    if (r["ok"].AsBool) {}'
        assert scan(source, path="bepinex/x.cs") == []

    def test_an_EQUALITY_comparison_is_still_a_READ(self) -> None:
        # `== ` must not be mistaken for the assignment exclusion.
        assert scan(self.ALIAS + "    if (value.AsBool == want) {}", path="bepinex/x.cs")


class TestTheAudioMutatorBan:
    """P3-43. The STRUCTURAL half of "audio_info cannot reach a write path".

    Everything below scanned CLEAN before the rule existed -- nothing in the plugin has ever touched
    VaM's audio API -- so this bans something that is not there. That is the point: `audio_info`
    makes the plugin a place where a one-word edit (`PlayNow` instead of `playingClip`) turns a read
    into sound coming out of the user's speakers, and the standing constraint is that nothing may
    ever become audible. A ban enforced by CI beats a comment asking reviewers to be careful.
    """

    @pytest.mark.parametrize(
        "snippet",
        [
            "ctl.PlayNow(clip);",
            "ctl.PlayNowLoop(clip);",
            "ctl.PlayNowClearQueue(clip);",
            "ctl.PlayNext(clip);",
            "ctl.PlayNextClearQueue(clip);",
            "ctl.PlayIfClear(clip);",
            "ctl.QueueClip(clip);",
            "ctl.StopAndClearQueue();",
            "ctl.StopLoop();",
            "mgr.TestClip(clip);",
            "ctl.UnPause();",
            "ctl.TogglePause();",
            "src.mute = false;",
            "ctl.volume = 1.0f;",
            "ctl.pitch = 2f;",
            "st.CallAudioClipAction(name, clip);",
        ],
    )
    def test_every_audio_mutator_is_FLAGGED(self, snippet: str) -> None:
        assert scan(snippet) != []

    @pytest.mark.parametrize(
        "snippet",
        [
            # READS of the same surface -- what audio_info actually does.
            'n["volume"] = FloatNode(ctl.volume);',
            "bool muted = src.mute;",
            "if (src.isPlaying) { }",
            "JSONNode c = ClipNode(ctl.playingClip);",
            "List<string> a = st.GetAudioClipActionNames();",
            # An EQUALITY test is a read, not an assignment.
            "if (src.mute == want) { }",
            # Words that merely contain a banned name are not calls on it.
            "int queueClipCount = 0;",
        ],
    )
    def test_a_READ_of_the_audio_surface_is_NOT_flagged(self, snippet: str) -> None:
        # A rule that fired on the op's own reads would have to be suppressed to ship it, and a
        # suppressed rule protects nothing.
        assert scan(snippet) == []

    @pytest.mark.parametrize("snippet", ["queue.Stop();", "watchdog.Pause();", "src.Stop();"])
    def test_bare_Stop_and_Pause_are_NOT_banned(self, snippet: str) -> None:
        # Deliberately out of scope: they are ordinary words on queues, coroutines and watchdogs,
        # and a rule that fires on those trains people to ignore it. What is banned is either
        # uniquely audio or an ASSIGNMENT to an audio field -- the thing that changes output state.
        assert scan(snippet) == []

    def test_the_REAL_plugin_source_still_passes(self) -> None:
        # Including bepinex/AudioOps.cs, which reads this exact surface.
        assert scan_dir(BEPINEX) == []


class TestTheAudioImportSite:
    """Task 13 item 2. `QueueClip` stays banned (it is on the audio-mutator list) everywhere EXCEPT
    the audio_import op, which adds a clip to the scene's library on purpose and plays nothing.
    Only QueueClip is exempt there: every other mutator stays banned in that file too."""

    LINE = "URLAudioClip clip = library.QueueClip(normalized, null, false);"

    def test_QueueClip_is_ALLOWED_in_the_import_op(self) -> None:
        assert scan(self.LINE, path="bepinex/AudioImportOps.cs") == []
        assert scan(self.LINE, path="bepinex\\AudioImportOps.cs") == []

    @pytest.mark.parametrize("path", ["bepinex/AudioOps.cs", "bepinex/AtomOps.cs"])
    def test_QueueClip_stays_FLAGGED_everywhere_else(self, path: str) -> None:
        assert scan(self.LINE, path=path) != []

    @pytest.mark.parametrize(
        "snippet", ["ctl.PlayNow(clip);", "mgr.TestClip(clip);", "src.volume = 1f;"]
    )
    def test_every_OTHER_mutator_stays_FLAGGED_in_the_import_op(self, snippet: str) -> None:
        assert scan(snippet, path="bepinex/AudioImportOps.cs") != []

    def test_a_line_with_QueueClip_AND_another_mutator_is_FLAGGED(self) -> None:
        line = "library.QueueClip(p, null, false); ctl.PlayNow(c);"
        assert scan(line, path="bepinex/AudioImportOps.cs") != []


class TestTheAudioClipActionSite:
    """P1-13 (a). The ban on `CallAudioClipAction(` matched NOTHING: VaM's JSONStorable has no such
    method (probe: Register/Deregister/GetNames/Is/Get only). The real route to play a clip action
    is `GetAudioClipAction(name).actionCallback(clip)`, and it was NOT banned -- so the guarantee
    that "audio_info cannot reach a write path" rested on nobody writing that line.

    Now `GetAudioClipAction(` is banned everywhere EXCEPT one reviewed file: the invoke_action audio
    branch, which plays a clip on purpose (D-029/D-038) and refuses by KIND when the operator blocks
    audio output. AudioOps.cs -- audio_info -- is not that file, so the read-only proof still holds.
    """

    def test_fetching_a_clip_action_is_FLAGGED_in_any_ordinary_file(self) -> None:
        assert scan("var a = st.GetAudioClipAction(name);", path="bepinex/AudioOps.cs") != []

    def test_the_old_nonexistent_name_stays_banned_too(self) -> None:
        assert scan("st.CallAudioClipAction(name, clip);", path="bepinex/AtomOps.cs") != []

    def test_it_is_ALLOWED_only_in_the_one_reviewed_file(self) -> None:
        line = "JSONStorableActionAudioClip act = storable.GetAudioClipAction(action);"
        assert scan(line, path="bepinex/AtomOps.cs") == []
        assert scan(line, path="bepinex/AudioOps.cs") != []
        assert scan(line, path="bepinex/UiOps.cs") != []

    def test_listing_clip_action_NAMES_is_still_just_a_read(self) -> None:
        assert scan("var n = st.GetAudioClipActionNames();", path="bepinex/AudioOps.cs") == []


# --- pre-launch Task 12: the plugin side ---------------------------------------------------------
@pytest.mark.parametrize("snippet", ["foreach (var k in d.Keys) {}", "var v = d.Values;"])
def test_keys_and_values_enumeration_is_banned_in_mvrscript_code(snippet: str) -> None:
    # csc accepts it; VaM's in-game Mono compiler cannot load Dictionary.KeyCollection.Enumerator
    # (Possession Manager's compile-check found it). The BepInEx plugin is compiled by csc, so
    # the rule is scoped to MVRScript code.
    assert scan(snippet, extra=MVRSCRIPT_BANNED)
    assert not scan(snippet)


def test_the_plugin_side_library_sample_and_fixture_are_sandbox_clean() -> None:
    from scripts.source_lint import SAMPLE, SAMPLE_FIXTURES

    assert scan_dir(SAMPLE, extra=MVRSCRIPT_BANNED) == []
    assert scan_dir(SAMPLE_FIXTURES, extra=MVRSCRIPT_BANNED) == []


def test_the_bepinex_app_tools_sample_is_lint_clean() -> None:
    from scripts.source_lint import APP_SAMPLE

    assert os.path.isdir(APP_SAMPLE)
    assert scan_dir(APP_SAMPLE) == []


def test_the_gate_scans_the_plugin_side_sample(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pytest.TempPathFactory
) -> None:
    import scripts.source_lint as sl

    bad = tmp_path / "Bad.cs"  # type: ignore[operator]
    bad.write_text("var t = x.GetType();\n", encoding="utf-8")
    monkeypatch.setattr(sl, "SAMPLE", str(tmp_path))
    assert sl.main() == 1


@pytest.mark.parametrize("snippet", ["public enum ArgType { A, B }", "    enum Mode { X }"])
def test_an_enum_declaration_is_banned_in_mvrscript_code(snippet: str) -> None:
    # Task 12 live batch, 2026-11-18: VaM's own script compiler crashed the WHOLE GAME (native,
    # mono_custom_attrs_get_attr in TypeBuilder.CreateType) compiling a plugin that declared an
    # enum -- the crash Possession Manager bisected (its D23: enums crashed 4/4, int constants
    # loaded 2/2). csc accepts it, so only this rule catches it before VaM does.
    assert scan(snippet, extra=MVRSCRIPT_BANNED)
    assert not scan(snippet)


# --- review of the Task 12 live fix -------------------------------------------------------------
@pytest.mark.parametrize(
    "snippet",
    [
        "[Flags]enum E {",
        "[Serializable]enum E {",
        "enum E // note",
        "    public enum",
        "class C { enum E { A } }",
        "int x;enum E{A}",
    ],
)
def test_every_enum_declaration_form_is_caught(snippet: str) -> None:
    assert scan(snippet, extra=MVRSCRIPT_BANNED)


@pytest.mark.parametrize(
    "snippet",
    [
        "var all = Enumerable.Range(0, 3);",
        "IEnumerator enumerator = list.GetEnumerator();",
        "var v = System.Enum.Parse(t, s);",
        "int @enum = 1;",
        "int x; // enum E { A }",
        'Log(" enum Foo :");',
    ],
)
def test_enum_in_an_identifier_comment_or_string_is_not_a_declaration(snippet: str) -> None:
    assert not [v for v in scan(snippet, extra=MVRSCRIPT_BANNED) if "enum" in v.reason]


@pytest.mark.parametrize(
    "snippet",
    [
        "public int Count { get; set; }",
        "public string Name { get; }",
        "int X { get; private set; }",
    ],
)
def test_an_auto_property_is_banned_in_mvrscript_code(snippet: str) -> None:
    # Possession Manager removed auto-properties in the same bisect as its enums and bans them
    # (AGENTS.md, SourceHygieneTests); never tested alone, so banned with them.
    assert scan(snippet, extra=MVRSCRIPT_BANNED)


def test_a_property_with_a_body_is_not_an_auto_property() -> None:
    assert not scan("public int MaxSteps { get { return 240; } }", extra=MVRSCRIPT_BANNED)


def test_a_folder_on_another_drive_is_scanned_and_named_in_full(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pytest.TempPathFactory
) -> None:
    # CI 2026-12-01: the checkout is on D: and the temp folder on C:, where no relative path exists.
    import scripts.source_lint as sl

    bad = tmp_path / "Bad.cs"  # type: ignore[operator]
    bad.write_text("var t = x.GetType();\n", encoding="utf-8")
    other = "Y:" if str(tmp_path)[:2].upper() != "Y:" else "X:"
    monkeypatch.setattr(sl, "HERE", other + "\\checkout")
    found = sl.scan_dir(str(tmp_path), extra=MVRSCRIPT_BANNED)
    assert [v.file for v in found] == [str(bad)]


# --- Task 8 review: an IMGUI layout call passes its options array -------------------------------
#
# A GUILayout call that leaves out its `params GUILayoutOption[]` argument makes the compiler build
# an empty array. Against net10.0 (the C# test tier) that is the shared Array.Empty, so AllocProbe
# sees nothing; against VaM's mscorlib, which has no Array.Empty, it is `new GUILayoutOption[0]` on
# every call, every frame. The bridge therefore passes an options array itself, always (NoOptions,
# or a cached `...Options` array).

_UNPASSED = [
    "GUILayout.BeginHorizontal();",
    'GUILayout.Label("x", _textStyle);',
    "if (GUILayout.Button(UpdateText.NotNowLabel, _buttonStyle)) NotNow(v);",
    "x = GUILayout.Toggle(on, Label);",
    "GUILayout.BeginVertical();",
    # The options argument split onto the next line is still read as the call's last argument.
    '_r = GUILayout.Window(Id, _r, _draw, "",\n    _windowStyle);',
    # A string holding a comma or a paren is one argument.
    'GUILayout.Label("a, b (c)", _textStyle);',
    # A style named like options is still a style: only the last argument counts.
    "GUILayout.Label(text, _styleOptions, _textStyle);",
    "UnityEngine.GUILayout.BeginHorizontal();",
    # GUILayoutUtility's GetRect and GetAspectRect end in the same params array.
    "Rect r = GUILayoutUtility.GetRect(10f, 10f);",
    "Rect r = GUILayoutUtility.GetAspectRect(2f);",
    "Rect r = UnityEngine.GUILayoutUtility.GetRect(content, _textStyle);",
]


@pytest.mark.parametrize("snippet", _UNPASSED)
def test_a_layout_call_without_its_options_array_is_refused_in_the_bridge(snippet: str) -> None:
    found = scan(snippet, layout_options=True)
    assert [v.reason for v in found] == [found[0].reason] and "GUILayoutOption" in found[0].reason
    assert not scan(snippet)  # the rule is the bridge's: other folders are not IMGUI code


@pytest.mark.parametrize(
    "snippet",
    [
        "GUILayout.BeginHorizontal(NoOptions);",
        'GUILayout.Label("x", _textStyle, NoOptions);',
        'if (GUILayout.Button("Copy", _buttonStyle, _copyOptions)) Copy();',
        '_r = GUILayout.Window(Id, _r, _draw, "", _windowStyle,\n    _panelOptions);',
        "_s = GUILayout.BeginScrollView(_s, _scrollOptions);",
        # No params array to build: nothing to pass.
        "GUILayout.Space(fs * 0.5f);",
        "GUILayout.FlexibleSpace();",
        "GUILayout.EndHorizontal();",
        "_o = new[] { GUILayout.Width(fs * 5f) };",
        "_o = new[] { GUILayout.Height(h) };",
        "// GUILayout.BeginHorizontal();",
        "Draw(); // GUILayout.BeginHorizontal();",
        # A paren or comma inside a string or a nested call is not the call's own.
        'GUILayout.Label("a)", _textStyle, NoOptions);',
        "GUILayout.Label(Text(a, b), _textStyle, NoOptions);",
        "UnityEngine.GUILayout.BeginHorizontal(NoOptions);",
        "Rect r = GUILayoutUtility.GetRect(10f, 10f, NoOptions);",
        "Rect r = GUILayoutUtility.GetLastRect();",
        "GUILayout.BeginArea(new Rect(0f, 0f, 1f, 1f));",
        'GUILayout.Label("x", _textStyle, this.NoOptions);',
        # Not an alias of either class.
        "using UnityEngine;",
        "using Options = System.Collections.Generic.List<int>;",
    ],
)
def test_a_layout_call_that_passes_its_options_is_allowed(snippet: str) -> None:
    assert scan(snippet, layout_options=True) == []


@pytest.mark.parametrize(
    "snippet",
    [
        "using GL = UnityEngine.GUILayout;",
        "using GL = global::UnityEngine.GUILayout;",
        "    using GL = GUILayout;",
        "using static UnityEngine.GUILayout;",
        "using U = UnityEngine.GUILayoutUtility;",
        "using static UnityEngine.GUILayoutUtility;",
    ],
)
def test_an_alias_or_static_import_of_the_layout_classes_is_refused(snippet: str) -> None:
    # Either would let `GL.Label("x")` or a bare `Label("x")` past the call rule, so the bridge
    # names the class at every call.
    found = scan(snippet + "\nvoid F() { }\n", layout_options=True)
    assert [(v.line, "alias" in v.reason) for v in found] == [(1, True)]
    assert not scan(snippet)


def test_the_bridge_gate_refuses_a_planted_layout_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pytest.TempPathFactory
) -> None:
    import scripts.source_lint as sl

    bad = tmp_path / "Bad.cs"  # type: ignore[operator]
    bad.write_text("void Draw() {\n    GUILayout.BeginHorizontal();\n}\n", encoding="utf-8")
    monkeypatch.setattr(sl, "BEPINEX", str(tmp_path))
    assert sl.main() == 1
    found = sl.scan_dir(str(tmp_path), layout_options=True)
    assert [(v.line, v.text) for v in found] == [(2, "GUILayout.BeginHorizontal();")]


def test_the_bridge_passes_its_options_in_every_layout_call() -> None:
    assert scan_dir(BEPINEX, layout_options=True) == []
