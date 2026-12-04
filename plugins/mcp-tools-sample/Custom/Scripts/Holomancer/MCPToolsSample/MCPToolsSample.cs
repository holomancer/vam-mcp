// SPDX-License-Identifier: MIT
// MCP Tools Sample -- the reference plugin for VamMcpTools.cs (vam-mcp pre-launch spec 7).
//
// Copyright (c) 2026 Holomancer. MIT licence. Load it on any atom (or as a session plugin), ask your
// AI agent to approve it, and the agent can call the four tools below. Each one's effect can be
// checked independently, which is what makes it a good first plugin to try:
//   count_atoms  reads the scene: how many atoms, by type;
//   nudge_atom   moves an atom's main control (check it with the agent's get_transform);
//   set_note     writes this plugin's own "note" text (check it with get_param);
//   wait_frames  a multi-frame job: answers "pending", then finishes N frames later.
// reset_note also appears as a Keybindings command (it takes no arguments).
using System;
using System.Collections.Generic;
using System.Globalization;
using SimpleJSON;
using UnityEngine;
using VamMcpToolkit;

namespace Holomancer.MCPToolsSample
{
    public class MCPToolsSample : MVRScript
    {
        public const string CountOutput =
            "{\"type\":\"object\",\"properties\":{"
            + "\"count\":{\"type\":\"integer\",\"description\":\"How many atoms the scene holds.\"},"
            + "\"byType\":{\"type\":\"object\",\"description\":\"Atom type to how many of it.\"}},"
            + "\"required\":[\"count\",\"byType\"]}";

        JSONStorableString _note;
        VamMcpTools _tools;

        public override void Init()
        {
            _note = new JSONStorableString("note", "");
            RegisterString(_note);

            _tools = new VamMcpTools(this, "MCPToolsSample");
            _tools.Tool("count_atoms").Title("Count atoms")
                .Description("Counts the atoms in the open scene, in total and by atom type.")
                .Read().Output(CountOutput).Handler(CountAtoms);
            _tools.Tool("nudge_atom").Title("Nudge an atom")
                .Description("Moves an atom's main control by a small offset in metres.")
                .Mutate()
                .Arg("atom", VamMcpTools.ArgType.String, true, "The atom's id, for example Cube.")
                .Arg("dx", VamMcpTools.ArgType.Number, false, "Metres along x.")
                .Arg("dy", VamMcpTools.ArgType.Number, false, "Metres along y.")
                .Arg("dz", VamMcpTools.ArgType.Number, false, "Metres along z.")
                .Handler(NudgeAtom);
            _tools.Tool("set_note").Title("Set the note")
                .Description("Sets this plugin's note text, readable as its 'note' parameter.")
                .Mutate()
                .Arg("text", VamMcpTools.ArgType.String, true, "The note's new text.")
                .Handler(SetNote);
            _tools.Tool("wait_frames").Title("Wait some frames")
                .Description("Waits the given number of frames, then reports how many it waited.")
                .Read()
                .Arg("frames", VamMcpTools.ArgType.Integer, true, "How many frames, 1 to 240.")
                .Job(WaitFrames);
            _tools.Tool("reset_note").Title("Clear the note")
                .Description("Clears this plugin's note text.")
                .Mutate().KeybindingCommand().Handler(ResetNote);
            _tools.Register();
        }

        void Update()
        {
            if (_tools != null) _tools.Tick();
        }

        void OnDestroy()
        {
            if (_tools != null) _tools.Dispose();
        }

        // Keybindings asks this script for its commands; the library answers.
        public void OnBindingsListRequested(List<object> bindings)
        {
            if (_tools != null) _tools.AddBindings(bindings);
        }

        public string Note { get { return _note.val; } }

        static VamMcpTools.Result CountAtoms(VamMcpTools.Args args)
        {
            var sc = SuperController.singleton;
            if (sc == null) return VamMcpTools.Error("VaM is not ready yet");
            List<Atom> atoms = sc.GetAtoms();
            var counts = new Dictionary<string, int>();
            var order = new List<string>();
            for (int i = 0; i < atoms.Count; i++)
            {
                string type = atoms[i].type ?? "";
                int n;
                if (!counts.TryGetValue(type, out n)) order.Add(type);
                counts[type] = n + 1;
            }
            var byType = new JSONClass();
            for (int i = 0; i < order.Count; i++)
                byType[order[i]] = counts[order[i]].ToString(CultureInfo.InvariantCulture);
            var c = new JSONClass();
            c["count"] = atoms.Count.ToString(CultureInfo.InvariantCulture);
            c["byType"] = byType;
            return VamMcpTools.Ok(c);
        }

        static VamMcpTools.Result NudgeAtom(VamMcpTools.Args args)
        {
            var sc = SuperController.singleton;
            Atom atom = sc == null ? null : sc.GetAtomByUid(args.Str("atom"));
            if (atom == null)
                return VamMcpTools.Error("no atom called '" + args.Str("atom") + "' in this scene");
            FreeControllerV3 control = atom.mainController;
            if (control == null)
                return VamMcpTools.Error("atom '" + atom.uid + "' has no main control to move");
            var delta = new Vector3(args.Num("dx"), args.Num("dy"), args.Num("dz"));
            if (delta.magnitude > 2f)
                return VamMcpTools.Error("a nudge is at most 2 metres; split a bigger move");
            control.transform.position = control.transform.position + delta;
            Vector3 p = control.transform.position;
            var c = new JSONClass();
            c["atom"] = atom.uid;
            var pos = new JSONClass();
            pos["x"] = p.x.ToString("R", CultureInfo.InvariantCulture);
            pos["y"] = p.y.ToString("R", CultureInfo.InvariantCulture);
            pos["z"] = p.z.ToString("R", CultureInfo.InvariantCulture);
            c["position"] = pos;
            return VamMcpTools.Ok(c);
        }

        VamMcpTools.Result SetNote(VamMcpTools.Args args)
        {
            _note.val = args.Str("text");
            var c = new JSONClass();
            c["note"] = _note.val;
            return VamMcpTools.Ok(c);
        }

        VamMcpTools.Result ResetNote(VamMcpTools.Args args)
        {
            _note.val = "";
            return VamMcpTools.Ok(null);
        }

        static VamMcpTools.Job WaitFrames(VamMcpTools.Args args)
        {
            int frames = args.Int("frames");
            // A job factory reports a bad argument by throwing; the library makes it an error result.
            // At most VamMcpTools.DefaultMaxSteps: the hub waits about ten seconds for a call.
            if (frames < 1 || frames > VamMcpTools.DefaultMaxSteps)
                throw new ArgumentException("frames must be 1 to " + VamMcpTools.DefaultMaxSteps);
            return new FrameWait(frames);
        }

        sealed class FrameWait : VamMcpTools.Job
        {
            readonly int _total;
            int _left;

            public FrameWait(int frames)
            {
                _total = frames;
                _left = frames;
            }

            public override VamMcpTools.Result Step()
            {
                if (--_left > 0) return null;
                var c = new JSONClass();
                c["frames"] = _total.ToString(CultureInfo.InvariantCulture);
                return VamMcpTools.Ok(c);
            }
        }
    }
}
