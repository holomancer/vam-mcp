// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The ONE stock world every cross-tier wire frame is replayed into (WireFixtureTests). The hub's
// probe arguments (scripts/wire_fixtures.py, PROBES and _BY_NAME) name the things staged here, so
// each recorded op can produce a REAL success reply -- a refusal pins only the error path and none
// of the reply fields the hub actually reads.
//
// Every piece below is staged the way an existing test already stages it (named next to each
// part); nothing here invents stub behaviour. Values are fixed so a recorded reply never changes
// between runs.
//
//   Person           Person atom: controllers control/hipControl/headControl/lHandControl/
//                    rHandControl; body parts head/hip/lHand/rHand; skinned mesh; joint limits.
//   Person:geometry  DAZCharacterSelector: morph "Probe Morph", clothing item Probe.Pack.1:/...
//                    /Probe.vam (available, not worn), hair item ProbeHair.vam (worn).
//   Person:Probe     a plain storable: float `level` 0.5, bool `flag`, string `label`, action `Go`.
//   Person:HeadAudioSource   an AudioSourceControl with a float `volume` and an action `Mute`.
//   Person:PluginManager     one plugin, script storable `plugin#0_Probe`, publishing binding
//                    command `Probe Command`; its panel (open, on the Plugins tab) holds a scroll
//                    view with a button `Probe Button` and a slider `Probe Slider`.
//   Person:AppearancePresets the preset storable save_look and apply_preset drive.
//   Button           a UIButton atom (with a linkable `object` body, the link_controller target).
//   prefabs          Cube, InvisibleLight.
//   files            Saves/scene/probe.json (the loaded scene), Saves/vam_mcp/checkpoints/probe.json.
using System.Collections.Generic;
using System.IO;
using MVR.FileManagement;
using SimpleJSON;
using VamMcp.Tests.FakeVpb;
using UnityEngine;
using UnityEngine.UI;

namespace VamMcp.Tests
{
    internal static class WireWorld
    {
        public const string Package = "Probe.Pack.1";
        public const string ClothingItem = Package + ":/Custom/Clothing/Female/Probe/Probe.vam";
        public const string HairItem = Package + ":/Custom/Hair/Female/Probe/ProbeHair.vam";
        public const string Scene = "Saves/scene/probe.json";
        public const string Checkpoint = "Saves/vam_mcp/checkpoints/probe.json";
        public const string PluginStore = "plugin#0_Probe";
        public const string PluginUrl = Package + ":/Custom/Scripts/Probe/Probe.cslist";
        const string PresetFolder = "Custom/Atom/Person/Appearance";
        // The `ui tree` refs scripts/wire_fixtures.py hard-codes for ui_click / ui_set
        // (_BUTTON_REF / _SLIDER_REF). Checked below, so a drift fails here by name.
        public const string ButtonRef = "ui_8";
        public const string SliderRef = "ui_13";

        public static void Populate(VamWorld w)
        {
            // UI FIRST: `ui tree` refs are "ui_" + GetInstanceID(), and the stub's ids count up from
            // the world's reset. Staging the widgets before anything else keeps their refs (which
            // the probes name) independent of how the rest of this world is built.
            UIDynamicButton button;
            UIDynamicSlider slider;
            Transform customUI = StagePanelWidgets(out button, out slider);
            string buttonRef = "ui_" + button.GetInstanceID(), sliderRef = "ui_" + slider.GetInstanceID();
            if (buttonRef != ButtonRef || sliderRef != SliderRef)
                throw new System.InvalidOperationException(
                    "WireWorld's widget refs moved (button " + buttonRef + ", slider " + sliderRef
                    + "): update ButtonRef/SliderRef here and _BUTTON_REF/_SLIDER_REF in "
                    + "scripts/wire_fixtures.py, then re-record");

            Atom person = StagePerson(w);
            StageGeometry(w, person);
            StageProbeStorable(person);
            StageAudio(person);
            StagePlugin(w, person, customUI);
            StageAbiPlugin(w, person);
            StageVpb();
            StageCouple(w);
            StagePresets(w, person);
            StageButtonAtom(w);
            StageCamera(w);
            StageScene(w);

            // AddAtomTests: VaM creates only a type it has a prefab for.
            w.Controller.atomPrefabs = new[] { new Atom { type = "Cube" }, new Atom { type = "InvisibleLight" } };
            // B3 review M-3: an added atom has what a real one has -- a main controller, so it can be
            // positioned, and a still attach point -- so the recorded reply carries settled/settleSec.
            w.Controller.Stub_OnAtomAdded = added =>
            {
                added.mainController = new FreeControllerV3 { name = "control", containingAtom = added };
                added.childAtomContainer = new UnityEngine.Transform();
            };
            // gpu_info reads the device type (an enum in real Unity, never null).
            SystemInfo.Stub_GraphicsDeviceType = "Direct3D11";
        }

