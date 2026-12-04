# Demo clip for the Hub page

A 60 to 90 second desktop recording that shows what vam-mcp is for: you type what you want, the
assistant works the whole of VaM (the scene, the lights, the camera, VaM's own menus, performance),
and it looks at its own result. It goes first in the Hub gallery.

Not rehearsed yet. Every beat maps to a published tool (named in brackets, from `docs/TOOLS.md`),
but the exact replies, timings and built-in item names have to come from one dry run before
recording.

## What the clip must and must not show

- SFW only. One Person in a built-in default look, fully clothed in built-in clothing; no
  third-party looks (their creators' licences and names stay off the page).
- No personal names anywhere: no Windows user name (it shows in paths like `C:\Users\<name>`),
  no account name or email in the AI app, no personal scene, look or profile names. Run the AI app
  from a folder like `C:\demo`, and start recording after any banner that names the account.
- No error states, and no permission settings that look unsafe (no "allow everything").
- VaM in desktop mode. VR is untested, so the clip shouldn't suggest it.

## Setup

1. In VaM: a scene with one Person, a floor, and a chair or sofa from VaM's built-in content,
   saved as `Demo`. Fully clothed, built-in items only. Close VaM's menu.
2. Load a different scene (VaM's default is fine), so the clip can open `Demo` on camera.
3. Screen layout at 2560x1440 or 1920x1080: VaM on the left two thirds, the AI app on the right
   third. Claude Code in Windows Terminal with a large font (the text has to be readable on a
   phone), or Claude Desktop.
4. Client permissions: allow the read-only tools so they don't prompt (`docs/PERMISSIONS.md`,
   "careful" profile), and leave `vam_core_load_scene_commit` on ask, so the clip shows the one
   approval prompt.
5. Recorder: OBS, 60 fps, both windows. Hide the taskbar and notifications.

## Beats

Type each request as written (or close to it). Speed up the waiting parts 2x to 4x in the edit and
leave the typing and the results at real speed.

| # | You type | What it does (tools) | On screen | Length |
|---|---|---|---|---|
| 1 | `Open my Demo scene.` | Previews the load, which saves a checkpoint of the open scene, then asks you before it replaces it (`vam_core_load_scene`, then `vam_core_load_scene_commit`) | The approval prompt in the AI app; you approve; the scene loads in VaM | 10 s |
| 2 | `Light her with a warm key light from her left and frame her from the waist up, from the side.` | Finds the Person, builds a light rig aimed at her head, moves the camera to a waist shot from the side (`vam_core_list_atoms`, `vam_core_add_light_rig`, `vam_core_camera`) | Lights appear, the view swings round and settles | 15 s |
| 3 | `Change her top to <a built-in top> and show me.` | Finds the item among installed content, dresses her, takes a screenshot without moving your view (`vam_find_content`, `vam_core_wear`, `vam_core_capture`) | The top changes; the screenshot shows up in the AI app | 15 s |
| 4 | `Does anything look off in that shot?` | Looks at its own screenshot and answers; if it finds something (a hand through the chair, say), it fixes it and shoots again | Its answer, ideally a small fix and a second shot | 10-20 s |
| 5 | `Open VaM's lighting tab for the key light.` | Selects the light and opens its panel in VaM's own UI (`vam_core_command` select, `vam_core_ui_panel`) | VaM's menu opens on the light's settings: the point that it drives VaM's UI, not only the scene | 8 s |
| 6 | `How smooth is this scene? Measure it for 20 seconds.` | Measures frame times inside VaM (`vam_core_frames` start, then stop) | The reply: median frame time, 1% lows, worst frames | 10 s (sped up) |

End on the framed shot in VaM with the AI app's last reply beside it. No title card is needed:
the Hub page names it.

If time is short, cut beat 5 first, then beat 6. Beats 1 to 4 are the core.

## Dry run before recording

Run the whole script once without recording and note:

- the built-in top's real name in beat 3 (ask `What tops are built into VaM?` first and pick one
  that looks clearly different);
- whether beat 2's framing needs a second try (if it does, rephrase the request, not the clip);
- any reply that's long enough to scroll the AI app (ask it to keep replies short at the start of
  the session: `Keep your replies to one or two lines.`);
- anything that prompts for permission other than beat 1's load.

## Captions (optional, burned in, 2 to 4 words each)

1. "It asks first"  2. "Lights and camera"  3. "Wardrobe, then a look"  4. "It checks its work"
5. "VaM's own menus"  6. "Performance, measured"
