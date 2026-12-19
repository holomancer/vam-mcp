// SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
// The bridge's own ops, declared in ONE place -- wire name, whether it may travel inside a `batch`,
// and the handler that runs it. Dispatch and BatchOp both read this table. The VPB tag ops
// (`vam_adapter_vpb_*`) are not in it: Dispatch passes them to VpbTagDispatch (VpbTagOps.cs), which
// has its own list, so a batch cannot carry them.
using System;
using System.Collections.Generic;
using SimpleJSON;

namespace VamMcp
{
    public partial class VamMcpBridge
    {
        /// <summary>One bridge op: its wire name, whether a batch may carry it, and its
        /// handler (the bridge instance, the op's arguments, the request id).</summary>
        sealed class Op
        {
            public readonly string Name;
            public readonly bool Batchable;
            public readonly Func<VamMcpBridge, JSONNode, string, JSONNode> Run;

            public Op(
                string name, bool batchable, Func<VamMcpBridge, JSONNode, string, JSONNode> run)
            {
                Name = name;
                Batchable = batchable;
                Run = run;
            }
        }

        /// <summary>
        /// `batchable` is an ALLOW-list flag, not a deny-list of async ops, and the
        /// direction matters: a deny-list fails OPEN the day someone adds a new async op and
        /// forgets to list it, whereas an op declared `false` is simply not batchable until someone
        /// decides it is. Deliberately narrow -- the synchronous read/write primitives a composite
        /// actually bursts, not every op that happens to be synchronous today. The batchable ops
        /// come first.
        /// </summary>
        static readonly Op[] Ops = {
            new Op("ping", true, (b, a, id) => b.Ping()),
            new Op("get_param", true, (b, a, id) => b.GetParam(a)),
            new Op("set_param", true, (b, a, id) => b.SetParam(a)),
            new Op("describe_atom", true, (b, a, id) => b.DescribeAtom(a)),
            new Op("list_atoms", true, (b, a, id) => b.ListAtoms(a)),
            new Op("gpu_info", true, (b, a, id) => b.GpuInfo()),
            new Op("set_atom_state", true, (b, a, id) => b.AtomStateOp(a)),
            new Op("content-status", true, (b, a, id) => b.ContentStatus(a)),
            new Op("find_morphs", true, (b, a, id) => b.FindMorphsOp(a)),
            new Op("manifests", true, (b, a, id) => b.Manifests(a)),
            // One bounded synchronous pass over VaM state, no coroutine, no frame waits.
            new Op("get_state", true, (b, a, id) => b.GetStateOp(a)),
            // The last scene load's record, for a hub that stopped listening.
            new Op("last_load", true, (b, a, id) => b.LastLoadOp()),
            // The reads a live OBSERVER wants in one frame: the next five ops. Each is one bounded
            // pass with no coroutine and no frame waits, so none can register a pending reply that
            // would answer over the batch's request id. `list_body_parts` is the one that motivated
            // batching at all: sampling a contact geometry means reading two atoms' body parts AT ONE
            // INSTANT, which N round trips cannot give you.
            new Op("list_body_parts", true, (b, a, id) => b.ListBodyPartsOp(a)),
            new Op("audio_info", true, (b, a, id) => b.AudioInfoOp(a)),
            new Op("worn_items", true, (b, a, id) => b.WornItemsOp(a)),
            new Op("diagnose_scene", true, (b, a, id) => b.DiagnoseSceneOp(a)),
            new Op("list_plugins", true, (b, a, id) => b.ListPluginsOp(a)),
            // VaM's message/error log: one synchronous read of two strings and two counts.
            new Op("vam_log", true, (b, a, id) => b.VamLogOp(a)),
            // One bounded synchronous pass, read only -- and batching it is what gives TWO
            // people's poses at the same instant, the input a contact pose needs.
            new Op("pose_snapshot", true, (b, a, id) => b.PoseSnapshotOp(a)),
            // One synchronous pass over the physics model, read only.
            new Op("joint_limits", true, (b, a, id) => b.JointLimitsOp(a)),
            new Op("camera", false, (b, a, id) => b.CameraOp(a, id)),
            new Op("load_scene", false, (b, a, id) => b.LoadScene(a, id)),
            new Op("file_exists", false, (b, a, id) => b.FileExistsOp(a)),
            new Op("remove_atom", false, (b, a, id) => b.RemoveAtom(a)),
            new Op("screenshot", false, (b, a, id) => b.ScreenshotAsync(a, id)),
            // NOT batchable: it is the wire op for BOTH get_transform (sync) and set_transform
            // (multi-frame). Admitting it for the read would admit the async write, whose deferred
            // reply would answer over the BATCH's request id. The batch flag is the bridge's
            // INDEPENDENT guard against a mistaken hub, so the read is excluded hub-side instead.
            new Op("transform", false, (b, a, id) => b.TransformOp(a, id)),
            new Op("add_atom", false, (b, a, id) => b.AddAtomOp(a, id)),
            new Op("freeze", false, (b, a, id) => b.FreezeOp(a)),
            new Op("command", false, (b, a, id) => b.CommandOp(a)),
            new Op("storable_json", false, (b, a, id) => b.StorableJsonOp(a)),
            new Op("game_mode", false, (b, a, id) => b.GameModeOp(a)),
            new Op("apply_preset", false, (b, a, id) => b.ApplyPresetOp(a)),
            new Op("invoke_action", false, (b, a, id) => b.InvokeActionOp(a)),
            new Op("bindings", false, (b, a, id) => b.BindingsOp(a)),
            new Op("remove_all_worn", false, (b, a, id) => b.RemoveAllWornOp(a)),
            new Op("refresh_packages", false, (b, a, id) => b.RefreshPackagesOp(a)),
            new Op("repair_scene", false, (b, a, id) => b.RepairSceneOp(a, id)),
            new Op("add_plugin", false, (b, a, id) => b.AddPluginOp(a, id)),
            new Op("remove_plugin", false, (b, a, id) => b.RemovePluginOp(a)),
            new Op("reload_plugin", false, (b, a, id) => b.ReloadPluginOp(a, id)),
            new Op("link_controller", false, (b, a, id) => b.LinkControllerOp(a)),
            new Op("press_button", false, (b, a, id) => b.PressButtonOp(a)),
            new Op("checkpoint", false, (b, a, id) => b.CheckpointOp(a)),
            new Op("save_scene", false, (b, a, id) => b.SaveSceneOp(a, false)),
            new Op("overwrite_scene", false, (b, a, id) => b.SaveSceneOp(a, true)),
            new Op("save_look", false, (b, a, id) => b.SaveLookOp(a, id)),
            // Published only through the hub's two-call flow.
            new Op("overwrite_look", false, (b, a, id) => b.SaveLookOp(a, id, true)),
            // Reached only through the hub's client-gated vam_trust_plugin.
            new Op("plugin_unquarantine", false, (b, a, id) => b.PluginUnquarantineOp(a)),
            // vam_core_security_pref READS VaM's security settings (never sets one).
            new Op("security_pref", false, (b, a, id) => b.SecurityPrefOp(a)),
            // Reached only through the client-gated vam_core_browser.
            new Op("browser", false, (b, a, id) => b.BrowserNavigateOp(a)),
            new Op("pose_apply", false, (b, a, id) => b.PoseApplyOp(a, id)),
            new Op("motion", false, (b, a, id) => b.MotionOp(a)),
            new Op("frames", false, (b, a, id) => b.FramesOp(a)),
            new Op("sample", false, (b, a, id) => b.SampleOp(a, id, _Truthy(a["untilStable"]))),
            new Op("pixel_probe", false, (b, a, id) => b.PixelProbeOp(a, id)),
            new Op("markers", false, (b, a, id) => b.MarkersOp(a)),
            new Op("mesh_delta", false, (b, a, id) => b.MeshSnapOp(a, id)),
            new Op("offscreen_capture", false, (b, a, id) => b.ZoomShotOp(a, id)),
            new Op("restore", false, (b, a, id) => b.RestoreOp(a, id)),
            new Op("mount_package", false, (b, a, id) => b.MountPackageOp(a, id)),
            new Op("audio_import", false, (b, a, id) => b.AudioImportOp(a, id)),
            new Op("wear_item", false, (b, a, id) => b.WearItemOp(a, id)),
            new Op("package_status", false, (b, a, id) => b.PackageStatusOp(a)),
            new Op("unregister_package", false, (b, a, id) => b.UnregisterPackageOp(a)),
            // NOT batchable: sync for a single read but a coroutine for mode=window (like
            // `transform`); published only as sample's engagement metric.
            new Op("engagement", false, (b, a, id) => b.EngagementOp(a, id)),
            new Op("plugin-call", false, (b, a, id) => b.PluginCall(a)),
            // The request id reaches only the batched ops, all synchronous (the batch flag), which
            // never use it: a batch answers in this frame. An async op that slipped onto the list
            // would use it, and BatchOp's backstop reports that case.
            new Op("batch", false, (b, a, id) => b.BatchOp(a, id)),
            new Op("ui", false, (b, a, id) => b.UiOp(a, id)),
            // The file dialog is its own op, so its operation is `mode` like every tool's (as a
            // mode of `ui` it would need a second selector).
            new Op("ui_file", false, (b, a, id) => AttachModal(b.UiFile(a))),
        };

        /// <summary>The registry by wire name. Built once; a name declared twice fails here, at
        /// type load (which would stop the plugin loading in VaM), so OpRegistryTests catches it
        /// before it can ship, and the exception names the op.</summary>
        static readonly Dictionary<string, Op> OpsByName = IndexOps(Ops);

        static Dictionary<string, Op> IndexOps(Op[] ops)
        {
            var byName = new Dictionary<string, Op>(StringComparer.Ordinal);
            for (int i = 0; i < ops.Length; i++)
            {
                if (byName.ContainsKey(ops[i].Name))
                    throw new InvalidOperationException(
                        "vam-mcp op registry: '" + ops[i].Name + "' is declared twice");
                byName.Add(ops[i].Name, ops[i]);
            }
            return byName;
        }

        static Op FindOp(string tool)
        {
            Op op;
            return tool != null && OpsByName.TryGetValue(tool, out op) ? op : null;
        }
    }
}