        // --- UI: a plugin panel with a scroll view, a button and a slider (UiScrollTests) ---------

        static Transform StagePanelWidgets(out UIDynamicButton button, out UIDynamicSlider slider)
        {
            var customUI = new Transform();   // the plugin's panel root, open (active)
            var up = new Vector3(0f, 1f, 0f);
            var right = new Vector3(1f, 0f, 0f);

            var sr = new ScrollRect();
            sr.gameObject.Stub_AddComponent(sr);
            customUI.Stub_Children.Add(sr);
            sr.transform.parent = customUI;
            var viewport = new RectTransform { Stub_Corners = Corners(0f, 400f, up, right) };
            var content = new RectTransform
            {
                Stub_Corners = Corners(400f - 1400f, 400f, up, right),
                rect = new Rect(0, 0, 1, 1400f),
            };
            viewport.parent = sr.transform;
            content.parent = viewport;
            sr.viewport = viewport;
            sr.content = content;

            button = new UIDynamicButton { label = "Probe Button" };
            button.button = new Button();
            button.transform.parent = content;
            button.gameObject.Stub_AddComponent(new RectTransform { Stub_Corners = Corners(360f, 400f, up, right) });
            Resources.Stub_Objects.Add(button);

            slider = new UIDynamicSlider { label = "Probe Slider" };
            slider.slider = new Slider { minValue = 0f, maxValue = 1f };
            slider.transform.parent = content;
            slider.gameObject.Stub_AddComponent(new RectTransform { Stub_Corners = Corners(300f, 340f, up, right) });
            Resources.Stub_Objects.Add(slider);

            // UI gaps (b): a plain status Text on the panel, so `ui tree {includeText}` records a Text
            // row end to end. Created AFTER the two widgets, so their refs above do not move.
            var status = new Text { text = "Probe status: ready" };
            var statusGo = new GameObject { name = "Status" };
            status.Stub_BindGameObject(statusGo);
            statusGo.Stub_AddComponent(status);
            content.Stub_AddChild(statusGo.transform);
            Resources.Stub_Objects.Add(status);
            return customUI;
        }

        static Vector3[] Corners(float bottom, float top, Vector3 up, Vector3 right)
        {
            Vector3 b = up * bottom, t = up * top;
            return new[] { b, t, t + right, b + right };
        }

        // --- the Person -----------------------------------------------------------------------------

        static Atom StagePerson(VamWorld w)
        {
            Atom person = w.AddPerson("Person", "control", "hipControl", "headControl",
                                      "lHandControl", "rHandControl");
            person.type = "Person";
            VamWorld.SetPos(VamWorld.Ctrl(person, "control"), 0f, 0f, 0f);
            VamWorld.SetPos(VamWorld.Ctrl(person, "hipControl"), 0f, 1f, 0f);
            VamWorld.SetPos(VamWorld.Ctrl(person, "headControl"), 0f, 1.6f, 0f);
            VamWorld.SetPos(VamWorld.Ctrl(person, "lHandControl"), 0.4f, 1f, 0f);
            VamWorld.SetPos(VamWorld.Ctrl(person, "rHandControl"), -0.4f, 1f, 0f);

            // ListBodyPartsTests / MeshDeltaTests: anatomy is the LINKABLE rigidbodies.
            Rigidbody head = Body("head", 0f, 1.6f, 0f);
            Rigidbody hip = Body("hip", 0f, 1f, 0f);
            Rigidbody lHand = Body("lHand", 0.4f, 1f, 0f);
            Rigidbody rHand = Body("rHand", -0.4f, 1f, 0f);
            person.linkableRigidbodies = new[] { head, hip, lHand, rHand };
            // LinkControllerTests: the body a hand controller follows when Off.
            VamWorld.Ctrl(person, "rHandControl").followWhenOffRB = rHand;
            VamWorld.Ctrl(person, "lHandControl").followWhenOffRB = lHand;

            // MeshDeltaTests: the skinned character a mesh snapshot reads.
            var run = new DAZCharacterRun();
            run.snappedSkinnedVertices = new[]
            {
                new Vector3(0f, 1f, 0.1f), new Vector3(0.1f, 1.1f, 0.1f), new Vector3(-0.1f, 1.6f, 0.1f),
            };
            person.Stub_Children.Add(run);
            // G-035 export_person: a three-vertex skin with one bone and one weight node, and
            // the morphed-rest snapshot beside the skinned one (no texture: the probe writes JSON).
            var skin = new DAZMergedSkinV2();
            var mesh = new Mesh
            {
                vertices = (Vector3[])run.snappedSkinnedVertices.Clone(),
                uv = new[] { new Vector2(0f, 0f), new Vector2(1f, 0f), new Vector2(0f, 1f) },
            };
            mesh.Stub_Triangles.Add(new[] { 0, 1, 2 });
            skin.Stub_Mesh = mesh;
            skin.dazMesh = new DAZMesh { numBaseVertices = 3, materialNames = new[] { "Torso" } };
            skin.nodes = new[] { new DAZSkinV2Node { name = "hip", fullyWeightedVertices = new[] { 0, 1, 2 } } };
            skin.root = new DAZBones { dazBones = new[] { new DAZBone { name = "hip", morphedWorldPosition = new Vector3(0f, 1f, 0f) } } };
            run.skin = skin;
            run.snappedMorphedUVVertices = (Vector3[])run.snappedSkinnedVertices.Clone();
            run.snappedMorphedUVNormals = new[] { new Vector3(0f, 0f, 1f), new Vector3(0f, 0f, 1f), new Vector3(0f, 0f, 1f) };

            // JointLimitsTests: anatomy joints under rescale2/PhysicsModel.
            var physics = new Transform();
            person.transform.Stub_Find["rescale2/PhysicsModel"] = physics;
            Rigidbody thigh = JointBody(physics, "rThigh", -20f, 120f, 30f, null);
            JointBody(physics, "rShin", -150f, 0f, 5f, thigh);
            return person;
        }

        static Rigidbody Body(string name, float x, float y, float z)
        {
            var t = new Transform();
            t.position = new Vector3(x, y, z);
            return new Rigidbody { name = name, position = t.position, transform = t };
        }

        static Rigidbody JointBody(Transform physics, string name, float lowX, float highX, float y,
                                   Rigidbody parent)
        {
            var rb = new Rigidbody { name = name };
            rb.gameObject.Stub_AddComponent(new ConfigurableJoint
            {
                connectedBody = parent,
                axis = new Vector3(1f, 0f, 0f),
                secondaryAxis = new Vector3(0f, 1f, 0f),
                angularXMotion = ConfigurableJointMotion.Limited,
                angularYMotion = ConfigurableJointMotion.Limited,
                angularZMotion = ConfigurableJointMotion.Locked,
                lowAngularXLimit = new SoftJointLimit { limit = lowX },
                highAngularXLimit = new SoftJointLimit { limit = highX },
                angularYLimit = new SoftJointLimit { limit = y },
                angularZLimit = new SoftJointLimit { limit = 0f },
            });
            physics.Stub_ChildObjects.Add(rb);
            return rb;
        }

        // --- geometry: a morph, an available clothing item, a worn hair item (WearItemTests) ------

        static void StageGeometry(VamWorld w, Atom person)
        {
            const string varPath = "C:/Games/VaMX/AddonPackages/Probe.Pack.1.var";
            FileManager.Stub_Install(Package, varPath, true, 4);
            FileManager.Stub_ScannedPaths.Add(varPath);   // on disk: a package rescan keeps it
            var geo = new DAZCharacterSelector();
            person.Stub_Storables["geometry"] = geo;

            // FindMorphsTests: a morph's float is registered on geometry under its display name.
            DAZMorph morph = geo.Stub_AddMorph(1, "Probe Morph", "Probe Morph", "Body");
            geo.Stub_FloatParams["Probe Morph"] = morph.jsonFloat;

            var clothing = new DAZClothingItem
            {
                uid = "Probe:Probe",
                dynamicRuntimeLoadPath = ClothingItem,
                displayName = "Probe",
                packageUid = Package,
            };
            geo.clothingItems = new[] { clothing };
            geo.Stub_AddItemToggle(clothing, false);
            // WearItemTests.MeshArrivesAt: the item's material storable registers once its mesh
            // loads -- the by-effect signal wear_item waits for.
            person.Stub_PendingStorables["Probe:ProbeMaterialProbe"] = new JSONStorable();
            person.Stub_StorablesArriveAtFrame = 5;

            var hair = new DAZHairGroup
            {
                uid = "Probe:ProbeHair",
                dynamicRuntimeLoadPath = HairItem,
                displayName = "ProbeHair",
                packageUid = Package,
                active = true,
            };
            geo.hairItems = new[] { hair };
            geo.Stub_AddItemToggle(hair, true);
            person.Stub_Storables["Probe:ProbeHairMaterial"] = new JSONStorable();
        }

        // --- the plain storable every generic param/action probe names (InvokeActionTests) --------

        static void StageProbeStorable(Atom person)
        {
            var st = new JSONStorable();
            st.Stub_SetStoreId("Probe");
            st.Stub_FloatParams["level"] = new JSONStorableFloat { name = "level", val = 0.5f, min = 0f, max = 1f };
            st.Stub_BoolParams["flag"] = new JSONStorableBool();
            st.Stub_StringParams["label"] = new JSONStorableString { val = "probe" };
            st.Stub_Actions.Add("Go");
            // What VaM's own enumeration (describe_atom) and GetJSON (storable_json) report for it.
            st.Stub_AllParamAndActionNames.AddRange(new[] { "level", "flag", "label", "Go" });
            st.Stub_Json["id"] = "Probe";
            st.Stub_Json["level"] = "0.5";
            st.Stub_Json["label"] = "probe";
            person.Stub_Storables["Probe"] = st;
        }

        // --- audio (AudioInfoTests) -------------------------------------------------------------

        static void StageAudio(Atom person)
        {
            var src = new AudioSource { clip = new AudioClip { name = "probe_clip" } };
            src.Stub_Stage(muted: false, vol: 0.8f);
            var ctl = new AudioSourceControl { name = "HeadAudioSource", audioSource = src };
            ctl.Stub_Stage(vol: 0.5f, p: 1.0f, lp: false);
            ctl.Stub_SetStoreId("HeadAudioSource");
            ctl.Stub_FloatParams["volume"] = new JSONStorableFloat { name = "volume", val = 0.5f, min = 0f, max = 1f };
            // Refusal audit phase 4b: an output-state ACTION for vam_core_audio_output mode action.
            ctl.Stub_Actions.Add("Mute");
            ctl.Stub_AllParamAndActionNames.AddRange(new[] { "volume", "Mute" });
            person.audioSourceControls = new[] { ctl };
            person.Stub_Storables["HeadAudioSource"] = ctl;

            // AudioInfoTests.StageClipLibrary: the scene's clip registry, with one clip.
            var library = new URLAudioClipManager();
            library.Stub_Categories["Probe"] = new List<NamedAudioClip>
            {
                new NamedAudioClip { uid = "probe_clip", displayName = "Probe Clip", category = "Probe" },
            };
            // audio_import (Task 13 item 2): a queued clip loads on the next frame, as a small file does.
            library.Stub_OnQueue = c => c.Stub_ReadyAfterFrames = 1;
            URLAudioClipManager.singleton = library;
        }

        // --- the plugin (PluginManagementTests, BindingOpsTests, AtomPluginPanelTests) -------------

        static void StagePlugin(VamWorld w, Atom person, Transform customUI)
        {
            var pm = new MVRPluginManager();
            pm.containingAtom = person;
            person.Stub_Storables["PluginManager"] = pm;
            Resources.Stub_Objects.Add(pm);

            var script = new MVRScript();
            script.Stub_SetStoreId(PluginStore);
            script.containingAtom = person;
            // BindingOpsTests.StageProvider: answers the Keybindings protocol with one command.
            script.Stub_MessageHandler = delegate (string method, object arg)
            {
                if (method != "OnBindingsListRequested") return;
                var list = arg as List<object>;
                if (list == null) return;
                list.Add(new JSONStorableAction { name = "Probe Command", actionCallback = delegate { } });
                // Refusal audit phase 4b: a sound command for vam_core_audio_output mode binding.
                list.Add(new JSONStorableAction { name = "Probe Toggle Mute", actionCallback = delegate { } });
            };
            person.Stub_Storables[PluginStore] = script;

            MVRPlugin mp = pm.CreatePlugin();   // plugin#0
            mp.pluginURLJSON.val = PluginUrl;
            mp.scriptControllers.Add(new MVRScriptController { script = script, customUI = customUI });
            // A plugin added later compiles; a reload rebuilds the controllers (ReloadMode.Replace).
            pm.Stub_ScriptControllersOnCreate = 1;
            pm.Stub_Reload = MVRPluginManager.ReloadMode.Replace;

            // AtomPluginPanelTests.GivePluginsPanel: the atom's built-in panel, Plugins tab, Edit mode.
            AtomPluginPanelTests.GivePluginsPanel(w, person, customUI);
        }

        /// <summary>The callId the hub gives its FIRST plugin call while the wire fixtures are
        /// recorded (scripts/wire_fixtures.py pins uuid4 to a counter).</summary>
        public const string FirstCallId = "00000000000000000000000000000001";

        // --- a plugin speaking vam-mcp's tool interface (ManifestSweepTests.AbiScript; the manifest
        // is examples/VamMcpExampleTool.cs's). The stub's CallAction runs no code, so its result is
        // staged: what the example returns for {text: "hi"}, echoing the recorded first callId.
        static void StageAbiPlugin(VamWorld w, Atom person)
        {
            var pm = (MVRPluginManager)person.Stub_Storables["PluginManager"];
            var script = new MVRScript();
            script.Stub_SetStoreId("plugin#1_Echo");
            script.containingAtom = person;
            script.Stub_StringParams["vamMcpManifest"] = new JSONStorableString(
                "vamMcpManifest",
                "{\"vam_mcp_manifest\":true,\"abiVersion\":1,\"tools\":[{"
                + "\"name\":\"echo_upper\",\"title\":\"Echo upper\","
                + "\"description\":\"Returns the given text converted to upper case.\","
                + "\"permissionClass\":\"read\",\"inputSchema\":{\"type\":\"object\","
                + "\"properties\":{\"text\":{\"type\":\"string\"}},\"required\":[\"text\"]}}]}");
            script.Stub_StringParams["vamMcpArgs"] = new JSONStorableString("vamMcpArgs", "");
            script.Stub_StringParams["vamMcpResult"] = new JSONStorableString(
                "vamMcpResult",
                "{\"status\":\"ok\",\"content\":{\"text\":\"HI\"},\"callId\":\"" + FirstCallId + "\"}");
            script.Stub_Actions.Add("vamMcpInvoke");
            person.Stub_Storables["plugin#1_Echo"] = script;
            MVRPlugin mp = pm.CreatePlugin();   // plugin#1
            mp.pluginURLJSON.val = "Probe.Pack.1:/Custom/Scripts/Probe/Echo.cslist";
            mp.scriptControllers.Add(new MVRScriptController { script = script });
            w.Bridge.T_BindStallThreshold(10000);
        }

        // --- VPB's gallery tag store (VpbTagOpsTests.World): one tagged scene ----------------------
        public const string VpbItemPackage = "Probe.Pack.1";
        public const string VpbItemPath = "Saves/scene/probe.json";

        static void StageVpb()
        {
            Store.Reset();
            VamHookPlugin.Install("Scenes", "Appearance");
            Store.Vocabulary.Add("probe");
            Store.Rows[Store.Key("Scenes", VpbItemPackage, VpbItemPath)] =
                new System.Collections.Generic.HashSet<string> { "probe" };
            // G-090: one tag category, holding nothing yet; VPB's gallery not opened (no panels).
            Store.SeedCategory("Group", "#4C6B8C");
            VamMcpBridge.T_SetVpbTagTypes(typeof(VpbLocalDatabase), typeof(VamHookPlugin));
            VamMcpBridge.T_SetVpbGalleryType(typeof(Gallery));
        }

        // --- a male and a female Person for sample's engagement metric (EngagementTests.StageMale
        // and StageFemale): the shaft's collider chain, and the receiver's labia/vagina triggers.
        static void StageCouple(VamWorld w)
        {
            var man = new Atom { uid = "Man", type = "Person" };
            Cap(man, "AutoColliderGen1Hard", new Vector3(0, 0.03f, 0), 0.06f, 0.01f);
            Cap(man, "AutoColliderGen2Hard", new Vector3(0, 0.06f, 0), 0.04f, 0.012f);
            Cap(man, "AutoColliderGen3aHard", new Vector3(0, 0.10f, 0), 0.04f, 0.011f);
            Cap(man, "AutoColliderGen3bHard", new Vector3(0, 0.13f, 0), 0.02f, 0.01f);
            w.Controller.Stub_Atoms["Man"] = man;
            var her = new Atom { uid = "Her", type = "Person" };
            her.rigidbodies = new[]
            {
                new Rigidbody { name = "LabiaTrigger", position = new Vector3(0, 0.14f, 0) },
                new Rigidbody { name = "VaginaTrigger", position = new Vector3(0, 0.12f, 0) },
            };
            w.Controller.Stub_Atoms["Her"] = her;
        }

        static void Cap(Atom atom, string name, Vector3 pos, float height, float radius)
        {
            var c = new CapsuleCollider { height = height, radius = radius };
            var go = new GameObject();
            go.name = name;
            go.Stub_AddComponent(c);
            c.Stub_BindGameObject(go);
            c.transform.position = pos;
            atom.Stub_Children.Add(c);
        }

        // --- presets (SaveLookTests, ApplyPresetTests) -------------------------------------------

        static void StagePresets(VamWorld w, Atom person)
        {
            var storable = new JSONStorable();
            storable.Stub_SetStoreId("AppearancePresets");
            storable.Stub_UrlParams["presetBrowsePath"] =
                new JSONStorableUrl { suggestedPath = PresetFolder, fileRemovePrefix = "Preset_" };
            string root = w.Root;
            var byName = new JSONStorableString();
            // In VaM this assignment stores the preset and writes the .vap -- modelled by effect.
            byName.Stub_Transform = (incoming, current) =>
            {
                string path = Path.Combine(root, PresetFolder.Replace('/', Path.DirectorySeparatorChar),
                                           "Preset_" + incoming + ".vap");
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                File.WriteAllText(path, "{\"setUnlistedParamsToDefault\":\"true\",\"storables\":[]}");
                return incoming;
            };
            storable.Stub_StringParams["StorePresetWithName"] = byName;
            foreach (string action in new[] { "LoadPresetWithPath", "MergeLoadPresetWithPath" })
            {
                storable.Stub_PresetFilePathActions[action] = new JSONStorableActionPresetFilePath
                {
                    name = action,
                    storable = storable,
                    actionCallback = delegate (string path) { },
                };
            }
            person.Stub_Storables["AppearancePresets"] = storable;
        }

        // --- a UIButton atom (PressButtonTests), also the link target (LinkControllerTests) -------

        static void StageButtonAtom(VamWorld w)
        {
            var atom = new Atom { uid = "Button", type = "UIButton" };
            atom.Stub_Storables["Trigger"] = new UIButtonTrigger { button = new Button() };
            atom.linkableRigidbodies = new[] { new Rigidbody { name = "object", position = new Vector3(1f, 1f, 0f) } };
            w.Controller.Stub_Atoms["Button"] = atom;
        }

        // --- the desktop camera (CameraGetTests, ProbeOpsTests) ------------------------------------

        static void StageCamera(VamWorld w)
        {
            Camera cam = w.StageCameraRig();
            cam.fieldOfView = 40f;
            cam.transform.position = new Vector3(0f, 1.4f, 2.5f);
            // ViewSetCaptureTests: in VaM the camera is a CHILD of navigationRig, so placing the rig
            // carries the camera; the stub's transforms are independent until told so.
            Transform rig = w.Controller.navigationRig;
            rig.Stub_OnPositionSet = v =>
            {
                cam.transform.position = cam.transform.position + (v - rig.position);
                return v;
            };
            // CameraFramingTests: key points project centred and in front of the camera.
            cam.Stub_ViewportPoint = new Vector3(0.5f, 0.5f, 3f);
            // ZoomShotTests: VaM's own screenshot camera, which zoom_shot borrows off-screen.
            var borrowed = new Camera { fieldOfView = 25f, enabled = false };
            borrowed.transform.position = new Vector3(9f, 9f, 9f);
            w.Controller.hiResScreenshotCamera = borrowed;
            // UiFileTests: VaM's file dialog exists but is CLOSED. Open, it is a modal that blocks
            // every ui click/set, and this one world serves those probes too.
            w.Controller.Stub_ShowFileBrowser(false);
        }

        // --- the loaded scene, a checkpoint, and what a scene save returns (CheckpointTests,
        //     DiagnoseRepairTests, LoadSceneTests) ----------------------------------------------

        static string SceneJson()
        {
            return "{\"atoms\":["
                 + "{\"id\":\"Person\",\"type\":\"Person\",\"storables\":["
                 + "{\"id\":\"geometry\",\"hair\":[{\"id\":\"" + HairItem + "\"}]}]},"
                 + "{\"id\":\"Button\",\"type\":\"UIButton\",\"storables\":[]}]}";
        }

        static void StageScene(VamWorld w)
        {
            string json = SceneJson();
            FileManager.Stub_FileText[Scene] = json;
            FileManager.Stub_FileText[Checkpoint] = json;
            WriteFile(w, Scene, json);
            WriteFile(w, Checkpoint, json);
            w.Controller.Stub_SaveJSON = (JSONClass)JSON.Parse(json);
            w.Controller.isLoading = false;
            w.Controller.LoadedSceneName = Scene;
            // LogOps: VaM's own message and error logs, one line each.
            w.Controller.Stub_Message("probe message");
            w.Controller.Stub_Error("probe error");
        }

        static void WriteFile(VamWorld w, string rel, string text)
        {
            string full = Path.Combine(w.Root, rel.Replace('/', Path.DirectorySeparatorChar));
            Directory.CreateDirectory(Path.GetDirectoryName(full));
            File.WriteAllText(full, text);
        }
    }
}
